"""搜索工具：多后端（duckduckgo / bing / auto），用 SEARCH_BACKEND 切换。

- duckduckgo：需要能访问 ddg 的网络环境
- bing：纯 httpx 抓 cn.bing.com 搜索结果页解析，多数网络环境可用
- auto（默认）：先试 ddg，失败自动回退 bing
"""
from __future__ import annotations

import os
import sys
from typing import Any

import httpx
from selectolax.parser import HTMLParser

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def web_search(query: str, max_results: int = 5) -> list[dict[str, str]]:
    backend = os.getenv("SEARCH_BACKEND", "auto").strip().lower()
    if backend == "duckduckgo":
        return _search_ddg(query, max_results)
    if backend == "bing":
        return _search_bing(query, max_results)
    # auto：优先 ddg，失败回退 bing
    try:
        return _search_ddg(query, max_results)
    except Exception as e:  # noqa: BLE001 - 搜索后端失败不影响主流程
        # 走 stderr 而非 stdout：MCP 的 stdio 传输约定 stdout 只能用于 JSON-RPC，
        # 任何额外输出都会破坏协议（最高危的坑）。
        sys.stderr.write(f"[search] duckduckgo 失败（{type(e).__name__}: {e}），回退 bing\n")
        sys.stderr.flush()
        return _search_bing(query, max_results)


def _search_ddg(query: str, max_results: int) -> list[dict[str, str]]:
    from ddgs import DDGS

    with DDGS() as ddgs:
        rows = list(ddgs.text(query, region="cn-zh", max_results=max_results))
    return [
        {
            "title": r.get("title") or "",
            "url": r.get("href") or "",
            "snippet": r.get("body") or "",
        }
        for r in rows
    ]


def _search_bing(query: str, max_results: int) -> list[dict[str, str]]:
    resp = httpx.get(
        "https://cn.bing.com/search",
        params={"q": query, "count": str(max_results)},
        headers={"User-Agent": _BROWSER_UA},
        timeout=15,
        follow_redirects=True,
    )
    resp.raise_for_status()
    tree = HTMLParser(resp.text)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for li in tree.css("li.b_algo"):
        a = li.css_first("h2 a") or li.css_first("a")
        if a is None:
            continue
        href = a.attributes.get("href", "")
        title = a.text(separator=" ", strip=True)
        # 过滤垃圾条目：无链接、无标题、重复
        if not href.startswith("http") or not title or href in seen:
            continue
        seen.add(href)
        p = li.css_first(".b_caption p") or li.css_first("p")
        snippet = p.text(separator=" ", strip=True) if p else ""
        out.append({"title": title, "url": href, "snippet": snippet})
        if len(out) >= max_results:
            break
    return out
