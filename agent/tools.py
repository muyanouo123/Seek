"""工具注册表：把「工具名 <-> JSON Schema <-> 执行函数」集中在这里。

agent 循环只跟这个模块打交道：
- tool_schemas()  -> 发给模型的 tools 参数
- dispatch_tool() -> 按名字执行工具，统一返回截断后的文本结果
加新工具 = 在 _HANDLERS 加一行 + 在 REGISTRY 加一段 schema，循环不用改。
"""
from __future__ import annotations

import json
from typing import Any

from tools import browser, filesystem, search, web

REGISTRY: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "在互联网上搜索关键词，返回若干条结果的标题、链接、摘要。研究的第一步通常用它。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词，尽量具体"},
                    "max_results": {
                        "type": "integer",
                        "description": "最多返回几条结果",
                        "minimum": 1,
                        "maximum": 10,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "读取一个网页的正文文本，用于深入了解某篇资料。返回截断后的正文。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "网页完整 URL"},
                    "max_chars": {
                        "type": "integer",
                        "description": "最多保留多少字符",
                        "minimum": 1000,
                        "maximum": 30000,
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url_js",
            "description": "用无头浏览器（系统 Edge）读取网页正文，用于 fetch_url 读不到的 JS 渲染页或反爬站（如知乎、百度百科）。比 fetch_url 慢很多（约 5-40 秒），正文同样截断。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "网页完整 URL"},
                    "max_chars": {
                        "type": "integer",
                        "description": "最多保留多少字符",
                        "minimum": 1000,
                        "maximum": 30000,
                    },
                    "wait_ms": {
                        "type": "integer",
                        "description": "页面加载完成后额外等待 JS 渲染的毫秒数",
                        "minimum": 0,
                        "maximum": 15000,
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_notes",
            "description": "把研究过程中的笔记/摘要保存到本地文件（markdown）。研究进行中可以随时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "笔记标题"},
                    "content": {"type": "string", "description": "笔记内容（markdown）"},
                },
                "required": ["title", "content"],
            },
        },
    },
]

_SCHEMAS = {t["function"]["name"]: t for t in REGISTRY}


def tool_schemas() -> list[dict]:
    return list(_SCHEMAS.values())


def dispatch_tool(name: str, arguments: str, max_chars: int = 6000) -> str:
    """执行一次工具调用，把结果整理成一段文本（截断，防止把上下文撑爆）。

    任何异常都转成"错误文本"返回给模型，让它能自己决定下一步——这是 agent 容错的关键。
    """
    if name not in _SCHEMAS:
        return f"错误：未知工具 {name!r}。可用工具：{', '.join(_SCHEMAS)}"
    try:
        args = json.loads(arguments) if arguments.strip() else {}
    except json.JSONDecodeError as e:
        return f"错误：工具参数不是合法 JSON（{e}），请重新构造参数。"

    try:
        result = _HANDLERS[name](args)
    except Exception as e:  # noqa: BLE001 - 工具失败要让模型能继续
        return f"错误：工具执行失败：{type(e).__name__}: {e}"

    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n…（结果过长，已截断，剩余 {len(text) - max_chars} 字符）"
    return text


def _web_search(args: dict[str, Any]) -> list[dict[str, str]]:
    query = str(args.get("query", ""))
    n = _to_int(args.get("max_results"), 5)
    return search.web_search(query, n)


def _fetch_url(args: dict[str, Any]) -> str:
    url = str(args.get("url", ""))
    n = _to_int(args.get("max_chars"), 8000)
    return web.fetch_url(url, n)


def _fetch_url_js(args: dict[str, Any]) -> str:
    url = str(args.get("url", ""))
    n = _to_int(args.get("max_chars"), 8000)
    wait_ms = _to_int(args.get("wait_ms"), 3000)
    return browser.fetch_url_js(url, n, wait_ms)


def _save_notes(args: dict[str, Any]) -> str:
    return filesystem.save_notes(str(args.get("title", "note")), str(args.get("content", "")))


_HANDLERS: dict[str, Any] = {
    "web_search": _web_search,
    "fetch_url": _fetch_url,
    "fetch_url_js": _fetch_url_js,
    "save_notes": _save_notes,
}


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
