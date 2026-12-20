"""Windows 安装版更新。旧程序的副本等待原进程退出，再离线备份、安装和自检。"""
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from services import history_store, storage, updates

_UNINSTALL = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
              r"\{EE7B034F-D76B-41D4-8C92-0252DFD2E110}_is1")


def _plain(path):
    # 安装目录、更新包和备份均只允许本机真实路径，避免通过联接点写入其它位置。
    if (not path.is_absolute() or str(path).startswith(("\\\\", "//"))
            or path.resolve(strict=True) != path or path.is_symlink() or path.is_junction()):
        raise ValueError("更新目录或文件位置异常。")
    return path


def _installed_dir():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        raise ValueError("自动安装仅适用于 Windows 安装版。")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _UNINSTALL) as key:
        app = _plain(Path(winreg.QueryValueEx(key, "InstallLocation")[0]))
    profile = _plain(storage.ROOT)
    if (app.is_relative_to(profile) or profile.is_relative_to(app)
            or not _plain(app / "Doro.exe").is_file() or not _plain(app / "_internal").is_dir()):
        raise ValueError("请用原安装包手动更新。")
    return app


def available():
    """源码、未安装的解压副本、失效的安装记录都不能自动覆盖安装。"""
    try:
        return _installed_dir() / "Doro.exe" == Path(sys.executable)
    except (OSError, ValueError):
        return False


def _package(version):
    if updates.version_key(version) <= updates.version_key(updates.current_version()):
        raise ValueError("更新版本无效。")
    folder = storage.DATA_DIR / "updates" / version
    _plain(folder / updates.MANIFEST)
    return _plain(folder / updates.INSTALLER)


def _check_files(folder, names):
    for name in names:
        path = Path(folder) / name
        if path.is_symlink() or path.is_junction():
            raise ValueError("程序中含有链接，请手动更新。")
    return []


def _backup_program(app):
    backup = storage.ROOT / "update-backup"
    backup.mkdir(exist_ok=True)
    program = _plain(backup) / "program"
    history = history_store.active_path(storage.DATA_DIR).resolve()
    if history.is_relative_to(backup) or history.is_relative_to(app / "_internal"):
        raise ValueError("请先将聊天记录移出程序和更新备份目录。")
    if program.exists():
        # 只回收本程序明确标记的旧副本。目录中出现个人记录时宁可中止。
        if (not (_plain(program) / ".doro-backup").is_file()
                or any(program.rglob(storage.HISTORY))
                or any(p.name not in {"Doro.exe", "_internal", ".doro-backup"}
                       and not re.fullmatch(r"[a-f0-9]{32}(?:\.go)?", p.name)
                       for p in program.iterdir())):
            raise ValueError("请先检查 update-backup 下的旧文件。")
        shutil.rmtree(program)
    elif (backup / "data.zip").exists():
        raise ValueError("请先检查 update-backup 下是否有其他备份。")
    program.mkdir()
    (program / ".doro-backup").touch()
    shutil.copy2(app / "Doro.exe", program / "Doro.exe")
    shutil.copytree(app / "_internal", program / "_internal", ignore=_check_files)
    return program


def _backup_data(backup):
    """只备份个人设置、记忆和聊天，不复制 .env、日志、安装包或旧聊天副本。"""
    data = _plain(storage.DATA_DIR)
    history = history_store.active_path(data)
    temporary = backup / (uuid4().hex + ".tmp")
    try:
        with ZipFile(temporary, "x", ZIP_DEFLATED) as archive:
            for item in data.glob("*.json"):
                if not item.name.startswith("history") or item.name == history_store.LOCATION:
                    archive.write(_plain(item), "data/" + item.name)
            if history.exists():
                name = "data/" if history.parent == data else "external/"
                archive.write(_plain(history), name + storage.HISTORY)
        temporary.replace(backup / "data.zip")
    finally:
        temporary.unlink(missing_ok=True)


def _child(executable, *args):
    # PyInstaller 子进程必须从自己的 _internal 载入库，不能继续锁住待升级的文件。
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    for name in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        env.pop(name, None)
    if hasattr(sys, "_MEIPASS"):
        bundle = Path(sys._MEIPASS)
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                      if p and not Path(p).is_relative_to(bundle))
    if executable.name != updates.INSTALLER or not hasattr(sys, "_MEIPASS"):
        return subprocess.Popen([str(executable), *args], cwd=executable.parent, env=env)
    # 只在单线程助手启动 Inno 时切回系统 DLL 搜索路径。
    import ctypes
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        return subprocess.Popen([str(executable), *args], cwd=executable.parent, env=env)
    finally:
        ctypes.windll.kernel32.SetDllDirectoryW(sys._MEIPASS)


def launch(installer, release):
    """从桌宠的工作线程调用。副本准备好并取得原进程句柄后才通知 UI 正常退出。"""
    if not available() or Path(installer) != _package(release.version):
        raise ValueError("请在原安装版中重新检查更新。")
    if updates.verify_installer(installer, release.version) != release:
        raise updates.UpdateError("更新内容已改变，请重新检查更新。")
    program = _backup_program(Path(sys.executable).parent)
    nonce = uuid4().hex
    ready = program / nonce
    child = _child(program / "Doro.exe", "--finish-update", release.version, nonce)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and child.poll() is None:
        if ready.exists():
            ready.rename(ready.with_suffix(".go"))
            return
        time.sleep(0.1)
    raise OSError("更新助手未能启动，请稍后重试。")


def _wait_for_exit(ready, app):
    import _winapi
    import ctypes
    proc = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 0x1000, False, os.getppid())
    try:
        image = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(len(image))
        if (not ctypes.windll.kernel32.QueryFullProcessImageNameW(
                ctypes.c_void_p(proc), 0, image, ctypes.byref(size))
                or Path(image.value) != app / "Doro.exe"):
            return False
        ready.touch(exist_ok=False)
        return (_winapi.WaitForSingleObject(proc, 90_000) == _winapi.WAIT_OBJECT_0
                and _winapi.GetExitCodeProcess(proc) == 0 and ready.with_suffix(".go").is_file())
    finally:
        _winapi.CloseHandle(proc)


@contextmanager
def _verified_setup(package, version):
    """从最后一次验签到 Inno 退出始终拒绝对安装包的写入和删除。"""
    import _winapi
    handle = _winapi.CreateFile(str(package), _winapi.GENERIC_READ, 1, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        updates.verify_installer(package, version)
        yield
    finally:
        _winapi.CloseHandle(handle)


def _healthy(app, version):
    try:
        child = _child(app / "Doro.exe", "--smoke-test", version)
        try:
            return child.wait(timeout=75) == 0
        except subprocess.TimeoutExpired:
            child.kill()  # 仅结束本次启动的临时目录自检，不结束用户进程。
            child.wait()
    except OSError:
        pass
    return False


def _restore(app, program):
    """恢复运行文件，保留新版残留目录供排查。绝不覆盖用户数据或手改卸载记录。"""
    recovery = app / ("repair-" + uuid4().hex)
    recovery.mkdir()
    shutil.copytree(program / "_internal", recovery / "old", ignore=_check_files)
    shutil.copy2(program / "Doro.exe", recovery / "old.exe")
    target = app / "_internal"
    if target.exists():
        _plain(target).rename(recovery / "incomplete")
    (recovery / "old").rename(target)
    (recovery / "old.exe").replace(app / "Doro.exe")


def _apply(app, program, version):
    old_version = updates.current_version()
    try:
        package = _package(version)
        _backup_data(program.parent)
        with _verified_setup(package, version):
            setup = _child(package, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/SP-", "/NORESTART",
                           "/NOCLOSEAPPLICATIONS", "/NORESTARTAPPLICATIONS",
                           "/RESTARTEXITCODE=3010", "/DIR=" + str(app))
            status = setup.wait()
    except Exception:
        return "备份、校验或启动安装程序失败，已取消更新。"
    if status == 0 and _healthy(app, version):
        # 只移除本次已验证的缓存，保留备份，不在系统盘积累历次完整安装包。
        try:
            package.unlink()
            package.with_name(updates.MANIFEST).unlink()
            package.parent.rmdir()
        except OSError:
            pass
        return ""
    # Inno 可能已自行回滚。先检查版本和离线自检，再决定是否还需恢复。
    if not _healthy(app, old_version):
        _restore(app, program)
        if not _healthy(app, old_version):
            raise OSError("旧程序自检失败。")
    return "新版本未通过安装或自检，已恢复旧版程序。"


def _warn(text):
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, text, "Doro 更新", 0x30)


def _restart(app):
    try:
        process = _child(app / "Doro.exe")
        return process.wait(timeout=4) == 0
    except subprocess.TimeoutExpired:
        return True  # 已经在运行，不能中止正常桌宠。
    except OSError:
        return False


def finish(version, nonce):
    """内部入口。安装目标只取注册表，包名、程序路径和数据位置都不能从命令行指定。"""
    try:
        app = _installed_dir()
        program = _plain(storage.ROOT / "update-backup" / "program")
        if (not re.fullmatch(r"[a-f0-9]{32}", nonce)
                or Path(sys.executable) != program / "Doro.exe" or not _wait_for_exit(program / nonce, app)):
            return 1
        with storage.data_session(storage.DATA_DIR):
            note = _apply(app, program, version)
        if not _restart(app):
            if note:
                raise OSError()
            with storage.data_session(storage.DATA_DIR):
                _restore(app, program)
                if not _healthy(app, updates.current_version()):
                    raise OSError()
            if not _restart(app):
                raise OSError()
            note = "新版本未能正常启动，已恢复旧版程序。"
        if note:
            _warn(note)
        return 0 if not note else 1
    except Exception:
        _warn("未能完成更新。请确认 Doro 已退出后重新打开，必要时手动重装。原数据目录已保留。")
        return 1
