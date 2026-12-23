"""自然语言点歌。模型只提议，所有曲目、播放和确认都在主线程核对。"""
from dataclasses import dataclass, replace
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QObject, Signal, Slot

from core import song_context, song_intent, turns
from services import song_import, song_recommend, song_requests
from services.song_sources import Song


@dataclass
class Decision:
    ticket: Event
    session: tuple
    text: str
    bubble: object
    previous: tuple | None
    interpreting: bool


@dataclass
class Offer:
    song: Song
    cloud: bool
    deadline: float
    session: tuple
    previous: object = None
    mood: str = "any"


def _decide(signal, ticket, text, intent, exclude, has_previous, client, link, root):
    """与界面对象隔离。耗时的曲库解码和语义判断不阻塞消息输入。"""
    song = None
    try:
        if intent is None:
            intent = song_intent.infer(text, ticket, has_previous=has_previous,
                                       client=client, link=link, root=root)
        if intent and intent.action in ("pick", "change") and not ticket.is_set():
            song = song_recommend.choose(intent.mood, ticket, exclude=exclude, root=root)
    except InterruptedError:
        return
    except Exception as error:
        from services import diagnostics
        diagnostics.record("request", error)
    if not ticket.is_set():
        try:
            signal.emit(ticket, intent, song)
        except RuntimeError:
            pass  # 窗口已经关闭。


class NaturalSongs(QObject):
    resolved = Signal(object, object, object)

    def __init__(self, chat):
        super().__init__()
        self.chat = chat
        self.job = self.offer = None
        self.resolved.connect(self._resolved)

    def cancel(self):
        if self.job:
            self.job.ticket.set()
            self.job = None
        self.offer = None

    def session(self):
        anchor = self.chat.pet.worker.song_anchor
        return anchor[::2] if anchor else ()

    def active(self, session):
        chat = self.chat
        dialogue = chat.panel.dialogue
        return (dialogue.song_chat is chat and session == self.session() and not chat.import_card
                and not dialogue.changing_session() and not chat.pet.worker.closing.is_set())

    def _previous(self):
        chat = self.chat
        if chat.recent_song:
            card, anchor, until, version = chat.recent_song
            dialog = chat.pet.cover_dialog
            if (monotonic() < until and chat.attached and chat.card is card and dialog
                    and dialog.chat is chat and not dialog.busy and dialog.output
                    and dialog.song is card.song and self.active(anchor[::2])):
                return card, version
            chat.recent_song = None
        return None

    def _ask(self, song, previous=None, mood="any"):
        from ui.song_chat import _sing_scope
        chat = self.chat
        dialog = chat.pet.cover_controls()
        if not song.file_stamp and previous is not None:
            chat.say("这版只能重听啦。想换个片段，可以重新点歌或把原曲拖给我～")
            return
        if not song.file_stamp or song_import.stamp(song.path) != song.file_stamp:
            chat.say("原曲被移动或改过啦，请重新点歌吧～")
            return
        cloud = dialog.cloud.isChecked()
        self.offer = Offer(song, cloud, monotonic() + 120, self.session(), previous, mood)
        cost = "云端会上传音频和音色模型，按量计费" if cloud else "会使用本机显卡"
        who = f"{song.artist[:24]}的" if song.artist else ""
        opening = "还是" if previous else ("先抱抱你～我挑了" if mood == "comfort" else "我挑了")
        version = f"（{song.edition.label}）" if song.edition else ""
        chat.ask(f"{opening}{who}《{song.title[:56]}》{version}，唱{_sing_scope(song.clip)}给你听，好不好呀？\n{cost}。")

    def _confirm(self, offer):
        chat = self.chat
        dialog = chat.pet.cover_controls()
        if dialog.busy:
            chat.say("还有一首在准备，等我唱好再选吧～")
            return
        if offer.previous is not None:
            previous = self._previous()
            if not previous or previous[0] is not offer.previous:
                chat.say("刚才那首已经换啦，重新点一下吧～")
                return
        if song_import.stamp(offer.song.path) != offer.song.file_stamp:
            chat.say("原曲被移动或改过啦，请重新点歌吧～")
            return
        if dialog.cloud.isChecked() != offer.cloud:
            self._ask(offer.song, offer.previous, offer.mood)
            return
        dialog.sing_imported(chat, None, offer.song, chat.pet.worker.song_anchor)

    def _start(self, text, intent, previous, exclude):
        chat = self.chat
        pet = chat.pet
        worker = pet.worker
        chat.choice_until = chat.title_until = 0
        chat.pending_order = None
        ticket = Event()
        bubble = chat.panel.add_bubble(text, mine=True)
        self.job = Decision(ticket, self.session(), text, bubble, previous, intent is None)
        try:
            Thread(target=_decide, name="doro-song-choice", daemon=True,
                   args=(self.resolved, ticket, text, intent, exclude, bool(previous),
                         worker.client, worker.link, pet.settings.parent)).start()
        except RuntimeError:
            self.cancel()
            chat.say("这次没能选好歌，直接告诉我《歌名》再试一次吧～")

    @Slot(object, object, object)
    def _resolved(self, ticket, intent, song):
        job = self.job
        if not job or ticket is not job.ticket or ticket.is_set():
            return
        self.job = None
        chat = self.chat
        if not self.active(job.session):
            return
        prior = job.previous
        if not intent:
            # 普通闲聊沿用原来的连发队列，不重复显示或再做一次意图识别。
            chat.recent_song = None
            chat.panel.dialogue.queue_chat(job.text, job.bubble)
            return
        if chat.pet.cover_dialog and chat.pet.cover_dialog.busy:
            chat.say("上一首还在准备，等我一下下～")
            return
        if intent.action in ("pick", "change"):
            if song:
                self._ask(replace(song, clip=intent.clip), mood=intent.mood)
            else:
                chat.say("本地曲库里暂时挑不到合适的歌啦。告诉我歌名，或者把原曲拖过来吧～")
        elif intent.action == "sing" and intent.title:
            order = song_requests.Order(intent.title, intent.artist, intent.clip, natural=True)
            chat.attached = True
            chat.pet.cover_controls().request_in_chat(order, chat)
        elif prior and self._previous() == prior:
            if intent.action == "repeat":
                self._ask(replace(prior[0].song, clip=intent.clip, file_stamp=prior[1]), prior[0])
            elif intent.action == "replay":
                chat.say("想听刚才这首呀？回「再放一遍」就能直接听啦～")
        else:
            chat.say("想听哪一首呀？把《歌名》告诉我吧～")

    def handle(self, text, control, waiting):
        chat = self.chat
        dialog = chat.pet.cover_dialog
        offer = self.offer
        if offer and (monotonic() >= offer.deadline or not self.active(offer.session)):
            self.offer = offer = None
        if offer or self.job:
            if control == "status":
                chat.panel.add_bubble(text, mine=True)
                chat.say("还在挑呢，稍等一下下～" if self.job else "在等你确认要不要唱呀～")
                return True
            if control == "cancel" or text in ("算了", "先不唱了", "不用了"):
                self.cancel()
                chat.panel.add_bubble(text, mine=True)
                chat.say("好，先不唱啦～")
                return True
            if self.job and not self.job.interpreting and song_context.affirmative(text):
                chat.panel.add_bubble(text, mine=True)
                chat.say("等我挑好歌，你看过歌名再确认呀～")
                return True
            # 未判定的前一句可能是普通聊天。连发时保留气泡顺序并作废迟到的模型建议。
            job = self.job
            self.cancel()
            if job and job.interpreting and self.active(job.session):
                chat.panel.dialogue.queue_chat(job.text, job.bubble)
            if offer and chat.latest(chat.question) and song_context.affirmative(text):
                chat.panel.add_bubble(text, mine=True)
                self._confirm(offer)
                return True
        if control or chat.import_card:
            return False
        previous = self._previous()
        choosing = bool(offer or waiting or (chat.pending_order and monotonic() < chat.title_until))
        intent = song_context.local(text, previous=bool(previous), choosing=choosing)
        if not intent:
            return False
        if dialog and dialog.busy:
            chat.panel.add_bubble(text, mine=True)
            chat.say("还有一首在准备，等我一下下～")
            return True
        if intent.action == "replay" and previous:
            chat.panel.add_bubble(text, mine=True)
            dialog.replay_in_chat(chat)
            return True
        if intent.action == "repeat":
            if offer:
                chat.panel.add_bubble(text, mine=True)
                self._ask(replace(offer.song, clip=intent.clip), offer.previous, offer.mood)
            elif waiting:
                from ui.song_chat import _scope, _sing_scope
                chat.panel.add_bubble(text, mine=True)
                dialog.request = replace(dialog.request, clip=intent.clip)
                dialog.segment.display(intent.clip)
                if chat.card is not None:
                    chat.card.describe(chat.card.name, _scope(intent.clip))
                chat.choice_cloud = dialog.cloud.isChecked()
                cost = "（云端翻唱会计费）" if chat.choice_cloud else ""
                question = "现在唱给你听好吗？" if chat.listed == 1 else "想听第几首呀？"
                chat.ask(f"改唱{_sing_scope(intent.clip)}啦，{question}{cost}")
            elif previous:
                chat.panel.add_bubble(text, mine=True)
                self._ask(replace(previous[0].song, clip=intent.clip, file_stamp=previous[1]), previous[0])
            else:
                return False
            return True
        if intent.action in ("change", "pick"):
            exclude = offer.song.title if offer else previous[0].song.title if previous else ""
            if waiting:
                exclude = dialog.request.title
                dialog.clear_selection()
            if offer and intent.mood == "any":
                intent = replace(intent, mood=offer.mood)
            self._start(text, intent, previous, exclude)
            return True
        return False

    def try_model(self, text):
        chat = self.chat
        worker = chat.pet.worker
        dialog = chat.pet.cover_dialog
        if (not worker.client or not worker.link or not worker.link.online or (dialog and dialog.busy)
                or turns.is_local(text) or turns.control(text) or not song_intent.may_infer(text)):
            return False
        previous = self._previous()
        self._start(text, None, previous, previous[0].song.title if previous else "")
        return True
