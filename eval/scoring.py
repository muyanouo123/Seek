"""评测评分（学习路径第 4 步）：把一次研究产出量化成三个维度 + 加权总分。

评分公式：
    总分 = 0.3×结构分 + 0.3×引用分 + 0.4×裁判分

- 结构分：报告是否带标准段落（结论摘要/正文/参考资料）、标题数量、正文长度
- 引用分：去重来源 URL 数量，min(count×12.5, 100)，≥8 个来源满分
- 裁判分：让模型当裁判，给覆盖度/事实可信度打 0-10 分（复用 parsing.py 解析）
          裁判调用失败时静默降级：judge 维度作废，总分按剩余两维归一化

用途：量化"改一行提示词到底有没有变好"。跑完整套问题集后写 results.json，
     输出每题分数 + 平均分，方便前后对比。
"""
from __future__ import annotations

import re
from typing import Optional

from agent.llm import LLM
from agent.parsing import extract_json_object

# 期望的报告标准结构（对应 prompts.py 里给模型规定的三个小节）
_SECTIONS = ["结论摘要", "正文", "参考资料"]
_STRUCTURE_SECTION_POINTS = 20.0  # 三个小节都在 = 60 分

_JUDGE_SYSTEM = """你是一名严谨的研究报告评审员。你会收到一份深度研究报告，
请从两个维度打分（各 0-10 分）：
- coverage：对主题的覆盖度。是否回答了问题、信息是否充分、有没有明显遗漏。
- factuality：事实可信度。结论是否有来源支撑、是否言之有据、有没有明显臆造。

只输出一个 JSON 对象，不要输出任何其他内容：
{"coverage": 0-10, "factuality": 0-10, "comment": "一句话总评"}
"""


def _structure_score(report: str) -> dict:
    """结构分（0-100）：三个标准小节各 20 + 标题数最多 20 + 正文长度最多 20。"""
    points = 0.0
    present = {s: (f"## {s}" in report) for s in _SECTIONS}
    for s, ok in present.items():
        if ok:
            points += _STRUCTURE_SECTION_POINTS

    # 标题数：Markdown 标题越多说明组织越细（但别漏了标准结构本身就贡献的）
    headings = len(re.findall(r"^#{1,4}\s", report, re.MULTILINE))
    heading_points = min(headings * 4.0, 20.0)  # ≥5 个标题满分

    # 正文长度：≥3000 字符视为信息量充足
    length_points = min(len(report) / 3000 * 20.0, 20.0)

    total = points + heading_points + length_points
    return {
        "score": round(total, 1),
        "sections": present,
        "headings": headings,
        "chars": len(report),
    }


def _citation_score(report: str) -> dict:
    """引用分（0-100）：去重 URL 数量，≥8 个来源满分。"""
    urls = set(re.findall(r"\[[^\]]*\]\(https?://[^)]+\)", report))
    # 链接文本可能带来源名，去重按 URL 本体（取括号里的完整 URL）
    url_bodies = {re.match(r"\[[^\]]*\]\((https?://[^)]+)\)", m).group(1) for m in urls if re.match(r"\[[^\]]*\]\((https?://[^)]+)\)", m)}
    count = len(url_bodies)
    score = min(count * 12.5, 100.0)
    return {"score": round(score, 1), "unique_urls": count}


def _judge_score(llm: LLM, report: str) -> Optional[dict]:
    """裁判分：单次低温度、无工具调用，让模型打分。失败返回 None（调用方降级）。"""
    if not report.strip():
        return None
    try:
        reply = llm.chat(
            [
                {"role": "system", "content": _JUDGE_SYSTEM},
                {"role": "user", "content": "请评审以下研究报告：\n\n" + report[:12000]},
            ],
            temperature=0.0,
        )
        data = extract_json_object(reply.content or "")
        if not data:
            return None
        coverage = int(data.get("coverage") or 0)
        factuality = int(data.get("factuality") or 0)
        coverage = max(0, min(coverage, 10))
        factuality = max(0, min(factuality, 10))
        return {
            "coverage": coverage,
            "factuality": factuality,
            "comment": str(data.get("comment") or ""),
            "score": round((coverage + factuality) / 2 * 10.0, 1),  # 0-100
        }
    except Exception:  # noqa: BLE001 - 裁判失败不影响整体评测
        return None


def score_report(report: str, llm: Optional[LLM] = None) -> dict:
    """对一份报告评分，返回完整分数明细。

    llm 可传 None（纯离线跑结构分/引用分，裁判分置 None 且标记 judge_failed）。
    """
    structure = _structure_score(report)
    citations = _citation_score(report)
    judge = _judge_score(llm, report) if llm is not None else None

    if judge is not None:
        total = 0.3 * structure["score"] + 0.3 * citations["score"] + 0.4 * judge["score"]
        judge_failed = False
    else:
        # 裁判缺位时按剩余两维归一化，避免总分被压低失真
        total = (0.3 * structure["score"] + 0.3 * citations["score"]) / 0.6
        judge_failed = True

    return {
        "total": round(total, 1),
        "structure": structure,
        "citations": citations,
        "judge": judge,
        "judge_failed": judge_failed,
    }
