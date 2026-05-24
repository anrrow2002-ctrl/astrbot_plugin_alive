import asyncio
import random
import time

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.message.components import Plain

COMMON_TYPOS = [
    ("的", "得"),
    ("在", "再"),
    ("做", "作"),
    ("是", "试"),
    ("那", "哪"),
    ("呢", "呐"),
    ("哈", "蛤"),
    ("啊", "阿"),
    ("吗", "嘛"),
    ("好", "号"),
    ("就", "旧"),
    ("我", "握"),
    ("你", "泥"),
    ("他", "它"),
    ("来", "莱"),
]

REGRET_WORDS = ["算了", "不说了", "...", "当我没说", "嗯...算了", "...我说太多了"]
TYPO_ADMIT = ["啊打错字了", "等等不对", "我重发", "等下我打错了", "不是这个意思"]
REGRET_EMOJIS = ["😅", "🫠", "🤐", "🙊", "..."]
REGRET_BEHAVIORS = [
    ("silent", 30),
    ("text", 30),
    ("typo_admit", 20),
    ("emoji", 10),
    ("redo_short", 10),
]

REGRET_TRIGGERS = [
    "其实",
    "说实话",
    "不瞒你说",
    "坦白说",
    "说真的",
    "说句实话",
    "我觉得吧",
    "有时候我",
    "其实我一直",
]

HUMAN_FILLS = ["嗯", "啊", "哦", "先等等", "我想想", "对", "其实"]
HUMAN_CORRECTION = [
    "啊，*{char}",
    "等下，*{char}",
    "我刚想说，*{char}",
    "嗯，*{char}",
]
HUMAN_REGRET_REPLIES = ["嗯…", "我改口了", "算了", "我刚想说…", "别介意", "没事"]

EMOJI_MAP = {
    "happy": ["🤣", "😭", "💀", "😆", "🫵"],
    "confused": ["🤔", "😶", "🫠", "😑", "❓"],
    "calm": ["👌", "🙃", "😑", "✋", "😐"],
    "surprised": ["😮", "😅", "😬", "‼️", "👀"],
    "sad": ["😔", "🫠", "💤", "😶‍🌫️"],
}

KAOMOJI_MAP = {
    "happy": ["(≧▽≦)", "ヾ(≧▽≦*)o", "(＾▽＾)", "(´▽｀)ノ"],
    "confused": ["(°ロ°)", "(＞﹏＜)", "(?_?)", "(・・?)"],
    "calm": ["(￣▽￣)", "(・_・)", "（￣ー￣）"],
    "surprised": ["Σ(°△°|||)", "(゜o゜)", "( ﾟДﾟ)"],
    "sad": ["(；_；)", "(╥_╥)", "(T▽T)"],
    "embarrassed": ["(*ﾉωﾉ)", "(⁄ ⁄•⁄ω⁄•⁄ ⁄)", "(//▽//)"],
}

POKE_REACTIONS = [
    "干嘛啦",
    "戳什么戳",
    "？？",
    "哎",
    "你戳我干嘛",
    "....",
    "别戳了",
    "嗯？",
    "有事说事",
    "( ˘•ω•˘ )",
]


@register("astrbot_plugin_alive", "张安若", "让机器人更活人", "0.5.1")
class HumanLike(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        cfg = config or {}

        self.typo_enabled = bool(cfg.get("typo_enabled", True))
        self.typo_prob = float(cfg.get("typo_prob", 0.06))

        self.regret_enabled = bool(cfg.get("regret_enabled", True))
        self.regret_prob = float(cfg.get("regret_prob", 0.025))
        self.regret_mode = str(cfg.get("regret_mode", "smart"))

        self.emoji_enabled = bool(cfg.get("emoji_enabled", True))
        self.emoji_prob = float(cfg.get("emoji_prob", 0.12))

        self.kaomoji_enabled = bool(cfg.get("kaomoji_enabled", False))
        self.kaomoji_prob = float(cfg.get("kaomoji_prob", 0.06))

        self.poke_enabled = bool(cfg.get("poke_enabled", True))
        self.poke_prob = float(cfg.get("poke_prob", 0.03))
        self.poke_react = bool(cfg.get("poke_react", True))

        self.quote_enabled = bool(cfg.get("quote_enabled", False))
        self.quote_prob = float(cfg.get("quote_prob", 0.12))

        self._message_flags = {}
        self._chat_state = {}

    def _get_state(self, event: AstrMessageEvent):
        platform = event.get_platform_name()
        group_id = getattr(event.message_obj, "group_id", None)
        convo_key = (
            platform,
            str(group_id) if group_id else "private",
            str(event.get_sender_id()),
        )
        if convo_key not in self._chat_state:
            self._chat_state[convo_key] = {
                "turns": 0,
                "last_user_text": "",
                "last_user_ts": 0.0,
                "last_bot_ts": 0.0,
                "last_poke_ts": 0.0,
                "last_quote_ts": 0.0,
                "last_regret_ts": 0.0,
            }
        return self._chat_state[convo_key]

    def _update_context(self, event: AstrMessageEvent):
        state = self._get_state(event)
        now = time.monotonic()
        user_text = getattr(event, "message_str", "") or ""
        state["turns"] += 1
        state["last_user_text"] = user_text.strip()
        state["last_user_ts"] = now
        return state

    def _mark_bot_action(self, event: AstrMessageEvent, action: str = "bot"):
        state = self._get_state(event)
        now = time.monotonic()
        state["last_bot_ts"] = now
        if action != "bot":
            state[f"last_{action}_ts"] = now

    def _contains_question_like(self, text: str) -> bool:
        if "?" in text:
            return True
        return any(
            token in text
            for token in [
                "吗",
                "呢",
                "怎么",
                "为什么",
                "怎么了",
                "谁",
                "哪",
                "多少",
                "有没有",
                "能不能",
                "要不要",
                "是不是",
            ]
        )

    def _is_command_like(self, text: str) -> bool:
        stripped = text.strip()
        return bool(stripped.startswith("/")) or bool(stripped.startswith("#"))

    def _detect_mood(self, text: str, user_text: str = "") -> str:
        combined = f"{text} {user_text}"

        if any(word in combined for word in ["哈哈", "好玩", "有意思", "开心", "谢谢", "感谢", "嗨", "你好", "太棒", "不错", "真不错"]):
            return "happy"

        if any(word in combined for word in ["唉", "算了", "无所谓", "随便", "罢了", "烦", "难过", "伤心", "不开心", "不舒服"]):
            return "sad"

        if any(word in combined for word in ["啊", "哇", "居然", "竟然", "震惊", "真的假的", "！！", "！！！", "有点意外"]):
            return "surprised"

        if any(word in combined for word in ["不知道", "也许", "可能", "感觉", "好像", "其实", "我想想", "想想", "不确定"]):
            return "confused"

        if self._contains_question_like(user_text) or "?" in user_text:
            return "calm"

        return "calm"

    def _pick_emoji(self, text: str, user_text: str = "") -> str:
        mood = self._detect_mood(text, user_text)
        return random.choice(EMOJI_MAP.get(mood, EMOJI_MAP["calm"]))

    def _pick_kaomoji(self, text: str, user_text: str = "") -> str:
        mood = self._detect_mood(text, user_text)
        if random.random() < 0.15:
            mood = "embarrassed"
        return random.choice(KAOMOJI_MAP.get(mood, KAOMOJI_MAP["calm"]))

    def _should_regret(self, text: str, state: dict | None = None) -> bool:
        state = state or {}
        user_text = state.get("last_user_text", "")
        now = time.monotonic()

        if self._contains_question_like(user_text):
            return False

        if any(trigger in text for trigger in REGRET_TRIGGERS):
            chance = 0.5
        elif len(text) > 80:
            chance = 0.12
        elif any(token in text for token in ["！", "啊", "哎", "唉", "好吧", "行吧"]):
            chance = 0.04
        else:
            chance = self.regret_prob

        if state.get("last_bot_ts") and now - float(state["last_bot_ts"]) < 10:
            chance *= 0.45

        if state.get("last_regret_ts") and now - float(state["last_regret_ts"]) < 60:
            chance *= 0.3

        if len(user_text) >= 2 and len(user_text) < 12:
            chance *= 0.85

        return random.random() < chance

    def _should_poke(self, event: AstrMessageEvent, state: dict) -> bool:
        user_text = state.get("last_user_text", "")
        now = time.monotonic()
        if not user_text or self._is_command_like(user_text):
            return False
        if state.get("turns", 0) < 2:
            return False
        if state.get("last_poke_ts") and now - float(state["last_poke_ts"]) < 35:
            return False
        if state.get("last_bot_ts") and now - float(state["last_bot_ts"]) < 8:
            return False
        if state.get("last_user_ts") and now - float(state["last_user_ts"]) < 7:
            return False
        if state.get("last_user_ts") and now - float(state["last_user_ts"]) > 35:
            return False

        score = 0
        if self._contains_question_like(user_text):
            score += 1
        if any(token in user_text for token in ["你好", "嗨", "在吗", "你在吗", "谢谢", "好的", "嗯", "哦", "嘛"]):
            score += 1
        if len(user_text) >= 8:
            score += 1
        if any(token in user_text for token in ["你", "我", "他", "她", "它", "这个", "那个"]):
            score += 1

        if score < 2:
            return False

        return random.random() < self.poke_prob * 1.6

    def _should_quote(self, event: AstrMessageEvent, state: dict) -> bool:
        user_text = state.get("last_user_text", "")
        now = time.monotonic()
        if not user_text or self._is_command_like(user_text):
            return False
        if state.get("turns", 0) < 2:
            return False
        if len(user_text) < 4:
            return False
        if state.get("last_quote_ts") and now - float(state["last_quote_ts"]) < 90:
            return False
        if state.get("last_bot_ts") and now - float(state["last_bot_ts"]) < 6:
            return False
        if not (self._contains_question_like(user_text) or any(token in user_text for token in ["你", "我", "这个", "那个", "这", "那", "怎么", "为什么", "是不是", "可以吗", "要不要"])):
            return False
        return random.random() < self.quote_prob

    def _get_text_components(self, result) -> list[str]:
        if not result or not getattr(result, "chain", None):
            return []
        return [component.text for component in result.chain if getattr(component, "text", None)]

    def _safe_text(self, text: str) -> str:
        return text.strip()

    def _decorate_human_reply(self, text: str) -> str:
        if not text:
            return text
        if random.random() < 0.45:
            return f"{random.choice(HUMAN_FILLS)}，{text}"
        return text

    def _build_poke_role_reply(self, event: AstrMessageEvent) -> str:
        state = self._get_state(event)
        user_text = state.get("last_user_text", "")
        now = time.monotonic()

        if self._contains_question_like(user_text):
            return random.choice(["嗯？", "我看看", "先等等"])

        if state.get("last_bot_ts") and now - float(state["last_bot_ts"]) < 8:
            return random.choice(["嗯", "先等等", "我想想", "对"])

        if len(user_text) >= 8:
            return random.choice(["嗯", "哦", "我想想", "对"])

        return random.choice(HUMAN_FILLS)

    def _build_send_target(self, event: AstrMessageEvent):
        group_id = getattr(event.message_obj, "group_id", None)
        user_id = event.get_sender_id()
        if group_id:
            return {"type": "group", "group_id": int(group_id)}
        return {"type": "private", "user_id": int(user_id)}

    async def _send_through_client(self, event: AstrMessageEvent, text: str):
        target = self._build_send_target(event)
        try:
            client = event.bot
            if target["type"] == "group":
                return await client.api.call_action(
                    "send_group_msg",
                    group_id=target["group_id"],
                    message=text,
                )
            return await client.api.call_action(
                "send_private_msg",
                user_id=target["user_id"],
                message=text,
            )
        except Exception as e:
            logger.warning(f"[alive] 发送消息失败: {e}")
            raise

    async def _send_correction(self, event: AstrMessageEvent, correct_char: str):
        await asyncio.sleep(random.uniform(0.8, 1.8))
        try:
            phrase = random.choice(HUMAN_CORRECTION).replace("{char}", correct_char)
            await event.send(MessageChain([Plain(phrase)]))
        except Exception as e:
            logger.warning(f"[alive] 更正发送失败: {e}")

    async def _apply_regret(self, event: AstrMessageEvent, original_text: str):
        try:
            from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent

            if not isinstance(event, AiocqhttpMessageEvent):
                return

            client = event.bot
            ret = await self._send_through_client(event, original_text)
            sent_id = ret.get("message_id") if isinstance(ret, dict) else None
            if not sent_id:
                return

            logger.info(f"[alive] 撤回流程开始，临时消息 id={sent_id}")
            await asyncio.sleep(random.uniform(3, 7))
            await client.api.call_action("delete_msg", message_id=sent_id)
            logger.info(f"[alive] 已撤回消息 id={sent_id}")

            await asyncio.sleep(random.uniform(0.5, 2))
            behavior = random.choices(
                [item[0] for item in REGRET_BEHAVIORS],
                weights=[item[1] for item in REGRET_BEHAVIORS],
            )[0]

            if behavior == "text":
                reply = self._decorate_human_reply(random.choice(HUMAN_REGRET_REPLIES))
                await event.send(MessageChain([Plain(reply)]))
            elif behavior == "typo_admit":
                reply = self._decorate_human_reply(random.choice(TYPO_ADMIT))
                await event.send(MessageChain([Plain(reply)]))
                await asyncio.sleep(random.uniform(1, 2.5))
                await event.send(MessageChain([Plain(self._decorate_human_reply(original_text))]))
            elif behavior == "emoji":
                await event.send(MessageChain([Plain(random.choice(REGRET_EMOJIS))]))
            elif behavior == "redo_short":
                short = original_text[: max(len(original_text) // 3, 5)]
                await event.send(MessageChain([Plain(self._decorate_human_reply(short + "..."))]))
        except Exception as e:
            logger.warning(f"[alive] 撤回流程失败: {e}")

    async def _do_poke(self, event: AstrMessageEvent):
        await asyncio.sleep(random.uniform(1, 3))
        try:
            reply = random.choice(HUMAN_FILLS)
            await event.send(MessageChain([Plain(reply)]))
            logger.info(f"[alive] 主动戳人文本消息已发送：{reply}")
        except Exception as e:
            logger.warning(f"[alive] 主动戳人文本消息发送失败: {e}")

    @filter.on_decorating_result()
    async def maybe_typo(self, event: AstrMessageEvent):
        self._update_context(event)
        if not self.typo_enabled or event.get_platform_name() != "aiocqhttp":
            return
        if random.random() > self.typo_prob:
            return

        result = event.get_result()
        text_components = self._get_text_components(result)
        if not text_components:
            return

        random.shuffle(COMMON_TYPOS)
        for correct, wrong in COMMON_TYPOS:
            for index, text in enumerate(text_components):
                if correct in text:
                    result.chain[index].text = text.replace(correct, wrong, 1)
                    self._message_flags[event] = True
                    asyncio.create_task(self._send_correction(event, correct))
                    logger.info(f"[alive] 打错字：{correct} -> {wrong}")
                    return

    @filter.on_decorating_result()
    async def maybe_emoji_kaomoji(self, event: AstrMessageEvent):
        state = self._update_context(event)
        if event.get_platform_name() != "aiocqhttp":
            return

        result = event.get_result()
        text_components = self._get_text_components(result)
        if not text_components:
            return

        user_text = state.get("last_user_text", "")

        for index, text in enumerate(text_components):
            suffix = ""
            if self.kaomoji_enabled and random.random() < self.kaomoji_prob:
                suffix = " " + self._pick_kaomoji(text, user_text)
            elif self.emoji_enabled and random.random() < self.emoji_prob:
                suffix = self._pick_emoji(text, user_text)

            if suffix:
                result.chain[index].text = text + suffix
                return

    @filter.on_decorating_result()
    async def maybe_regret(self, event: AstrMessageEvent):
        state = self._update_context(event)
        if not self.regret_enabled or event.get_platform_name() != "aiocqhttp":
            return
        if self._message_flags.get(event):
            return

        result = event.get_result()
        text_components = self._get_text_components(result)
        if not text_components:
            return

        original = self._safe_text("".join(text_components))
        if not original:
            return

        if self.regret_mode == "smart":
            if not self._should_regret(original, state):
                return
        elif random.random() > self.regret_prob:
            return

        result.chain = []
        self._mark_bot_action(event, "regret")
        asyncio.create_task(self._apply_regret(event, original))

    @filter.on_decorating_result()
    async def maybe_quote(self, event: AstrMessageEvent):
        state = self._update_context(event)
        if not self.quote_enabled or event.get_platform_name() != "aiocqhttp":
            return
        if not self._should_quote(event, state):
            return

        result = event.get_result()
        text_components = self._get_text_components(result)
        if not text_components:
            return

        try:
            message_id = event.message_obj.message_id
        except AttributeError:
            return
        if not message_id:
            return

        for index, text in enumerate(text_components):
            if text:
                result.chain[index].text = f"[CQ:reply,id={message_id}]" + text
                self._mark_bot_action(event, "quote")
                logger.info(f"[alive] 引用回复：{message_id}")
                return

    @filter.on_decorating_result()
    async def maybe_poke(self, event: AstrMessageEvent):
        state = self._update_context(event)
        if not self.poke_enabled or event.get_platform_name() != "aiocqhttp":
            return
        if not self._should_poke(event, state):
            return
        self._mark_bot_action(event, "poke")
        asyncio.create_task(self._do_poke(event))

    @filter.on_decorating_result()
    async def humanize_delivery(self, event: AstrMessageEvent):
        """
        不再接管消息发送，直接交给 AstrBot / QQBot 原生发送逻辑。
        这样可以避免自定义停顿、分段与原始消息链路冲突。
        """
        return

    @filter.on_decorating_result()
    async def on_poke_received(self, event: AstrMessageEvent):
        if not self.poke_react:
            return

        try:
            raw_message = getattr(event.message_obj, "raw_message", None) or {}
            notice_type = raw_message.get("notice_type", "")
            sub_type = raw_message.get("sub_type", "")
            if notice_type == "notify" and sub_type == "poke":
                await asyncio.sleep(random.uniform(0.5, 2))
                await event.send(MessageChain([Plain(random.choice(POKE_REACTIONS))]))
                logger.info("[alive] 被戳反应已发送")

                if random.random() < 0.75:
                    await asyncio.sleep(random.uniform(0.6, 1.5))
                    role_reply = self._build_poke_role_reply(event)
                    await event.send(MessageChain([Plain(role_reply)]))
                    logger.info(f"[alive] 被戳角色逻辑反应已发送：{role_reply}")
        except Exception:
            pass
