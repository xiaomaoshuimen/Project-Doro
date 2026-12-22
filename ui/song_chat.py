"""点歌和重听共用播放器。只保存唱好的卡片，不进模型和长期记忆。"""
import re
from dataclasses import replace
from pathlib import Path
from time import monotonic
from uuid import uuid4

from services import cover, song_recordings, song_requests
from services.song_sources import LocalLibrary, Song
from services.song_catalog import key
from services.song_clips import Clip
from ui.song_card import SongCard


def _scope(clip):
    if not clip:
        return "整首"
    if clip.kind == "range":
        return f"从 {clip.start:g} 秒起唱 {clip.seconds:g} 秒"
    label = {"chorus": "副歌", "excerpt": "选段", "lyric": "按歌词选段"}[clip.kind]
    return f"{label} {clip.seconds:g} 秒"


class SongChat:
    def __init__(self, pet):
        self.pet = pet
        self.panel = pet.panel
        self.attached = False
        self.card = None
        self.order_anchor = None
        self.listed = 0
        self.choice_cloud = False
        self.title_until = self.choice_until = 0
        self.pending_order = None

    def detach(self):
        """切换或清空对话后，仍可以听歌，但不把上一段对话的反馈发到新会话。"""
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
            self.card = self.panel.add_message(card)
        else:
            self.card.describe(title, _scope(clip))
            self.card.state("准备中")

    def finish_card(self, status):
        self.order_anchor = None
        self.pet.feedback.forget_song(self.card)
        if self.card is not None and not self.card.output:
            self.card.state(status)
        self.card = None

    def ready(self, song, output, section=""):
        if self.card is not None:
            self.card.song = song
            self.card.output = output
            if section:
                self.card.set_subtitle(section)
            self.card.state("准备好啦", "播放")
        anchor, self.order_anchor = self.order_anchor, None
        if anchor is None:
            return
        try:
            ref = song_recordings.capture(output)
        except ValueError:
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
        if song_recordings.available(card.recording):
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
        if history:
            self.panel.close_page()

    def after_song(self, clip, cached):
        hint = "这段唱好啦～" if clip else "准备好啦，耳朵借我一下～"
        if not self.attached:
            self.report(hint)
            return
        if self.card is not None:
            self.pet.feedback.song_ready(self.card, clip=bool(clip), cached=cached)
        self._notify(hint)

    def say(self, line):
        self.panel.add_bubble(line)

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
            self.card.state("等你确认歌名" if fuzzy else "等你选版本")
        self.choice_until = monotonic() + 120
        self.choice_cloud = cloud
        self.listed = min(5, len(songs))
        labels = []
        for i, song in enumerate(songs[:self.listed], 1):
            name = song.path.name if song.path and song.title in song.path.stem else song.label()
            name = " ".join(name.split())
            if len(name) > 38:
                name = name[:24] + "…" + name[-12:]
            labels.append(f"{i}. {name}")
        more = "\n其他版本在「点歌翻唱」里哦。" if len(songs) > self.listed else ""
        warning = ""
        if order.artist and all(key(s.artist) != key(order.artist) for s in songs):
            warning = f"还没确认是{order.artist}的版本。"
        elif order.shared:
            warning = "按分享文案找到这些候选，和视频里的剪辑可能不同。"
        elif not fuzzy and len(songs) == 1 and key(songs[0].title) != key(order.title):
            warning = "找到了另一版。"
        cost = "，使用云端会计费" if cloud else ""
        if fuzzy and len(songs) == 1:
            song = songs[0]
            if self.card is not None:
                self.card.describe(song.title, _scope(order.clip))
                self.card.state("等你确认歌名", "确认")
            who = f"{song.artist[:24]}的" if song.artist else ""
            self.report(warning + f"你想听的是{who}《{song.title[:48]}》吗？\n"
                        f"回「就这首」我就唱{_scope(order.clip)}{cost}。也可以说「取消点歌」。",
                        hint="找到了一首相近的歌，等你确认哦～")
            return
        question = "这几首里有你想听的吗？" if fuzzy else "想听哪一版呀？"
        self.report(warning + question + "\n" + "\n".join(labels) + more +
                    f"\n回「第一首」就唱{_scope(order.clip)}{cost}。也可以回「第一首副歌」。",
                    hint="找到了，选一版给你唱吧～")

    def _waiting(self, dialog, now):
        return bool(self.attached and dialog and dialog.chat is self and not dialog.busy
                    and dialog.choices.count() and now < self.choice_until)

    def _select_version(self, dialog, index, clip):
        if dialog.cloud.isChecked() and not self.choice_cloud:
            self.choice_cloud = True
            self.say("刚刚切到了云端，翻唱会计费。确定要唱的话，再选一次吧～")
            return
        dialog.choose_version(index, clip)

    def _choice(self, dialog, text):
        # 单独说「第一首」沿用原范围，也可以在选版本时改成副歌或精确时间。
        index = cover.song_choice(text)
        clip = dialog.request.clip
        if self.listed == 1 and text.rstrip("！!～~。 ") in ("唱吧", "就这首", "就这首吧", "唱这首", "确认翻唱"):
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
        dialog = self.pet.cover_dialog
        control = cover.song_control(text)
        now = monotonic()
        if dialog and dialog.music.follow_up(self, text):
            return True
        waiting = self._waiting(dialog, now)
        try:
            if waiting and self._choice(dialog, text):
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

        if order is None and self.pending_order and now < self.title_until:
            match = re.fullmatch(r"《([^《》\n]{1,80})》[。！!～~]*", text)
            if match:
                order = replace(self.pending_order, title=match[1].strip())
        self.title_until = 0
        self.pending_order = None
        if order is None:
            # 换了话题后，聊天中的数字不再能启动翻唱。
            if self.choice_until and self.card is not None:
                self.finish_card("未确认")
            self.choice_until = 0
            return False
        title = order.title
        if order.provider == "netease":
            self.attached = True
            self.choice_until = 0
            self.panel.add_bubble(f"网易云查歌词 {order.track_id}" if order.track_id else text, mine=True)
            self.say("我去找找这一版的歌词～" if order.lyrics else "我去网易云找找～")
            self.pet.cover_controls().music.search(order, self)
            return True
        echo = ("分享了抖音作品" + (f" · 《{title}》" if title else "")) if order.shared else text
        self.panel.add_bubble(echo, mine=True)
        if dialog and dialog.busy:
            self.say("还在收尾呢，等一下下哦。" if dialog.cancelled else
                     "上一首还在准备呢，想换歌的话先跟我说「取消点歌」吧～")
        elif not title:
            self.choice_until = 0
            self.title_until = now + 120
            self.pending_order = (replace(order, clip=order.clip or Clip("excerpt"))
                                  if order.shared else order)
            self.say("这条分享里没认出歌名，发个《歌名》我帮你找一段吧～" if order.shared else
                     "好呀，想听哪首？把歌名放在《》里发给我吧～")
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
