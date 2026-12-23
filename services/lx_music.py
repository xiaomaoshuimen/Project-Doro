"""借助本机洛雪音乐桌面端获取点歌音轨。"""
from threading import Event, Lock
from time import monotonic

import av

from services import (lx_automation, lx_files, music_experience, music_library, open_song,
                      song_catalog, song_clips, song_import)


_active = Lock()
_BUDGET = 180
# 取消界面等待不会取消外部客户端的任务。短期保留未确认任务，防止再次点歌重复提交。
_unresolved = {}


def _guard(identity, cancel):
    for key, (_, until) in tuple(_unresolved.items()):
        if until <= monotonic():
            del _unresolved[key]
    if identity in _unresolved:
        ticket, _ = _unresolved[identity]
        if ticket and lx_automation.task_status(ticket, cancel) in ("failed", "blocked", "corrupt"):
            del _unresolved[identity]
            return
        raise ValueError("洛雪里上一条同名任务还没确认结束，先看看下载列表吧，下载好后也可以直接拖给我。")


def _remember(media, label):
    path = media.track.path
    if media.duplicate and music_experience.get_track_info(path, media.stamp):
        return media
    try:
        with path.open("rb") as raw, song_clips._open_audio(raw) as audio:
            bitrate = audio.streams.audio[0].codec_context.bit_rate or 0
    except (OSError, ValueError, IndexError, av.FFmpegError, OverflowError):
        bitrate = 0
    music_experience.remember_track(path, media.stamp, label, bitrate)
    return media


def _cached(title, artist, cancel):
    tracks, _ = music_library.refresh(cancel)
    choices = [t for t in tracks if lx_files._matches(t.title, t.artist, title, artist)]
    if len(choices) > 1:
        raise ValueError("本地有多个同名版本，请指定歌手或把选好的音频拖给我。")
    if choices:
        track = choices[0]
        stamp = song_import.stamp(track.path)
        if stamp and music_experience.get_track_info(track.path, stamp):
            return song_import.Imported(track, False, True, stamp)


def _receive(library, before, ticket, cancel, deadline):
    """先等待稳定文件。无文件时再看任务行，绝不把超时当成允许重新提交的信号。"""
    started = monotonic()
    limit = min(deadline, started + 120)
    retried = False
    while True:
        song_import._check(cancel)
        remaining = limit - monotonic()
        if remaining <= 0:
            raise lx_files.WaitTimeout("下载还没结束，请先看看洛雪的任务列表，我不重复下啦。")
        try:
            media = lx_files.wait_import(library, before, *ticket, cancel,
                                         ticket=ticket, timeout=min(12, remaining))
            return media, "success"
        except lx_files.WaitTimeout:
            song_import._check(cancel)
        state = lx_automation.task_status(ticket, cancel)
        song_import._check(cancel)
        if state == "paused":
            raise ValueError("这首歌在洛雪里暂停了，继续下载后再叫我吧。")
        if state in ("pending", "unknown"):
            continue
        if state == "done":
            # 有些版本先刷新界面、后写标签。完成后只补等文件，不能另开一条任务。
            try:
                media = lx_files.wait_import(library, before, *ticket, cancel, ticket=ticket, timeout=5)
                return media, "success"
            except lx_files.WaitTimeout:
                music_experience.record("lx:" + ticket.platform, "corrupt", monotonic() - started)
                raise ValueError("洛雪显示完成，但音轨、录音版本或音质没能核对上。请检查下载或拖入原曲。") from None
        if state == "failed" and not retried and monotonic() < limit:
            lx_files.snapshot(library, cancel, title=ticket.title, artist=ticket.artist)
            song_import._check(cancel)
            if not lx_automation.retry(ticket, cancel):
                raise lx_automation.AutomationError("task")
            retried = True
            continue
        if state in ("failed", "corrupt", "blocked"):
            return None, state
        raise lx_automation.AutomationError("task")


def _acquire(library, title, artist, cancel, identity):
    _guard(identity, cancel)
    previous = None
    miss = None
    tried = set()
    platform = ""
    deadline = monotonic() + _BUDGET
    while len(tried) < 6:
        song_import._check(cancel)
        if monotonic() >= deadline:
            raise ValueError("这次找歌等得有点久，稍后再试吧。")
        # 每次换平台前重新检查同名文件，防止上一任务晚到或有人手动放入。
        before = lx_files.snapshot(library, cancel, title=title, artist=artist)
        song_import._check(cancel)
        started = monotonic()
        try:
            ticket = (lx_automation.download(title, artist, cancel, platform=platform,
                                             previous=previous, after_miss=miss)
                      if platform else lx_automation.download(title, artist, cancel))
        except InterruptedError:
            _unresolved[identity] = None, monotonic() + 180
            raise
        except lx_automation.AutomationError as exc:
            if exc.code == "timeout":
                _unresolved[identity] = None, monotonic() + 180
            song_import._check(cancel)
            if exc.code not in ("missing", "quality") or not exc.platform or exc.platform in tried:
                raise
            if platform and exc.platform != platform:
                raise lx_automation.AutomationError("changed") from exc
            tried.add(exc.platform)
            available = exc.platforms
            if not previous:
                miss = exc
        else:
            miss = None
            if isinstance(ticket, lx_automation.Ticket):
                _unresolved[identity] = ticket, monotonic() + 600
            song_import._check(cancel)
            if not isinstance(ticket, lx_automation.Ticket) or not ticket.platform:
                media = lx_files.wait_import(library, before, *ticket, cancel)
                _unresolved.pop(identity, None)
                return media
            if ticket.platform in tried or (platform and platform != ticket.platform):
                raise lx_automation.AutomationError("changed")
            label = "lx:" + ticket.platform
            try:
                media, state = _receive(library, before, ticket, cancel, deadline)
            except lx_files.WaitTimeout:
                song_import._check(cancel)
                music_experience.record(label, "timeout", monotonic() - started)
                raise
            song_import._check(cancel)
            _unresolved.pop(identity, None)
            if media:
                music_experience.record(label, "success", monotonic() - started)
                return _remember(media, label)
            if state != "blocked":
                music_experience.record(label, state, monotonic() - started)
            if not ticket.artist or not ticket.album or not ticket.seconds:
                raise ValueError("没法确认其他平台是同一版录音，请把想听的版本拖给我吧。")
            previous = ticket
            title, artist = ticket
            tried.add(ticket.platform)
            available = ticket.platforms
        alternatives = ["lx:" + p for p in available if p not in tried and p != "聚合大会"]
        if not alternatives:
            break
        platform = music_experience.rank(alternatives)[0].removeprefix("lx:")
    song_import._check(cancel)
    if artist and monotonic() < deadline:
        lx_files.snapshot(library, cancel, title=title, artist=artist)
        options = (dict(seconds=previous.seconds, album=previous.album, quality=previous.quality)
                   if previous else {})
        found = open_song.find(title, artist, cancel, **options)
        if found:
            return found
    raise ValueError("暂时没找到能下载的同版原曲，告诉我歌手或把音频拖给我吧。")


def import_song(request: tuple[str, str], cancel: Event) -> song_import.Imported:
    """聊天明确点名洛雪后执行。只交付音轨，翻唱由卡片另行确认。"""
    title, artist = request
    if not title.strip() or any(len(s) > 100 or not s.isprintable() for s in request):
        raise ValueError("请用「洛雪下载 歌手 - 歌名」告诉我想听哪首歌。")
    if not lx_files.supported(title, artist):
        raise ValueError("洛雪自动点歌暂时只找原曲。现场版、翻唱或伴奏请自行选好后拖给我。")
    song_import._check(cancel)
    if not _active.acquire(blocking=False):
        raise ValueError("我还在等上一首洛雪歌曲，稍等一下或先取消吧。")
    try:
        library = lx_files.configured()
        identity = library.path, song_catalog.key(title)
        existing = lx_files.lookup(library, title, artist, cancel)
        if existing is not None:
            _unresolved.pop(identity, None)
            return _remember(existing, "lx:本地")
        return _cached(title, artist, cancel) or _acquire(library, title, artist, cancel, identity)
    finally:
        _active.release()
