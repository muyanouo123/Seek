"""网页正文读取：httpx 抓静态 HTML + selectolax 提取主文本。

- fetch_url：纯 httpx，快但读不了反爬站（403）和 JS 渲染页；
  遇到反爬 403/429 自动降级到 tools/browser.py 的浏览器抓取。
- extract_page_text：共享的正文提取函数，fetch_url 和浏览器抓取共用。

局限：JS 渲染的页面（小红书、动态站点等）纯 httpx 读不到正文；
浏览器抓取能覆盖，但个别站仍会识别无头浏览器返回空正文。
"""
from __future__ import annotations

import httpx
from selectolax.parser import HTMLParser

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 只有反爬类状态码才值得降级到浏览器（404 没意义，SSL EOF 是瞬时网络问题浏览器也未必能解）
_DOWNGRADE_STATUS = {403, 429}


def fetch_url(url: str, max_chars: int = 8000) -> str:
    if not url.startswith(("http://", "https://")):
        return f"错误：URL 必须以 http:// 或 https:// 开头：{url}"
    try:
        resp = httpx.get(url, headers={"User-Agent": _UA}, timeout=20, follow_redirects=True)
        resp.raise_for_status()
    except httpx.HTTPStatusError as e:
        if e.response.status_code in _DOWNGRADE_STATUS:
            return _downgrade_to_browser(url, max_chars, e.response.status_code)
        raise
    return extract_page_text(resp.text, max_chars)


def _downgrade_to_browser(url: str, max_chars: int, status: int) -> str:
    """纯 httpx 被反爬拒绝后，改用无头浏览器重试。

    延迟导入 tools.browser，避免 web -> browser -> web 循环 import。
    """
    from tools.browser import fetch_url_js

    result = fetch_url_js(url, max_chars, wait_ms=3000)
    if result.startswith("错误："):
        return f"错误：httpx HTTP {status}，浏览器抓取也失败：{result}"
    return f"（httpx HTTP {status}，已自动改用浏览器抓取）\n{result}"


def extract_page_text(html: str, max_chars: int = 8000) -> str:
    """从原始 HTML 提取主正文文本：删噪音标签，优先 article/main/body，截断。"""
    tree = HTMLParser(html)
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
