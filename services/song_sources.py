"""点歌只向已登记的音源询问歌名。模型、播放和 UI 不依赖具体平台。"""
from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Protocol

from services import cover, music_library
from services.song_catalog import MusicBrainz, base_title, instrumental, key, lookup, title_score

if TYPE_CHECKING:
    from services.song_clips import Clip
    from services.song_requests import Order
    from services.song_versions import Edition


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
    fuzzy: bool = False
    file_stamp: tuple = field(default=(), repr=False)
    # 仅保留用户主动点名的检索词，不能用文件名、音轨标签自动拼接网络请求。
    lyric_query: tuple[str, str] | None = field(default=None, repr=False, compare=False)
    edition: Edition | None = field(default=None, repr=False, compare=False)

    def check_import(self):
        if self.file_stamp:
            from services.song_import import stamp
            if not self.path or stamp(self.path) != self.file_stamp:
                raise ValueError("这份音频已移动或更改，请重新拖入文件。")

    def label(self):
        if self.path:
            if self.edition:
                return " · ".join(filter(None, [self.path.name, self.edition.label, self.edition.reason]))
            if self.title not in self.path.stem:
                return " · ".join(filter(None, [self.source.name, self.title, self.artist, self.path.name]))
            return f"{self.source.name} · {self.path.name}"
        return " · ".join(filter(None, [self.source.name, self.title, self.artist, self.album, self.duration,
                                         "仅资料" if self.discovery_only else ""]))

    def cache_key(self):
        """只复用本次启动中、同一音色配置下生成的同一个版本。"""
        def version(path):
            info = path.stat()
            return path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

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
            return self.source.name, profile, source, self.clip, lrc, self.lyric_query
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


_TRACK_NUMBER = re.compile(r"^\s*\d{1,3}(?:[.、_）)\-]\s*|\s+)(?=\D)")
_SEPARATOR = re.compile(r"\s*[-_—–－·]+\s*|(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")
_TAG = re.compile(r"[\[\]【】()（）《》_]|翻唱|清唱|现场|原唱|无损|^(?:live|remix|cover|dj|\d+)$", re.I)


def _local_names(stem):
    """按可能的歌名、歌手、是否标准命名列举。一个文件最终只保留一种解释。"""
    yield stem, "", True
    plain = _TRACK_NUMBER.sub("", stem).strip()
    if plain != stem:
        yield plain, "", False
    if match := re.fullmatch(r"(.*?)《([^《》]+)》(.*)", plain):
        yield match[2] + match[3], match[1].strip(" -_"), False
    if match := re.fullmatch(r"[\[【]([^\]】]+)[\]】]\s*(.+)", plain):
        yield match[2], match[1], False
    if match := re.fullmatch(r"(.+?)\s*[(（]([^()（）]+)[)）]", plain):
        # 版本后缀不是歌手，保留在歌名里，避免用原版歌词匹配现场版。
        if base_title(plain) != key(match[1]):
            yield match[1], match[2], False
    for sep in _SEPARATOR.finditer(plain):
        left, right = plain[:sep.start()], plain[sep.end():]
        if not left or not right:
            continue
        standard = stem == plain and sep[0] == " - " and plain.count(" - ") == 1 and not _TAG.search(left)
        yield right, left, standard
        if base_title(plain) != key(left):
            yield left, right, False


def _local_match(source, track, title, artist):
    path = track.path
    best = None
    variants = list(_local_names(path.stem))
    named_artist, _, named_title = path.stem.rpartition(" - ")
    tagged = (track.title, track.artist) != (named_title, named_artist)
    if tagged:
        variants.insert(0, (track.title, track.artist, False))
    for name, singer, standard in variants:
        score = title_score(name, title)
        if not score:
            continue
        if tagged and key(name) == key(track.title) and not singer:
            singer = track.artist
        artist_ok = not artist or key(artist) == key(singer)
        conflict = tagged and (key(name) != key(track.title) or key(singer) != key(track.artist))
        uncertain = conflict or not standard or score < 1 or not artist_ok or instrumental(path.stem)
        rank = (not uncertain, score, artist_ok, not singer)
        if best is None or rank > best[0]:
            best = rank, Song(source, name, singer, path=path, fuzzy=uncertain, seconds=track.seconds)
    return best


class LocalLibrary:
    name = "本地曲库"

    def by_lyric(self, clip, cancel):
        from services.song_clips import has_lyric
        songs = []
        for track in music_library.refresh(cancel)[0]:
            if cancel.is_set():
                raise InterruptedError
            if track.lyrics and has_lyric(track.path, clip):
                songs.append(Song(self, track.title, track.artist, path=track.path, clip=clip,
                                  fuzzy=True, seconds=track.seconds))
        return songs

    def search(self, title, cancel, artist="", *, all_versions=False):
        matches = [match for track in music_library.refresh(cancel)[0]
                   if (match := _local_match(self, track, title, artist))]
        matches.sort(key=lambda row: row[0], reverse=True)
        exact = [song for _, song in matches if not song.fuzzy]
        similar = [song for _, song in matches if song.fuzzy]
        if all_versions:
            return exact + similar
        if exact:
            # 仍优先采用直接以歌名命名的原文件，同名不同格式需要用户选择。
            return [s for s in exact if not s.artist] or exact
        return similar[:5]

    def prepare(self, song, folder, cancel):
        song.check_import()
        if song.path.is_symlink() or not song.path.is_file():
            raise ValueError("这首歌已经不在曲库里了，重新搜一下吧。")
        return song.path


def _jamendo():
    from services import credentials, storage
    from services.jamendo import Jamendo
    client_id = os.getenv("JAMENDO_CLIENT_ID")
    if client_id is None:
        try:
            for item in credentials._bindings(storage.ROOT):
                if item.key == "JAMENDO_CLIENT_ID":
                    client_id = item.value
        except (OSError, ValueError):
            return None
    return Jamendo(client_id) if client_id and client_id.strip() else None


def sources() -> tuple[Source, ...]:
    from services.ccmixter import CCMixter
    from services.netease import Netease
    from services.openverse import Openverse, WikimediaCommons
    base = LocalLibrary(), CCMixter(), Netease(), Openverse(), WikimediaCommons(), MusicBrainz()
    jamendo = _jamendo()
    return (*base, jamendo) if jamendo else base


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
    provider = "" if isinstance(request, str) else request.provider
    if provider == "local_lyrics":
        return LocalLibrary().by_lyric(clip, cancel)
    if provider == "library":
        local = LocalLibrary().search(title, cancel, artist, all_versions=True)
        return local or music_library.references(title, cancel, artist)
    if provider == "jamendo":
        source = _jamendo()
        if not source:
            raise ValueError("Jamendo 还没配置。请在 .env 里填写 JAMENDO_CLIENT_ID。")
        return source.search(title, cancel)
    if provider == "hifive":
        # 免费联调有每日限额，只在用户点名时调用。
        from services.hifive import hifive_trial
        songs = hifive_trial(cancel).search(title, cancel)
        music_library.remember(songs, cancel)
        return songs
    if provider == "netease":
        from services.netease import Netease
        source = Netease()
        if artist and (not artist.isprintable() or len(artist) > 80
                       or re.search(r'[/\\:@<>|]|(?:www\.|https?:|sk-)\S+|\d{11,}', artist, re.I)):
            raise ValueError("请只输入歌手和歌名。")
        songs = ([source.by_id(request.track_id, cancel)] if request.track_id
                 else source.search(title, cancel, artist))
        music_library.remember(songs, cancel)
        return songs
    if provider:
        raise ValueError("这个曲库暂时无法查询。")
    local, *online = sources()
    browse = not isinstance(request, str) and request.search_only
    # 点歌不能因为一份文件恰好只用歌名命名，就漏掉带歌手、来源或版本标签的同名曲。
    expanded = not isinstance(request, str) and not browse and (not artist or bool(request.edition))
    found = local.search(title, cancel, artist, all_versions=browse or expanded)
    if expanded:
        family = [s for s in found if base_title(s.title) == base_title(title)]
        found = family or found[:5]
    if artist and not browse:
        from services.song_versions import artist_matches
        named = [s for s in found if artist_matches(s, artist) and base_title(s.title) == base_title(title)]
        if named:
            # 括号里的完整别名也能定位，但保留模糊标记，仍需用户确认。
            return [replace(s, clip=clip, lyric_query=(title, artist) if not s.fuzzy else None)
                    for s in named]
    if not any(not song.fuzzy for song in found):
        # 只发送用户原本输入的歌名。本地候选、文件路径和选段歌词都留在本机。
        try:
            remote = lookup(online, title, cancel)
        except InterruptedError:
            raise
        except (ValueError, OSError):
            if not found:
                found = music_library.references(title, cancel, artist)
                if not found:
                    raise
            remote = []
        if cancel.is_set():
            raise InterruptedError
        music_library.remember(remote, cancel)
        if not found:
            found = remote or music_library.references(title, cancel, artist)
        elif remote and not remote[0].discovery_only:
            found = sorted(found + remote, key=lambda s: (not s.fuzzy, title_score(s.title, title)), reverse=True)
    if artist:
        preferred = [s for s in found if key(s.artist) == key(artist) and not s.discovery_only and not s.fuzzy]
        if preferred:
            found = preferred
        else:
            found = sorted(found, key=lambda s: key(s.artist) != key(artist))
            found = [s if key(s.artist) == key(artist) else replace(s, fuzzy=True) for s in found]
    return [replace(s, clip=clip, lyric_query=(title, artist) if (
        s.path and not s.fuzzy and key(s.title) == key(title)
        and (not artist or key(s.artist) == key(artist))) else None) for s in found]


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
    end = None
    if song.path and song.path.suffix.lower() == ".flac":
        from services.song_link_cache import video_end
        song.check_import()
        end = video_end(song.path, cancel)
    if song.path and not song.clip and end is None:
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
            section = extract(path, target, song.clip, cancel, online_lrc=lrc, song=song, end_limit=end)
            path = target
            if cancel.is_set():
                raise InterruptedError
        elif end is not None:
            from services.song_clips import Clip, extract
            target = folder / "音轨.wav"
            extract(path, target, Clip("range", seconds=end), cancel)
            path = target
        return Prepared(path, scratch, section)
    except Exception:
        scratch.cleanup()
        raise
