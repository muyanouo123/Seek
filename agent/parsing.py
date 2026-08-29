"""公共 JSON 解析：宽容地从一个文本里抠出 JSON。

设计成共用模块的原因：planner（研究计划）、memory（压缩摘要）、
scoring（裁判评分）三处都要解析模型输出的 JSON，统一实现避免各写一份。

容忍点：```json 围栏、前后杂字、{{ }} 双花括号（模型可能照抄提示词模板）。
解析失败一律返回 None，调用方静默跳过——绝不因为格式问题卡死主流程。
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional


def extract_json(text: str) -> Optional[Any]:
    """从文本里提取第一个合法 JSON 对象/数组。"""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if m:
        text = m.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    candidate = text[start : end + 1]
    # 容错：模型可能照抄提示词里的 {{ }}（例如 {{...}}）
    if candidate.startswith("{{") and candidate.endswith("}}"):
        candidate = candidate[1:-1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        return None


def extract_json_object(text: str) -> Optional[dict]:
    """提取 JSON 并要求是 dict。"""
    data = extract_json(text)
    return data if isinstance(data, dict) else None
