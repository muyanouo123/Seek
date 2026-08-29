"""网页正文读取：httpx 抓静态 HTML + selectolax 提取主文本。

局限：JS 渲染的页面（小红书、动态站点等）读不到正文。
扩展方向：加一个 Playwright 版 fetch_url_js —— 这正好是 README 学习路径第 2 步的练手题。
"""
from __future__ import annotations

import httpx
from selectolax.parser import HTMLParser

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def fetch_url(url: str, max_chars: int = 8000) -> str:
    if not url.startswith(("http://", "https://")):
        return f"错误：URL 必须以 http:// 或 https:// 开头：{url}"
    resp = httpx.get(url, headers={"User-Agent": _UA}, timeout=20, follow_redirects=True)
    resp.raise_for_status()

    tree = HTMLParser(resp.text)
    for tag in tree.css(
        "script, style, noscript, svg, nav, footer, header, aside, form, button, iframe"
    ):
        tag.decompose()

    main = tree.css_first("article") or tree.css_first("main") or tree.css_first("body")
    if main is None:
        return "无法提取正文（页面结构异常）。"

    text = main.text(separator="\n", strip=True)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    body = "\n".join(lines)

    if len(body) > max_chars:
        body = body[:max_chars] + f"\n…（正文过长，已截断，剩余 {len(body) - max_chars} 字符）"
    return body or "（页面没有可提取的文本内容）"
