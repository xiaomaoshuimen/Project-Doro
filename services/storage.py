"""管理数据文件的位置、聊天入口的独占访问和 JSON 安全写入。"""
import errno
import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
ASSETS = ROOT / "assets"

# 所有个人数据都放在 data 目录中。测试使用自己的临时目录。
CONFIG = "config.json"
HISTORY = "history.json"
MEMORIES = "memories.json"
PERSONALITY = "personality.json"
EMOTIONS = "emotions.json"
NEEDS = "needs.json"
DECISIONS = "decisions.json"
GROWTH = "growth.json"
MUSIC_TASTE = "music_taste.json"
SONG_VERSIONS = "song_versions.json"
AWARENESS = "awareness.json"
THOUGHTS = "thoughts.json"
TIME_STATS = "time_stats.json"
GREETING_STATS = "greeting_stats.json"
FEEDBACK_STATS = "feedback_stats.json"
PET_SETTINGS = "pet_settings.json"
USAGE_STATS = "usage_stats.json"
PRICES_CACHE = "prices_cache.json"


class DataSessionError(RuntimeError):
    """无法安全地打开这份数据。"""


def _lock_file(file):
    """立即尝试加锁。文件关闭或进程结束时，操作系统会释放锁。"""
    if os.name == "nt":
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def data_session(folder):
    """同一份数据只允许一个聊天入口使用。保留锁文件以免两个进程锁住不同的文件。"""
    problem = "无法使用数据目录，请检查 data 文件夹的读写权限。"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        file = (folder / ".doro.lock").open("a+b")
    except OSError as error:
        raise DataSessionError(problem) from error

    with file:
        try:
            _lock_file(file)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                problem = ("已有程序在使用这份数据。请先在原聊天窗口输入「再见」，"
                           "或右键退出桌宠，再重新打开。")
            raise DataSessionError(problem) from error
        yield


def save_json(path, data):
    """先完整写入临时文件，再替换旧文件，避免中途退出损坏记录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False,
                           prefix=".xiyue-", suffix=".tmp")
    temp = Path(f.name)
    try:
        with f:
            json.dump(data, f, ensure_ascii=False, indent=4, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
