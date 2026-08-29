"""评测（学习路径第 4 步）：跑固定问题集，逐题记录轨迹 + 评分，汇总结果。

现在不止"记录过程"，还量化产出：
- 每题存完整轨迹到 traces.jsonl（工具调用 + 报告全文）
- 每题算 结构/引用/裁判 三维分数，写 results.json（原子替换）
- 结束时打印每题总分 + 平均分，方便"改一行提示词"前后对比

用法：python -m eval.run_eval
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

from agent.llm import LLM
from agent.loop import run_research
from config import get_config
from eval.questions import QUESTIONS
from eval.scoring import score_report

OUT_DIR = Path(__file__).resolve().parent.parent / "eval_output"


def _prepare_console() -> None:
    """Windows 控制台默认 GBK，个别字符（如 •）会编码失败崩溃，统一切 UTF-8 + 替换。"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass


_prepare_console()


def main() -> None:
    cfg = get_config()
    llm = LLM(cfg.base_url, cfg.api_key, cfg.model)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    trace_path = OUT_DIR / "traces.jsonl"
    results: list[dict] = []

    for q in QUESTIONS:
        print(f"\n=== {q} ===")
        calls: list[str] = []
        report = run_research(llm, q, on_progress=lambda name, summary: calls.append(name))

        scores = score_report(report, llm)
        record = {
            "time": datetime.now().isoformat(),
            "query": q,
            "tool_calls": calls,
            "report": report,
            "scores": scores,
        }
        with trace_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        results.append({"query": q, "scores": scores})
        print(
            f"[done] 工具调用 {len(calls)} 次：{', '.join(calls) or '无'} | "
            f"总分 {scores['total']} (结构 {scores['structure']['score']} / "
            f"引用 {scores['citations']['score']} / 裁判 {scores['judge'] and scores['judge']['score'] or 'N/A'})"
        )

    # 原子写 results.json：先写临时文件再 rename，避免中途崩溃留下半截文件
    tmp = OUT_DIR / "results.json.tmp"
    tmp.write_text(
        json.dumps({"run_at": datetime.now().isoformat(), "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(OUT_DIR / "results.json")

    avg = sum(r["scores"]["total"] for r in results) / len(results) if results else 0
    print(f"\n平均分：{avg:.1f}  （共 {len(results)} 题，详见 eval_output/results.json）")


if __name__ == "__main__":
    main()
