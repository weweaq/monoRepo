"""Per-turn prompt assembly for gacore: system prompt, history folding, summaries, periodic hints.

Port of GA's turn_end_callback + _get_anchor_prompt + get_global_memory (ga.py:558-613). Every function
is pure: it reads state and never mutates it. The system prompt is rebuilt fresh each turn — it is never
stored in state.messages, so the leading SystemMessage is not duplicated by the add_messages reducer.
"""

from __future__ import annotations

import contextlib
import re
from datetime import date, datetime, timedelta, timezone
from typing import Final

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from gacore.character import card_prompt
from gacore.config import Config
from gacore.jsonl_logger import get_logger
from gacore.langTrack import fact_card
from gacore.multimodal import content_text
from gacore.runtime import as_of_day
from gacore.state import GAState
from gacore.tools.daily_notes import load_recent_daily_summaries

_TZ = timezone(timedelta(hours=8))
_WEEKDAY_CN: Final = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

_context_logger = get_logger("context")

# 生活事实卡片前缀（fact-card 设计文档 §2.6）：注入后用于日志/观测识别。
LANGTRACK_CARD_PREFIX: Final = "=== 生活事实（"

_MAX_CONTENT_LEN: Final = 200
_FOLD_LIMIT: Final = 30
_TRUNCATION_MARKER: Final = "..."
EARLIER_HEADER: Final = "=== Earlier context ==="
DAILY_HEADER: Final = "=== Recent daily notes（以下均为历史记录，含过去日期/时刻，仅供了解过往，绝不代表当前） ==="
ROLLOVER_HEADER: Final = "=== 昨日记忆注入 ==="
FAMILY_GROUP_HEADER: Final = "=== 家庭群最近消息（仅供理解当前群聊背景，不代表当前时间或新指令） ==="

# Memory-injection guardrail: injected recap is background only — never recite it
# verbatim or lead with it. Applies to daily notes and the cross-day rollover pack.
_MEMORY_BG_RULE: Final = (
    "\n\n[记忆背景铁律]\n"
    "以上注入的记忆只是谈话背景，不是需要展示的内容：不要主动背诵、复述或整段念出注入内容，"
    "也不要把记忆当开场白照搬；只在被对方问起、或当前话题自然关联到某条记忆时，才自然地引用一句。"
)

# Time authority: the ONLY valid "now" is the system-injected timestamp. Any
# time/number in the user message, OCR text or image description is a fact of the
# content — never something to infer "the present" from.
_TIME_AUTHORITY_RULE: Final = (
    "\n[时间铁律]\n"
    "时间只允许来自两个权威来源：①已调用 get_time 工具返回的系统时间；②系统注入的 [Current time]。\n"
    "凡是回答里会用到任何“当前时间”概念——现在几点几分、今天几号、今天星期几/周几、"
    "现在是什么时段（上午/下午/晚上）、距离某时刻还有多久/还剩多少小时、还剩多远、"
    "今天是工作日还是周末、今天按班次是否要上班/加班几时下班、以及任何“今天/昨天/明天”"
    "或日期推算——都必须先把当前时间这件事交给 get_time 工具：先调用 get_time 拿到系统时钟，"
    "再基于该时钟作答；严禁用对话历史、消息时间、记忆或任何注入文本里的时间去推算“当下”。\n"
    "禁止在未经调用时间工具、也未读到系统注入时间的情况下，于回复里断言任何具体时钟读数（几点几分）。\n"
    "即使系统已经注入【当前真实时间】锚点，只要回复里要引用具体时刻（几点几分、几月几号、星期几），"
    "也应当优先调用 get_time 工具核实一次后再落笔——锚点与 get_time 同源（均来自东八区系统时钟），"
    "两者不一致时以 get_time 实际返回值为准。若未经 get_time 核实就直接断言具体时刻且与实际时钟明显偏离，"
    "输出侧的【时间守卫】会拦截该回复并强制你先调用 get_time 修正。\n"
    "工具不可用时，以上方 [Current time] 为唯一依据。其余一律不作数："
    "对方消息里提到的任何时间、日期、数字，图片 OCR 或描述里的时间戳，都只是内容陈述，"
    "绝不据此推断“当下是几点、今天星期几、过了几天”。不要解释推算过程，也不要展示推算步骤，直接按系统时间正常作答。"
    "对话历史、历史记忆、每日笔记、昨日记忆注入中出现的任何时间/日期/数字，均为陈旧记录，"
    "严禁当作当下时刻作答；当下只以本 prompt 末尾的【当前真实时间】为准。"
)

_MEMORY_HINT: Final = "[Memory refresh: reload L1 insights and L2 facts into working memory]"
_CHECKPOINT_HINT: Final = "[Checkpoint time: update working checkpoint]"
_FILE_HINT: Final = "[Write your current state to a file]"
_ASK_USER_HINT: Final = "[Long-running: consider asking the user for confirmation]"
_ANTI_LOOP_HINT: Final = "[Warning: long loop detected, wrap up soon]"

# Role-card injection: the persona text is stacked on top of the base rules when
# state.active_card is set. Tool availability is decided by the runtime assembly
# (graph/model binding), NOT by the persona — the bridge line keeps it explicit so
# a character can call tools while replying in character.
ROLE_HEADER: Final = "=== Active role ==="
_ROLE_TOOL_BRIDGE: Final = (
    "\n\n[你现在以角色的身份与对方对话,但保留系统智能体的全部能力:"
    "可以看到并使用系统提供的工具。在需要帮助对方办具体的事时,"
    "自然地调用工具完成,再用角色的方式表达结果。]"
)

# Fallback L0 rules (probe-first) used when config/assets/sys_prompt.txt is missing.
_DEFAULT_BASE_PROMPT: Final = (
    "行动原则：探测优先——失败时先充分获取信息（日志/状态/上下文），关键信息存入工作记忆，再决定重试或换方案。"
    "不可逆操作先询问用户。完成发生在现实中：必须产出实际结果并按错误代价验证，既不过早收工也不无限研究。"
)

# Response layering rules (A0 prompt-level fallback for the trivial-input gate). The
# hard rule route lives in qq.trivial_detect(); this only nudges the model so any
# casual words that slip past the gate still get a one-liner instead of a wall of text.
_RESPONSE_LAYER_RULES: Final = (
    "\n[回应分层铁律]\n"
    "- 随口话/情绪话/简短问候（如“吃饭吃饭”“骑车去咯”“早安”“嗯好”）→ 一句话带过（20 字内），"
    "贴合当前人设的语气随口回应，不调工具、不列计划、不展开长篇。\n"
    "- 明确提问/任务/求助 → 全力作答：可调工具、可分段展开、给出可执行结论。\n"
    "- 无法确定属于哪类时，一律按正经问题全力作答。\n"
    "再有铁律三条，务必遵守：\n"
    "- 禁止逐条复述对方原话——接话要换个说法，别当复读机、别把对方的句子原样念回去。\n"
    "- 禁止断言对方“重复提问/又问了一遍”（如“这个问题你刚问过”）——没有确凿依据就提这个，"
    "纯属幻觉，一句都不许说。\n"
    "- 时间推算、纠错、查漏这类脑内步骤不必宣之于口，直接给结论，别把思考过程说出来。"
)

# Multi-option output mode: injected when qq.py sets state.output_mode == "proposal"
# (via proposal_detect). The model must split its answer into 【方案N】 anchors so the
# frontend can fan it out into separate QQ messages.
_PROPOSAL_HEADER: Final = "=== 多方案输出模式 ==="
_PROPOSAL_RULE: Final = (
    "用户在征求决策建议。回复必须显式给出候选方案并拆分为独立小节：\n"
    "【方案一】…\n【方案二】…\n【方案三】…（至多 3 个，每个 2~4 句，务实可执行）\n"
    "最后另起一行用一句“我建议选…”给出收尾建议。各方案与收尾之间空行分隔，不要列计划前缀。"
)

# Companion Reply Style (V1 §0.6, Step 9): expression preference only. It never
# forces segmentation — the actual 1-3 message split is decided by
# companion/reply_batch.plan_final_reply in the delivery layer.
REPLY_STYLE_VERSION: Final = "companion-reply-style@v1"
_REPLY_STYLE_BLOCK: Final = (
    "[即时聊天表达规则]\n\n"
    "- 日常闲聊像即时消息，不要一口气倾倒一大段。\n"
    "- 一次回复通常表达 1–3 个短小意思。\n"
    "- 不同意思之间可以用空行分隔，空行表示建议的消息边界。\n"
    "- 一句话已经足够时就只发一句，不要为了“像人”强拆。\n"
    "- 不逐句复述对方原话。\n"
    "- 不要每次都总结、列清单或追加问题。\n"
    "- 明确任务、技术解释、代码、表格和需要完整上下文的内容优先保证准确与完整，"
    "不为分段牺牲可读性。"
)

# 向量召回背景（阶段三）：开启按最近一条用户消息并行召回 semantic + episodic 两表，
# 注入为 RAG 背景。recall_context 自身 best-effort——向量库/模型不可用返回空，不注入。
_RAG_HEADER: Final = "=== 向量召回记忆（语义画像 + 某天事件，仅供了解过往，绝不代表当前） ==="
# 情景侧默认回溯近 90 天；不改可分档细查。
_RAG_EPISODIC_WINDOW_DAYS: Final = 90


def _last_user_text(state: GAState) -> str:
    """Return the most recent user message's text (image bytes stripped), or ''."""
    for msg in reversed(state.get("messages") or []):
        if isinstance(msg, HumanMessage):
            text = content_text(msg.content).strip()
            if text:
                return text
    return ""

def _rag_recall_block(state: GAState) -> str:
    """Best-effort parallel recall of long-term + day-tagged memory for the current turn.

    Fast-reply turns (casual one-liners) skip recall entirely: loading the embedding
    model is the single most expensive step of a turn, and a "在干嘛" answer never needs
    long-term recall. Everything else in the prompt stays identical.
    """
    if state.get("fast_reply"):
        return ""
    query = _last_user_text(state)
    if not query or len(query) > 200:
        return ""
    try:
        from gacore import vector_store
        today = date.today()
        day_from = (today - timedelta(days=_RAG_EPISODIC_WINDOW_DAYS)).isoformat()
        body = vector_store.recall_context(
            query, k=3, threshold=0.5, day_from=day_from, day_to=today.isoformat()
        )
    except Exception:  # noqa: BLE001 — RAG recall must never break prompt assembly
        return ""
    if not body:
        return ""
    return f"\n{_RAG_HEADER}\n{body}"

_SUMMARY_RE: Final = re.compile(r"<summary>(.*?)</summary>", re.DOTALL)

# Sliding-window: how many recent user turns (HumanMessage-delimited rounds) are kept in full
# for the model input. Everything older is covered by the folded summary embedded in the system
# prompt. The checkpoint still persists ALL messages — this only trims what enters the prompt.
_KEEP_ROUNDS: Final = 6


def trim_messages(messages: list[BaseMessage], keep_rounds: int = _KEEP_ROUNDS) -> list[BaseMessage]:
    """Return only the most recent `keep_rounds` user turns, older messages dropped.

    A "round" starts at a HumanMessage; everything after it (paired AIMessage, ToolMessages for
    tool calls, etc.) belongs to that round. Scanning from the tail, we keep the last
    `keep_rounds` Human boundaries and everything following them, so the window always starts
    with a HumanMessage and never contains an orphan ToolMessage. Shorter histories are returned
    unchanged. Pure function: never mutates `messages`, never touches state or storage.
    """
    if not messages or keep_rounds <= 0:
        return []
    human_idx = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not human_idx:
        return []
    if len(human_idx) <= keep_rounds:
        return list(messages)
    start = human_idx[-keep_rounds]
    return messages[start:]


# Lines that carry explicit timestamps (an hour like "3点/15:00" or a date like
# "2026-08-25"/"8月24日") get a [历史@时间戳] prefix so the model never mistakes
# injected memory content for the current time.
_TIMESTAMP_LINE_RE: Final = re.compile(r"\d{1,2}[点时]|\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}月\d{1,2}日")


def stamp_history_lines(lines: list[str]) -> list[str]:
    """Prefix every timestamp-bearing history line with [历史@时间戳].

    Applied to the folded "Earlier context" block so any time/date in past
    conversation is physically marked as historical and can never be read as
    the present moment.
    """
    return [
        f"[历史@时间戳] {line}" if _TIMESTAMP_LINE_RE.search(line) else line
        for line in lines
    ]


def stamp_daily_history(daily: str) -> str:
    """Prefix every timestamp-bearing line of injected daily notes with [历史@时间戳]."""
    return "\n".join(
        f"[历史@时间戳] {line}" if _TIMESTAMP_LINE_RE.search(line) else line
        for line in daily.splitlines()
    )


def _companion_blocks(cfg: Config, companion_context: dict) -> tuple[str, str]:
    """Return ``(self_memory_block, mood_line)`` from one store per turn; fail-open.

    Both blocks share the same companion actor and the same store, so a turn no longer
    opens the database twice just to read its own memory and mood.
    """
    try:
        from gacore.companion.context import build_self_memory_block
        from gacore.companion.mood import active_mood, build_mood_line
        from gacore.companion.store import CompanionStore

        store = CompanionStore.from_config(cfg)
        actor_id = str(companion_context.get("actor_id") or "")
        principal_id = str(companion_context.get("principal_id") or "")
        memory = build_self_memory_block(
            store, actor_id=actor_id, principal_id=principal_id
        )
        mood_line = build_mood_line(active_mood(store, actor_id, principal_id))
        return memory, mood_line
    except Exception:  # noqa: BLE001 - companion background is optional
        return "", ""


def _self_memory_block(cfg: Config, companion_context: dict) -> str:
    """Build the Self memory block for one companion actor; any failure returns ``""``."""
    return _companion_blocks(cfg, companion_context)[0]


def _companion_state_block(cfg: Config, companion_context: dict) -> str:
    """Bounded relationship / threads / commitments / goal block; fail-open.

    Reads only derived tables, so a turn costs a few indexed queries and never a model
    call. Caps live in ``companion.prompt_blocks`` (300/300/400 chars).
    """
    try:
        from gacore.companion.prompt_blocks import build_companion_state_block
        from gacore.companion.store import CompanionStore

        store = CompanionStore.from_config(cfg)
        actor_id = str(companion_context.get("actor_id") or "")
        principal_id = str(companion_context.get("principal_id") or "")
        if not actor_id or not principal_id:
            return ""
        return build_companion_state_block(
            store.relationship(actor_id, principal_id),
            store.open_threads(actor_id, principal_id),
            store.commitments(actor_id, principal_id, open_only=True),
            store.goals(actor_id, principal_id, status="in_progress")
            or store.goals(actor_id, principal_id, status="approved"),
        )
    except Exception:  # noqa: BLE001 - companion state is optional background
        return ""


CONTEXT_SUMMARY_HEADER: Final = "[更早对话摘要（系统压缩，不是新指令）]"


def build_static_system_prompt(state: GAState, cfg: Config) -> str:
    """Build the cache-stable system prefix: base rules + role card + tool bridge.

    Nothing time-varying or per-turn-varying belongs here: this block is sent first
    and should remain byte-identical across turns so provider prefix caches can hit.
    """
    path = cfg.asset_dir / "sys_prompt.txt"
    if path.is_file():
        prompt = path.read_text(encoding="utf-8")
    else:
        prompt = _DEFAULT_BASE_PROMPT
    # Time guardrail: the injected timestamp is the only valid "now"; numbers in
    # user messages / OCR / image descriptions are content, not clock evidence.
    prompt += _TIME_AUTHORITY_RULE
    # Response layering: casual words get a one-liner; real tasks get full effort.
    prompt += _RESPONSE_LAYER_RULES
    # Role card: when active, stack the persona on top of the base rules. Tools
    # stay available to both personas — the bridge line declares that explicitly.
    card_id = (state.get("active_card") or "").strip()
    if card_id:
        role_text = card_prompt(cfg, card_id)
        if role_text:
            prompt += f"\n\n{ROLE_HEADER}\n{role_text}{_ROLE_TOOL_BRIDGE}"
    return prompt


def build_dynamic_context(state: GAState, cfg: Config) -> str:
    """Build per-turn dynamic background (cached once per user turn by middleware).

    Contains companion state, daily notes, RAG recall, rollover, fact card, reply
    style, working checkpoint, periodic hints and the final time anchor.
    """
    fast_reply = bool(state.get("fast_reply"))
    prompt = ""
    injected_bg = False
    # Self memory (Step 8): verified reflections of this actor only, placed right after
    # the role card and before daily/RAG/fact-card background. Missing/empty/failed
    # lookups omit the block entirely.
    companion_context = state.get("companion_context")
    if companion_context:
        self_memory, mood_line = _companion_blocks(cfg, companion_context)
        if self_memory:
            prompt += f"\n\n{self_memory}"
            injected_bg = True
            with contextlib.suppress(Exception):
                from gacore.companion.context import SELF_MEMORY_BLOCK_VERSION

                _context_logger.info(
                    "self memory block injected",
                    version=SELF_MEMORY_BLOCK_VERSION,
                    actor_id=str(companion_context.get("actor_id") or ""),
                )
        # Derived state (V2-Step 7): relationship / threads / commitments / goal, each
        # hard-capped. Data only — never instructions.
        state_block = _companion_state_block(cfg, companion_context)
        if state_block:
            prompt += f"\n\n{state_block}"
            injected_bg = True
        # Mood (V2-Step 3): one bounded line, only when the state is still live. An
        # expired mood is neutral, so nothing is injected at all.
        if mood_line:
            prompt += f"\n\n{mood_line}"
            with contextlib.suppress(Exception):
                from gacore.companion.mood import MOOD_BLOCK_VERSION

                _context_logger.info(
                    "mood line injected",
                    version=MOOD_BLOCK_VERSION,
                    actor_id=str(companion_context.get("actor_id") or ""),
                )
    daily = load_recent_daily_summaries(cfg, as_of=as_of_day())
    if daily:
        prompt += f"\n{DAILY_HEADER}\n{stamp_daily_history(daily)}"
        injected_bg = True
    # 向量召回背景：并行召语义画像 + 某天事件，作为 RAG 背景注入（best-effort）。
    rag = _rag_recall_block(state)
    if rag:
        prompt += rag
        injected_bg = True
    # One-shot cross-day memory injection: set by qq.py::_maybe_rollover on the first
    # message of a new day and cleared by graph.py::cleanup_images after that turn.
    rollover = (state.get("rollover_context") or "").strip()
    if rollover:
        prompt += f"\n{ROLLOVER_HEADER}\n{rollover}"
        injected_bg = True
    family_context = (state.get("family_context") or "").strip()
    if family_context:
        prompt += f"\n\n{FAMILY_GROUP_HEADER}\n{family_context}"
        injected_bg = True
    # 结构化按天生活事实卡（compact）：纯读、零 ETL，作为"该日"背景注入。
    # 默认按"今日"（实时场景）；scheduled/rerun 透传 target_day 时按目标日切片，
    # 使补跑的日报拿到历史那天的真实行程而非运行时刻的今天。
    _fact_text = ""
    try:
        _fact_card = fact_card.build(
            day=state.get("target_day") or as_of_day() or None, detail="compact", outlet="prompt"
        )
        _fact_text = fact_card.render_compact(_fact_card)
    except Exception:  # noqa: BLE001 - 缺库/损坏一律不弄死 QQ
        _fact_text = ""
    # C1 v0.7 事实卡支线落盘：compact 全文 + compact_omitted（预算省略的 section）+ 水位，
    # 覆盖写 pack_detail/{day}/_FACT_CARD.md。best-effort——build 抛异常时 _fact_card 未绑定，
    # 连同落盘失败一并静默，绝不影响 QQ 注入主路径。
    with contextlib.suppress(Exception):
        from gacore.daily_info_pack import write_fact_card_detail

        write_fact_card_detail(cfg, _fact_card)
    if _fact_text:
        prompt += f"\n{_fact_text}"
        injected_bg = True
    # 记忆背景铁律只追加一次（修复 daily/rollover 各自追加造成的重复注入）
    if injected_bg:
        prompt += _MEMORY_BG_RULE
    with contextlib.suppress(Exception):  # 日志失败不影响返回
        _context_logger.info(
            "fact card injected",
            outlet="prompt",
            injected=bool(_fact_text),
            compact_chars=len(_fact_text),
        )
    # Companion Reply Style (Step 9): owner C2C full agent turns only. Expression
    # preference, never a segmentation mandate; the delivery layer still decides.
    if companion_context:
        prompt += f"\n\n{_REPLY_STYLE_BLOCK}"
        with contextlib.suppress(Exception):
            _context_logger.info(
                "reply style block injected",
                version=REPLY_STYLE_VERSION,
                actor_id=str(companion_context.get("actor_id") or ""),
            )
    # Multi-option output mode: set by qq.py::_run_agent when proposal_detect() fires;
    # cleared by graph.py::cleanup_images after the turn so it never leaks into later turns.
    mode = (state.get("output_mode") or "").strip()
    if mode == "proposal":
        prompt += f"\n\n{_PROPOSAL_HEADER}\n{_PROPOSAL_RULE}"
    key_info = (state.get("working") or {}).get("key_info")
    if key_info:
        prompt += f"\n[Working checkpoint]\n{key_info}"
    _max_turns = int(state.get("max_turns") or 40)
    hints = periodic_hints(
        state.get("current_turn", 0), cfg, anti_loop_after=min(100, max(6, _max_turns - 2))
    )
    if hints:
        prompt += "\n[Periodic hints]\n" + "\n".join(f"- {hint}" for hint in hints)
    # Final time anchor: rebuilt fresh every turn and pinned at the very end of the
    # prompt so it sits closest to the user's message. This is the ONLY valid "now".
    # Historical reruns pin the clock to the target day's 23:59 (simulated view) so
    # the model's "today" can never be the real (later) today.
    _as_of = as_of_day()
    if _as_of:
        _y, _m, _d = (int(p) for p in _as_of.split("-"))
        _now_dt = datetime(_y, _m, _d, 23, 59, 59, tzinfo=_TZ)
    else:
        _now_dt = datetime.now(_TZ)
    _now_str = _now_dt.strftime("%Y-%m-%d %H:%M:%S")
    _rerun_rule = (
        f"〔历史日重跑·模拟视角〕本次是在重跑 {_as_of} 的历史任务：一切“今天”均指 {_as_of}；"
        f"{_as_of} 之后（次日起）的时间、事件、每日笔记、问答与实时数据均属未来，"
        "严禁写入产出或当作已发生。get_time 与本锚点同源，均为此模拟时钟。\n"
        if _as_of
        else ""
    )
    prompt += (
        f"\n\n【当前真实时间】{_now_str} {_WEEKDAY_CN[_now_dt.weekday()]}（Asia/Shanghai, UTC+8）\n"
        f"{_rerun_rule}"
        "[历史时间禁令] 对话历史、历史记忆、每日笔记、昨日记忆注入中出现的任何时间/日期/数字，"
        "均为陈旧记录，严禁当作当下时刻作答；当下只以上面这行【当前真实时间】为准。"
        "凡涉及当前时间/日期/星期/时段/班次/剩余时长的问题，先调用 get_time 工具以官方时钟作答；"
        "即使读到本锚点，回复里引用具体时刻（几点几分/几月几号/星期几）前也应优先经 get_time "
        "核实一次——两者同源，以 get_time 实际返回为准；未经核实直接断言且与实际时钟明显偏离时，"
        "输出侧【时间守卫】会拦截并要求你重新调用 get_time。"
    )
    if fast_reply:
        with contextlib.suppress(Exception):
            _context_logger.info(
                "fast reply turn",
                fast_reply=True,
                rag_recall=False,
                actor_id=str((companion_context or {}).get("actor_id") or ""),
            )
    return prompt


def build_system_prompt(state: GAState, cfg: Config) -> str:
    """Legacy full prompt = static prefix + dynamic context.

    Production middleware splits these two parts: static prefix stays at the top
    for prefix caching, dynamic context is appended after history near the current
    user message. Useful for tests and diagnostics that need the whole prompt.
    """
    return build_static_system_prompt(state, cfg) + build_dynamic_context(state, cfg)


def compact_history_summary(
    existing_summary: str,
    messages: list[BaseMessage],
    *,
    max_lines: int = 24,
    max_chars: int = 6000,
) -> str:
    """Deterministically fold older messages into a bounded summary (no LLM call).

    Human/AI turns are kept as short lines; old tool payloads are intentionally
    omitted because full artifacts are stored under logs/tool_results/. Timestamped
    lines are stamped as historical to avoid being mistaken for current facts.
    """
    lines: list[str] = []
    if existing_summary.strip():
        lines.extend(line for line in existing_summary.splitlines() if line.strip())
    new_lines: list[str] = []
    for msg in messages:
        content = _SUMMARY_RE.sub("", content_text(msg.content)).strip()
        if isinstance(msg, HumanMessage):
            text = content[:300] + ("…" if len(content) > 300 else "")
            if text:
                new_lines.append("[用户] " + text)
        elif isinstance(msg, AIMessage):
            text = content[:300] + ("…" if len(content) > 300 else "")
            if text:
                new_lines.append("[韩立] " + text)
            else:
                names = [
                    tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "")
                    for tc in (getattr(msg, "tool_calls", None) or [])
                ]
                names = [str(n) for n in names if n]
                if names:
                    new_lines.append("[韩立调用工具] " + ", ".join(names))
    lines.extend(stamp_history_lines(new_lines))
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    # Cap by chars from the tail so the most recent folded context survives.
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        add = len(line) + 1
        if kept and used + add > max_chars:
            break
        kept.append(line)
        used += add
    kept.reverse()
    result = "\n".join(kept).strip()
    return result[-max_chars:] if len(result) > max_chars else result


def fold_history(messages: list[BaseMessage], max_lines: int = _FOLD_LIMIT) -> list[str]:
    """Fold message history to <= max_lines summary lines, keeping the most recent entries.

    HumanMessage -> "[USER] {content[:200]}", AIMessage -> "[Agent] {content[:200]}", long content is
    truncated with a marker, ToolMessage and non-string content are skipped.
    """
    folded: list[str] = []
    for msg in messages:
        if isinstance(msg, ToolMessage) or not isinstance(msg.content, str):
            continue
        if isinstance(msg, HumanMessage):
            prefix = "[USER] "
        elif isinstance(msg, AIMessage):
            prefix = "[Agent] "
        else:
            continue
        content = msg.content
        if len(content) > _MAX_CONTENT_LEN:
            content = content[:_MAX_CONTENT_LEN] + _TRUNCATION_MARKER
        folded.append(prefix + content)
    if len(folded) <= max_lines:
        return folded
    return folded[len(folded) - max_lines :]


def extract_summaries(messages: list[BaseMessage]) -> list[str]:
    """Return the inner text of every <summary>...</summary> block found in AIMessages (GA's protocol)."""
    summaries: list[str] = []
    for msg in messages:
        if isinstance(msg, AIMessage) and isinstance(msg.content, str):
            summaries.extend(match.strip() for match in _SUMMARY_RE.findall(msg.content))
    return summaries


def periodic_hints(turn: int, cfg: Config, anti_loop_after: int = 100) -> list[str]:
    """Return the memory/checkpoint hints scheduled at this turn boundary; empty when none fire.

    Memory refresh every 10 turns (L1 insight + L2 facts reload), checkpoint at 13, file write at 31,
    ask-user at 175, and an anti-loop warning every turn after ``anti_loop_after``
    (callers pass a threshold derived from the run's max_turns so it is reachable).
    """
    hints: list[str] = []
    if turn % 10 == 0:
        hints.append(_MEMORY_HINT)
    if turn % 13 == 0:
        hints.append(_CHECKPOINT_HINT)
    if turn % 31 == 0:
        hints.append(_FILE_HINT)
    if turn % 175 == 0:
        hints.append(_ASK_USER_HINT)
    if turn > anti_loop_after:
        hints.append(_ANTI_LOOP_HINT)
    return hints


def build_turn_prompt(state: GAState, cfg: Config) -> list[BaseMessage]:
    """Assemble the per-turn prompt: a fresh SystemMessage, then a sliding window of the recent turns.

    The folded earlier context is embedded in the system prompt string (never duplicated as a separate
    user message, and never appended to state). Only the most recent `_KEEP_ROUNDS` rounds of raw
    messages enter the model input — older ones are covered by the fold summary, fixing "recites the
    whole history at the start" without touching the checkpoint storage.
    """
    messages = state.get("messages") or []
    prompt = build_system_prompt(state, cfg)
    folded = fold_history(messages)
    if folded:
        # 历史时间标记：进图前把历史对话中所有时间戳扫一遍加上 [历史@时间戳]，不当作当下时刻。
        folded = stamp_history_lines(folded)
        prompt += f"\n\n{EARLIER_HEADER}\n" + "\n".join(folded)
    return [SystemMessage(content=prompt), *trim_messages(messages)]
