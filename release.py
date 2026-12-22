"""维护者入口。默认只在本地做预演，只有 --publish 会提交版本并同步两个渠道。"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZipFile

from services import updates
from services.storage import save_json
from tools import publish, release_key

ROOT = Path(__file__).resolve().parent
TOKENS = {"github": "DORO_GITHUB_TOKEN", "cnb": "DORO_CNB_TOKEN"}
VERSION_FILES = ("pyproject.toml", "uv.lock")
PROJECT = ("character", "core", "memory", "services", "time_system", "ui", "tools", "tests")
BUILD_SETTINGS = "build.json"


def run(args, cwd=ROOT, *, capture=False):
    """测试、Git 和打包子进程都不需要两端的发布令牌。"""
    env = os.environ.copy()
    for key in (*TOKENS.values(), "DEEPSEEK_API_KEY", "OPENAI_API_KEY", "PYTHONPATH"):
        env.pop(key, None)
    env.update(QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    return subprocess.run(args, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE if capture else None,
                          text=True, encoding="utf-8", errors="replace").stdout


def git(*args):
    return run(["git", *args], capture=True).strip()


def assert_clean(config):
    if git("branch", "--show-current") != "main" or git("status", "--porcelain"):
        raise ValueError("请在 main 分支上先检查、提交自己的修改，再发布。")
    repo = config["github"]
    if git("remote", "get-url", "--push", "--all", "origin") not in {
            "https://github.com/" + repo, f"https://github.com/{repo}.git", f"git@github.com:{repo}.git"}:
        raise ValueError("origin 与更新配置中的 GitHub 仓库不一致。")
    return git("rev-parse", "HEAD")


def notes_for(tag, file):
    if file:
        text = file.read_text(encoding="utf-8-sig").strip()
    else:
        subjects = []
        if (ROOT / ".git").exists():
            previous = git("tag", "--merged", "HEAD", "--sort=-version:refname", "--list", "v*")
            previous = next((v for v in previous.splitlines()
                             if v != tag and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", v)), "")
            commits = git("log", "-26", "--no-merges", "--format=%s", previous + "..HEAD" if previous else "HEAD")
            subjects = list(dict.fromkeys(s for s in commits.splitlines() if s and s != f"release: Doro {tag}"))[:25]
        text = "\n".join("• " + line for line in subjects) or f"Doro {tag} 版本更新"
    if not text or len(text) > 6000:
        raise ValueError("更新说明须在 1 至 6000 字内。")
    return text


def change_version(root, version):
    updates.version_key(version)
    changed = {}
    for name in VERSION_FILES:
        prefix = rb'^name = "project-xiyue"\r?\n'
        path = root / name
        data, count = re.subn(b'(' + prefix + rb'version = ")[^"]+(")', rb'\g<1>' + version.encode() + rb'\2',
                              path.read_bytes(), flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f"无法确认 {name} 中的项目版本。")
        changed[path] = data
    for path, data in changed.items():
        path.write_bytes(data)


def snapshot(target, version):
    """只收集源码、测试、公开配置和内置素材。绝不复制 data、.env 或虚拟环境。"""
    target.mkdir()
    files = [ROOT / name for name in (*VERSION_FILES, "main.py", "pet.py", "release.py",
                                     "services/prices.json", "services/update_sources.json")]
    for folder in PROJECT:
        files.extend((ROOT / folder).rglob("*.py"))
    files.extend(ROOT / "services/cloud_cover/remote" / file for file in ("run.sh", "setup.sh"))
    files.extend((ROOT / "tools/windows").glob("*.ps1"))
    files.append(ROOT / "tools/windows/Doro.iss")
    for name in ("config.json", "swing.webp", "doro-standing.png", "doro.png", "doro-four.ico", "swing.gif"):
        files.append(ROOT / "assets/characters/doro" / name)
    for source in files:
        if source.is_symlink() or not source.resolve(strict=True).is_relative_to(ROOT):
            raise ValueError("发布文件不能引用仓库外的内容。")
        relative = source.relative_to(ROOT)
        dest = target / relative
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(source, dest)
    change_version(target, version)
    digest = hashlib.sha256()
    for path in sorted(p for p in target.rglob("*") if p.is_file()):
        digest.update(path.relative_to(target).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def settings(args):
    path = release_key.private_path().with_name(BUILD_SETTINGS)
    cfg = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    for name in ("iscc", "notices", "output"):
        val = getattr(args, name) or cfg.get(name)
        if not val:
            raise ValueError("请先用 setup 设置 --iscc、--notices 和 --output。")
        cfg[name] = str(Path(val).resolve())
    if not Path(cfg["iscc"]).is_file() or not Path(cfg["notices"]).exists():
        raise ValueError("找不到 Inno Setup 或第三方许可文件。")
    if Path(cfg["output"]).is_relative_to(ROOT):
        raise ValueError("安装包应输出到项目以外的目录。")
    if args.action == "setup":
        if path.exists():
            save_json(path, cfg)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as file:
                json.dump(cfg, file, ensure_ascii=False, indent=2)
    return cfg


def collect_notices(source, folder):
    folder.mkdir()
    if source.is_dir():
        for file in source.glob("*.txt"):
            shutil.copyfile(file, folder / file.name)
    else:
        with ZipFile(source) as archive:
            for file in archive.namelist():
                if re.fullmatch(r"notices/[\w.\-]+\.txt", file):
                    (folder / file.split("/")[1]).write_bytes(archive.read(file))
    if not (folder / "THIRD-PARTY-NOTICES.txt").exists():
        raise ValueError("缺少第三方许可汇总。")
    for package in ("cryptography", "pycparser", "cffi"):
        dist = distribution(package)
        files = [f for f in dist.files or [] if f.name.startswith("LICENSE") and ".dist-info/" in str(f)]
        if not files:
            raise ValueError("没有找到依赖许可文件 " + package)
        for f in files:
            shutil.copyfile(f.locate(), folder / f"{package}-{dist.version}-{f.name}.txt")


def build(tree, work, cfg):
    print("正在隔离目录检查依赖并运行离线测试…", flush=True)
    run(["uv", "lock", "--check", "--offline"], tree)
    run([sys.executable, "-B", "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-q"], tree)
    collect_notices(Path(cfg["notices"]), work / "notices")
    print("正在生成 Windows 安装包并运行自检…", flush=True)
    run([shutil.which("pwsh") or "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(tree / "tools/windows/build.ps1"), "-Project", str(tree), "-PythonExe", sys.executable,
         "-ISCC", cfg["iscc"], "-Notices", str(work / "notices"), "-Output", str(work / "build")], tree)
    return work / "build/release" / updates.INSTALLER



def package(tree, output, cfg, version, notes, important, fingerprint):
    installer = output / updates.INSTALLER
    manifest = output / updates.MANIFEST
    marker = output / "source.sha256"
    if output.exists():
        # 断线重试复用首次产物。重新构建的 exe 即使源码相同，字节也可能不同。
        if not all(p.is_file() for p in (marker, installer, manifest)):
            raise ValueError("输出目录已存在且不完整，请先检查目录。")
        signed = updates.parse_release(manifest.read_bytes(), updates.load_config()["public_key"])
        with installer.open("rb") as f:
            same = hashlib.file_digest(f, "sha256").hexdigest() == signed.sha256
        if not (same and signed.version == version and signed.notes == notes and signed.important == important
                and signed.size == installer.stat().st_size and marker.read_text("ascii") == fingerprint):
            raise ValueError("同版本已有不同产物，请保留原包，核对源码、参数和版本号。")
        print("使用已验证的同一批发布文件。")
        return installer, manifest
    work = tree.parent
    setup = build(tree, work, cfg)
    ready = work / "ready"
    ready.mkdir()
    setup.replace(ready / updates.INSTALLER)
    release_key.sign_package(ready / updates.INSTALLER, version, notes, important)
    (ready / marker.name).write_text(fingerprint, encoding="ascii")
    ready.rename(output)
    return installer, manifest


def push_tag(config, version, tag, original):
    if assert_clean(config) != original:
        raise ValueError("构建期间 HEAD 发生变化，请重新检查版本。")
    existing = git("tag", "--list", tag)
    if existing:
        if updates.current_version() != version or git("rev-list", "-1", tag) != original:
            raise ValueError("已有同名标签指向其它版本，拒绝改写。")
    else:
        if updates.current_version() != version:
            change_version(ROOT, version)
            git("commit", "--only", "-m", "release: Doro " + tag, "--", *VERSION_FILES)
        git("tag", "-a", tag, "-m", "Doro " + tag)
    # 依靠服务端拒绝非快进和同名标签冲突；不使用强制推送。
    git("push", "--atomic", "origin", "refs/heads/main", "refs/tags/" + tag)


def release(args):
    version = args.action.removeprefix("v")
    tag = "v" + version
    if updates.version_key(version) < updates.version_key(updates.current_version()):
        raise ValueError("发布版本不能低于项目版本。")
    config = updates.load_config()
    if args.publish and not all(config[p] for p in TOKENS):
        raise ValueError("正式双源发布还缺少仓库地址，请先配置 services/update_sources.json。")
    cfg = settings(args)
    release_key.read_key()
    original, credentials = None, {}
    if args.publish:
        original = assert_clean(config)
        for provider, var in TOKENS.items():
            token = os.environ.get(var)
            if not token:
                raise ValueError(f"缺少发布凭证 {var}。")
            credentials[provider] = token
        for provider, token in credentials.items():
            publish.preflight(provider, config[provider], token, version)
    notes = notes_for(tag, args.notes)
    folder = tag if args.publish else f"{tag}-{datetime.now():%Y%m%d-%H%M%S}"
    output = Path(cfg["output"]) / ("正式发布" if args.publish else "本地预演") / folder
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="build-") as work:
        tree = Path(work) / "src"
        fingerprint = snapshot(tree, version)
        installer, manifest = package(tree, output, cfg, version, notes, args.important, fingerprint)
        if not args.publish:
            print("预演完成。没有提交、推送或上传。", output)
            return
        # 若工作区中途有修改，拒绝把错误的标签和安装包配对。
        if snapshot(Path(work) / "compare", version) != fingerprint:
            raise ValueError("发布内容已变更，请重新核对。")
    push_tag(config, version, tag, original)
    for provider, token in credentials.items():
        repo = config[provider]
        print(f"正在发布并匿名复核 {provider}…", flush=True)
        publish.publish(provider, repo, token, version, notes, installer, manifest)
        publish.verify_public(provider, repo, version, installer, manifest)
        print(f"{provider} 验证通过。")
    print(f"Doro {tag} 双源发布完成。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", help="setup、init-key 或 v主版本.次版本.修订号")
    parser.add_argument("--iscc", type=Path)
    parser.add_argument("--notices", type=Path, help="许可文件目录或包含 notices 目录的 ZIP")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--notes", type=Path, help="UTF-8 更新说明文本，默认提取提交标题")
    parser.add_argument("--important", action="store_true", help="重要修复，空闲时优先提醒")
    parser.add_argument("--publish", action="store_true", help="实际提交版本、推送并发布到两个平台")
    args = parser.parse_args(argv)
    try:
        if args.action == "init-key":
            release_key.initialize()
            print("已核对本机签名密钥与项目公钥。")
        elif args.action == "setup":
            settings(args)
            print("已保存本机打包路径。")
        else:
            release(args)
    except (OSError, ValueError, KeyError, updates.UpdateError, publish.PublishError,
            subprocess.CalledProcessError, shutil.Error) as exc:
        print("流程已停止。", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
