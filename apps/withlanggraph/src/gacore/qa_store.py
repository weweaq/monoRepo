"""提问回路 qa 落库层（P3，spec §5.3）。

文件优先不建表（spec §6）：``data/qa/{date}.jsonl`` 每行一个问题，
``candidates.jsonl`` 画像候选（pending/confirmed/rejected），
``open_state.json`` 裸回答指针（有且仅有 1 条待答问题时生效）。

约定：已回答的 question_key 永不再问（seed 跳过）；未答最多重问 2 期
（push 计数，超限归档为"用户不关心"）；回答只影响下一期，不自动写长期画像。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from gacore.audit import _load_topic_synonyms, _topic_from_table
from gacore.config import Config
from gacore.jsonl_logger import get_logger

logger = get_logger("qa_store")

_TZ = timezone(timedelta(hours=8))
_MAX_ASKS: int = 2  # 未答最多触达 2 次（3.0 用户拍板：问两次没答就归档，不问第三次）
_IGNORED_AFTER_HOURS: int = 24  # 发出后超过该时长仍无回答，记一次 ignored_count
# P3 来源静音（proactive-inquiry-2.0 §7）：同一来源连续 N 次被忽略 → 静音 D 天。
_SOURCE_MUTE_AFTER_IGNORES: int = 2
_SOURCE_MUTE_DAYS: int = 14
_SIMILAR_JACCARD: float = 0.6  # 同期 token(2-gram) 重合阈值
_BARE_ANSWER_MAX_CHARS: int = 30
# 输入法常把半角连字符替换成 en/em dash（– — − －），锚点匹配一并认
_DASH = r"[-\u2013\u2014\u2212\uff0d]"
_ANCHOR_RE = re.compile(r"^\s*-\s*\[想问你" + _DASH + r"(\d+)\]\s*(.*)$")
# 显式回答：必须带方括号（裸 `Q3 财报什么时候发？` 这类正常消息不得被吞成答案）
_BRACKET_RE = re.compile(r"^\s*\[\s*(想问你" + _DASH + r"|[Qq])\s*(\d+)\s*\]\s*(.*)$")
_BARE_ANCHOR_RE = re.compile(r"^\s*想问你" + _DASH + r"\s*(\d+)\s*(.*)$")
_ANSWER_WORD_RE = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")
# 像问句的内容不是答案：裸答只在"唯一待答"时兜底，不能把「Q3 财报什么时候发？」记成回答
_LOOKS_LIKE_QUESTION_RE = re.compile(r"[?？]\s*$|吗\s*$|什么|怎么|为什么|为啥|哪|谁|多少|是不是|有没有")
# 周报交互前缀：识别到就交回周报解析器，绝不进裸答（否则「评分 5 5」会被记成问题答案）
_WEEKLY_CMD_RE = re.compile(r"^\s*(?:评分|打分|候选)")
_WEEK_ID_RE = re.compile(r"^\d{4}-W\d{2}$")
_NOISE_RE = re.compile(r"[\d\s，。？！？、:：;；()（）\[\]【】,.\-—/\"'“”‘’]+")

# P1 多问题回答匹配（proactive-inquiry-2.0 §6）：规则层只做归因、不拦截聊天。
# 规则分 = 主题词命中(0.3) + 用户消息 2-gram 被问题覆盖的比例(0.7)。
_RULE_TOPIC_WEIGHT: float = 0.3
_RULE_OVERLAP_WEIGHT: float = 0.7
_RULE_HIT_MIN: float = 0.70
_RULE_AMBIGUITY_GAP: float = 0.10
_LLM_BAND_LOW: float = 0.45
_LLM_BAND_HIGH: float = 0.70
_LLM_CONF_MIN: float = 0.75
_LLM_MIN_CHARS: int = 8
_MATCH_MAX_CHARS: int = 120
_MATCH_PROMPT: str = (
    "你是回答归因分类器。给定待答问题列表和用户刚发的一条消息，判断这条消息是否在回答其中某个问题。\n"
    "只在消息确实回答了某题时给出该题 key；在提问、闲聊、转述或含糊时一律 question_key=null。\n"
    "只输出一行 JSON，不要解释：{\"question_key\": \"<key 或 null>\", \"confidence\": <0-1>}\n\n"
    "问题列表：\n{questions}\n\n用户消息：{content}"
)


def _now_dt() -> datetime:
    return datetime.now(tz=_TZ)


def _now() -> str:
    return _now_dt().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(tz=_TZ).date().isoformat()


def _qa_dir(cfg: Config) -> Path:
    return cfg.root / "data" / "qa"


def _day_files(cfg: Config) -> list[Path]:
    d = _qa_dir(cfg)
    return sorted(d.glob("*.jsonl")) if d.is_dir() else []


def _read_rows(cfg: Config) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for f in _day_files(cfg):
        if f.name == "candidates.jsonl":
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and "question_key" in row:
                rows.append(row)
    return rows


def _write_day(cfg: Config, day: str, rows: list[dict[str, Any]]) -> None:
    path = _qa_dir(cfg) / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def _rewrite_row(cfg: Config, row: dict[str, Any]) -> None:
    day = row["day"]
    path = _qa_dir(cfg) / f"{day}.jsonl"
    lines: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        data = json.loads(line)
        lines.append(json.dumps(row if data.get("question_key") == row["question_key"] else data,
                                ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def question_key(cfg: Config, question: str) -> str:
    """sha1(topic + 意图)：主题取词表命中（无则空），意图 = 问题文本去数字/日期/噪声后归一。"""
    topic = _topic_from_table(_load_topic_synonyms(cfg), question) or ""
    intent = _NOISE_RE.sub("", question).lower()
    return hashlib.sha1(f"{topic}|{intent}".encode("utf-8")).hexdigest()[:16]


def topic_of(cfg: Config, text: str) -> str:
    """主题词：优先复用 audit 词表，未命中时退回去噪声后的短片段（供 7 天冷却比较）。"""
    table = _topic_from_table(_load_topic_synonyms(cfg), text or "")
    if table:
        return str(table)
    return _NOISE_RE.sub("", text or "")[:12]


def _bigrams(text: str) -> set[str]:
    clean = _NOISE_RE.sub("", text)
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _similar(a: str, b: str) -> bool:
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return False
    return len(ba & bb) / len(ba | bb) > _SIMILAR_JACCARD


def _day_as_date(day: str) -> str:
    """把行的日锚归一成 ISO 日期：`YYYY-Www`（周报提问）折算到该周周日，其余非日期返回空串。"""
    if _WEEK_ID_RE.match(day):
        year, num = day.split("-W")
        try:
            monday = date.fromisocalendar(int(year), int(num), 1)
        except ValueError:
            return ""
        return (monday + timedelta(days=6)).isoformat()
    return day if len(day) == 10 and day[4] == "-" else ""


def _match_config(cfg: Config) -> dict[str, Any]:
    """``config/proactive.json`` 的 ``match`` 段；缺失/损坏时按默认（LLM 兜底开启）。"""
    path = cfg.root / "config" / "proactive.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    match = raw.get("match") if isinstance(raw, dict) else None
    return match if isinstance(match, dict) else {}


def _rule_score(question: str, content: str, *, topic: str = "") -> float:
    """规则归因分：主题词命中 + 用户消息 2-gram 被问题覆盖的比例。

    分母取用户消息的 2-gram，而不是问题的：短答「在读」也能在「你是在读还是上班？」
    里拿到满分覆盖；长问题里的「依据：…」尾巴不会稀释分数。
    """
    bg_q, bg_c = _bigrams(question), _bigrams(content)
    if not bg_q or not bg_c:
        return 0.0
    topic_hit = 1.0 if topic and topic in content else 0.0
    overlap = len(bg_q & bg_c) / len(bg_c)
    return round(_RULE_TOPIC_WEIGHT * topic_hit + _RULE_OVERLAP_WEIGHT * overlap, 4)


def _rank_rule(cfg: Config, content: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    table = _load_topic_synonyms(cfg)
    ranked = []
    for row in rows:
        question = str(row.get("question") or "")
        topic = _topic_from_table(table, question) or ""
        ranked.append(
            {
                "question_key": row["question_key"],
                "question": question,
                "topic": topic,
                "score": _rule_score(question, content, topic=topic),
            }
        )
    return sorted(ranked, key=lambda r: r["score"], reverse=True)


def _llm_classify(
    content: str, ranked: list[dict[str, Any]], *, llm: Any = None
) -> dict[str, Any] | None:
    """轻量归因分类（失败/超时/坏 JSON 一律 None，绝不影响聊天）。"""
    try:
        if llm is None:
            from gacore.llm import get_llm

            llm = get_llm([], bind_tools=False)
        lines = "\n".join(f"- {r['question_key']} | {r['question']}" for r in ranked)
        prompt = _MATCH_PROMPT.replace("{questions}", lines).replace("{content}", content)
        resp = llm.invoke(prompt)
        text = getattr(resp, "content", resp)
        if not isinstance(text, str):
            text = str(text)
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        data = json.loads(m.group(0))
    except Exception as exc:  # noqa: BLE001 — 归因失败只降级，不抛出
        logger.warning("qa llm match failed", error_type=type(exc).__name__, error_message=str(exc))
        return None
    if not isinstance(data, dict):
        return None
    key = data.get("question_key")
    if not isinstance(key, str) or key not in {r["question_key"] for r in ranked}:
        return None
    try:
        confidence = float(data.get("confidence") or 0.0)
    except (TypeError, ValueError):
        return None
    return {"question_key": key, "confidence": max(0.0, min(1.0, confidence))}


def _hit(row: dict[str, Any], method: str, confidence: float) -> dict[str, Any]:
    return {
        "question_key": row["question_key"],
        "question": row["question"],
        "topic": row.get("topic", ""),
        "score": row.get("score", 0.0),
        "method": method,
        "confidence": round(confidence, 2),
    }


def match_answer(
    cfg: Config,
    content: str,
    *,
    open_: list[dict[str, Any]] | None = None,
    llm: Any = None,
) -> dict[str, Any] | None:
    """P1 多问题归因：规则优先，置信度不足时轻量 LLM 兜底。

    只在 2 个及以上开放问题时启用（唯一开放问题由 ``try_answer`` 的裸答路径覆盖）。
    本函数只返回归因结果、不落账、不拦截消息；调用方决定是否 ``record_answer``。
    歧义（两个问题都过阈值且分差 < 0.1）、问句、命令、周报交互一律不猜。
    """
    content = (content or "").strip()
    if not content or len(content) > _MATCH_MAX_CHARS:
        return None
    if content.startswith("/") or _WEEKLY_CMD_RE.match(content) or _LOOKS_LIKE_QUESTION_RE.search(content):
        return None
    rows = open_ if open_ is not None else open_questions(cfg)
    if len(rows) < 2:
        return None
    ranked = _rank_rule(cfg, content, rows)
    top = ranked[0]
    if top["score"] >= _RULE_HIT_MIN:
        runner = ranked[1] if len(ranked) > 1 else None
        if runner and runner["score"] >= _RULE_HIT_MIN and top["score"] - runner["score"] < _RULE_AMBIGUITY_GAP:
            logger.info(
                "qa match ambiguous, skipped",
                top_score=top["score"],
                runner_score=runner["score"],
            )
            return None
        return _hit(top, "rule", top["score"])
    if _LLM_BAND_LOW <= top["score"] < _LLM_BAND_HIGH and len(content) > _LLM_MIN_CHARS:
        if not bool(_match_config(cfg).get("llm_enabled", True)):
            return None
        verdict = _llm_classify(content, ranked, llm=llm)
        if not verdict or float(verdict.get("confidence") or 0.0) < _LLM_CONF_MIN:
            return None
        row = next((r for r in ranked if r["question_key"] == verdict["question_key"]), None)
        return _hit(row, "llm", float(verdict["confidence"])) if row else None
    return None


def match_and_record(
    cfg: Config,
    content: str,
    *,
    open_: list[dict[str, Any]] | None = None,
    llm: Any = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """后台归因并落账（QQ 侧调用，不拦截消息）；未命中返回 None。"""
    hit = match_answer(cfg, content, open_=open_, llm=llm)
    if not hit:
        return None
    row = record_answer(
        cfg,
        hit["question_key"],
        content,
        method=hit["method"],
        confidence=hit["confidence"],
        now=now,
    )
    if row is None:
        return None
    logger.info(
        "qa answer matched",
        question_key=hit["question_key"],
        method=hit["method"],
        confidence=hit["confidence"],
    )
    return hit


def _load_open_state(cfg: Config) -> dict[str, Any]:
    path = _qa_dir(cfg) / "open_state.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def set_prompt_order(cfg: Config, keys: list[str]) -> None:
    """记录本次推送的编号顺序：[Q1]..[Qn] 与用户看到的消息顺序一一对应（解析入口用它）。"""
    state = _load_open_state(cfg)
    state["day"] = _today()
    state["keys"] = list(keys)
    state.setdefault("question_key", "")
    path = _qa_dir(cfg) / "open_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _refresh_open_state(cfg: Config) -> None:
    open_ = [r for r in _read_rows(cfg) if r.get("status") == "open"]
    single = open_[0]["question_key"] if len(open_) == 1 else ""
    prev = _load_open_state(cfg)
    # keys 是「用户看到的那条消息」的不可变快照：只由 set_prompt_order 整体替换。
    # 这里若按 open 集合过滤，答掉 Q1 后编号会整体前移，后续 [Q2] 就会指到第 3 题。
    path = _qa_dir(cfg) / "open_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "day": prev.get("day") or _today(),
                "question_key": single,
                "keys": list(prev.get("keys") or []),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def seed_questions(cfg: Config, day: str, bullets: list[str]) -> dict[str, int]:
    """把投递正文「想问你」bullets 种入 qa 库；已答 key 与同期语义重复不再开放。"""
    existing = _read_rows(cfg)
    answered = {r["question_key"] for r in existing if r.get("status") == "answered"}
    day_rows = [r for r in existing if r.get("day") == day and r.get("kind") != "candidate"]
    day_file_rows = [r for r in day_rows]
    counts = {"seeded": 0, "dup_answered": 0, "dup_similar": 0}
    kept_texts = [r["question"] for r in day_file_rows]
    for bullet in bullets:
        m = _ANCHOR_RE.match(bullet.strip())
        if not m:
            continue
        num, text = m.group(1), m.group(2).strip()
        key = question_key(cfg, text)
        if key in answered:
            counts["dup_answered"] += 1
            continue
        if any(r["question_key"] == key for r in day_file_rows):
            continue
        if any(_similar(text, prev) for prev in kept_texts):
            counts["dup_similar"] += 1
            continue
        row = {
            "question_key": key,
            "question": text,
            "anchor": f"想问你-{num}",
            "day": day,
            "status": "open",
            "answer": "",
            "answer_day": "",
            "asks": 0,
            # P0 提问账本（proactive-inquiry-2.0 §8）：来源 + 首次/最近发送 + 连续未回次数。
            # 旧行缺这些字段时一律按空/0 读取，不影响既有解析。
            "source": "qa_open",
            "asked_at": "",
            "delivered_at": "",
            "ignored_count": 0,
            # P1 归因字段（回答后写入；未答行保持空值）。
            "answered_at": "",
            "match_method": "",
            "match_confidence": 0.0,
            "created_at": _now(),
            "updated_at": _now(),
        }
        day_file_rows.append(row)
        kept_texts.append(text)
        counts["seeded"] += 1
    _write_day(cfg, day, day_file_rows)
    _refresh_open_state(cfg)
    logger.info("qa questions seeded", day=day, **counts)
    return counts


def open_questions(cfg: Config, *, before_date: str | None = None) -> list[dict[str, Any]]:
    """未答问题（按日锚+锚点排序）；`before_date` 为 as-of 栅栏（周报取本周口径用）。"""
    rows = [r for r in _read_rows(cfg) if r.get("status") == "open"]
    if before_date:
        rows = [r for r in rows if (_day_as_date(str(r.get("day", ""))) or "") < before_date]
    return sorted(rows, key=lambda r: (r.get("day", ""), int(re.sub(r"\D", "", r.get("anchor", "")) or 0)))


def seed_candidates(
    cfg: Config, candidates: list[dict[str, Any]], *, day: str | None = None, kind: str = "candidate"
) -> dict[str, int]:
    """把候选种成待答问题（P2 候选池 ``kind=candidate``；3.0 出题人 ``kind=composed``）。

    候选由 ``proactive_candidates.select`` 或 ``question_composer.compose`` 产出
    （source/ref/topic/anchor/question/evidence/freshness/gain）。去重规则与日报问题一致：
    已回答 key 永不再入池、同 key 跳过、同日 2-gram 相似跳过；同一 topic 7 天内最多
    出现一次。候选行与日报问题共用同一份 jsonl，因此 ``mark_pushed``/
    ``mark_ignored``/``reply_stats``/P1 匹配层全部自动生效。
    """
    day = day or _today()
    existing = _read_rows(cfg)
    answered = {r["question_key"] for r in existing if r.get("status") == "answered"}
    cutoff = (_now_dt() - timedelta(days=7)).date().isoformat()
    recent_topics = {
        str(r.get("topic") or "") or topic_of(cfg, str(r.get("question") or ""))
        for r in existing
        if (_day_as_date(str(r.get("day", ""))) or "") >= cutoff
    }
    day_rows = [r for r in existing if r.get("day") == day]
    counts = {"seeded": 0, "dup_answered": 0, "dup_similar": 0, "dup_topic": 0}
    kept_texts = [r["question"] for r in day_rows]
    for cand in candidates:
        text = str(cand.get("question") or "").strip()
        if not text:
            continue
        key = question_key(cfg, text)
        if key in answered:
            counts["dup_answered"] += 1
            continue
        if any(r["question_key"] == key for r in day_rows):
            continue
        topic = str(cand.get("topic") or "") or topic_of(cfg, text)
        if topic and topic in recent_topics:
            counts["dup_topic"] += 1
            continue
        if any(_similar(text, prev) for prev in kept_texts):
            counts["dup_similar"] += 1
            continue
        n = len(day_rows) + 1
        row = {
            "question_key": key,
            "question": text,
            "anchor": f"候选-{day}-{n}" if kind == "candidate" else f"composed-{day}-{n}",
            "day": day,
            "kind": kind,
            "status": "open",
            "answer": "",
            "answer_day": "",
            "asks": 0,
            "source": str(cand.get("source") or ""),
            "ref": str(cand.get("ref") or ""),
            "topic": topic,
            "evidence": list(cand.get("evidence") or []),
            "freshness": str(cand.get("freshness") or ""),
            "gain": float(cand.get("gain") or 0.0),
            "asked_at": "",
            "delivered_at": "",
            "ignored_count": 0,
            "answered_at": "",
            "match_method": "",
            "match_confidence": 0.0,
            "created_at": _now(),
            "updated_at": _now(),
        }
        day_rows.append(row)
        kept_texts.append(text)
        if topic:
            recent_topics.add(topic)
        counts["seeded"] += 1
    if counts["seeded"]:
        _write_day(cfg, day, day_rows)
        _refresh_open_state(cfg)
    logger.info("qa candidates seeded", day=day, **counts)
    return counts



def record_answer(
    cfg: Config,
    key: str,
    answer: str,
    *,
    method: str = "explicit",
    confidence: float = 1.0,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """落回答：行转 answered + 画像候选 pending；返回更新后的行（未找到返回 None）。

    ``method``/``confidence`` 记录回答是怎么归因到这条问题的（P1）：
    ``explicit``（[Qn]/[想问你-N] 或直接 API 落账）、``rule``（2-gram 规则）、
    ``llm``（轻量分类兜底）。``answer`` 字段本身就是回答原文，不再另设 answer_text。
    """
    ts_dt = (now or _now_dt()).astimezone(_TZ)
    ts = ts_dt.strftime("%Y-%m-%d %H:%M:%S")
    for row in _read_rows(cfg):
        if row["question_key"] != key or row.get("status") != "open":
            continue
        row["status"] = "answered"
        row["answer"] = answer
        row["answer_day"] = ts_dt.date().isoformat()
        row["answered_at"] = ts
        row["match_method"] = method
        row["match_confidence"] = round(float(confidence), 2)
        row["updated_at"] = _now()
        _rewrite_row(cfg, row)
        cand_path = _qa_dir(cfg) / "candidates.jsonl"
        cand_path.parent.mkdir(parents=True, exist_ok=True)
        with cand_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(
                {
                    "question_key": key,
                    "question": row["question"],
                    "answer": answer,
                    "status": "pending",
                    "answered_at": ts,
                    "match_method": method,
                    "match_confidence": round(float(confidence), 2),
                    "created_at": _now(),
                    "updated_at": _now(),
                },
                ensure_ascii=False,
            ) + "\n")
        _refresh_open_state(cfg)
        logger.info(
            "qa answer recorded",
            question_key=key,
            answer_len=len(answer),
            match_method=method,
            match_confidence=round(float(confidence), 2),
        )
        return row
    return None


def _drop_pending_candidate(cfg: Config, key: str) -> None:
    """回滚回答时连带删掉由它产生的 pending 画像候选（已 confirmed/rejected 的不动）。"""
    path = _qa_dir(cfg) / "candidates.jsonl"
    if not path.is_file():
        return
    kept: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            kept.append(line)
            continue
        if (
            isinstance(row, dict)
            and row.get("question_key") == key
            and row.get("status") == "pending"
        ):
            continue
        kept.append(line)
    path.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")


def unanswer(cfg: Config, key: str) -> bool:
    """回滚一次回答：状态改回 open 并清空匹配字段（P1 人工纠错入口）。

    问题重新进入未答池；由这次回答产生的 pending 候选一并移除，避免周报继续消费
    一条已被撤销的答案。
    """
    for row in _read_rows(cfg):
        if row["question_key"] != key or row.get("status") != "answered":
            continue
        row["status"] = "open"
        row["answer"] = ""
        row["answer_day"] = ""
        row["answered_at"] = ""
        row["match_method"] = ""
        row["match_confidence"] = 0.0
        row["updated_at"] = _now()
        _rewrite_row(cfg, row)
        _drop_pending_candidate(cfg, key)
        _refresh_open_state(cfg)
        logger.info("qa answer rolled back", question_key=key)
        return True
    return False


def mark_pushed(cfg: Config, keys: list[str], *, now: datetime | None = None) -> None:
    """推送成功后 asks+1，并落提问账本（首次 asked_at / 最近 delivered_at）。

    P0 只记账不改行为：``asks`` 仍是重问预算的唯一依据；``asked_at`` 只在首次发送时写入，
    ``delivered_at`` 每次覆盖，供 ignored_count 与 7 日回复率统计使用。
    """
    keyset = set(keys)
    ts = (now or _now_dt()).astimezone(_TZ).strftime("%Y-%m-%d %H:%M:%S")
    for row in _read_rows(cfg):
        if row["question_key"] in keyset and row.get("status") == "open":
            row["asks"] = int(row.get("asks") or 0) + 1
            if not row.get("asked_at"):
                row["asked_at"] = ts
            row["delivered_at"] = ts
            row["updated_at"] = _now()
            _rewrite_row(cfg, row)


def _parse_ts(raw: Any) -> datetime | None:
    """Parse the ``YYYY-MM-DD HH:MM:SS`` timestamps written by this module."""
    try:
        return datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S").replace(tzinfo=_TZ)
    except (TypeError, ValueError):
        return None


def mark_ignored(
    cfg: Config,
    *,
    now: datetime | None = None,
    after_hours: int = _IGNORED_AFTER_HOURS,
) -> int:
    """给"发出后超时仍未答"的问题记一次 ignored_count（P0 账本）。

    以 ``delivered_at`` 为锚：同一轮发送最多记一次（``ignored_marked_for`` 幂等标记），
    之后若再次推送，delivered_at 变化，下一轮超时才能再记一次。只追加计数，
    不影响 ``status``/``asks``/重问预算，因此对现有推送行为零改动。
    """
    cutoff = (now or _now_dt()).astimezone(_TZ) - timedelta(hours=after_hours)
    n = 0
    for row in _read_rows(cfg):
        if row.get("status") != "open":
            continue
        delivered = str(row.get("delivered_at") or "")
        sent_dt = _parse_ts(delivered)
        if sent_dt is None or sent_dt > cutoff:
            continue
        if row.get("ignored_marked_for") == delivered:
            continue
        row["ignored_count"] = int(row.get("ignored_count") or 0) + 1
        row["ignored_marked_for"] = delivered
        row["updated_at"] = _now()
        _rewrite_row(cfg, row)
        n += 1
    if n:
        logger.info("qa ignored questions counted", count=n, after_hours=after_hours)
    return n


def reply_stats(cfg: Config, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
    """近 N 天提问/回答/忽略统计（P0 验收：ops 能看到真实 7 日回复率）。

    分母是"窗口内实际发出过的问题"（``asked_at`` 落在窗口内）；只统计发过的问题，
    避免把尚未推送的种子问题算成 0 回复。旧行没有 ``asked_at`` 时退回 ``delivered_at``。
    """
    current = (now or _now_dt()).astimezone(_TZ)
    cutoff = current - timedelta(days=days)
    today = current.date().isoformat()
    asked_rows: list[dict[str, Any]] = []
    asked_today = 0
    for row in _read_rows(cfg):
        asked_dt = _parse_ts(row.get("asked_at") or row.get("delivered_at") or "")
        if asked_dt is None or asked_dt < cutoff:
            continue
        asked_rows.append(row)
        if asked_dt.date().isoformat() == today:
            asked_today += 1
    answered = [r for r in asked_rows if r.get("status") == "answered"]
    ignored = [r for r in asked_rows if int(r.get("ignored_count") or 0) > 0]
    by_source: dict[str, dict[str, int]] = {}
    for row in asked_rows:
        source = str(row.get("source") or "qa_open")
        bucket = by_source.setdefault(source, {"asked": 0, "answered": 0, "ignored": 0})
        bucket["asked"] += 1
        if row.get("status") == "answered":
            bucket["answered"] += 1
        if int(row.get("ignored_count") or 0) > 0:
            bucket["ignored"] += 1
    asked = len(asked_rows)
    return {
        "window_days": days,
        "asked": asked,
        "asked_today": asked_today,
        "answered": len(answered),
        "ignored": len(ignored),
        "answer_rate": round(len(answered) / asked, 2) if asked else 0.0,
        "by_source": by_source,
    }


def source_health(
    cfg: Config, *, days: int = 30, now: datetime | None = None
) -> dict[str, dict[str, Any]]:
    """按来源统计近 N 天提问/回答/忽略，并给出"连续忽略"链长（P3）。

    连续链只看最新一条开始：最新一条已答 → 链断；最新一条尚未判定（ignored_count=0
    且仍 open）→ 链断；只有"已判定为忽略"的连续行才累加。来源静音据此计算，
    不新增任何表或字段。
    """
    current = (now or _now_dt()).astimezone(_TZ)
    cutoff = current - timedelta(days=days)
    rows: list[tuple[datetime, dict[str, Any]]] = []
    for row in _read_rows(cfg):
        asked_dt = _parse_ts(row.get("asked_at") or row.get("delivered_at") or "")
        if asked_dt is None or asked_dt < cutoff:
            continue
        rows.append((asked_dt, row))
    rows.sort(key=lambda item: item[0], reverse=True)

    health: dict[str, dict[str, Any]] = {}
    closed: set[str] = set()
    for _asked_dt, row in rows:
        source = str(row.get("source") or "qa_open")
        bucket = health.setdefault(
            source,
            {"asked": 0, "answered": 0, "ignored": 0, "consecutive_ignored": 0, "last_ignored_at": ""},
        )
        bucket["asked"] += 1
        if row.get("status") == "answered":
            bucket["answered"] += 1
        if int(row.get("ignored_count") or 0) > 0:
            bucket["ignored"] += 1
        if source in closed:
            continue
        if row.get("status") == "answered":
            closed.add(source)
            continue
        if int(row.get("ignored_count") or 0) > 0:
            bucket["consecutive_ignored"] += 1
            if not bucket["last_ignored_at"]:
                bucket["last_ignored_at"] = str(
                    row.get("updated_at") or row.get("delivered_at") or ""
                )
        else:
            # 最新一条还没到 24h 判定窗口：链尚未成立，不能把旧忽略算成"连续"。
            closed.add(source)
    return health


def muted_sources(
    cfg: Config,
    *,
    now: datetime | None = None,
    mute_days: int = _SOURCE_MUTE_DAYS,
    min_ignores: int = _SOURCE_MUTE_AFTER_IGNORES,
) -> dict[str, str]:
    """P3 静音来源：连续忽略 ≥N 次 → 从最后一次忽略起静音 D 天。

    返回 ``{source: until}``（until 为 ``YYYY-MM-DD HH:MM:SS`` 东八区）；已过期的不返回。
    """
    current = (now or _now_dt()).astimezone(_TZ)
    out: dict[str, str] = {}
    for source, bucket in source_health(cfg, now=current).items():
        if int(bucket.get("consecutive_ignored") or 0) < min_ignores:
            continue
        anchor = _parse_ts(bucket.get("last_ignored_at") or "") or current
        until_dt = anchor + timedelta(days=max(1, int(mute_days)))
        if until_dt > current:
            out[source] = until_dt.strftime("%Y-%m-%d %H:%M:%S")
    return out


def archive_stale(cfg: Config, max_asks: int = _MAX_ASKS) -> int:
    """未答且 asks >= max_asks 的问题在下次推送前归档为「用户不关心」，不再注入/推送。

    3.0 语义（2026-10-27 用户反馈「同一个问题问三次」）：触达上限 = max_asks 次——
    ``>=`` 保证第 3 次推送永远不会发生（旧 ``>`` 口径允许问满 3 次，已废）。
    """
    n = 0
    for row in _read_rows(cfg):
        if row.get("status") == "open" and int(row.get("asks") or 0) >= max_asks:
            row["status"] = "archived"
            row["updated_at"] = _now()
            _rewrite_row(cfg, row)
            n += 1
    if n:
        _refresh_open_state(cfg)
        logger.info("qa stale questions archived", count=n)
    return n


def archive_muted(cfg: Config, sources: Iterable[str]) -> int:
    """归档被静音来源的未答问题（设计 §7：连续忽略 → 来源静音 + 问题归档）。

    静音期 14 天内这些问题不推送；归档后即使静音到期也不会把两周前的旧问题再翻出来。
    """
    targets = {str(s) for s in sources or () if s}
    if not targets:
        return 0
    n = 0
    for row in _read_rows(cfg):
        if row.get("status") != "open":
            continue
        if str(row.get("source") or "qa_open") not in targets:
            continue
        row["status"] = "archived"
        row["updated_at"] = _now()
        _rewrite_row(cfg, row)
        n += 1
    if n:
        _refresh_open_state(cfg)
        logger.info("qa muted-source questions archived", count=n, sources=sorted(targets))
    return n


def _resolve_explicit(
    cfg: Config, kind: str, idx: int, open_: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """把 `[Qn]` / `[想问你-N]` 解析到具体问题（决策 29）。

    - `[想问你-N]`：锚点属于某一份正文，取**最近一期**含该锚点的问题（按归一日期比较，
      周报的 `YYYY-Www` 折算到周日）。
    - `[Qn]`：按推送时落盘的展示顺序（`set_prompt_order`，不可变快照）解析；没有快照时
      退化为"最近一期正文的第 n 条"。
    - 点名的编号已答/越界时**返回 None**，绝不 fall-through 到别的题（静默答错比不捕获更糟）。
    """
    if kind == "Q":
        keys = list(_load_open_state(cfg).get("keys") or [])
        if keys:
            if not 1 <= idx <= len(keys):
                return None
            key = keys[idx - 1]
            return next((r for r in open_ if r["question_key"] == key), None)
    same = [
        r for r in open_
        if int(re.sub(r"\D", "", r.get("anchor", "")) or 0) == idx
    ]
    if not same:
        return None
    return max(same, key=lambda r: _day_as_date(str(r.get("day", ""))) or "")


def try_answer(cfg: Config, content: str, *, allow_bare: bool = True) -> str | None:
    """QQ 捕获入口（决策 8：不走订正阶梯）。命中返回确认文本，未命中返回 None。"""
    content = (content or "").strip()
    if _WEEKLY_CMD_RE.match(content):
        # 评分/候选是周报交互的领地：即使本次不适用（已评分/无 pending）也不能被裸答吞掉
        return None
    open_ = open_questions(cfg)
    kind: str | None = None
    idx = 0
    text = ""
    m = _BRACKET_RE.match(content)
    if m:
        kind = "想问你" if m.group(1).startswith("想问你") else "Q"
        idx = int(m.group(2))
        text = (m.group(3) or "").strip()
    else:
        m2 = _BARE_ANCHOR_RE.match(content)
        if m2:
            kind = "想问你"
            idx = int(m2.group(1))
            text = (m2.group(2) or "").strip()
    if kind is not None:
        if not _ANSWER_WORD_RE.search(text):
            # 只发了锚点/标点：不当作裸回答吞掉（交回普通对话，由助手追问）
            return None
        row = _resolve_explicit(cfg, kind, idx, open_)
        if row and record_answer(cfg, row["question_key"], text, method="explicit"):
            return f"✅ 已记下你对 [Q{idx}] 的回答，会进下一期日报。"
        return None
    if (
        allow_bare
        and open_
        and len(open_) == 1
        and int(open_[0].get("asks") or 0) > 0
        and 0 < len(content) <= _BARE_ANSWER_MAX_CHARS
        and not _LOOKS_LIKE_QUESTION_RE.search(content)
    ):
        row = record_answer(cfg, open_[0]["question_key"], content, method="rule")
        if row:
            return "✅ 已记下你的回答，会进下一期日报。"
    return None


def all_rows(cfg: Config) -> list[dict[str, Any]]:
    """qa 库全量行（含 archived），供信息包 detail 与运维查看；内部读口的外公开。"""
    return _read_rows(cfg)


def set_candidate_status(cfg: Config, question_key: str, status: str) -> bool:
    """更新画像候选状态（pending/confirmed/rejected）；未找到该候选返回 False。"""
    path = _qa_dir(cfg) / "candidates.jsonl"
    if not path.is_file():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    hit = False
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if isinstance(row, dict) and row.get("question_key") == question_key:
            row["status"] = status
            row["updated_at"] = _now()
            hit = True
            out.append(json.dumps(row, ensure_ascii=False))
        else:
            out.append(line)
    if hit:
        path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return hit


def stats(cfg: Config) -> dict[str, Any]:
    """度量（spec §5.3）：每期提问数、回答率、去重命中。"""
    rows = _read_rows(cfg)
    answered = sum(1 for r in rows if r.get("status") == "answered")
    archived = sum(1 for r in rows if r.get("status") == "archived")
    per_day: dict[str, int] = {}
    for r in rows:
        per_day[r.get("day", "")] = per_day.get(r.get("day", ""), 0) + 1
    return {
        "total": len(rows),
        "answered": answered,
        "archived": archived,
        "answer_rate": round(answered / len(rows), 2) if rows else 0.0,
        "per_day": per_day,
    }


def qa_brief(
    cfg: Config, *, before_date: str | None = None, recent_days: int = 7
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`_QA` 信息源取数（决策 24）：近 N 天已回答问答（新→旧）+ 未答问题。

    as-of 栅栏（决策 30）：只取 `answer_day <= before_date` 的回答、`day < before_date`
    的未答问题；否则历史重跑会把之后才发生的问答当成已知事实注入。
    """
    rows = _read_rows(cfg)
    anchor = before_date or _today()
    horizon = (datetime.fromisoformat(anchor) - timedelta(days=recent_days)).date().isoformat()
    answered = sorted(
        (
            r
            for r in rows
            if r.get("status") == "answered"
            and r.get("kind") != "candidate"
            and horizon < str(r.get("answer_day", "")) <= anchor
        ),
        key=lambda r: str(r.get("answer_day", "")),
        reverse=True,
    )
    open_ = [
        r
        for r in rows
        if r.get("status") == "open"
        and r.get("kind") != "candidate"
        and (_day_as_date(str(r.get("day", ""))) or "") < anchor
    ]
    return answered, open_
