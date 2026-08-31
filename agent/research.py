"""完整研究流程编排：计划 → 工具循环 → 落盘 → 事件收尾。

Web 后端（web/app.py）和 MCP（mcp_server.py）都调用 run_full_research()，
把事件推给各自的 on_event；取消/异常都在这里统一转成事件，调用方不用处理
内部细节。
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from agent import planner
from agent.llm import LLM
from agent.loop import Cancelled, run_research_stream
from config import Config, get_config
from tools.filesystem import save_report

EventFn = Callable[[dict], None]


def run_full_research(
    query: str,
    on_event: EventFn,
    should_cancel: Optional[Callable[[], bool]] = None,
    cfg: Optional[Config] = None,
    with_plan: bool = True,
) -> dict:
    """跑完整个研究（计划→循环→落盘），返回汇总 stats。

    事件顺序（全走 on_event）：
      plan_loaded → …工具事件/流式正文… → report → saved → end
    取消时不抛异常：发 cancelled 事件后发 end，正常返回。
    """
    cfg = cfg or get_config()
    llm = LLM(cfg.base_url, cfg.api_key, cfg.model)
    t0 = time.time()

    # 阶段一：研究计划（失败直接跳过，不影响后续）
    plan = None
    if with_plan:
        try:
            plan = planner.make_plan(llm, query)
        except Exception:  # noqa: BLE001 - 计划失败不致命
            plan = None

    report: Optional[str] = None
    path = None
    iterations = 0
    compactions = 0
    cancelled = False
    error: Optional[str] = None

    def _event(ev: dict) -> None:
        nonlocal iterations, compactions
        t = ev["type"]
        if t == "report":
            iterations = ev.get("iterations", iterations)
        elif t == "compact":
            compactions += 1
        on_event(ev)

    # 阶段二 + 三：工具循环研究 → 落盘
    try:
        report = run_research_stream(
            llm, query, plan, on_event=_event, should_cancel=should_cancel, cfg=cfg
        )
    except Cancelled:
        cancelled = True
    except Exception as e:  # noqa: BLE001 - 任何异常转成 error 事件
        error = f"{type(e).__name__}: {e}"
        on_event({"type": "error", "message": error})
    else:
        if report:
            try:
                path = save_report(report, query)
                if cfg.rag_enabled:
                    _save_to_memory(cfg, query, report)
            except Exception as e:  # noqa: BLE001 - 报告没存上也不影响展示
                on_event({"type": "error", "message": f"保存报告失败：{e}"})
        on_event({"type": "saved", "path": str(path) if path else None})

    if cancelled:
        on_event({"type": "cancelled"})
    elapsed = round(time.time() - t0, 1)
    on_event(
        {
            "type": "end",
            "iterations": iterations,
            "elapsed_seconds": elapsed,
            "cancelled": cancelled,
            "error": error,
            "compactions": compactions,
        }
    )

    return {
        "report": report,
        "path": str(path) if path else None,
        "iterations": iterations,
        "elapsed_seconds": elapsed,
        "cancelled": cancelled,
        "error": error,
        "compactions": compactions,
    }


def _save_to_memory(cfg: Config, query: str, report: str) -> None:
    """把完成的报告写入跨会话记忆库（RAG 写入侧）。失败静默，不影响主流程。"""
    try:
        from agent.memory_store import MemoryStore  # 延迟导入避免环

        MemoryStore(cfg.memory_db_path).add_report(query, report)
    except Exception:  # noqa: BLE001 - 记忆写入失败不影响研究
        return
