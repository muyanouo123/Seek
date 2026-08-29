"""MCP 服务器（学习路径第 5 步）：把深度研究 agent 暴露成 MCP 工具，供 Claude 等客户端调用。

工具：
- deep_research(topic, with_plan)：跑一轮完整研究（计划→搜索→报告），过程事件流式上报进度，返回报告 Markdown
- list_reports()：列出已保存的研究报告
- get_report(name)：读某份报告原文

传输走 stdio。⚠️ 最高危的坑：**stdout 只能输出 JSON-RPC**，
本模块（及其 import 的代码）任何 print 都会破坏协议——tools/search.py 的调试日志已改走 stderr。

mcp 包用的是 2.x：类名从 FastMCP 改成了 MCPServer，@server.tool() 装饰器用法几乎一致。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

# mcp 2.x 里存在两个 Context 类（mcp.server.context 与 mcp.server.mcpserver.context），
# 工具管理器校验 ctx 参数时只认后者。必须用 mcpserver.context.Context 做注解，
# 否则 find_context_parameter 识别不到，schema 生成会把 ctx 当普通参数炸掉。
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context

from agent.research import run_full_research
from tools import filesystem

server = MCPServer(
    "deep-research",
    title="深度研究 Agent",
    description="针对一个主题做多轮联网深度研究，产出一份带来源的 Markdown 报告。",
    version="0.1.0",
)


@server.tool(description="针对一个主题做多轮联网深度研究，返回带来源的 Markdown 研究报告。过程事件会流式上报进度。")
async def deep_research(topic: str, *, with_plan: bool = True, ctx: Context) -> str:
    """跑完整研究。研究在后台线程执行，事件循环这边轮询事件列表并上报进度。

    ctx 调用都发生在事件循环线程（轮询循环里），后台线程只往 list append，
    避免跨线程操作连接对象。研究耗时通常几分钟，期间逐条上报关键动作。
    """
    events: list[dict[str, Any]] = []

    def on_event(ev: dict[str, Any]) -> None:
        events.append(ev)

    # run_full_research 是同步阻塞的（内部还会跑 LLM 流式），放线程池跑，
    # 不让 MCP 的事件循环卡住。
    task = asyncio.create_task(
        asyncio.to_thread(run_full_research, topic, on_event, None, None, with_plan)
    )

    # 轮询期间上报"关键动作"；final_delta 正文太碎，跳过不刷屏。
    # 用 report_progress（标准进度机制，不带已废弃的 logging capability）。
    # total 传 None = 不确定进度（研究总步数事前未知），客户端显示为活动条。
    sent = 0
    steps = 0
    while not task.done():
        await asyncio.sleep(0.5)
        while sent < len(events):
            ev = events[sent]
            sent += 1
            t = ev["type"]
            if t == "plan_loaded":
                await ctx.report_progress(5, None, f"研究计划：{len(ev['questions'])} 个子问题")
            elif t == "tool_call":
                steps += 1
                await ctx.report_progress(float(steps), None, f"工具调用：{ev['tool']}（第 {ev['iteration']} 轮）")
            elif t == "compact":
                await ctx.report_progress(float(steps), None, f"上下文压缩：节省 {ev['saved_chars']} 字符")
            elif t == "saved":
                await ctx.report_progress(95, None, f"报告已保存：{ev.get('path')}")

    stats = await task
    report = stats.get("report") or next(
        (e["content"] for e in events if e["type"] == "report"),
        "（研究未产生报告）",
    )
    return report


@server.tool(description="列出已保存的研究报告（名称/大小/保存时间），按时间倒序。")
def list_reports() -> str:
    reports = filesystem.list_reports()
    if not reports:
        return "（暂无报告）"
    lines = []
    for r in reports:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["mtime"]))
        lines.append(f"- {r['name']}（{r['size']} 字节，{stamp}）")
    return "\n".join(lines)


@server.tool(description="读取某份研究报告的完整 Markdown 内容。")
def get_report(name: str) -> str:
    content = filesystem.read_report(name)
    if content is None:
        return f"错误：找不到报告 {name!r}。可先用 list_reports 查看有哪些。"
    return content


def main() -> None:
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    main()
