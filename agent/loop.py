"""★ 核心：手写的工具调用循环（零框架）。

agent 的全部秘密就在 run_research() 里，骨架只有十几行：

    发消息给模型 → 若它想调工具：逐个执行并把结果回填 → 再发
    → 直到模型不再调工具，它返回的文本就是最终答案。

阅读顺序：先读 run_research()，再读 agent/llm.py 和 agent/tools.py。

两个入口：
- run_research()           —— 薄包装，CLI/eval 用，返回报告文本
- run_research_stream()    —— 事件驱动内部实现，Web/MCP 复用，每轮流式

事件 dict 全部可 JSON 序列化，Web 端原样转 SSE：
  start / plan_loaded / assistant_turn / tool_call / tool_result /
  final_delta / report / error / cancelled
"""
from __future__ import annotations

from typing import Callable, Optional

from config import Config, get_config
from agent import prompts
from agent import tools as tool_registry
from agent.llm import LLM, ToolCall
from agent.memory import _debug_enabled, compact_history, validate_messages

# 进度回调：(工具名, 结果首行摘要) -> None，用于 CLI 展示
ProgressFn = Callable[[str, str], None]
# 事件回调：收到一个事件 dict（可 JSON 序列化），Web/CLI/MCP 各自消费
EventFn = Callable[[dict], None]


class Cancelled(Exception):
    """研究被用户取消（should_cancel 返回 True 时抛出）。"""


def _assistant_message(reply) -> dict:
    """把模型的回复构造成符合 OpenAI 格式的 assistant 消息（含 tool_calls 时）。

    DeepSeek 思考模型会在回复里带 reasoning_content（思维链），网关要求回传时
    原样带上，否则 400 拒绝——所以这里不能丢。
    """
    msg: dict = {"role": "assistant", "content": reply.content}
    if getattr(reply, "reasoning_content", None):
        msg["reasoning_content"] = reply.reasoning_content
    if reply.tool_calls:
        msg["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.arguments},
            }
            for tc in reply.tool_calls
        ]
    return msg


def _tool_message(tc: ToolCall, result: str) -> dict:
    """工具结果消息必须带 tool_call_id，模型才能把它和对应的调用对上。"""
    return {"role": "tool", "tool_call_id": tc.id, "content": result}


def _stream_turn(
    llm: LLM,
    messages: list[dict],
    on_event: Optional[EventFn],
    iteration: int,
) -> LLMReply:
    """流式发一轮（带工具），content 只在【最终回合】作为 final_delta 转发。

    本网关的模型在工具回合也会流式输出"旁白"（如"我将按计划搜索…"），
    直接转发会被误当成报告正文。因此按回合缓冲 content，结束时判断：
    - 有工具调用 → 该回合是过程回合，旁白丢弃；
    - 无工具调用 → 该回合就是最终报告，把缓冲内容分批转发（实时生成，非打字）。
    """
    content_parts: list[str] = []
    if on_event is None:
        reply = llm.chat_stream(messages, tools=tool_registry.tool_schemas())
    else:
        def on_delta(delta: str) -> None:
            content_parts.append(delta)

        reply = llm.chat_stream(
            messages, tools=tool_registry.tool_schemas(), on_delta=on_delta
        )

    if on_event is not None:
        if not reply.tool_calls and content_parts:
            # 分批转发，避免上千个小事件刷屏
            batch = ""
            for piece in content_parts:
                batch += piece
                if len(batch) >= 200:
                    on_event({"type": "final_delta", "iteration": iteration, "delta": batch})
                    batch = ""
            if batch:
                on_event({"type": "final_delta", "iteration": iteration, "delta": batch})
        on_event(
            {
                "type": "assistant_turn",
                "iteration": iteration,
                "content": reply.content,
                "tools": [tc.name for tc in reply.tool_calls],
            }
        )
    return reply


def run_research_stream(
    llm: LLM,
    query: str,
    plan: Optional[dict] = None,
    on_event: Optional[EventFn] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    cfg: Optional[Config] = None,
) -> str:
    """事件驱动的完整研究循环，返回最终报告文本。

    被取消时抛 Cancelled（调用方自行决定发不发 cancelled 事件）。
    """
    cfg = cfg or get_config()

    if on_event:
        on_event({"type": "start", "query": query})
        questions = (plan or {}).get("research_questions") or []
        if questions:
            on_event({"type": "plan_loaded", "questions": questions})

    # 计划阶段的产出注入系统提示词，让研究有方向
    plan_text = None
    if plan:
        qs = plan.get("research_questions") or []
        sq = plan.get("search_queries") or []
        lines = [f"- {q}" for q in qs]
        if sq:
            lines.append("\n建议的开局搜索词（优先使用）：")
            lines += [f"- {s}" for s in sq]
        plan_text = "要回答的子问题：\n" + "\n".join(lines)

    # 跨会话记忆检索：把历史研究里相关的 facts/报告片段注入系统提示词
    # （RAG 检索侧，纯 BM25 零 LLM；失败静默，不影响研究）
    memory_text = None
    if cfg.rag_enabled:
        try:
            from agent.memory_store import MemoryStore  # 延迟导入避免环

            hits = MemoryStore(cfg.memory_db_path).search(
                query, top_facts=cfg.rag_top_facts, top_reports=cfg.rag_top_reports
            )
        except Exception:  # noqa: BLE001 - 记忆检索失败不影响研究
            hits = []
        if hits:
            lines = ["以下条目按相关度排序，标注了来源主题："]
            for h in hits:
                label = "事实" if h["type"] == "fact" else "报告片段"
                lines.append(f"- [{label}·来自「{h['query']}」] {h['text']}")
            memory_text = "\n".join(lines)
            if on_event:
                on_event(
                    {
                        "type": "memory_hits",
                        "count": len(hits),
                        "queries": [h["query"] for h in hits[:5]],
                    }
                )

    messages = [
        {"role": "system", "content": prompts.build_system_prompt(plan_text, memory_text)},
        {"role": "user", "content": query},
    ]

    for step in range(1, cfg.max_iterations + 1):
        if should_cancel and should_cancel():
            raise Cancelled()
        reply = _stream_turn(llm, messages, on_event, step)
        messages.append(_assistant_message(reply))

        # 模型没回内容也没调工具（偶发），轻轻推一下让它继续
        if not reply.tool_calls and not (reply.content or "").strip():
            messages.append({"role": "user", "content": "请继续。"})
            continue

        # 不再调工具 -> 信息够了，返回的就是最终研究报告
        if not reply.tool_calls:
            report = reply.content or "（模型未返回内容）"
            if on_event:
                on_event({"type": "report", "content": report, "iterations": step})
            return report

        # 逐个执行工具调用，结果回填后继续下一轮
        for tc in reply.tool_calls:
            if should_cancel and should_cancel():
                raise Cancelled()
            if on_event:
                on_event(
                    {
                        "type": "tool_call",
                        "iteration": step,
                        "tool": tc.name,
                        "arguments": tc.arguments,
                    }
                )
            result = tool_registry.dispatch_tool(
                tc.name, tc.arguments, max_chars=cfg.max_tool_result_chars
            )
            summary = result.splitlines()[0][:120] if result else ""
            if on_event:
                on_event(
                    {
                        "type": "tool_result",
                        "iteration": step,
                        "tool": tc.name,
                        "summary": summary,
                        "ok": not result.startswith("错误："),
                    }
                )
            messages.append(_tool_message(tc, result))

        # 上下文压缩：消息太长且回合够多时，把最早几轮折叠成一条摘要
        # （保留最近 keep_turns 轮细节，其余收进 facts/sources/open_questions；
        #   顺带把 facts 写入跨会话记忆库，供后续研究复用）
        messages, cinfo = compact_history(
            llm,
            messages,
            trigger_chars=cfg.memory_compact_chars,
            keep_turns=cfg.memory_keep_turns,
            hard_cap_chars=cfg.memory_hard_cap_chars,
            db_path=str(cfg.memory_db_path),
        )
        if cinfo:
            if on_event:
                on_event({"type": "compact", **cinfo})
            if _debug_enabled() and not validate_messages(messages):
                raise RuntimeError("压缩后消息配对被破坏（validate_messages 失败）")

    # 达到最大轮数，强制收尾
    if should_cancel and should_cancel():
        raise Cancelled()
    force = [
        {
            "role": "user",
            "content": "已到达最大研究轮数，请基于现有信息立即输出最终研究报告。",
        }
    ]
    if on_event:
        def on_delta(delta: str) -> None:
            on_event({"type": "final_delta", "iteration": cfg.max_iterations, "delta": delta})
        reply = llm.chat_stream(messages + force, on_delta=on_delta)
    else:
        reply = llm.chat(messages + force)
    report = reply.content or "（超时，模型未返回内容）"
    if on_event:
        on_event({"type": "report", "content": report, "iterations": cfg.max_iterations})
    return report


def run_research(
    llm: LLM,
    query: str,
    plan: Optional[dict] = None,
    on_progress: Optional[ProgressFn] = None,
) -> str:
    """兼容包装：内部走事件驱动循环，把事件映射回旧的 on_progress 回调。

    CLI / eval 继续用这个入口，行为与原来一致。
    """
    holder: dict[str, str] = {}

    def on_event(ev: dict) -> None:
        t = ev["type"]
        if t == "tool_result" and on_progress:
            on_progress(ev["tool"], ev.get("summary") or "")
        elif t == "report":
            holder["report"] = ev["content"]

    try:
        run_research_stream(llm, query, plan, on_event=on_event)
    except Cancelled:
        pass
    return holder.get("report", "（研究被取消）")
