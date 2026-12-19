"""桌宠空闲时的一次联想。定时器只提供机会，产生想法本身不会向聊天窗口发消息。"""
import json
import random
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from character import emotions, growth, interests, needs, personality, reflection, thoughts
from core import decisions, decision_review
from core.initiative import estimated_cost, quiet
from memory import lifecycle, topics
from memory.conversations import load_book, recent_turns
from memory.long_term import load_memory
from memory.prompt import parse_idea
from services import config, storage
from services.billing import record_usage
from services.history_store import active_path
from services.pricing import get_current_price
from time_system.network_clock import beijing_now
from time_system.session import parse_time

COOLDOWN = timedelta(minutes=45)
IDLE = timedelta(minutes=10)
MAX_OUTPUT = 128


@dataclass(frozen=True)
class Seed:
    topic: str
    anchor: int  # -1 表示自己的兴趣，其余指向真实对话中的一件事
    affinity: float
    importance: float
    related: str = ""


def choose_seed(rows, profile, now):
    """只用固定话题名做联想。已翻篇、私密、求助或玩笑的对话不拿来练习。"""
    graph, likes = profile["topics"], profile["interests"]
    timeline = lifecycle.reviewed(rows)
    heads = {t.root: t for _, t in timeline}
    positions = {row["pos"] for row, _ in timeline}
    choices, excluded = {}, set()
    for _, item in reversed(timeline):
        names = topics.detect(graph, item.text)
        head = heads[item.root]
        if (head.status(now, profile) != "活跃" or item.root not in positions
                or head.kind in ("玩笑", "倾诉") or not thoughts.allowed(item.text)):
            excluded.update(names)
            continue
        for name in names:
            if (name in choices or name in excluded or topics.blocked(graph, name)
                    or name in interests.EVENTS):
                continue
            affinity = interests.affinity(likes, name)
            choices[name] = Seed(name, item.root, affinity, topics.importance(graph, name, now, affinity))
    # 兴趣本身也可以成为起点。曾经被搁下的事等用户主动再提。
    for name in interests.PRESETS:
        if name not in choices and name not in excluded and not topics.blocked(graph, name):
            affinity = interests.affinity(likes, name)
            if affinity >= 50:
                choices[name] = Seed(name, -1, affinity, 0)
    if not choices:
        return None
    # 关联双方都必须能独立进入本轮候选，旧会话和已封存的话题不会借联想回来。
    seeds = []
    for seed in choices.values():
        related = next((name for name in topics.related(graph, seed.topic, now)
                        if name in choices and choices[name].anchor >= 0), "")
        seeds.append(Seed(seed.topic, seed.anchor, seed.affinity, seed.importance, related))
    weights = [max(1, s.affinity - 30 + s.importance + (60 if s.anchor >= 0 else 0)) for s in seeds]
    return random.choices(seeds, weights=weights)[0]


def chance(seed, mood, now, count):
    """每个检查时刻都可能什么也没发生，今天想得多了就慢下来。"""
    probability = (0.04 + seed.affinity * .002 + seed.importance * .0025
                   + mood["好奇"] * .002 + mood["期待"] * .001
                   + (mood["开心"] - 35) * .001 - mood["担心"] * .002
                   + (0.05 if 18 <= now.hour < 23 else 0) - count * .012)
    return min(.78, max(.02, probability))


def associate(seed, now, mood):
    """本地模式组合兴趣、情绪与时段，留下一个角度，聊天时再决定怎么说。"""
    subject = seed.topic
    approaches = [
        (f"如果用一句话留住{subject}带来的感受，会选哪个小细节？", "好奇"),
        (f"把{subject}变成一幅小画面，最先想到的颜色和声音。", "好奇"),
        (f"关于{subject}，想试试和平常完全相反的做法。", "期待"),
    ]
    if seed.related:
        approaches.append((f"{subject}和{seed.related}里，哪些看似无关的小细节其实很相像？", "好奇"))
    if now.hour >= 18:
        approaches.append((f"夜里安静下来的时候，{subject}会让人注意到什么不同的细节？", "平静"))
    if max(mood["难过"], mood["担心"]) > 10:
        approaches.append((f"情绪低落时，{subject}里有什么让人安心的小细节？", "平静"))
    if mood["害羞"] >= 8:
        approaches.append((f"想说说{subject}里一件自己特别在意、说出来又有点不好意思的小事。", "害羞"))
    if mood["开心"] >= 35:
        approaches.append((f"想聊聊{subject}里那种很小、却会让人忍不住笑的瞬间。", "开心"))
    idea, feeling = random.choice(approaches)
    return {"idea": idea, "importance": round(min(85, 23 + seed.affinity * .45 + seed.importance * .3))}, feeling


def request(seed, now, mood):
    # 只发送固定词表中的标签、时段和心情。聊天原文、记忆和其他想法均不出现在这里。
    instruction = (
        "你是 Doro，温柔、真诚、好奇。给以后聊天留一个新鲜具体的小观察或联想。"
        "只写可以分享的内容，不写思考过程，不虚构经历和用户事实，不发消息或要求回应。"
        '没有新意就输出 {}，否则只输出 JSON {"idea":"一句不超过50字的分享素材",'
        '"importance":60,"emotion":"好奇"}。重要性为0到100的整数，感受选平静或'
        + "、".join(emotions.BASELINE) + "。"
    )
    subject = f"{seed.topic}与{seed.related}" if seed.related else seed.topic
    return [{"role": "system", "content": instruction},
            {"role": "user", "content": f"{now.hour}时，{personality.describe_mood(mood)}，主题是{subject}。"}]


def generate(client, messages, model, now):
    price = get_current_price(now, model)
    result = client.with_options(max_retries=0, timeout=8).chat.completions.create(
        model=model, messages=messages, max_tokens=MAX_OUTPUT,
        response_format={"type": "json_object"}, extra_body={"thinking": {"type": "disabled"}},
    )
    record_usage(result.usage, price)
    if not result.choices or getattr(result.choices[0], "finish_reason", None) not in (None, "stop"):
        return None, None
    try:
        data = json.loads(result.choices[0].message.content or "{}")
    except (TypeError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    emotion = data.pop("emotion", "平静")
    if not isinstance(emotion, str) or emotion not in (*emotions.BASELINE, "平静"):
        return None, None
    return parse_idea(data), emotion


def allowance(last, now, rules):
    if last:
        checked = parse_time(last["at"])
        if now - checked < COOLDOWN:
            return None
        if checked.date() == now.date():
            return last if last["count"] < rules["daily_limit"] else None
    return dict(count=0, paid=0, reserved=0)


def check(client, root, cancelled):
    """一次独处机会。请求前落盘占用次数，跨天不补跑。网络等待期间不占用锁。"""
    now = beijing_now()
    settings = config.load_config(root)
    rules = settings["thinking"]
    online = rules["mode"] == "联网"
    if (cancelled() or rules["mode"] == "暂停" or quiet(now, settings["initiative"])
            or (online and client is None)):
        return
    with thoughts.LOCK:
        memory = load_memory(root / storage.MEMORIES)
        if not memory or memory["mode"] != "自动":
            return
        path = active_path(root)
        book = load_book(path)
        rows = recent_turns(book, memory, settings["model"]["context_turns"])
        if not rows or rows[-1]["pos"] + 2 != book["next_pos"]:
            return
        last = parse_time(rows[-1].get("replied_at"))
        if not last or now - last < IDLE:
            return
        profile = growth.load(root, create=False)
        mood = needs.current_mood(root, now)
        if not profile or not mood:
            return
        state = thoughts.load(root, book, memory, profile, now)
        prior = allowance(state["attempt"], now, rules)
        if not prior:
            return
        seed = choose_seed(rows, profile, now)
        if not seed or random.random() >= chance(seed, mood, now, prior["count"]):
            return
        attempt = dict(prior, at=now.isoformat(), count=prior["count"] + 1)
        # 复盘只能替代已经获准的独处思考。共用当日次数、冷却和预算。
        pending = decisions.due_review(root, now) if online else None
        if online:
            model = settings["model"]["name"]
            if pending:
                messages = decision_review.request(*pending["args"])
                cost = estimated_cost(messages, model, decision_review.MAX_OUTPUT)
                if cost is None or cost > Decimal(decision_review.MAX_COST):
                    return
            else:
                messages = request(seed, now, mood)
                cost = estimated_cost(messages, model, MAX_OUTPUT)
            budget = Decimal(str(rules["daily_budget"]))
            if cost is None or Decimal(str(prior["reserved"])) + cost > budget:
                return
            attempt.update(paid=prior["paid"] + 1, reserved=float(Decimal(str(prior["reserved"])) + cost))
        if cancelled() or config.load_config(root) != settings:
            return
        state["attempt"] = attempt
        thoughts.save(root, state)
        if pending and not decisions.reserve_review(root, now, pending):
            return

    if cancelled():
        return
    if pending:
        result = decision_review.generate(client, messages, model, now)
        if not result:
            return
    else:
        note, feeling = generate(client, messages, model, now) if online else associate(seed, now, mood)
        if not parse_idea(note):
            return
    if cancelled():
        return
    with thoughts.LOCK:
        done = beijing_now()
        if (cancelled() or quiet(done, settings["initiative"]) or config.load_config(root) != settings
                or active_path(root) != path or load_book(path) != book
                or load_memory(root / storage.MEMORIES) != memory
                or growth.load(root, create=False) != profile
                or thoughts.load(root, book, memory, profile, done) != state or cancelled()):
            return
        if pending:
            if decisions.remember_review(root, done, now, pending, result):
                needs.record(root, done, "思考")
                decisions.complete(root, done, "自主思考")
            return
        grounded = seed.anchor >= 0
        source = (thoughts.fingerprint(state["scope"], seed.anchor) if grounded
                  else thoughts.fingerprint("interest", seed.topic))
        accepted = thoughts.remember(state, note, seed.topic, seed.anchor, source, done)
        # 先保存这次影响的指纹，避免在写入异常或重启后反复影响自己。
        changes = reflection.apply(state["reflection"], profile, done, source, seed.topic,
                                   feeling, grounded=grounded)
        thoughts.save(root, state)
        if accepted:
            satisfaction = needs.satisfaction({feeling: 10})
            needs.record(root, done, "思考", affinity=seed.affinity, satisfaction=satisfaction)
            decisions.complete(root, done, "自主思考", satisfaction=satisfaction,
                               important=note["importance"] >= 85, idea=True, curious=feeling == "好奇")
        if changes:
            growth.save(root, profile)
            emotions.record_event(root, done, changes)
