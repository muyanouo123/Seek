"""搜索工具：多后端（duckduckgo / bing / auto），用 SEARCH_BACKEND 切换。

- duckduckgo：需要能访问 ddg 的网络环境
- bing：纯 httpx 抓 cn.bing.com 搜索结果页解析，多数网络环境可用
- auto（默认）：先试 ddg，失败自动回退 bing
"""
from __future__ import annotations

import os
import re
import sys
from typing import Any

import httpx
from selectolax.parser import HTMLParser

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 明显的外国站国别后缀，直接过滤。
# 起因："管材"在日语里也是常用词，cn.bing 对裸词查询常把日本商铺（.co.jp 等）混进结果。
# 保守起见只列这些确定给中文研究带来不了有效资料的后缀，改这里就能增删。
_FOREIGN_SUFFIXES = (
    ".co.jp", ".jp", ".ne.jp", ".or.jp",
    ".kr", ".co.kr",
    ".in", ".co.in",
    ".de", ".fr", ".ru", ".it", ".es", ".nl", ".pl", ".br", ".mx",
)

# 日文假名（平/片假名）与韩文谚文——中文页面绝不会出现这些字符。
# 专门对付用 .com 域名掩藏的日本站（monotaro.com、kanzaipro.com 这类 TLD 过滤拦不住）。
_FOREIGN_SCRIPTS = re.compile(r"[぀-ヿㇰ-ㇿ가-힯]")


def _clean_results(results: list[dict[str, str]]) -> list[dict[str, str]]:
    """统一清洗搜索结果：去掉海外垃圾站 + 按 URL 去重，喂给模型的是干净结果。"""
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for r in results:
        url = (r.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        host = url.split("/")[2].split(":")[0].lower()
        # ① 国别后缀：.co.jp / .kr / .de 这类
        if any(host == s or host.endswith(s) for s in _FOREIGN_SUFFIXES):
            continue
        # ② 外文脚本：标题/摘要含假名或谚文（日韩站，即使域名是 .com）
        title_snip = f"{r.get('title') or ''} {r.get('snippet') or ''}"
        if _FOREIGN_SCRIPTS.search(title_snip):
            continue
        if url in seen or not r.get("title"):
            continue
        seen.add(url)
        out.append(r)
    return out


def web_search(query: str, max_results: int = 5) -> list[dict[str, str]]:
    backend = os.getenv("SEARCH_BACKEND", "auto").strip().lower()
    if backend == "duckduckgo":
        return _clean_results(_search_ddg(query, max_results))
    if backend == "bing":
        return _clean_results(_search_bing(query, max_results))
    # auto：优先 ddg，失败回退 bing
    try:
        return _clean_results(_search_ddg(query, max_results))
    except Exception as e:  # noqa: BLE001 - 搜索后端失败不影响主流程
        # 走 stderr 而非 stdout：MCP 的 stdio 传输约定 stdout 只能用于 JSON-RPC，
        # 任何额外输出都会破坏协议（最高危的坑）。
        sys.stderr.write(f"[search] duckduckgo 失败（{type(e).__name__}: {e}），回退 bing\n")
        sys.stderr.flush()
        return _clean_results(_search_bing(query, max_results))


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
