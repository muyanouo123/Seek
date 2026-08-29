"""浏览器抓取：Playwright + 系统 Edge 读取 JS 渲染/反爬页面的正文。

为什么需要它：tools/web.py 的 fetch_url 用纯 httpx，百度百科/知乎这类反爬站
直接 403，JS 渲染页也读不到正文。这个模块用真实浏览器（系统安装的 Edge，
channel="msedge"，不需要下载浏览器）加载页面，解决这两类问题。

线程模型（关键）：Playwright sync API 底层是 greenlet，对象绑定创建它的线程，
跨线程使用会抛 "cannot switch to a different thread"。所以不能用模块级单例，
必须用 threading.local() 做【每线程单例】：
- 每个研究 job 在自己的线程里串行执行工具，天然互不干扰；
- 每个线程懒启动自己的 Playwright + Browser（Edge 进程），线程内复用；
- 每次调用 new_context() 隔离 cookie/存储，结束后 close，浏览器进程本身复用；
- 线程退出时 weakref.finalize 自动关浏览器，防无头 Edge 进程泄漏。

容错约定（与 web.py 一致）：任何异常返回 "错误：..." 文本，绝不抛给循环。
日志走 sys.stderr（MCP 的 stdio 协议下 stdout 只能用于 JSON-RPC）。
"""
from __future__ import annotations

import sys
import threading
import time
import weakref

from tools.web import extract_page_text

_THREAD_LOCAL = threading.local()

# 真实 Edge UA（比 httpx 的假 Chrome UA 更可信，带 Edg/ 标记更真实）
_EDGE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0"
)

_GOTO_TIMEOUT_MS = 30_000        # goto 最多等 30s，超时当"部分渲染"继续
_TOTAL_DEADLINE_S = 40           # 单次抓取总耗硬上限（loop 对单工具无超时，靠这个兜底）
_MAX_WAIT_MS = 15_000            # wait_ms 上限
_DEFAULT_WAIT_MS = 3_000         # 默认等 JS 渲染 3s


def fetch_url_js(url: str, max_chars: int = 8000, wait_ms: int = _DEFAULT_WAIT_MS) -> str:
    """用无头 Edge 打开网页，等 JS 渲染后提取正文。

    返回正文文本（截断到 max_chars）；任何失败返回 "错误：..." 文本，绝不抛异常。
    """
    if not url.startswith(("http://", "https://")):
        return f"错误：URL 必须以 http:// 或 https:// 开头：{url}"

    max_chars = max(1000, min(max_chars, 30000))
    wait_ms = max(0, min(wait_ms, _MAX_WAIT_MS))
    deadline = time.monotonic() + _TOTAL_DEADLINE_S

    try:
        _playwright, browser = _get_browser()
        context = browser.new_context(
            user_agent=_EDGE_UA,
            locale="zh-CN",
            viewport={"width": 1280, "height": 800},
        )
        try:
            page = context.new_page()
            _apply_stealth(page)

            # domcontentloaded 而非 networkidle：知乎等站长轮询，networkidle 等不到
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS)
            except Exception:  # noqa: BLE001 - goto 超时/中途失败：拿部分渲染的 DOM 也算成果
                pass

            # 按总 deadline 剩余时间 clamp 等待，让 JS 把正文渲染出来
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms > 0:
                page.wait_for_timeout(min(wait_ms, remaining_ms))

            html = page.content()
            if _is_browser_error_page(html):
                return "错误：浏览器无法访问该页面（连接失败或站点拦截）"
            return extract_page_text(html, max_chars)
        finally:
            context.close()  # 每次调用独立的 cookie/存储，用完即关
    except Exception as e:  # noqa: BLE001 - 工具失败要让模型能继续
        return f"错误：浏览器抓取失败：{type(e).__name__}: {e}"


def _get_browser():
    """每线程懒加载 (playwright, browser) 单例。"""
    holder = getattr(_THREAD_LOCAL, "holder", None)
    if holder is not None:
        return holder.playwright, holder.browser

    # 延迟导入：playwright 未安装/损坏时，agent 其余功能不受影响
    from playwright.sync_api import sync_playwright

    p = sync_playwright().start()
    try:
        browser = p.chromium.launch(
            channel="msedge",  # 用系统安装的 Edge，不需要 playwright install 下载浏览器
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
    except Exception:
        p.stop()  # 启动失败，清掉再抛，让下次调用自愈重试
        del _THREAD_LOCAL.holder
        raise

    holder = _Holder(p, browser)
    _THREAD_LOCAL.holder = holder
    # 线程退出时自动关浏览器 + 停 playwright，防止研究 job 结束后泄漏无头 Edge 进程
    weakref.finalize(holder, _cleanup, p, browser)
    sys.stderr.write("[browser] 无头 Edge 已启动\n")
    sys.stderr.flush()
    return p, browser


class _Holder:
    """thread-local 里的持有者，作为 weakref.finalize 的存活锚点。"""

    # __weakref__ 必须有：__slots__ 类默认不支持弱引用，finalize 依赖它
    __slots__ = ("playwright", "browser", "__weakref__")

    def __init__(self, playwright, browser) -> None:
        self.playwright = playwright
        self.browser = browser


def _apply_stealth(page) -> None:
    """尽力而为的隐身：覆盖 webdriver 标记（headless 常被反爬据此识别）。"""
    page.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )


# Chromium 网络错误页的标记：DNS 失败/连接被拒/不安全端口等会渲染错误页而不是抛异常
_BROWSER_ERROR_MARKERS = (
    "neterror",
    "ERR_NAME_NOT_RESOLVED",
    "ERR_CONNECTION_REFUSED",
    "ERR_UNSAFE_PORT",
    "ERR_TIMED_OUT",
)


def _is_browser_error_page(html: str) -> bool:
    return any(m in html for m in _BROWSER_ERROR_MARKERS)


def _cleanup(p, browser) -> None:
    """线程退出回调：关浏览器 + 停 playwright，吞掉一切异常。"""
    try:
        browser.close()
        p.stop()
        sys.stderr.write("[browser] 无头 Edge 已关闭\n")
    except Exception:  # noqa: BLE001
        pass
    finally:
        sys.stderr.flush()
