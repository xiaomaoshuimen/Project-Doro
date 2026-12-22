"""点歌的云端执行入口。开机前只做本机准备，取回成品后先关机再保存和播放。"""
from contextlib import contextmanager
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import threading
import time

from services import cover, compshare
from . import provider
from .provider import Problem


def enabled():
    # 明确登记过才默认开启。凭据失效时要提示原因，不能偷偷改用本机显卡。
    return cover._local(cover.HOME) and (cover.HOME / "cloud/instances.json").is_file()


@contextmanager
def _exclusive(home):
    """桌面、命令行和启动恢复共用系统锁，防止为同一首歌重复付费。"""
    path = home / "cloud"
    if not cover._local(home) or not path.is_dir() or path.is_symlink() or path.is_junction():
        raise Problem("请检查本机云端翻唱绑定目录。")
    with (path / "task.lock").open("a+b") as f:
        f.seek(0)
        try:
            import sys
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_NB | fcntl.LOCK_EX)
        except OSError as error:
            raise Problem("还有一首歌正在云端处理或确认关机，请稍后再试。") from error
        yield


def recover_on_startup(notify):
    home = cover.HOME
    if not cover._local(home) or not (home / "cloud/pending.json").is_file():
        return

    def recover():
        try:
            with _exclusive(home):
                provider.recover(home)
        except Exception:
            if (home / "cloud/pending.json").exists():
                try:
                    notify(provider.ALERT)
                except RuntimeError:
                    pass  # 桌宠已退出，下次启动仍会检查
    threading.Thread(target=recover, daemon=False, name="DoroCloudStop").start()


def _perform(home, source, work, cancel, progress):
    from . import audio, payload, transport
    start = None

    def check():
        if cancel.is_set():
            raise InterruptedError
        if start is not None and time.monotonic() - start >= provider.SECONDS - 70:
            raise Problem("云端翻唱快到时限了，已停止这次任务。可以试试短一些的版本。")

    check()
    progress(2, "正在提取音频，视频画面和原文件名不上传")
    song = work / "song.wav"
    frames, song_hash = audio.prepare_audio(source, song, check)
    progress(5, "正在核对 15 步翻唱需要的音色和模型")
    try:
        bundle = payload.prepare(home, cover.ENGINE.parent, work, check)
    except ValueError:
        raise Problem("本地音色或歌声模型校验未通过，未开机。") from None
    machine = provider.choose(home, check, progress)
    card = machine.card
    check()
    progress(12, f"正在启动 RTX {card} 并设置定时关机")
    start = time.monotonic()
    try:
        machine.start(check)
        check()
        try:
            transport.execute(machine, bundle, home, song, work, check, progress)
        except transport.TransferError as error:
            raise Problem(str(error)) from None
    finally:
        if machine.lease:
            # 即使窗口已销毁、界面回调失败或取消信号已触发，也必须独立执行关机。
            try:
                progress(93, f"正在确认 RTX {card} 已关机")
            finally:
                machine.stop()
    start = None
    check()
    progress(97, "云端已关机，正在核对成品")
    result = audio.save(work, home / "output", source.stem, card, bundle.model_sha256,
                        frames, song_hash, check)
    if machine.cleanup_pending:
        result["cleanup_warning"] = "未能确认清理云端临时音频，下次使用该实例会重试。"
    return result


def run(source: Path, cancel, progress):
    """只有用户点歌触发。计费与音频操作在工作线程中执行，不重发开机请求。"""
    home = cover.HOME
    try:
        with _exclusive(home):
            provider.recover(home)
            if cancel.is_set():
                raise InterruptedError
            for path in (home / "temp", home / "output"):
                if path.is_symlink() or path.is_junction():
                    raise Problem("翻唱临时目录和成品目录不能指向其他位置。")
                path.mkdir(exist_ok=True)
            if shutil.disk_usage(home).free < 1600 * 1024**2:
                raise Problem("请先在语音盘留出 1.6 GB 临时空间，未开机。")
            with TemporaryDirectory(prefix="cloud-", dir=home / "temp") as folder:
                return _perform(home, Path(source), Path(folder), cancel, progress)
    except (InterruptedError, Problem):
        raise
    except compshare.ConnectionCheckError as error:
        raise Problem(str(error)) from None
    except ImportError:
        raise Problem("云端翻唱缺少依赖，请同步 Doro 项目环境后再试。") from None
    except Exception:
        raise Problem("这次云端翻唱没有完成，请检查网络、原曲和模型文件后再试。") from None
