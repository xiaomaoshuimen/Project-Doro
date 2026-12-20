"""正式版更新。远端只提供清单和安装包，本机决定版本、可信公钥和下载地址。"""
import base64
import hashlib
import json
import re
import time
import tomllib
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from services import diagnostics
from services.storage import save_json

SOURCES = Path(__file__).with_name("update_sources.json")
PRODUCT = "Doro-windows-x64"
INSTALLER = "Doro-Setup.exe"
MANIFEST = "update.json"
MAX_MANIFEST = 64 * 1024
MAX_PACKAGE = 512 * 1024 * 1024
DAY = 24 * 3600
LOCK = Lock()
NETWORK_ERRORS = (OSError, HTTPException, ValueError, RecursionError)


class UpdateError(Exception):
    """可在更新窗口中显示的提示，不能包含下载地址或原始网络异常。"""


class SourceUnavailable(UpdateError):
    pass


class UpdateCancelled(UpdateError):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    important: bool
    size: int
    sha256: str
    signature: str = ""
    provider: str = field(default="", compare=False)

    def payload(self):
        return {"product": PRODUCT, "schema": 1, "version": self.version, "notes": self.notes,
                "important": self.important, "size": self.size, "sha256": self.sha256}

    def signing_bytes(self):
        return json.dumps(self.payload(), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8")

    def document(self):
        return dict(self.payload(), signature=self.signature)


def version_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,3})(?:\.(?:0|[1-9]\d{0,3})){2}", value, re.ASCII):
        raise UpdateError("版本号应为三段数字，例如 0.10.0。")
    return tuple(map(int, value.split(".")))


def current_version():
    with (SOURCES.parents[1] / "pyproject.toml").open("rb") as f:
        version = tomllib.load(f)["project"]["version"]
    version_key(version)
    return version


def _root(provider, repo):
    if (not isinstance(repo, str) or len(repo) > 240
            or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", repo, re.ASCII)
            or any(part in {".", ".."} for part in repo.split("/"))):
        raise UpdateError("更新仓库路径不正确。")
    if provider == "github" and repo.count("/") == 1:
        return f"https://github.com/{repo}/releases"
    if provider == "cnb":
        return f"https://cnb.cool/{repo}/-/releases"
    raise UpdateError("更新源不正确。")


def load_config():
    try:
        config = json.loads(SOURCES.read_text(encoding="utf-8"))
        for key in ("github", "cnb", "public_key"):
            if not isinstance(config[key], str):
                raise ValueError
        for provider, repo in _channels(config):
            _root(provider, repo)
        if config["public_key"]:
            _public_key(config["public_key"])
        return config
    except (OSError, KeyError, ValueError, TypeError, RecursionError) as exc:
        raise UpdateError("更新配置不完整，请重新安装官方版本。") from exc


def _public_key(encoded):
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(encoded, validate=True))


def _channels(config):
    return [(name, config[name]) for name in ("cnb", "github") if config[name]]


def configured():
    try:
        config = load_config()
        return bool(config["public_key"] and _channels(config))
    except UpdateError:
        return False


def parse_release(raw, public_key, provider=""):
    try:
        if len(raw) > MAX_MANIFEST:
            raise ValueError
        data = json.loads(raw.decode("utf-8"))
        release = Release(*(data[key] for key in ("version", "notes", "important", "size",
                                                 "sha256", "signature")), provider=provider)
        if (data != release.document() or type(data["schema"]) is not int
                or not isinstance(release.notes, str) or len(release.notes) > 6000
                or type(release.important) is not bool or type(release.size) is not int
                or not 0 < release.size <= MAX_PACKAGE
                or not re.fullmatch("[0-9a-f]{64}", release.sha256)):
            raise ValueError
        version_key(release.version)
        _public_key(public_key).verify(base64.b64decode(release.signature, validate=True),
                                       release.signing_bytes())
        return release
    except (ValueError, TypeError, KeyError, InvalidSignature, RecursionError) as exc:
        raise UpdateError("更新信息未通过签名或格式校验。") from exc


def verify_installer(installer, expected_version):
    """更新助手在真正执行安装前再从磁盘复验，不能只信下载阶段的检查。"""
    installer = Path(installer)
    try:
        with installer.with_name(MANIFEST).open("rb") as f:
            release = parse_release(f.read(MAX_MANIFEST + 1), load_config()["public_key"])
        if (release.version != expected_version
                or version_key(release.version) <= version_key(current_version())
                or installer.name != INSTALLER or installer.is_symlink()
                or installer.stat().st_size != release.size):
            raise UpdateError("安装包版本或大小不符，已停止更新。")
        with installer.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != release.sha256:
                raise UpdateError("安装包内容不符，已停止更新。")
        return release
    except OSError as exc:
        raise UpdateError("无法读取已下载的更新。") from exc


class _Redirect(HTTPRedirectHandler):
    def __init__(self, follow):
        self.follow = follow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.follow:
            return None
        url = urlsplit(newurl)
        if (url.scheme != "https" or url.username is not None or url.port not in (None, 443)
                or url.hostname not in {"github.com", "release-assets.githubusercontent.com",
                                        "objects.githubusercontent.com", "cnb.cool", "asset.cnb.cool"}):
            raise UpdateError("下载地址无法确认，请稍后再试。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, *, follow=True, timeout=5):
    req = Request(url, headers={"User-Agent": "Doro-Updater", "Cache-Control": "no-cache"})
    return build_opener(_Redirect(follow)).open(req, timeout=timeout)


def latest_tag(provider, repo):
    """公开网页入口能匿名查询，禁止将发布令牌打包进用户的桌宠。"""
    base = _root(provider, repo)
    try:
        with _open(base + "/latest", follow=False):
            raise UpdateError("更新源没有返回版本信息。")
    except HTTPError as exc:
        with exc:
            if exc.code not in (301, 302, 303, 307, 308) or not exc.headers.get("Location"):
                raise SourceUnavailable("暂时无法访问更新源。") from exc
            target = unquote(urljoin(base + "/latest", exc.headers["Location"])).rstrip("/")
        if target == base:
            return ""
        if not target.startswith(base + "/tag/v"):
            raise UpdateError("更新源返回的版本地址无效。")
        tag = target.removeprefix(base + "/tag/")
        version_key(tag[1:])
        return tag
    except NETWORK_ERRORS as exc:
        raise SourceUnavailable("暂时无法访问更新源。") from exc


def asset_url(provider, repo, tag, filename):
    if not tag.startswith("v") or filename not in (MANIFEST, INSTALLER):
        raise UpdateError("无效的更新地址。")
    version_key(tag[1:])
    return f"{_root(provider, repo)}/download/{tag}/{filename}"



def _state_file(folder):
    return Path(folder) / "update_state.json"


def _state(folder):
    try:
        obj = json.loads(_state_file(folder).read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            return obj
    except NETWORK_ERRORS:
        pass
    return {}


def _recent(value):
    return type(value) in (float, int) and 0 <= time.time() - value < DAY


def due(data_dir):
    return configured() and not _recent(_state(data_dir).get("checked"))


def snooze(data_dir, release):
    with LOCK:
        state = _state(data_dir)
        state.update(deferred=release.version, deferred_at=time.time())
        save_json(_state_file(data_dir), state)


def _discover(provider, repo, public_key, installed):
    tag = latest_tag(provider, repo)
    if not tag or version_key(tag[1:]) <= installed:
        return None
    with _open(asset_url(provider, repo, tag, MANIFEST)) as response:
        raw = response.read(MAX_MANIFEST + 1)
    release = parse_release(raw, public_key, provider)
    if tag != "v" + release.version:
        raise UpdateError("更新清单与版本号不一致。")
    return release


def check(data_dir, *, manual=False):
    config = load_config()
    if not config["public_key"] or not _channels(config):
        raise UpdateError("尚未配置正式更新渠道。")
    with LOCK:
        state = _state(data_dir)
        if not manual and _recent(state.get("checked")):
            return None
        state["checked"] = time.time()
        try:
            save_json(_state_file(data_dir), state)
        except OSError as error:
            diagnostics.record("upgrade", error)
            if not manual:
                return None

    installed = version_key(current_version())
    found, failures, incomplete = {}, 0, False
    for provider, repo in _channels(config):
        try:
            release = _discover(provider, repo, config["public_key"], installed)
        except (*NETWORK_ERRORS, UpdateError) as exc:
            diagnostics.record("upgrade", exc)
            failures += 1
            # 另一个渠道已确认没有新版时，单纯断网不应让检查失败。
            if not isinstance(exc, SourceUnavailable):
                incomplete = True
            continue
        if release:
            key = version_key(release.version)
            if key in found and release != found[key]:
                raise UpdateError("两个渠道的同一版本内容不一致，已暂停更新。")
            found.setdefault(key, release)
    if not found:
        if failures == len(_channels(config)) or incomplete:
            raise UpdateError("暂时无法确认最新版本，请检查网络或稍后重试。")
        return None
    latest = found[max(found)]
    if (not manual and latest.version == state.get("deferred")
            and _recent(state.get("deferred_at"))):
        return None
    return latest


def _receive(url, file, release, progress, cancelled):
    digest = hashlib.sha256()
    received = 0
    start = time.monotonic()
    progress(0, release.size)
    with _open(url, timeout=12) as response:
        length = response.headers.get("Content-Length")
        if response.status != 200 or (length is not None and int(length) != release.size):
            raise UpdateError("安装包大小不符。")
        while True:
            if cancelled():
                raise UpdateCancelled("已取消下载。")
            if time.monotonic() - start > 1800:
                raise UpdateError("下载超时。")
            block = response.read(128 * 1024)
            if not block:
                break
            received += len(block)
            if received > release.size:
                raise UpdateError("安装包过大。")
            file.write(block)
            digest.update(block)
            progress(received, release.size)
    if received != release.size or digest.hexdigest() != release.sha256:
        raise UpdateError("安装包下载不完整或内容不符。")


def download(data_dir, release, progress, cancelled):
    config = load_config()
    verified = parse_release(json.dumps(release.document()).encode(), config["public_key"])
    if version_key(verified.version) <= version_key(current_version()):
        raise UpdateError("已阻止重复安装或降级。")
    folder = Path(data_dir)
    try:
        for part in ("updates", verified.version):
            folder = folder / part
            if folder.is_symlink() or folder.is_junction():
                raise UpdateError("更新目录异常，已停止下载。")
            folder.mkdir(exist_ok=True, parents=True)
    except OSError as exc:
        raise UpdateError("更新目录不可写，请检查权限或磁盘空间。") from exc
    installer = folder / INSTALLER
    channels = sorted(_channels(config), key=lambda entry: entry[0] != release.provider)
    for provider, repo in channels:
        if cancelled():
            raise UpdateCancelled("已取消下载。")
        temp = None
        try:
            url = asset_url(provider, repo, "v" + verified.version, INSTALLER)
            with NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as file:
                temp = Path(file.name)
                _receive(url, file, verified, progress, cancelled)
            if cancelled():
                raise UpdateCancelled("已取消下载。")
            save_json(folder / MANIFEST, verified.document())
            temp.replace(installer)
            verify_installer(installer, verified.version)
            return installer
        except UpdateCancelled:
            raise
        except (*NETWORK_ERRORS, UpdateError) as error:
            diagnostics.record("upgrade", error)
        finally:
            if temp:
                temp.unlink(missing_ok=True)
    raise UpdateError("下载或校验未完成，请检查网络和磁盘空间，再试一次。")
