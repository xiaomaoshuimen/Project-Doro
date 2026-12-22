"""点歌只向已登记的音源询问歌名。模型、播放和 UI 不依赖具体平台。"""
from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Protocol

from services import cover
from services.song_catalog import MusicBrainz, key, lookup, same_title

if TYPE_CHECKING:
    from services.song_clips import Clip
    from services.song_requests import Order


class Source(Protocol):
    name: str

    def search(self, title: str, cancel: Event) -> list[Song]: ...
    def prepare(self, song: Song, folder: Path, cancel: Event) -> Path: ...


@dataclass(frozen=True)
class Song:
    source: Source
    title: str
    artist: str = ""
    path: Path | None = None
    page: str = ""
    license: str = ""
    url: str = ""
    size: int = 0
    duration: str = ""
    discovery_only: bool = False
    clip: Clip | None = None
    album: str = ""
    track_id: int = 0
    seconds: float = 0.
    timeline: Lyrics | None = field(default=None, repr=False)

    def label(self):
        if self.path:
            return f"{self.source.name} · {self.path.name}"
        return " · ".join(filter(None, [self.source.name, self.title, self.artist, self.album, self.duration,
                                         "仅资料" if self.discovery_only else ""]))

    def cache_key(self):
        """只复用本次启动中、同一音色配置下生成的同一个版本。"""
        def version(path):
            info = path.stat()
            return path, info.st_size, info.st_mtime_ns

        try:
            profile = version(cover.HOME / "cover-profile.json")
            source = version(self.path) if self.path else (self.page, self.url, self.size, self.license)
            lrc = None
            if self.clip and self.path:
                sidecar = self.path.with_suffix(".lrc")
                if not sidecar.is_symlink() and sidecar.is_file():
                    lrc = version(sidecar)
                elif self.timeline:
                    lrc = self.timeline.song.track_id, hash(self.timeline.text)
            return self.source.name, profile, source, self.clip, lrc
        except OSError:
            return None

    def credit(self):
        if not self.page:
            return ""
        return (f"原作《{self.title}》  {self.artist}\n来源  {self.source.name}  {self.page}\n"
                f"原作许可  {self.license}\n改动  Doro 分离人声、转换歌声并重新混音。\n")


@dataclass(frozen=True)
class Lyrics:
    """本次运行中用户查过的一份时间轴，不能作为原曲提交给翻唱服务。"""
    song: Song
    text: str = field(repr=False)
    chorus: float | None = None

    def matches(self, song: Song) -> bool:
        if not song.path or key(self.song.title) != key(song.title):
            return False
        if song.artist and key(self.song.artist) != key(song.artist):
            return False
        if not self.song.seconds or song.path.with_suffix(".lrc").exists():
            return False
        from services.song_clips import duration
        length = duration(song.path)
        return length > 0 and abs(length - self.song.seconds) <= 1.5


def query_lyrics(song: Song, cancel: Event) -> Lyrics:
    from services.song_clips import parse_lrc, chorus_start
    if cancel.is_set():
        raise InterruptedError
    if not song.discovery_only or not song.track_id:
        raise ValueError("先在网易云选一个版本吧。")
    text = song.source.lyric(song, cancel)
    if cancel.is_set():
        raise InterruptedError
    if not text.strip():
        raise ValueError("这个版本暂时没查到歌词，换一版试试吧。")
    return Lyrics(song, text, chorus_start(parse_lrc(text)))


class LocalLibrary:
    name = "本地曲库"

    def search(self, title, cancel, artist="", *, all_versions=False):
        library = cover.HOME / "songs"
        if not cover._local(library) or not library.is_dir():
            return []
        if library.is_symlink() or library.is_junction():
            raise ValueError("请使用本地曲库文件夹，不支持目录链接。")
        exact, alternatives = [], []
        try:
            for path in sorted(library.iterdir()):
                if cancel.is_set():
                    raise InterruptedError
                if path.suffix.lower() not in cover.MEDIA or path.is_symlink() or not path.is_file():
                    continue
                if key(path.stem) == key(title):
                    exact.append(Song(self, path.stem, path=path))
                    continue
                singer, _, name = path.stem.rpartition(" - ")
                if same_title(name, title):
                    alternatives.append(Song(self, name, singer, path=path))
        except InterruptedError:
            raise
        except OSError as exc:
            raise ValueError("本地曲库读取失败，请检查文件夹权限。") from exc
        if artist or all_versions:
            return exact + alternatives
        return exact or alternatives

    def prepare(self, song, folder, cancel):
        if song.path.is_symlink() or not song.path.is_file():
            raise ValueError("这首歌已经不在曲库里了，重新搜一下吧。")
        return song.path


def sources() -> tuple[Source, ...]:
    from services.ccmixter import CCMixter
    from services.netease import Netease
    from services.openverse import Openverse, WikimediaCommons
    return LocalLibrary(), CCMixter(), Netease(), Openverse(), WikimediaCommons(), MusicBrainz()


def search(request: str | Order, cancel: Event) -> list[Song]:
    title = (request if isinstance(request, str) else request.title).strip()
    if (not 1 <= len(title) <= 80 or not title.isprintable()
            or re.search(r'[/\\:@<>|]|(?:www\.|https?:|sk-)\S+|\d{11,}', title, re.I)
            or title.lower().endswith(cover.MEDIA)):
        raise ValueError("请只输入歌名。本机文件请点「选择文件」。")
    if cancel.is_set():
        raise InterruptedError
    artist = "" if isinstance(request, str) else request.artist
    clip = None if isinstance(request, str) else request.clip
    if not isinstance(request, str) and request.provider == "netease":
        from services.netease import Netease
        source = Netease()
        if request.track_id:
            return [source.by_id(request.track_id, cancel)]
        if artist and (not artist.isprintable() or len(artist) > 80
                       or re.search(r'[/\\:@<>|]|(?:www\.|https?:|sk-)\S+|\d{11,}', artist, re.I)):
            raise ValueError("请只输入歌手和歌名。")
        return source.search(title, cancel, artist)
    local, *online = sources()
    browse = not isinstance(request, str) and request.search_only
    found = local.search(title, cancel, artist, all_versions=browse) or lookup(online, title, cancel)
    if artist:
        preferred = [s for s in found if key(s.artist) == key(artist) and not s.discovery_only]
        found = preferred or sorted(found, key=lambda s: key(s.artist) != key(artist))
    return [replace(s, clip=clip) for s in found]


@dataclass
class Prepared:
    path: Path
    temporary: tempfile.TemporaryDirectory | None = None
    section: tuple[float, float, str] | None = None

    def close(self):
        if self.temporary:
            self.temporary.cleanup()
            self.temporary = None


def prepare(song: Song, cancel: Event) -> Prepared:
    """联网原曲只在当前翻唱期间存在。失败、取消、结束均清除独立临时目录。"""
    if cancel.is_set():
        raise InterruptedError
    if song.discovery_only:
        raise ValueError("这条只有曲目信息，无法直接翻唱。")
    if song.path and not song.clip:
        return Prepared(song.source.prepare(song, cover.HOME / "songs", cancel))
    temp = cover.HOME / "temp"
    temp.mkdir(exist_ok=True)
    if temp.is_symlink() or temp.is_junction():
        raise ValueError("翻唱临时目录不能指向其他位置。")
    scratch = tempfile.TemporaryDirectory(prefix="song-", dir=temp, ignore_cleanup_errors=True)
    try:
        folder = Path(scratch.name)
        path = song.source.prepare(song, folder, cancel)
        if cancel.is_set():
            raise InterruptedError
        section = None
        if song.clip:
            from services.song_clips import extract
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", path.stem)[:42]
            target = folder / f"片段-{name}.wav"
            lrc = ""
            if song.clip.kind != "range" and song.timeline and song.timeline.matches(song):
                lrc = song.timeline.text
            section = extract(path, target, song.clip, cancel, online_lrc=lrc)
            path = target
            if cancel.is_set():
                raise InterruptedError
        return Prepared(path, scratch, section)
    except Exception:
        scratch.cleanup()
        raise
