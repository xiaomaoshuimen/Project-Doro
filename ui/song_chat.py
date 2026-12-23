"""点歌和重听共用播放器。只保存唱好的卡片，不进模型和长期记忆。"""
import re
from dataclasses import replace
from pathlib import Path
from time import monotonic
from uuid import uuid4

from core import song_context
from memory import song_preferences
from services import cover, douyin, song_import, song_recordings, song_requests, song_versions
from services.song_sources import LocalLibrary, Song
from services.song_catalog import key
from services.song_clips import Clip
from ui.song_card import SongCard
from ui.song_conversation import NaturalSongs


def _chorus_name(clip):
    if clip.occurrence == 0:
        return "副歌"
    if clip.occurrence == -1:
        return "最后一段副歌"
    number = dict(enumerate("一二三四五", 1)).get(clip.occurrence, clip.occurrence)
    return f"第{number}段副歌"


def _scope(clip):
    if not clip:
        return "整首"
    if clip.kind == "range":
        return f"从 {clip.start:g} 秒起唱 {clip.seconds:g} 秒"
    if clip.kind == "chorus":
        return _chorus_name(clip) + ("（自动）" if clip.natural else f" {clip.seconds:g} 秒")
    label = {"excerpt": "选段", "lyric": "按歌词选段"}[clip.kind]
    return f"{label} {clip.seconds:g} 秒"


def _sing_scope(clip):
    """聊天里用口语说范围，卡片保留精确的选段说明。"""
    if clip and clip.kind == "excerpt":
        return f"一小段（{clip.seconds:g} 秒）"
    if clip and clip.kind == "chorus" and clip.natural:
        return _chorus_name(clip)
    return _scope(clip)


class SongChat:
    def __init__(self, pet):
        self.pet = pet
        self.panel = pet.panel
        self.attached = False
        self.card = None
        self.import_card = None
        self.order_anchor = None
        self.listed = 0
        self.choice_cloud = False
        self.choice_session = None
        self.question = None
        self.title_until = self.choice_until = 0
        self.pending_order = None
        self.recent_song = None
        self.played_edition = None
        self.natural = NaturalSongs(self)

    def cancel_import(self):
        if self.import_card is not None:
            self.import_card.dismiss()

    def drop_file(self, path):
        self._begin_import(path)

    def import_link(self, url, order):
        """聊天和手动点歌面板共用入口。只给解析器规范链接和已筛选的歌曲名。"""
        if not douyin.valid(url) or not order.shared:
            return False
        return self._begin_import(url, share=replace(order, search_only=True))

    def import_lx(self, order):
        if order.provider != "lx" or order.shared or order.search_only or not order.title:
            return False
        return self._begin_import((order.title, order.artist), lx=order)

    def _cancel_alternatives(self, dialog):
        # 新来源或新话题取代同名搜索，不打断已经确认的翻唱。
        if (dialog and dialog.chat is self and dialog.pending and dialog.song is None
                and dialog.request and (dialog.request.shared or dialog.request.natural)):
            dialog.cancel_request()

    def _begin_import(self, source, *, share=None, lx=None):
        from ui.song_import import ImportCard
        self.recent_song = None
        self.natural.cancel()
        if self.panel.dialogue.song_chat is not self:
            return False
        if self.panel.dialogue.changing_session() or not self.panel.dialogue.online_label:
            self.say("等聊天准备好再发给我吧～")
            return False
        dialog = self.pet.cover_dialog
        self._cancel_alternatives(dialog)
        if dialog and dialog.busy:
            self.say("上一首还在准备呢，等我唱好再发给我吧～")
            return False
        if self.import_card is not None and self.import_card.media is None:
            if lx and self.import_card.lx == lx:
                self.say("正在等洛雪这首歌呢，稍等一下下～")
                return True
            if self.import_card.share is None:
                self.say("先等我收好这一首呀～")
                return False
            if self.import_card.pending_url == source:
                self.say("正在读这条视频呢，等我一下下～")
                return True
        self.cancel_import()
        if self.choice_until and self.card is not None:
            self.finish_card("未确认")
        self.title_until = self.choice_until = 0
        self.pending_order = None
        if dialog and dialog.music.chat is self:
            dialog.music.cancel()
        if share:
            self.panel.add_bubble("分享了抖音作品" + (f" · 《{share.title}》" if share.title else ""), mine=True)
        elif lx:
            artist = f"{lx.artist} - " if lx.artist else ""
            scope = f" · {_scope(lx.clip)}" if lx.clip else ""
            self.panel.add_bubble(f"洛雪点歌 · {artist}《{lx.title}》{scope}", mine=True)
        self.import_card = ImportCard(self, share, lx=lx)
        self.panel.add_message(self.import_card)
        self.import_card.read(source)
        return True

    def link_failed(self, order, reason):
        """取不到视频原声时另列同名候选，保留选段意图，不能替用户选版本。"""
        hint = "也可以直接把有权使用的视频拖给我～"
        if not order.title:
            self.title_until = monotonic() + 120
            self.pending_order = replace(order, clip=order.clip or Clip("excerpt"))
            self.say(f"{reason}\n发个《歌名》可以找其他版本，{hint}")
            return
        dialog = self.pet.cover_controls()
        if dialog.busy:
            self.say(f"{reason}\n{hint}")
            return
        self.say(f"{reason}\n我再按歌名找找其他版本，{hint}")
        self.attached = True
        dialog.request_in_chat(order, self)

    def retry_segment(self):
        """选段失败后恢复原文件的选项，不自动改唱整首。"""
        from ui.song_import import ImportCard
        if not self.attached or not isinstance(self.card, ImportCard) or self.import_card is not None:
            return False
        self.import_card, self.card = self.card, None
        self.order_anchor = None
        self.import_card.offer()
        return True

    def detach(self):
        """切换或清空对话后，仍可以听歌，但不把上一段对话的反馈发到新会话。"""
        self.pet.worker.song_opinion = None
        self.natural.cancel()
        self.cancel_import()
        dialog = getattr(self.pet, "cover_dialog", None)
        if dialog and dialog.music.chat is self:
            dialog.music.cancel()
        self.pet.feedback.forget_song(self.card)
        self.attached = False
        self.card = None
        # 正在翻唱的任务仍持有旧对象。新会话查歌词也不能让旧结果重新附着。
        self.panel.dialogue.song_chat = SongChat(self.pet)

    def prepare(self, title, clip):
        if not self.attached:
            return
        if self.card is None:
            self.order_anchor = self.pet.worker.song_anchor
            card = SongCard(title, _scope(clip))
            card.action.clicked.connect(lambda: self._click(card))
            card.wait_for_search()
            self.card = self.panel.add_message(card)
        else:
            scope = "视频整段" if not clip and getattr(self.card, "share", None) else _scope(clip)
            self.card.describe(title, scope)
            self.card.state("准备中")

    def learning(self, clip):
        """拿到可唱的音轨后才说一次。临时回应不占用模型，也不写入历史。"""
        card = self.card
        if not self.attached or card is None or card.learning or card.output:
            return
        card.learning = True
        card.hide()
        self.say(self.pet.feedback.song_learning(clip=bool(clip or getattr(card, "share", None))))

    def finish_card(self, status):
        self.recent_song = None
        self.order_anchor = None
        self.pet.feedback.forget_song(self.card)
        if self.card is not None and not self.card.output:
            self.card.state(status)
            if self.card.learning:
                self.card.show()
        self.card = None

    def ready(self, song, output, section=""):
        try:
            ref, seconds = song_recordings.capture_with_duration(output)
        except ValueError:
            ref, seconds = None, None
        if self.card is not None:
            self.card.song = song
            self.card.output = output
            if section:
                self.card.set_subtitle(section)
            if song and song.edition:
                self.card.set_subtitle(f"{self.card.detail} · {song.edition.label}")
            self.card.voice(seconds)
            self.card.state("准备好啦", "播放")
            # 用户可能在等待时聊了别的。沿用同一个播放对象，将语音放在新消息之后。
            if self.card.learning or not self.latest(self.card):
                self.panel.bubbles.removeWidget(self.card)
                self.panel.add_message(self.card)
            self.card.learning = False
            self.card.show()
        anchor, self.order_anchor = self.order_anchor, None
        if anchor is None:
            return
        # 没有保留原曲时只能重听，不允许拿成品做二次翻唱。
        if self.attached and self.card:
            version = (song.file_stamp or song_import.stamp(song.path)) if song.path else ()
            self.recent_song = (self.card, anchor, monotonic() + 120, version)
        if ref is None:
            self.pet.notify("这份录音没能通过检查，歌曲卡片未保存。")
            return
        # 翻唱结束时可能已经切换会话，仍然归到点歌时的会话。
        uid = uuid4().hex
        detail = section or _scope(song.clip)
        if self.card is not None:
            self.card.recording, self.card.record_id = ref, uid
            detail = self.card.detail
        self.pet.worker.save_song(anchor, dict(id=uid, title=" ".join(song.title.split())[:256],
                                                detail=detail, ref=ref))

    def _recording_card(self, item, *, history=False, reuse=None, offer=False):
        card = reuse or SongCard(item["title"], "")
        if reuse is not None:
            card.describe(item["title"], "")
        else:
            card.action.clicked.connect(lambda: self._click(card, history=history))
        card.set_subtitle(item["detail"])
        card.recording = item["ref"]
        card.record_id = item.get("id")
        card.song = Song(LocalLibrary(), card.name, item.get("artist", ""))
        seconds = song_recordings.duration(card.recording)
        if seconds is not None:
            card.voice(seconds)
            if offer:
                card.state(item.get("artist") or "以前唱过", "试听")
            else:
                card.state("已唱好", "重听")
        else:
            card.state("录音不可用")
        return card

    def restored_card(self, item, *, history=False):
        return self._recording_card(item, history=history)

    def offer_recordings(self, items, order):
        """原位换成试听卡，不重复登记成品，也不触发唱完后的模型感想。"""
        if not self.attached:
            return
        first, self.card = self.card, None
        self.order_anchor = None
        self.choice_until = 0
        for i, item in enumerate(items):
            reuse = first if i == 0 else None
            card = self._recording_card(item, reuse=reuse, offer=True)
            if reuse is None:
                self.panel.add_message(card)
        top = items[0]
        if key(top["title"]) != key(order.title):
            line = f"你想听的是《{top['title']}》吗？我没找到原曲，先听听以前唱的这版呀～"
        elif order.artist and key(top.get("artist", "")) != key(order.artist):
            line = "没找到你点的那个版本。这里有以前唱的录音，想听可以点一下～"
        elif len(items) == 1 and top["detail"].startswith("试唱"):
            line = "原曲还没找到，不过我翻到了以前的试唱。点一下就能听啦～"
        else:
            line = "没找到能重新唱的原曲，想听以前唱的那版可以点「试听」呀～"
        self.report(line, hint="我翻到以前的录音啦，点开就能听～")

    def playback(self, active, paused=False):
        if self.card is None or not self.card.output:
            return
        if not active:
            self.card.state("已唱好", "重听")
        elif paused:
            self.card.state("已暂停", "继续")
        else:
            self.card.state("播放中", "暂停")

    def _click(self, card, *, history=False):
        if self.panel.dialogue.song_chat is not self:
            return
        dialog = self.pet.cover_controls()
        if not (card.output or card.recording):
            if card is self.card and self.listed == 1 and not dialog.busy:
                if self._waiting(dialog, monotonic()):
                    self._select_version(dialog, 1, dialog.request.clip)
                else:
                    self.finish_card("确认已过期")
            return
        if dialog.busy:
            self.report("还有一首在准备，等我一下下～")
            return
        if dialog.choices.count() and not dialog.output and self.choice_until > monotonic():
            self.report("还在等你选版本呢，先选一首或说「取消点歌」吧～")
            return
        if card is self.card and dialog.playback_active:
            dialog.toggle_pause()
            return
        self.natural.cancel()
        if card.recording:
            try:
                card.output = song_recordings.resolve(card.recording)
            except ValueError:
                card.output = None
                card.state("录音不可用")
                self.report("这份录音找不到或已被改动，暂时没法重听啦。")
                return
        elif not Path(card.output["mp3"]).is_file():
            card.state("找不到成品文件")
            card.output = None
            if self.card is card:
                self.finish_card("找不到成品文件")
            self.say("那份录音找不到啦，想再听可以重新点歌。")
            return
        self.attached = True
        # 退出历史页会销毁它的控件。优先绑定聊天里的原卡，否则只用底部播放条。
        target = card
        if history:
            target = None
            for index in reversed(range(self.panel.bubbles.count())):
                candidate = self.panel.bubbles.itemAt(index).widget()
                if (isinstance(candidate, SongCard) and candidate.recording == card.recording
                        and (not card.record_id or card.record_id == candidate.record_id)):
                    target = candidate
                    target.output = card.output
                    break
        dialog.play_card(self if target else None, target or card)
        anchor = self.pet.worker.song_anchor
        if target and anchor and dialog.chat is self and dialog.output:
            self.recent_song = (target, anchor, monotonic() + 120, ())
        if history:
            self.panel.close_page()

    def after_song(self, clip, cached):
        clip = bool(clip or getattr(self.card, "share", None))
        hint = "这段唱好啦～" if clip else "准备好啦，耳朵借我一下～"
        if not self.attached:
            self.report(hint)
            return
        if self.card is not None:
            self.pet.feedback.song_ready(self.card, clip=clip, cached=cached)
        self._notify(hint)

    def say(self, line):
        self.panel.add_bubble(line)

    def ask(self, line, *, hint=""):
        """只有刚问过的翻唱提议，才能用一句简单的肯定来回答。"""
        self.question = self.panel.add_bubble(line)
        if hint:
            self._notify(hint)

    def latest(self, widget):
        bubbles = self.panel.bubbles
        return bool(widget is not None and bubbles.count()
                    and bubbles.itemAt(bubbles.count() - 1).widget() is widget)

    def report(self, line, *, hint=""):
        if self.attached:
            self.say(line)
        self._notify(hint or line)

    def _notify(self, hint):
        if (not self.attached or not self.panel.isVisible() or self.panel.isMinimized()
                or self.panel.reading_page()):
            self.pet.notify(hint, action=self.pet.show_panel if self.attached else None)

    def versions(self, songs, order, cloud):
        if not self.attached:
            self.report("上次的搜歌有结果啦，可以去「点歌翻唱」里看。")
            return
        if songs[0].discovery_only:
            self.finish_card("还缺原曲")
            names = "、".join(dict.fromkeys(
                f"《{s.title[:28]}》" + (f"（{s.artist[:18]}）" if s.artist else "") for s in songs[:3]))
            hint = "也可以说「查歌词 歌手 - 歌名」。" if any(s.track_id for s in songs) else ""
            if order.provider in ("library", "hifive", "jamendo"):
                origin = {"hifive": "HIFIVE 免费测试曲库", "jamendo": "Jamendo", "library": "本地保存的资料"}
                self.report(f"在{origin[order.provider]}里查到了{names}。这里只能看曲目资料，还缺能翻唱的原曲哦～",
                            hint="找到曲目资料啦～")
                return
            self.report(f"查到了{names}，但还没找到能翻唱的音频。"
                        + ("可以在「点歌翻唱」里看作品页，或选一份本地原曲。" if songs[0].page
                           else "这是本机保存的资料，可以选一份本地原曲。") + hint,
                        hint="找到了曲目信息，还缺原曲哦。")
            return
        # 限制气泡长度。只允许用户选择列出的版本，其余保留在手动菜单中。
        fuzzy = any(s.fuzzy for s in songs)
        if self.card is not None:
            self.card.state("等你确认歌名" if fuzzy or order.natural else "等你选版本")
        self.choice_until = monotonic() + 120
        self.choice_cloud = cloud
        self.choice_session = self.natural.session()
        self.question = None
        self.listed = min(5, len(songs))
        editions = [s for s in songs if s.edition]
        requested = song_versions.selected(editions, order.edition)
        labels = []
        for i, song in enumerate(songs[:self.listed], 1):
            name = song.path.name if song.path and song.title in song.path.stem else song.label()
            name = " ".join(name.split())
            if len(name) > 38:
                name = name[:24] + "…" + name[-12:]
            if song.edition:
                if song.artist and song.artist not in name:
                    name += " · " + song.artist[:22]
                if song.edition.label not in name:
                    name += " · " + song.edition.label
                if song.edition.reason and song.edition.reason not in name:
                    name += f"（{song.edition.reason}）"
            labels.append(f"{i}. {name}")
        more = "\n其他版本在「点歌翻唱」里哦。" if len(songs) > self.listed else ""
        warning = ""
        if order.artist and not any(song_versions.artist_matches(s, order.artist) for s in songs):
            warning = f"还没确认是{order.artist}的版本。"
        elif order.shared:
            warning = "按分享文案找到这些候选，和视频里的剪辑可能不同。"
        elif not fuzzy and len(songs) == 1 and key(songs[0].title) != key(order.title):
            warning = "找到了另一版。"
        cost = "，使用云端会计费" if cloud else ""
        if order.edition and not requested:
            target = {"full": "完整版", "short": "短版", "previous": "你上次听的版本",
                      "douyin": "抖音版", "lx": "洛雪版", "favorite": "你喜欢的版本",
                      "frequent": "你常点的版本"}.get(order.edition, "这一版")
            warning += f"我还没法确定哪份是{target}。"
            if len(songs) == 1:
                self.choice_until = self.listed = 0
                self.finish_card("没确认到这版")
                self.report(warning + "\n目前只找到 " + labels[0][3:] + "。想换这版的话，重新点一下吧～")
                return
        if len(songs) == 1 and (order.natural or not order.search_only):
            song = songs[0]
            if self.card is not None:
                self.card.describe(song.title, _scope(order.clip))
                self.card.state("等你确认歌名", "确认")
            who = f"{song.artist[:24]}的" if song.artist else ""
            version = f"（{song.edition.label}）" if song.edition else ""
            self.ask(warning + f"{who}《{song.title[:48]}》{version}，我唱{_sing_scope(order.clip)}给你听，好不好呀？"
                     + ("（云端会计费）" if cloud else ""), hint="找到歌啦，要我唱给你听吗？")
            return
        question = "这几首里有你想听的吗？" if fuzzy else "想听哪一版呀？"
        if len(editions) > 1:
            question = "这几份同名，想听哪一版呀？"
            if len(requested) == 1:
                question = "第一份符合你的描述，选哪一版呀？"
            self.ask(warning + question + "\n" + "\n".join(labels) + more +
                     f"\n回「第一首」就唱{_scope(order.clip)}，也可以说版本或歌手{cost}。", hint="等你挑一版呀～")
            return
        show = self.ask if self.listed > 1 else self.report
        show(warning + question + "\n" + "\n".join(labels) + more +
             f"\n回「第一首」就唱{_scope(order.clip)}{cost}。也可以回「第一首副歌」。",
             hint="找到了，选一版给你唱吧～")

    def _waiting(self, dialog, now):
        return bool(self.attached and dialog and dialog.chat is self and not dialog.busy
                    and dialog.choices.count() and now < self.choice_until
                    and self.natural.active(self.choice_session))

    def _select_version(self, dialog, index, clip):
        if dialog.cloud.isChecked() != self.choice_cloud:
            self.choice_cloud = dialog.cloud.isChecked()
            mode = "云端翻唱会计费" if self.choice_cloud else "这次会使用本机显卡"
            if self.listed == 1:
                dialog.request = replace(dialog.request, clip=clip)
                dialog.segment.display(clip)
                if self.card is not None:
                    self.card.describe(self.card.name, _scope(clip))
                self.ask(f"刚刚切换了翻唱方式，{mode}。还要我唱{_sing_scope(clip)}吗？")
            else:
                self.ask(f"刚刚切换了翻唱方式，{mode}。再选一次想听的版本吧～")
            return
        dialog.choose_version(index, clip)

    def _version_reply(self, dialog, text):
        songs = [dialog.choices.itemData(i) for i in range(1, dialog.choices.count())]
        if not any(s and s.edition for s in songs):
            return False
        parsed = song_versions.reply(text, songs)
        if not parsed:
            return False
        selector, scope = parsed
        selected = song_versions.selected(songs, selector)
        current = self.latest(self.question)
        self.panel.add_bubble(text, mine=True)
        cost = "（云端会计费）" if dialog.cloud.isChecked() else ""
        if not current or len(selected) != 1 or selected[0] not in songs[:self.listed]:
            if not selected and selector == "previous":
                prompt = "我没找到上次听的那份原曲。"
            elif len(selected) > 1:
                prompt = "有好几份都符合呢。"
            else:
                prompt = "还不确定你说的是哪一版。"
            self.ask(prompt + "告诉我上面列的第几首吧～" + cost)
            return True
        clip = dialog.request.clip
        if scope:
            parsed = song_requests.parse("唱《歌曲》" + scope) if scope != "整首" else None
            clip = parsed.clip if parsed else None
        self._select_version(dialog, songs.index(selected[0]) + 1, clip)
        return True

    def _choice(self, dialog, text):
        # 单独说「第一首」沿用原范围，也可以在选版本时改成副歌或精确时间。
        if re.search(r"[？?]|[吗呢么][。！!～~ ]*$", text):
            return False
        if dialog.request.natural and re.fullmatch(r"[\d一二三四五]+[！!～~。 ]*", text):
            self.panel.add_bubble(text, mine=True)
            if self.listed == 1:
                self.ask("要我唱刚刚这首给你听吗？")
            else:
                self.say("想听哪个版本呀？可以说「第一首」或「第二首」～")
            return True
        index = cover.song_choice(text)
        clip = dialog.request.clip
        if song_context.affirmative(text):
            explicit = text.rstrip("！!～~。 ") in ("唱吧", "就这首", "就这首吧", "唱这首", "确认翻唱")
            if not explicit and not self.latest(self.question):
                return False
            if self.listed != 1:
                self.panel.add_bubble(text, mine=True)
                self.ask("想听哪一版呀？告诉我「第一首」或「第二首」就好～")
                return True
            index = 1
        if index is None:
            match = re.fullmatch(r"(?:唱|选|就唱)?(第?[一二三四五1-5](?:首|个|版))的?\s*(.*)", text)
            if not match:
                return False
            index = cover.song_choice(match[1].replace("版", "首"))
            tail = match[2].strip("吧呀！!～~ ")
            if tail == "整首":
                clip = None
            elif tail:
                parsed = song_requests.parse("唱《歌曲》" + tail)
                if not parsed or not parsed.clip:
                    return False
                clip = parsed.clip
        self.panel.add_bubble(text, mine=True)
        if not index or index > self.listed:
            self.say(f"我列了 {self.listed} 个版本，选这里面的一个吧～")
        else:
            self._select_version(dialog, index, clip)
        return True

    def handle(self, text):
        self.pet.worker.song_opinion = None
        # 分享文案中即使含有「第一首」「整段」，也不能确认上一次的付费翻唱。
        if "://" in text and "douyin.com" in text.lower():
            try:
                url = douyin.parse(text)["url"]
                order = song_requests.parse(text)
                if not order or not order.shared:
                    raise ValueError("请单独发一条抖音作品链接。")
                self.import_link(url, order)
            except ValueError as exc:
                self.cancel_import()
                self._cancel_alternatives(self.pet.cover_dialog)
                self.choice_until = self.title_until = 0
                self.pending_order = None
                self.say(str(exc))
            return True
        if self.import_card is not None and self.import_card.handle(text):
            return True
        dialog = self.pet.cover_dialog
        control = cover.song_control(text)
        now = monotonic()
        if dialog and dialog.music.follow_up(self, text):
            return True
        waiting = self._waiting(dialog, now)
        if (waiting or (dialog and dialog.busy and dialog.chat is self)
                or self.natural.offer or self.natural.job or now < self.title_until):
            if text.rstrip("。！!~～ ") in ("不唱了", "先别唱", "先不唱了", "别唱了", "不用唱了", "算了"):
                control = "cancel"
            if control == "cancel" and now < self.title_until:
                self.title_until = 0
                self.pending_order = None
                self.panel.add_bubble(text, mine=True)
                self.say("好，先不唱啦～")
                return True
        try:
            if waiting and self.listed > 1 and self._version_reply(dialog, text):
                return True
            if self.natural.handle(text, control, waiting):
                return True
            if waiting and "://" not in text and self._choice(dialog, text):
                return True
            order = song_requests.parse(text)
        except ValueError as exc:
            self.say(str(exc))
            return True
        music_context = dialog and (dialog.busy or dialog.output or waiting)
        if control in ("pause", "resume") and not music_context:
            if not any(word in text for word in ("播放", "音乐", "这首歌")):
                return False
            self.panel.add_bubble(text, mine=True)
            self.say("现在没在放歌哦～")
            return True
        if control and music_context:
            self.panel.add_bubble(text, mine=True)
            self._control(dialog, control, waiting)
            return True
        self._cancel_alternatives(dialog)

        if order is None and self.pending_order and now < self.title_until:
            match = re.fullmatch(r"《([^《》\n]{1,80})》[。！!～~]*", text)
            if match and song_requests.safe_title(match[1].strip()):
                order = replace(self.pending_order, title=match[1].strip())
        self.title_until = 0
        self.pending_order = None
        if order is None:
            # 换了话题后，聊天中的数字不再能启动翻唱。
            if self.choice_until and self.card is not None:
                self.finish_card("未确认")
            self.choice_until = 0
            if not control and self.natural.try_model(text):
                return True
            if self.played_edition and (previous := self.natural._previous()):
                card, stamp = previous
                if (card.song.edition is self.played_edition and stamp
                        and song_import.stamp(card.song.path) == stamp):
                    fact = song_preferences.contextual(text, self.played_edition.reference)
                    if fact:
                        self.pet.worker.song_opinion = (self.pet.worker.song_anchor, text, fact, self.recent_song[2])
            self.recent_song = None
            return False
        self.recent_song = None
        if order.provider == "lx":
            self.import_lx(order)
            return True
        self.cancel_import()
        title = order.title
        if order.provider == "netease":
            self.attached = True
            self.choice_until = 0
            self.panel.add_bubble(f"网易云查歌词 {order.track_id}" if order.track_id else text, mine=True)
            self.say("我去找找这一版的歌词～" if order.lyrics else "我去网易云找找～")
            self.pet.cover_controls().music.search(order, self)
            return True
        self.panel.add_bubble(text, mine=True)
        if dialog and dialog.busy:
            self.say("还在收尾呢，等一下下哦。" if dialog.cancelled else
                     "上一首还在准备呢，想换歌的话先跟我说「取消点歌」吧～")
        elif not title:
            self.choice_until = 0
            self.title_until = now + 120
            self.pending_order = order
            self.say("好呀，想听哪首？把《歌名》发给我，或者说「你挑吧」～")
        else:
            self.attached = True
            self.choice_until = 0
            if order.provider == "local_lyrics":
                self.say("我在本地曲库里找找这句～")
            elif order.provider in ("library", "library_summary"):
                self.say("我翻翻本地曲库～")
            elif order.provider == "hifive":
                self.say("我去 HIFIVE 免费测试曲库里查查～")
            elif order.provider == "jamendo":
                self.say("我去 Jamendo 上找找～")
            elif order.search_only:
                self.say(f"我先找找《{title}》，等你选好再唱～")
            self.pet.cover_controls().request_in_chat(order, self)
        return True

    def _control(self, dialog, control, waiting):
        if control in ("pause", "resume"):
            pause = control == "pause"
            if dialog.busy or waiting:
                self.say("还没开始播放呢～")
            elif not dialog.playback_active:
                self.say("这首已经停啦，想从头听可以说「再放一遍」～")
            elif dialog.paused == pause:
                self.say("已经暂停啦～" if pause else "已经在放啦～")
            elif dialog.set_paused(pause):
                self.say("好，先暂停一下～" if pause else "接着刚才的地方放啦～")
            else:
                self.say(dialog.status.text())
        elif control == "status":
            if dialog.cancelled and dialog.busy:
                self.say("在收尾啦，稍等一下哦。")
            elif dialog.busy:
                self.say("还在准备呢，唱好了我就放给你听～")
            elif waiting:
                self.say("在等你选版本呀～")
            elif dialog.paused:
                self.say("暂停着呢，想接着听就说「继续播放」～")
            else:
                self.say("正在放给你听呀～" if dialog.poll.isActive() else "唱好啦，想听就说「再放一遍」～")
        elif control == "replay":
            if dialog.busy or not dialog.output:
                self.say("这首还没准备好哦。")
            else:
                self.attached = True
                dialog.replay_in_chat(self)
        elif dialog.busy:
            dialog.cancel_request()
            self.say("好，先不唱啦。我去确认云端关机。" if dialog.cloud_job else "好啦，这次先不唱了～")
        elif waiting:
            self.choice_until = 0
            dialog.clear_selection()
            self.say("好，那这次先不唱啦～")
        elif dialog.playback_active:
            dialog.stop_playback()
            self.say("好，停下来啦～")
        else:
            self.say("已经停啦～")
