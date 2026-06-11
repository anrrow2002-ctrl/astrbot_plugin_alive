import asyncio
import random
import time

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.event.filter import EventMessageType
from astrbot.api.star import Context, Star, register
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.message.components import Plain

try:
    from astrbot.api.provider import ProviderRequest
except Exception:  # 兼容旧版本
    ProviderRequest = object

try:
    from astrbot.core.agent.message import TextPart
except Exception:  # 兼容旧版本
    TextPart = None

# ----------------------------------------------------------------------------
# 反悔 / 撤回相关
# ----------------------------------------------------------------------------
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
HUMAN_REGRET_REPLIES = ["嗯…", "我改口了", "算了", "我刚想说…", "别介意", "没事"]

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

# ----------------------------------------------------------------------------
# 注入给 LLM 的「表达风格」指令（emoji / 颜文字交给模型自己看氛围决定）
# ----------------------------------------------------------------------------
EMOJI_INSTRUCTION = (
    "\n\n【表达风格】聊天时你可以像真人一样，根据当前对话的真实氛围和你自己的情绪，"
    "自然地点缀 emoji。规则：不是每句都加，也绝不硬凑；只有当某句话确实带着明确情绪"
    "（开心、无语、惊讶、撒娇、敷衍、心疼等），且加上去会更贴合语气时，才在那句话末尾"
    "放一个最贴切的 emoji。优先服从语境，宁可不加也不要乱加，更不要堆叠多个。"
)
KAOMOJI_INSTRUCTION = (
    "\n\n【颜文字】在语气合适、且情绪偏可爱/俏皮/委屈/惊讶的句子里，可以偶尔用一个颜文字"
    "（如 (≧▽≦)、(＞﹏＜)、(￣▽￣)、(；_；) 等）替代或代替 emoji 来表达。同样不要每句都用，"
    "一条消息里 emoji 和颜文字二选一即可，不要同时堆叠。"
)

POKE_TOOL_INSTRUCTION = (
    "\n\n【QQ 戳一戳动作】你可以像真人一样使用 QQ 戳一戳，但它只能作为“正文之外的小动作”，"
    "不能替代正常回复。判断适合撒娇、逗对方、轻轻哄人、催一下或表达亲近时，"
    "先写自然台词，再在正文最后单独写 <poke_user/> 作为动作标记。"
    "重要：严禁只输出 <poke_user/>，也不要只调用动作不说话；至少要有一句角色自然台词。"
    "不要写‘我戳了戳你’，不要解释标记，标记会被系统隐藏。"
    "严肃问题、用户正在求助、线下模式、代码/插件排错、长篇分析、对方明显不想被打扰时，不要使用。"
)

POKE_TOOL_RESULT_DEFERRED = (
    "【内部动作已登记：本轮回复发送时会执行一次 QQ 戳一戳。"
    "不要把这句话或‘我戳了戳你’当成正文发给用户；"
    "现在必须继续用角色口吻输出至少一句自然台词，不能只做动作。】"
)

POKE_TOOL_RESULT_DONE = (
    "【内部动作已完成：你已经用 QQ 戳一戳了对方。"
    "不要把这句话当成正文发给用户；现在继续输出至少一句自然台词。】"
)

POKE_INLINE_MARKERS = (
    "<poke_user/>",
    "<poke_user>",
    "[poke_user]",
    "【poke_user】",
)


@register("astrbot_plugin_alive", "张安若", "让机器人更活人", "0.6.1-poke-guard")
class HumanLike(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        cfg = config or {}

        # 反悔/撤回
        self.regret_enabled = bool(cfg.get("regret_enabled", True))
        self.regret_prob = float(cfg.get("regret_prob", 0.025))
        self.regret_mode = str(cfg.get("regret_mode", "smart"))

        # emoji / 颜文字：现在是「是否向 LLM 注入风格指令」的开关
        self.emoji_enabled = bool(cfg.get("emoji_enabled", True))
        self.kaomoji_enabled = bool(cfg.get("kaomoji_enabled", False))

        # 戳一戳
        self.poke_enabled = bool(cfg.get("poke_enabled", True))   # 主动戳人
        self.poke_prob = float(cfg.get("poke_prob", 0.03))
        self.poke_tool_enabled = bool(cfg.get("poke_tool_enabled", True))  # 给 AI 注册戳一戳工具
        self.poke_react = bool(cfg.get("poke_react", True))       # 被戳是否反应
        self.poke_react_use_llm = bool(cfg.get("poke_react_use_llm", True))  # 被戳反应是否走 AI（否则用预置文本）
        self.poke_back_prob = float(cfg.get("poke_back_prob", 0.35))  # 被戳后戳回去的概率
        # 被戳后先等一小会儿：如果用户马上又发文字，就把「戳」合并进下一轮 LLM 上下文，避免两轮回复。
        self.poke_merge_window = float(cfg.get("poke_merge_window", 2.2))
        # LLM 工具调用戳一戳时，默认先登记动作，在本轮回复发送前后再执行，减少“工具状态文字”混进正文。
        self.poke_tool_defer = bool(cfg.get("poke_tool_defer", True))
        # 防止“只戳一戳不说话”的空回复。默认启用：AI 只能用隐藏标记申请戳一戳，插件在有正文时才执行。
        self.poke_require_text = bool(cfg.get("poke_require_text", True))
        self.poke_marker_enabled = bool(cfg.get("poke_marker_enabled", True))

        # 引用回复
        self.quote_enabled = bool(cfg.get("quote_enabled", False))
        self.quote_prob = float(cfg.get("quote_prob", 0.12))

        self._chat_state = {}

    # ------------------------------------------------------------------ state
    def _get_state(self, event: AstrMessageEvent, user_id=None, group_id=None):
        platform = event.get_platform_name()
        group_id = group_id if group_id is not None else getattr(event.message_obj, "group_id", None)
        sender_id = user_id if user_id is not None else event.get_sender_id()
        convo_key = (
            platform,
            str(group_id) if group_id else "private",
            str(sender_id),
        )
        if convo_key not in self._chat_state:
            self._chat_state[convo_key] = {
                "turns": 0,
                "last_user_text": "",
                "last_user_ts": 0.0,
                "last_bot_ts": 0.0,
                "last_poke_ts": 0.0,
                "last_inbound_poke_ts": 0.0,
                "last_quote_ts": 0.0,
                "last_regret_ts": 0.0,
                "pending_inbound_poke": None,
                "pending_tool_poke": None,
                "_last_update_ts": 0.0,
            }
        return self._chat_state[convo_key]

    def _update_context(self, event: AstrMessageEvent):
        state = self._get_state(event)
        now = time.monotonic()
        # 同一条消息会先后经过多个 on_decorating_result 钩子，
        # 用一个短时间窗去重，避免 turns 被重复累加。
        if now - state.get("_last_update_ts", 0.0) > 0.3:
            state["turns"] += 1
            state["_last_update_ts"] = now
        user_text = getattr(event, "message_str", "") or ""
        state["last_user_text"] = user_text.strip()
        state["last_user_ts"] = now
        return state

    def _mark_bot_action(self, event: AstrMessageEvent, action: str = "bot"):
        state = self._get_state(event)
        now = time.monotonic()
        state["last_bot_ts"] = now
        if action != "bot":
            state[f"last_{action}_ts"] = now

    def _append_extra_user_context(self, req: "ProviderRequest", text: str) -> bool:
        """向当前 LLM 请求追加一段临时用户侧上下文；旧版本 AstrBot 则回退到 system_prompt。"""
        if not text:
            return False
        try:
            parts = getattr(req, "extra_user_content_parts", None)
            if parts is not None and TextPart is not None:
                part = TextPart(text=text)
                if hasattr(part, "mark_as_temp"):
                    part = part.mark_as_temp()
                parts.append(part)
                return True
        except Exception as e:
            logger.debug(f"[alive] 追加临时上下文失败，尝试回退 system_prompt: {e}")

        try:
            req.system_prompt = (getattr(req, "system_prompt", "") or "") + "\n\n" + text
            return True
        except Exception as e:
            logger.warning(f"[alive] 注入临时上下文失败: {e}")
            return False

    def _extract_poke_extra_text(self, raw: dict) -> str:
        """尽量从各 OneBot 实现的扩展字段里捞出 QQ 客户端显示的拍一拍/戳一戳文案。

        OneBot v11 标准戳一戳事件只保证 user_id / target_id / group_id 等字段，
        不保证携带“拍了拍你的脑袋”这种客户端渲染文案；这里兼容 NapCat、Lagrange
        或其他实现可能额外透传的字段。
        """
        if not isinstance(raw, dict):
            return ""

        candidate_keys = (
            "raw_message", "message", "msg", "content", "text",
            "title", "tips", "tip", "prompt", "action", "suffix",
            "poke_action", "poke_suffix", "raw_info", "info", "operator_display",
        )
        candidates: list[str] = []

        def collect(value, depth: int = 0):
            if value is None or depth > 2:
                return
            if isinstance(value, str):
                v = value.strip()
                if v:
                    candidates.append(v)
            elif isinstance(value, dict):
                for key in candidate_keys:
                    if key in value:
                        collect(value.get(key), depth + 1)
            elif isinstance(value, list):
                for item in value[:6]:
                    collect(item, depth + 1)

        for key in candidate_keys:
            if key in raw:
                collect(raw.get(key))

        # 优先选择看起来像 QQ 客户端提示的文案；否则返回较短的第一个扩展文本。
        for text in candidates:
            if any(token in text for token in ["戳", "拍", "摸", "揉", "碰", "敲", "rua", "贴"]):
                return text[:80]
        return candidates[0][:80] if candidates else ""

    def _build_poke_event_prompt(self, raw: dict) -> str:
        extra = self._extract_poke_extra_text(raw)
        if extra:
            detail = f"，QQ 客户端显示的动作文案大概是：{extra}"
        else:
            detail = ""
        return (
            f"[系统事件：对方刚才用 QQ 的「戳一戳/拍一拍」碰了你一下{detail}。"
            "这不是一条普通文字消息；请把它当成当前对话里的一个小动作，"
            "结合用户这轮话自然回应。不要解释系统事件，也不要说自己看不到事件。]"
        )

    def _consume_pending_inbound_poke_for_request(self, event: AstrMessageEvent, req: "ProviderRequest"):
        state = self._get_state(event)
        pending = state.get("pending_inbound_poke")
        if not pending:
            return
        now = time.monotonic()
        ts = float(pending.get("ts", 0.0) or 0.0)
        # 防止很久以前的戳一戳污染后面的正常对话。
        if now - ts > max(8.0, float(self.poke_merge_window) + 5.0):
            state["pending_inbound_poke"] = None
            return
        prompt = pending.get("prompt") or ""
        if self._append_extra_user_context(req, prompt):
            pending["merged"] = True
            state["pending_inbound_poke"] = None
            logger.info("[alive] 被戳事件已合并进下一条用户消息的 LLM 上下文")

    def _set_pending_tool_poke(self, event: AstrMessageEvent) -> str:
        state = self._get_state(event)
        token = f"{time.monotonic():.6f}-{random.random():.6f}"
        state["pending_tool_poke"] = {
            "ts": time.monotonic(),
            "token": token,
        }
        return token

    async def _fallback_flush_pending_tool_poke(self, event: AstrMessageEvent, token: str):
        """兜底：如果模型只调用工具但没有产生正文，不再单独发戳，避免“动作型空回复”。"""
        await asyncio.sleep(1.4)
        state = self._get_state(event)
        pending = state.get("pending_tool_poke")
        if not pending or pending.get("token") != token:
            return
        state["pending_tool_poke"] = None
        logger.info("[alive] LLM 只调用了 poke_user 但没有正文，已取消纯戳一戳，避免空回复")

    def _consume_pending_tool_poke(self, event: AstrMessageEvent) -> bool:
        state = self._get_state(event)
        pending = state.get("pending_tool_poke")
        if not pending:
            return False
        state["pending_tool_poke"] = None
        ts = float(pending.get("ts", 0.0) or 0.0)
        return time.monotonic() - ts <= 30.0

    def _strip_tool_artifacts_from_result(self, result):
        """兜底清理模型把工具状态原样吐到正文里的情况。"""
        if not result or not getattr(result, "chain", None):
            return
        cleaned = []
        artifacts = (
            "内部动作已登记", "内部动作已完成", "你戳了戳对方",
            "戳一戳没发出去", "戳一戳失败", "poke_user",
        )
        for comp in result.chain:
            text = getattr(comp, "text", None)
            if text is None:
                cleaned.append(comp)
                continue
            t = text.strip()
            if t and any(a in t for a in artifacts) and len(t) <= 120:
                continue
            # 清理正文里夹带的一小段工具状态，但保留其他自然语言。
            for a in artifacts:
                t = t.replace(a, "")
            if t:
                comp.text = t.strip(" 　，,。；;（）()【】[]")
                if comp.text:
                    cleaned.append(comp)
        result.chain = cleaned

    def _strip_inline_poke_markers_from_result(self, result) -> bool:
        """把模型输出的 <poke_user/> 隐藏标记从正文里删掉，并返回是否出现过标记。"""
        if not result or not getattr(result, "chain", None):
            return False
        has_marker = False
        cleaned = []
        for comp in result.chain:
            text = getattr(comp, "text", None)
            if text is None:
                cleaned.append(comp)
                continue
            t = text
            for marker in POKE_INLINE_MARKERS:
                if marker in t:
                    has_marker = True
                    t = t.replace(marker, "")
            t = t.strip()
            if t:
                comp.text = t
                cleaned.append(comp)
        result.chain = cleaned
        return has_marker

    def _result_has_visible_text(self, result) -> bool:
        """判断清理工具痕迹后，最终是否还有用户能看到的自然文本。"""
        if not result or not getattr(result, "chain", None):
            return False
        for comp in result.chain:
            text = getattr(comp, "text", None)
            if isinstance(text, str) and text.strip():
                return True
        return False

    # --------------------------------------------------------------- helpers
    def _is_serious_or_offline_context(self, text: str) -> bool:
        """这些场景不适合用戳一戳：线下模式、技术排错、长分析、文档/法务/论文等。"""
        t = (text or "").lower()
        if not t:
            return False
        hard_words = (
            "线下模式", "现实模式", "offline", "严肃", "认真点", "别闹", "不要戳", "别戳",
            "代码", "bug", "报错", "插件", "配置", "日志", "接口", "token", "api",
            "论文", "文献", "理论", "模型", "框架", "数据", "问卷", "量表",
            "合同", "协议", "法务", "律师", "起草", "修改意见",
        )
        if any(w in t for w in hard_words):
            return True
        # 超长用户消息多数是求助/分析，不适合用纯小动作打断。
        return len(t) > 120

    def _contains_question_like(self, text: str) -> bool:
        if "?" in text or "？" in text:
            return True
        return any(
            token in text
            for token in [
                "吗", "呢", "怎么", "为什么", "怎么了", "谁", "哪",
                "多少", "有没有", "能不能", "要不要", "是不是",
            ]
        )

    def _is_command_like(self, text: str) -> bool:
        stripped = text.strip()
        return stripped.startswith("/") or stripped.startswith("#")

    def _get_text_components(self, result) -> list[str]:
        if not result or not getattr(result, "chain", None):
            return []
        return [c.text for c in result.chain if getattr(c, "text", None)]

    def _safe_text(self, text: str) -> str:
        return text.strip()

    def _decorate_human_reply(self, text: str) -> str:
        if not text:
            return text
        if random.random() < 0.45:
            return f"{random.choice(HUMAN_FILLS)}，{text}"
        return text

    def _get_real_message_id(self, event: AstrMessageEvent):
        """取 OneBot 协议层真实的数字 message_id，过滤掉 astrbot 合并出的虚拟 id。"""
        raw = getattr(event.message_obj, "raw_message", None)
        mid = None
        if isinstance(raw, dict):
            mid = raw.get("message_id")
        if mid is None:
            mid = getattr(event.message_obj, "message_id", None)
        if mid is None:
            return None
        if isinstance(mid, str):
            # combined-xxx 这种是合并消息的虚拟 id，引用无效
            if not mid.lstrip("-").isdigit():
                return None
            try:
                mid = int(mid)
            except ValueError:
                return None
        return mid

    # ----------------------------------------------------------- regret 判定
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
        if 2 <= len(user_text) < 12:
            chance *= 0.85

        return random.random() < chance

    def _should_poke(self, event: AstrMessageEvent, state: dict) -> bool:
        user_text = state.get("last_user_text", "")
        now = time.monotonic()
        if not user_text or self._is_command_like(user_text):
            return False
        if state.get("turns", 0) < 2:
            return False
        if state.get("pending_tool_poke"):
            return False
        if state.get("last_poke_ts") and now - float(state["last_poke_ts"]) < 35:
            return False
        if state.get("last_bot_ts") and now - float(state["last_bot_ts"]) < 8:
            return False
        # 注意：这里运行在 on_decorating_result 阶段，_update_context 刚把 last_user_ts 刷成当前时间。
        # 因此不能再用 now - last_user_ts 判断“用户刚发完多久”，否则主动戳一戳会永远被挡掉。
        if self._is_serious_or_offline_context(user_text):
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
        if not (self._contains_question_like(user_text) or any(
            token in user_text for token in ["你", "我", "这个", "那个", "这", "那", "怎么", "为什么", "是不是", "可以吗", "要不要"]
        )):
            return False
        return random.random() < self.quote_prob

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

    # ----------------------------------------------------- 低层发送 / 戳一戳
    def _get_group_id(self, event: AstrMessageEvent):
        """兼容不同 aiocqhttp/OneBot 实现的群号字段。"""
        group_id = getattr(event.message_obj, "group_id", None)
        if group_id:
            return group_id
        raw = getattr(event.message_obj, "raw_message", None)
        if isinstance(raw, dict):
            return raw.get("group_id")
        return None

    async def _send_text(self, client, group_id, user_id, text: str):
        if group_id:
            return await client.api.call_action("send_group_msg", group_id=int(group_id), message=text)
        return await client.api.call_action("send_private_msg", user_id=int(user_id), message=text)

    def _onebot_action_ok(self, ret) -> bool:
        """
        AstrBot 的 call_action 会把请求交给 OneBot 协议端。
        有些协议端失败时不抛异常，而是返回 {status: failed, retcode: 非0}。
        所以不能只看“没报错”，必须检查返回值。
        """
        if ret is None:
            # NapCat 的 send_poke 文档写响应数据为空；None 通常可视为成功。
            return True
        if not isinstance(ret, dict):
            return True

        status = str(ret.get("status", "")).lower()
        retcode = ret.get("retcode", ret.get("code", None))

        if status in {"failed", "fail", "error"}:
            return False
        if retcode is not None:
            try:
                if int(retcode) != 0:
                    return False
            except Exception:
                pass
        return True

    def _poke_action_candidates(self, group_id, user_id):
        """
        不同 OneBot 协议端的戳一戳 API 名不同：
        - Lagrange 常见：group_poke / friend_poke
        - NapCat 扩展：send_poke，可带 group_id；不带 group_id 走 friend_poke
        这里优先用更明确的 group_poke/friend_poke，再回退 send_poke。
        """
        uid = int(user_id)
        if group_id:
            gid = int(group_id)
            return (
                ("group_poke", {"group_id": gid, "user_id": uid}),
                ("send_poke", {"group_id": gid, "user_id": uid}),
                ("send_group_poke", {"group_id": gid, "user_id": uid}),
            )
        return (
            ("friend_poke", {"user_id": uid}),
            ("send_poke", {"user_id": uid}),
            ("send_friend_poke", {"user_id": uid}),
        )

    async def _send_poke(self, client, group_id, user_id):
        """主动戳一戳，兼容 NapCat / Lagrange，并校验 OneBot 返回值。"""
        last_errors = []
        for action, kw in self._poke_action_candidates(group_id, user_id):
            try:
                ret = await client.api.call_action(action, **kw)
                logger.info(f"[alive] 尝试戳一戳 action={action}, params={kw}, ret={ret}")
                if self._onebot_action_ok(ret):
                    logger.info(f"[alive] 戳一戳成功 action={action}")
                    return True
                last_errors.append(f"{action} 返回失败: {ret}")
            except Exception as e:
                last_errors.append(f"{action} 异常: {repr(e)}")
                logger.debug(f"[alive] 戳一戳 action={action} 失败: {e}")
                continue

        logger.warning("[alive] 主动戳一戳失败，所有候选 action 都不可用或返回失败：" + " | ".join(last_errors))
        return False

    # ------------------------------------------------------------- regret 流程
    async def _apply_regret(self, event: AstrMessageEvent, original_text: str):
        try:
            from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
                AiocqhttpMessageEvent,
            )
            if not isinstance(event, AiocqhttpMessageEvent):
                return

            client = event.bot
            group_id = getattr(event.message_obj, "group_id", None)
            user_id = event.get_sender_id()
            ret = await self._send_text(client, group_id, user_id, original_text)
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
                await event.send(MessageChain([Plain(self._decorate_human_reply(random.choice(HUMAN_REGRET_REPLIES)))]))
            elif behavior == "typo_admit":
                await event.send(MessageChain([Plain(self._decorate_human_reply(random.choice(TYPO_ADMIT)))]))
                await asyncio.sleep(random.uniform(1, 2.5))
                await event.send(MessageChain([Plain(self._decorate_human_reply(original_text))]))
            elif behavior == "emoji":
                await event.send(MessageChain([Plain(random.choice(REGRET_EMOJIS))]))
            elif behavior == "redo_short":
                short = original_text[: max(len(original_text) // 3, 5)]
                await event.send(MessageChain([Plain(self._decorate_human_reply(short + "..."))]))
        except Exception as e:
            logger.warning(f"[alive] 撤回流程失败: {e}")

    async def _do_poke(self, event: AstrMessageEvent, min_delay: float = 1.0, max_delay: float = 3.0):
        await asyncio.sleep(random.uniform(min_delay, max_delay))
        try:
            group_id = self._get_group_id(event)
            user_id = event.get_sender_id()
            ok = await self._send_poke(event.bot, group_id, user_id)
            if ok:
                logger.info("[alive] 主动戳一戳已发送")
            else:
                logger.warning("[alive] 主动戳一戳失败：所有 action 都不被支持")
        except Exception as e:
            logger.warning(f"[alive] 主动戳一戳失败: {e}")

    @filter.command("poke_test")
    async def cmd_poke_test(self, event: AstrMessageEvent):
        """手动测试当前协议端到底支持哪一个戳一戳 action。"""
        if event.get_platform_name() != "aiocqhttp":
            yield event.plain_result("当前平台不是 aiocqhttp，不能测试 QQ 戳一戳。")
            return

        group_id = self._get_group_id(event)
        user_id = event.get_sender_id()
        lines = [f"开始测试戳一戳：group_id={group_id or 'private'}, user_id={user_id}"]

        for action, kw in self._poke_action_candidates(group_id, user_id):
            try:
                ret = await event.bot.api.call_action(action, **kw)
                ok = self._onebot_action_ok(ret)
                lines.append(f"{'✅' if ok else '❌'} {action} params={kw} ret={ret}")
                if ok:
                    lines.append(f"可用 action：{action}")
                    break
            except Exception as e:
                lines.append(f"❌ {action} params={kw} error={repr(e)}")
        else:
            lines.append("没有测试出可用 action。请看 AstrBot/NapCat/Lagrange 控制台日志里的详细错误。")

        yield event.plain_result("\n".join(lines))

    # ================================ LLM 注入 ================================
    @filter.on_llm_request()
    async def inject_emoji_instruction(self, event: AstrMessageEvent, req: "ProviderRequest"):
        """注入稳定风格指令，并把短时间内的戳一戳事件合并到当前 LLM 请求。"""
        try:
            extra = ""
            if self.emoji_enabled:
                extra += EMOJI_INSTRUCTION
            if self.kaomoji_enabled:
                extra += KAOMOJI_INSTRUCTION
            if self.poke_tool_enabled:
                extra += POKE_TOOL_INSTRUCTION
            if extra:
                req.system_prompt = (getattr(req, "system_prompt", "") or "") + extra
            self._consume_pending_inbound_poke_for_request(event, req)
        except Exception as e:
            logger.warning(f"[alive] 注入表达风格 / 戳一戳上下文失败: {e}")

    # ============================ on_decorating_result ========================
    @filter.on_decorating_result()
    async def flush_inline_poke_marker(self, event: AstrMessageEvent):
        """AI 用 <poke_user/> 申请戳一戳：只有有正文时才执行，避免“只戳不说”的空回复。"""
        if not self.poke_marker_enabled or event.get_platform_name() != "aiocqhttp":
            return

        result = event.get_result()
        if not result or not getattr(result, "chain", None):
            return

        has_marker = self._strip_inline_poke_markers_from_result(result)
        if not has_marker:
            return

        # 严肃/线下/技术场景即便模型写了标记，也直接吞掉，不执行。
        state = self._get_state(event)
        user_text = (getattr(event, "message_str", "") or "").strip() or state.get("last_user_text", "")
        if self._is_serious_or_offline_context(user_text):
            logger.info("[alive] 当前场景不适合戳一戳，已忽略 <poke_user/>")
            return

        if not self._result_has_visible_text(result):
            # 极端情况：模型只输出了 <poke_user/>。补一个很短的安全文本，避免用户端空回。
            result.chain = [Plain(self._build_poke_role_reply(event))]
            logger.info("[alive] 检测到纯 <poke_user/>，已补短文本避免空回复")

        self._mark_bot_action(event, "poke")
        asyncio.create_task(self._do_poke(event, 0.15, 0.7))
        logger.info("[alive] <poke_user/> 标记已转换为真实戳一戳")

    @filter.on_decorating_result()
    async def maybe_regret(self, event: AstrMessageEvent):
        state = self._update_context(event)
        if not self.regret_enabled or event.get_platform_name() != "aiocqhttp":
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
        if not result or not getattr(result, "chain", None):
            return

        message_id = self._get_real_message_id(event)
        if message_id is None:
            logger.debug("[alive] 无有效 message_id，跳过引用")
            return

        try:
            from astrbot.core.message.components import Reply
            # 已经有引用就不重复插
            if isinstance(result.chain[0], Reply):
                return
            result.chain.insert(0, Reply(id=message_id))
            self._mark_bot_action(event, "quote")
            logger.info(f"[alive] 引用回复：{message_id}")
        except Exception as e:
            logger.warning(f"[alive] 引用回复失败: {e}")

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
    async def flush_pending_tool_poke(self, event: AstrMessageEvent):
        if event.get_platform_name() != "aiocqhttp":
            return
        if not self._consume_pending_tool_poke(event):
            return
        result = event.get_result()
        self._strip_tool_artifacts_from_result(result)
        if self.poke_require_text and not self._result_has_visible_text(result):
            logger.info("[alive] poke_user 工具调用没有正文，已取消执行戳一戳，避免空回复")
            return
        self._mark_bot_action(event, "poke")
        asyncio.create_task(self._do_poke(event, 0.15, 0.7))
        logger.info("[alive] LLM 工具戳一戳已并入本轮回复流程")


    # ============================ AI 主动戳一戳工具 ============================
    # 0.6.1 起默认不再注册为 LLM Tool，避免模型“只调用工具不输出正文”造成空回复。
    # 如果你一定要恢复工具调用，把下一行注释改回 @filter.llm_tool(name="poke_user")。
    async def poke_user(self, event: AstrMessageEvent):
        '''真实执行 QQ 戳一戳当前对话的对方。适合在撒娇、逗人、催一下、表达亲近或轻轻打断时主动调用。
        这是动作，不是文字；调用后不要把工具返回值复述给用户。
        '''
        if not self.poke_tool_enabled:
            return "(戳一戳功能已关闭)"
        if event.get_platform_name() != "aiocqhttp":
            return "(当前平台不支持戳一戳)"
        try:
            if self.poke_tool_defer:
                token = self._set_pending_tool_poke(event)
                asyncio.create_task(self._fallback_flush_pending_tool_poke(event, token))
                return POKE_TOOL_RESULT_DEFERRED

            group_id = getattr(event.message_obj, "group_id", None)
            user_id = event.get_sender_id()
            ok = await self._send_poke(event.bot, group_id, user_id)
            if ok:
                self._mark_bot_action(event, "poke")
            return POKE_TOOL_RESULT_DONE if ok else "(戳一戳没发出去)"
        except Exception as e:
            from astrbot.api import logger as _lg
            _lg.warning(f"[alive] llm_tool poke failed: {e}")
            return "(戳一戳失败了)"

    # ============================ 被戳一戳事件监听 ============================
    @filter.event_message_type(EventMessageType.ALL)
    async def on_poke_received(self, event: AstrMessageEvent):
        if not self.poke_react or event.get_platform_name() != "aiocqhttp":
            return

        raw = getattr(event.message_obj, "raw_message", None)
        if not isinstance(raw, dict):
            return
        if raw.get("post_type") != "notice":
            return
        if not (raw.get("notice_type") == "notify" and raw.get("sub_type") == "poke"):
            return

        self_id = raw.get("self_id")
        target_id = raw.get("target_id")
        # 只有被戳的是 bot 自己时才反应（否则群里别人互戳也会乱回）
        if self_id is None or str(target_id) != str(self_id):
            return

        group_id = raw.get("group_id")
        poker_id = raw.get("user_id") or event.get_sender_id()  # 戳 bot 的人
        client = event.bot
        state = self._get_state(event, user_id=poker_id, group_id=group_id)

        # 先把「被戳」登记为一个可合并的小动作。
        # 如果用户戳完马上补一句话，on_llm_request 会把这个系统事件塞进那一轮请求里，
        # 这样 AI 看到的是“戳 + 文字”同一轮互动，而不是先单独回一次戳、再回一次文字。
        token = f"{time.monotonic():.6f}-{random.random():.6f}"
        state["pending_inbound_poke"] = {
            "ts": time.monotonic(),
            "token": token,
            "prompt": self._build_poke_event_prompt(raw),
            "merged": False,
        }
        state["last_inbound_poke_ts"] = time.monotonic()

        merge_window = max(0.0, float(self.poke_merge_window))
        if merge_window > 0:
            await asyncio.sleep(merge_window)
            pending = state.get("pending_inbound_poke")
            if not pending or pending.get("token") != token:
                logger.info("[alive] 被戳事件已被下一条消息消费，跳过单独回应")
                return
            if pending.get("merged"):
                state["pending_inbound_poke"] = None
                logger.info("[alive] 被戳事件已合并，跳过单独回应")
                return
            # 超过等待窗口仍没有用户补充文字，才按“单独戳了 bot”处理。
            state["pending_inbound_poke"] = None

        # 1) 小概率先戳回去（纯动作，与下面 AI 说话互不影响）
        try:
            if random.random() < self.poke_back_prob:
                await asyncio.sleep(random.uniform(0.4, 1.0))
                await self._send_poke(client, group_id, poker_id)
                logger.info("[alive] 已戳回去")
        except Exception as e:
            logger.warning(f"[alive] 戳回去失败: {e}")

        # 2) 把「被戳」作为一条事件交给 AI，结合当前会话上下文自然回应（并记入历史）
        if self.poke_react_use_llm:
            try:
                provider = self.context.get_using_provider(umo=event.unified_msg_origin)
            except Exception:
                provider = None
            if provider is not None:
                try:
                    uid = event.unified_msg_origin
                    cid = await self.context.conversation_manager.get_curr_conversation_id(uid)
                    conversation = (
                        await self.context.conversation_manager.get_conversation(uid, cid)
                        if cid else None
                    )
                    await asyncio.sleep(random.uniform(0.4, 1.2))
                    yield event.request_llm(
                        prompt=self._build_poke_event_prompt(raw),
                        conversation=conversation,
                    )
                    logger.info("[alive] 被戳 → 已交给 LLM 生成反应")
                    return
                except Exception as e:
                    logger.warning(f"[alive] 被戳 LLM 反应失败，回退预置文本: {e}")

        # 3) 回退：没配 provider / 关闭了 LLM / 出错 → 预置文本
        try:
            await asyncio.sleep(random.uniform(0.5, 2))
            await self._send_text(client, group_id, poker_id, random.choice(POKE_REACTIONS))
            logger.info("[alive] 被戳反应已发送（预置文本）")
            if random.random() < 0.6:
                await asyncio.sleep(random.uniform(0.6, 1.5))
                await self._send_text(client, group_id, poker_id, self._build_poke_role_reply(event))
        except Exception as e:
            logger.warning(f"[alive] 被戳反应失败: {e}")