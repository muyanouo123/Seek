"""入口：python main.py "研究主题"（不带参数则交互输入）。

完整跑一遍：制定计划 → 工具循环研究 → 自动保存报告到 reports/ → 打印。
RAG 检索注入默认开启；想复现旧的"无记忆"行为，加 --no-rag。
"""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime

from rich.console import Console
from rich.panel import Panel

from agent import planner
from agent.llm import LLM
from agent.loop import run_research
from config import get_config


def _prepare_console() -> None:
    """Windows 控制台默认用 GBK，个别字符（如 • U+2022）编码失败会直接崩溃。
    统一切到 UTF-8 + 替换错误，保证任何字符都不崩（现代终端显示正常）。"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass


_prepare_console()
console = Console()


def main() -> None:
    raw_args = [a for a in sys.argv[1:] if a != "--no-rag"]
    no_rag = len(raw_args) != len(sys.argv) - 1
    query = " ".join(raw_args).strip()
    if not query:
        query = console.input("[bold]请输入研究主题：[/] ").strip()
    if not query:
        console.print("[red]主题不能为空。[/]")
        raise SystemExit(1)

    if no_rag:
        os.environ["RAG_ENABLED"] = "0"  # 必须在 get_config() 之前设置

    cfg = get_config()
    llm = LLM(cfg.base_url, cfg.api_key, cfg.model)

    console.print(Panel(f"[bold]研究主题[/]\n{query}", subtitle=f"模型: {cfg.model}", border_style="blue"))

    # 阶段一：研究计划
    with console.status("[cyan]制定研究计划…[/]"):
        plan = planner.make_plan(llm, query)
    if plan:
        qs = plan.get("research_questions") or []
        console.print(Panel("\n".join(f"- {q}" for q in qs), title="研究计划", border_style="cyan"))
    else:
        console.print("[dim]计划解析失败，直接进入研究阶段[/]")

    # 阶段二：工具循环研究
    console.print("\n[bold cyan]开始研究…[/]")
    report = run_research(llm, query, plan, on_progress=_show_progress)

    # 阶段三：保存报告
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = cfg.reports_dir / f"{stamp}_{_slug(query)}.md"
    path.write_text(report, encoding="utf-8")

    console.print(Panel(report, title="研究报告", border_style="green", width=100))
    console.print(f"[dim]已保存到: {path}[/]")


def _show_progress(name: str, summary: str) -> None:
    console.print(f"  [yellow]●[/] [cyan]{name}[/]  {summary}")


def _slug(text: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|\s]+", "_", text).strip("_")[:40]
    return s or "report"


if __name__ == "__main__":
    main()
