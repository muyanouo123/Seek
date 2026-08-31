"""上下文压缩（学习路径第 3 步）：研究轮数多、消息太长时，把早期回合折叠成一条摘要。

为什么需要：agent 循环把每轮完整消息（含工具结果）都发给模型，长研究会把
上下文撑爆。压缩 = 把最早的几轮"收成"一条 assistant 摘要消息，只保留最近
几轮细节，模型该有的信息（facts/sources/open_questions）还在，只是不再逐字
重发。

最高危的不变量：**消息配对**。assistant 的 tool_calls 必须和随后的 tool 消息
成对出现（OpenAI 格式要求）。所以压缩只能"整块删"——一个回合的边界就是
[带 tool_calls 的 assistant] + 紧随其后的连续 tool 消息。删完后再插入一条
无 tool_calls 的 assistant 摘要，不破坏任何配对。
"""
from __future__ import annotations

import os
from typing import Optional

from agent.llm import LLM
from agent.parsing import extract_json_object

_SUMMARY_INSTRUCTION = """请把下面的"前期研究对话"压缩成一条研究笔记摘要。

只输出一个 JSON 对象，不要输出任何其他内容，格式如下：
{
  "facts": ["已确认的事实1", "事实2", ...],
  "sources": ["已查过的来源URL", ...],
  "open_questions": ["还没弄清楚/仍需验证的问题", ...]
}
要求：
- facts 概括已找到的关键信息（带上关键数据/结论），不要复述搜索过程本身
- sources 列出已经读到过、可复用的来源 URL
- open_questions 列出仍缺少、值得继续搜索的内容
"""

_PREFIX = "[此前研究压缩摘要——直接复用已确认的信息，勿重复搜索相同内容]"


def split_turns(messages: list[dict]) -> list[list[dict]]:
    """把消息从 index 2 起切成"回合"。

    回合边界：一条 assistant 消息；若它带 tool_calls，则紧随其后的连续
    tool 消息都归入本回合（闭合块）。前两条（system + user 主题）永不压缩。
    """
    turns: list[list[dict]] = []
    i = 2
    n = len(messages)
    while i < n:
        msg = messages[i]
        turn = [msg]
        i += 1
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            while i < n and messages[i].get("role") == "tool":
                turn.append(messages[i])
                i += 1
        turns.append(turn)
    return turns


def total_chars(messages: list[dict]) -> int:
    """粗略量级：content + tool 参数/结果的字符数。够触发阈值用，不必精确。"""
    total = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            total += len(c)
        for tc in m.get("tool_calls") or []:
            total += len(tc.get("function", {}).get("arguments", "") or "")
    return total


def validate_messages(messages: list[dict]) -> bool:
    """配对不变式检查（DEBUG=1 时调用）：

    1. 每条 tool 消息必须能对上一条尚在等待的 assistant.tool_calls；
    2. 结束时不允许有未回填的 tool_call_id。
    """
    open_ids: set[str] = set()
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                open_ids.add(tc.get("id"))
        elif m.get("role") == "tool":
            cid = m.get("tool_call_id")
            if cid not in open_ids:
                return False
            open_ids.discard(cid)
    return not open_ids


def compact_history(
    llm: LLM,
    messages: list[dict],
    trigger_chars: int = 60000,
    keep_turns: int = 2,
    hard_cap_chars: int = 120000,
    db_path: Optional[str] = None,
) -> tuple[list[dict], Optional[dict]]:
    """若消息太长且回合够多，把最早的回合折叠成一条摘要。

    返回 (新消息, 压缩信息 dict 或 None)。摘要调用失败时静默降级：返回原文，
    绝不中断研究。若给出 db_path，把摘要里的 facts 顺带写入跨会话记忆库
    （RAG 的写入侧；失败静默，不影响主流程）。
    """
    if total_chars(messages) < trigger_chars:
        return messages, None

    turns = split_turns(messages)
    cut_count = len(turns) - keep_turns
    if cut_count <= 0:
        return messages, None

    cut_messages: list[dict] = []
    for t in turns[:cut_count]:
        cut_messages.extend(t)
    kept_messages: list[dict] = []
    for t in turns[cut_count:]:
        kept_messages.extend(t)

    summary_msg, facts = _summarize(llm, cut_messages)
    if summary_msg is None:
        return messages, None  # 降级：不压缩

    if db_path:
        _persist_facts(messages, facts, db_path)

    new_messages = messages[:2] + [summary_msg] + kept_messages
    before = total_chars(messages)
    after = total_chars(new_messages)
    return new_messages, {
        "cut_turns": cut_count,
        "kept_turns": len(turns) - cut_count,
        "before_chars": before,
        "after_chars": after,
        "saved_chars": before - after,
    }


def _persist_facts(messages: list[dict], facts: list[str], db_path: str) -> None:
    """把压缩摘出的 facts 写进跨会话记忆库。topic = 第一条 user 消息。

    任何异常都不抛（记忆写入失败绝不阻断研究）。
    """
    if not facts:
        return
    query = next(
        (m["content"] for m in messages
         if m.get("role") == "user" and isinstance(m.get("content"), str)),
        "",
    )
    if not query:
        return
    try:
        from agent.memory_store import MemoryStore  # 延迟导入避免环

        store = MemoryStore(db_path)
        for f in facts:
            store.add_fact(query, f)
    except Exception:  # noqa: BLE001 - 记忆失败不影响研究
        return


def _summarize(llm: LLM, messages: list[dict]) -> tuple[Optional[dict], list[str]]:
    """把旧消息压成一条 assistant 摘要消息。单次非流式、无 tools 调用。

    失败返回 (None, [])，调用方据此降级为不压缩。第二个返回值是摘要里的
    facts（供跨会话记忆库写入）。
    """
    try:
        text_parts: list[str] = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, str) and c:
                text_parts.append(c)
            for tc in m.get("tool_calls") or []:
                args = tc.get("function", {}).get("arguments", "")
                if args:
                    text_parts.append(args)
        joined = "\n".join(text_parts)
        if len(joined) > 120000:  # 截尾保护，防止摘要调用自身撑爆
            joined = joined[-120000:]

        reply = llm.chat(
            [
                {"role": "system", "content": "你是研究笔记整理助手，善于从长对话里提炼要点。"},
                {"role": "user", "content": _SUMMARY_INSTRUCTION + "\n\n待压缩对话：\n" + joined},
            ],
            temperature=0.2,
        )
        data = extract_json_object(reply.content or "")
        if not data:
            return None, []

        facts = [str(x) for x in (data.get("facts") or []) if x]
        sources = [str(x) for x in (data.get("sources") or []) if x]
        open_q = [str(x) for x in (data.get("open_questions") or []) if x]

        lines = [_PREFIX, "", "已确认事实："]
        lines += [f"- {f}" for f in facts]
        if sources:
            lines += ["", "已查来源："] + [f"- {s}" for s in sources]
        if open_q:
            lines += ["", "待办/未解决问题："] + [f"- {q}" for q in open_q]
        # 用 user 角色而非 assistant：网关对 DeepSeek 思考模式要求 assistant 消息
        # 携带 reasoning_content 才能回传；摘要是我们注入的信息，不是模型思考产物，
        # 用 user 角色天然规避该校验（实测确认）。
        return {"role": "user", "content": "\n".join(lines)}, facts
    except Exception:  # noqa: BLE001 - 摘要失败不影响研究
        return None, []


def _debug_enabled() -> bool:
    return os.getenv("DEBUG", "") == "1"
