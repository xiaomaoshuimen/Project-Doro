"""只在发布机运行。两个平台都先填好草稿，再把它设为最新正式版。"""
import hashlib
import json
import re
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class PublishError(RuntimeError):
    """可直接展示，不带访问令牌、临时 URL 或远端响应正文。"""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(_NoRedirect())
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}")
_API_HOSTS = {"api.github.com", "uploads.github.com", "api.cnb.cool"}
_DOWNLOAD_HOSTS = {"cnb.cool", "asset.cnb.cool", "github.com",
                   "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_MAX_JSON = 8 * 1024 * 1024
_NAMES = ("Doro-Setup.exe", "update.json")


def _checked_url(url, *, upload=False):
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        allowed = (host.endswith((".cnb.cool", ".myqcloud.com", ".tencentcos.cn"))
                   if upload else host in _DOWNLOAD_HOSTS)
        if allowed and parts.scheme == "https" and parts.netloc == host and not parts.fragment:
            return url
    except (ValueError, TypeError, AttributeError):
        pass
    raise PublishError("附件地址不属于预期的 HTTPS 服务，已停止。")


def _request(url, method="GET", *, token=None, body=None, missing_ok=False, file_size=None):
    """只向固定的 API 主机发令牌。附件下载手动逐跳跟随，第一跳后始终匿名。"""
    downloading = file_size is not None
    for _ in range(6):
        headers = {"User-Agent": "Doro-Release/1"}
        host = urlsplit(url).hostname
        if token:
            if host not in _API_HOSTS or not url.startswith(f"https://{host}/"):
                raise PublishError("拒绝向非发布平台发送令牌。")
            headers["Authorization"] = "Bearer " + token
            headers["Accept"] = ("application/vnd.cnb.api+json" if host == "api.cnb.cool"
                                 else "application/vnd.github+json")
        if downloading:
            headers["Accept"] = "application/octet-stream"
        if isinstance(body, dict):
            headers["Content-Type"] = "application/json"
            body = json.dumps(body, ensure_ascii=False).encode()
        try:
            if isinstance(body, Path):
                headers["Content-Length"] = str(body.stat().st_size)
                headers["Content-Type"] = "application/octet-stream"
                with body.open("rb") as src:
                    request = Request(url, src, headers, method=method)
                    with _OPENER.open(request, timeout=180) as response:
                        if response.status not in (200, 201, 204):
                            raise PublishError("平台未接受上传。")
                        return
            request = Request(url, body, headers, method=method)
            with _OPENER.open(request, timeout=60) as response:
                if downloading:
                    digest = hashlib.sha256()
                    count = 0
                    while chunk := response.read(1024 * 1024):
                        count += len(chunk)
                        if count > file_size:
                            break
                        digest.update(chunk)
                    if response.status != 200 or count != file_size:
                        raise PublishError("远端附件大小与本地不一致。")
                    return digest.hexdigest()
                if method == "PATCH" or (method == "POST" and body is None):
                    return
                raw = response.read(_MAX_JSON + 1)
                if len(raw) > _MAX_JSON:
                    raise PublishError("平台接口返回的内容过大。")
                return json.loads(raw)
        except HTTPError as exc:
            exc.close()
            if missing_ok and exc.code == 404:
                return None
            if downloading and exc.code in (301, 302, 303, 307, 308) and exc.headers.get("Location"):
                url = _checked_url(urljoin(url, exc.headers["Location"]))
                token = None
                continue
            raise PublishError(f"发布平台请求失败（HTTP {exc.code}）。请检查权限与网络后重试。") from None
        except (OSError, ValueError, HTTPException, RecursionError):
            raise PublishError("发布请求中断或响应无效。请使用同一份发布包重试。") from None
    raise PublishError("下载重定向次数过多。")


def _file_hash(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def _validate(provider, repo, version):
    if (provider not in ("github", "cnb") or not isinstance(repo, str) or len(repo) > 240
            or not isinstance(version, str) or not _VERSION.fullmatch(version)
            or len(repo.split("/")) < 2 or (provider == "github" and repo.count("/") != 1)
            or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", segment) or segment in (".", "..")
                   for segment in repo.split("/"))):
        raise PublishError("请检查平台、仓库路径和版本号。")


def _id(obj):
    value = str(obj.get("id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise PublishError("平台没有返回有效的版本或附件 ID。")
    return value


class _Publisher:
    def __init__(self, provider, repo, token, version):
        _validate(provider, repo, version)
        if not isinstance(token, str) or not token or not token.isascii() or not token.isprintable() or " " in token:
            raise PublishError("缺少有效的发布令牌。")
        self.token = token
        self.tag = "v" + version
        self.github = provider == "github"
        self.repo = repo
        self.branch = None
        self.base = (f"https://api.github.com/repos/{repo}" if self.github
                     else f"https://api.cnb.cool/{repo}")
        self.releases = self.base + ("/releases" if self.github else "/-/releases")

    def get(self, url, *, optional=False):
        result = _request(url, token=self.token, missing_ok=optional)
        if isinstance(result, dict) or (optional and result is None):
            return result
        raise PublishError("无法读取远端仓库或版本。")

    def check(self):
        info = self.get(self.base)
        visibility = info.get("visibility" if self.github else "visibility_level")
        if visibility not in ("public", "Public"):
            raise PublishError("更新源需要公开仓库，请核对仓库地址及可见性。")
        if self.github and (info.get("permissions") or {}).get("push") is False:
            raise PublishError("GitHub 账号没有该仓库的写权限。")
        if not self.github and self.branch is None:
            branch = self.get(self.base + "/-/git/head").get("name")
            if not isinstance(branch, str) or not branch:
                raise PublishError("CNB 仓库需先初始化默认分支。")
            self.branch = branch
        latest = self.get(self.releases + "/latest", optional=True)
        if latest is not None:
            remote = str(latest.get("tag_name", "")).removeprefix("v")
            if (not _VERSION.fullmatch(remote)
                    or tuple(map(int, remote.split("."))) > tuple(map(int, self.tag[1:].split(".")))):
                raise PublishError("远端最新版本号更高或无法比较，已停止发布。")

    def find(self):
        # GitHub 的按标签查询不一定返回草稿。带写权限的列表能找到中断的发布。
        existing = self.get(self.releases + "/tags/" + self.tag, optional=True)
        if existing:
            return existing
        param = "per_page" if self.github else "page_size"
        for page in range(1, 101):
            results = _request(f"{self.releases}?{param}=50&page={page}", token=self.token)
            if not isinstance(results, list) or any(not isinstance(r, dict) for r in results):
                raise PublishError("无法确认旧草稿，已停止。")
            matching = [r for r in results if r.get("tag_name") == self.tag]
            if len(matching) > 1:
                raise PublishError("同一版本有多份草稿，请先核对。")
            if matching:
                return self.get(self.releases + "/" + _id(matching[0]))
            if len(results) < 50:
                return None
        raise PublishError("发行记录过多，未能完成同版本检查。")

    def create(self, name, draft_body):
        form = {"tag_name": self.tag, "name": name, "body": draft_body,
                "draft": True, "prerelease": False}
        if not self.github:
            form.update(target_commitish=self.branch, make_latest="false")
        release = _request(self.releases, "POST", token=self.token, body=form)
        if not isinstance(release, dict) or release.get("draft") is not True:
            raise PublishError("平台没有确认草稿状态。")
        return release

    def upload(self, rid, file):
        if self.github:
            url = f"https://uploads.github.com/repos/{self.repo}/releases/{rid}/assets?name={file.name}"
            _request(url, "POST", token=self.token, body=file)
            return

        # CNB 需要申请临时地址、匿名 PUT、回调确认三个步骤。
        endpoint = self.releases + "/" + rid
        slot = _request(endpoint + "/asset-upload-url", "POST", token=self.token,
                        body={"asset_name": file.name, "size": file.stat().st_size,
                              "overwrite": False, "ttl": 0})
        if not isinstance(slot, dict):
            raise PublishError("CNB 未返回上传信息。")
        verify = slot.get("verify_url") or ""
        prefix = endpoint + "/asset-upload-confirmation/"
        if (not isinstance(verify, str) or not verify.lower().startswith(prefix.lower())
                or ".." in unquote(urlsplit(verify).path).split("/") or "#" in verify):
            raise PublishError("CNB 上传确认地址与当前发行版不符。")
        out = _checked_url(slot.get("upload_url") or "", upload=True)
        _request(out, "PUT", body=file)
        _request(verify, "POST", token=self.token)

    def verify_asset(self, asset, path, sha):
        if asset.get("size") != path.stat().st_size:
            raise PublishError("已有同名附件，但大小不同，拒绝覆盖。")
        digest = str(asset.get("digest") or "").removeprefix("sha256:")
        if str(asset.get("hash_algo")).lower().replace("-", "") == "sha256":
            digest = str(asset.get("hash_value"))
        if not re.fullmatch("[a-fA-F0-9]{64}", digest):
            url = (self.releases + "/assets/" + _id(asset) if self.github
                   else self.releases + "/download/" + self.tag + "/" + path.name)
            digest = _request(url, token=self.token, file_size=path.stat().st_size)
        if digest.lower() != sha:
            raise PublishError("已有同名附件，但 SHA-256 不同，拒绝覆盖。")

    def send(self, files, notes):
        hashes = {f.name: _file_hash(f) for f in files}
        name = f"Doro {self.tag}"
        # 用草稿指纹识别同一批文件，避免重试时发布用户另外创建的草稿。
        draft_body = notes + f"\n\n<!-- Doro {hashes['update.json']} -->"
        release = self.find() or self.create(name, draft_body)
        rid = _id(release)

        def attachments(record):
            if (record.get("tag_name") != self.tag or record.get("prerelease") or _id(record) != rid
                    or (record.get("draft") and (record.get("name") != name
                        or str(record.get("body") or "").replace("\r\n", "\n").strip() != draft_body.strip()))):
                raise PublishError("同标签已有其他发布或不同的草稿，请先核对。")
            found = {}
            for item in record.get("assets") or []:
                key = item.get("name") if isinstance(item, dict) else None
                if not isinstance(key, str) or key in found or (key not in _NAMES and record.get("draft")):
                    raise PublishError("草稿附件清单异常，请先核对。")
                found[key] = item
            return found

        missing = []
        existing = attachments(release)
        for path in files:
            if path.name in existing:
                self.verify_asset(existing[path.name], path, hashes[path.name])
            else:
                missing.append(path)
        if release.get("draft") is not True:
            if missing:
                raise PublishError("同名正式版缺少附件，拒绝直接修改。")
            return

        for path in missing:
            self.upload(rid, path)
        url = self.releases + "/" + rid
        ready = self.get(url)
        if ready.get("draft") is not True:
            raise PublishError("草稿状态已经改变。")
        complete = attachments(ready)
        for path in files:
            item = complete.get(path.name)
            if not item:
                raise PublishError("平台暂未确认全部附件，请稍后用同一份发布包重试。")
            self.verify_asset(item, path, hashes[path.name])
        self.check()
        _request(url, "PATCH", token=self.token, body={"body": notes, "draft": False,
                                                      "prerelease": False, "make_latest": "true"})


def preflight(provider, repo, token, version):
    """只读检查仓库和版本。"""
    _Publisher(provider, repo, token, version).check()


def publish(provider: str, repo: str, token: str, version: str, notes: str,
            installer: Path, manifest: Path) -> None:
    """发布已签名的完整包。网络异常后使用同一批文件重新执行即可。"""
    files = (Path(installer), Path(manifest))
    if (tuple(f.name for f in files) != _NAMES
            or not all(f.is_file() and not f.is_symlink() and f.stat().st_size for f in files)):
        raise PublishError("需要 Doro-Setup.exe 和 update.json。")
    remote = _Publisher(provider, repo, token, version)
    remote.check()
    remote.send(files, notes.replace("\r\n", "\n").strip())


def verify_public(provider, repo, version, installer, manifest):
    """从用户实际使用的地址匿名下载两个附件，逐个核对长度和 SHA-256。"""
    from services.updates import asset_url, latest_tag, UpdateError

    _validate(provider, repo, version)
    tag = "v" + version
    try:
        for delay in (0, 2, 5):
            if delay:
                time.sleep(delay)
            if latest_tag(provider, repo) == tag:
                break
        else:
            raise PublishError("匿名访问时还没有看到指定最新版本。")
        for path in (Path(manifest), Path(installer)):
            url = asset_url(provider, repo, tag, path.name)
            if _request(url, file_size=path.stat().st_size) != _file_hash(path):
                raise PublishError("匿名下载的内容与发布文件不一致。")
    except UpdateError:
        raise PublishError("无法匿名访问最新版本，请检查公开地址。") from None
