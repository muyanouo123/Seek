"""研究计划：让模型先想清楚"要查什么"，再进入工具循环。

用最宽容的方式解析模型输出的 JSON（容忍 ```json 围栏、前后杂字），
解析失败就返回 None，主流程直接跳过计划阶段——不会因为格式问题卡死。
"""
from __future__ import annotations

from typing import Optional

from agent.llm import LLM
from agent.parsing import extract_json_object

_INSTRUCTION = """请为下面的研究主题制定一份研究计划。

只输出一个 JSON 对象，不要输出任何其他内容，格式如下：
{
  "research_questions": ["子问题1", "子问题2", "子问题3"],
  "search_queries": ["初始搜索词1", "初始搜索词2"],
  "note": "你对这个主题的一句话判断（可空）"
}
要求：
- research_questions：3-6 个必须回答的子问题
- search_queries：2-4 条用来开局的搜索词，要具体、可搜索

研究主题：
"""


def make_plan(llm: LLM, query: str) -> Optional[dict]:
    reply = llm.chat(
        [{"role": "user", "content": _INSTRUCTION + query}],
        temperature=0.3,
    )
    return extract_json_object(reply.content or "")
