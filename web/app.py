"""FastAPI Web 服务：给深度研究 agent 一个浏览器界面。

API：
  POST /api/research                 创建研究任务（后台线程跑），返回 {job_id}
  GET  /api/research/{id}/events     SSE 实时事件流（断线重连 + Last-Event-ID 回放）
  POST /api/research/{id}/cancel     取消任务
  GET  /api/reports                  已保存报告列表
  GET  /api/reports/{name}           报告原文
  GET  /static/*                     前端构建产物（webui/dist）

线程模型：每个 job 一个 daemon 线程。事件 append 进普通 list——CPython 的
list.append/索引在 GIL 下是原子的，SSE 协程只做"按 index 读"，无需锁，也
不需要跨线程 asyncio.Queue。客户端断开不取消研究：后台线程继续，报告照存。

启动：python -m uvicorn web.app:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

# Windows 注册表把 .js 登记成 text/plain，Starlette 会原样发给浏览器；而浏览器对
# <script type="module"> 做严格 MIME 校验，text/plain 直接拒绝执行 → 页面全黑。
# 在 import mimetypes（已从注册表初始化完毕）之后 add_type 覆盖，进程内全局生效。
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("application/json", ".js.map")

from agent.research import run_full_research
from tools.filesystem import list_reports, read_report

BASE_DIR = Path(__file__).resolve().parent.parent
DIST_DIR = BASE_DIR / "webui" / "dist"


def _prepare_console() -> None:
    """Windows 控制台默认 GBK，个别字符会编码失败崩溃，统一切 UTF-8 + 替换。"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass


_prepare_console()


@dataclass
class ResearchJob:
    job_id: str
    query: str
    status: str = "running"  # running | done | cancelled | error
    events: list[dict] = field(default_factory=list)
    report: Optional[str] = None
    path: Optional[str] = None
    error: Optional[str] = None
    stats: dict = field(default_factory=dict)
    cancel_flag: bool = False
    thread: Optional[threading.Thread] = None
    created_at: float = field(default_factory=time.time)


class JobManager:
    """任务注册表：创建任务线程，按 job_id 取任务。"""

    def __init__(self) -> None:
        self._jobs: dict[str, ResearchJob] = {}
        self._lock = threading.Lock()

    def create(self, query: str) -> ResearchJob:
        job = ResearchJob(job_id=uuid.uuid4().hex[:12], query=query)
        with self._lock:
            self._jobs[job.job_id] = job

        def _run() -> None:
            def on_event(ev: dict) -> None:
                job.events.append(ev)
                t = ev["type"]
                if t == "report":
                    job.report = ev["content"]
                elif t == "saved":
                    job.path = ev["path"]
                elif t == "error":
                    job.error = ev["message"]
                elif t == "cancelled":
                    job.status = "cancelled"

            stats = run_full_research(
                query,
                on_event=on_event,
                should_cancel=lambda: job.cancel_flag,
            )
            job.stats = stats
            if job.status == "running":
                job.status = "cancelled" if stats["cancelled"] else "done"
            job.events.append({"type": "eof"})  # 本地结束标记，不对外发送

        job.thread = threading.Thread(target=_run, name=f"research-{job.job_id}", daemon=True)
        job.thread.start()
        return job

    def get(self, job_id: str) -> Optional[ResearchJob]:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if not job:
            return False
        job.cancel_flag = True
        return True


JOB_MANAGER = JobManager()

app = FastAPI(title="Deep Research Agent", version="0.3.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 本地个人工具，开发阶段放开
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "time": time.time()}


@app.post("/api/research")
async def start_research(request: Request) -> dict:
    body = await request.json()
    query = (body.get("query") or "").strip()
    if not query:
        raise HTTPException(400, "query 不能为空")
    job = JOB_MANAGER.create(query)
    return {"job_id": job.job_id}


@app.get("/api/research/{job_id}/events")
async def research_events(job_id: str, request: Request, since: int = 0) -> StreamingResponse:
    """SSE 事件流。

    - 首连：since=0，从头放送
    - 断线重连：客户端发 Last-Event-ID=<收到的最后一个事件 id>，从其后继续
    - 事件 id = 该事件在 job.events 中的下标（0 基）
    - 客户端断开不取消任务（后台线程继续）
    """
    job = JOB_MANAGER.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")

    index = max(since, 0)
    header = request.headers.get("last-event-id")
    if header and header.isdigit():
        # 重连：从已收事件的下一条开始
        index = max(index, int(header) + 1)

    async def gen():
        i = index
        while True:
            n = len(job.events)
            if i >= n:
                # 任务已结束且事件已发完 -> 关闭连接
                if job.status in ("done", "cancelled", "error"):
                    break
            else:
                while i < len(job.events):
                    ev = job.events[i]
                    if ev.get("type") == "eof":
                        i += 1
                        continue
                    yield f"id: {i}\n"
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    i += 1
            # 心跳，防止中间代理把长连接静默掐断
            yield ": ping\n\n"
            await asyncio.sleep(0.3)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # 关掉 nginx 缓冲，让事件即时到达
        },
    )


@app.post("/api/research/{job_id}/cancel")
def cancel_research(job_id: str) -> dict:
    if not JOB_MANAGER.cancel(job_id):
        raise HTTPException(404, "任务不存在")
    return {"ok": True}


@app.get("/api/reports")
def reports() -> dict:
    return {"reports": list_reports()}


@app.get("/api/reports/{name}")
def report_detail(name: str) -> dict:
    content = read_report(name)
    if content is None:
        raise HTTPException(404, "报告不存在")
    return {"name": name, "content": content}


# 前端构建产物存在时挂载（开发模式用 Vite dev server + 代理，生产用这里）
if DIST_DIR.is_dir():
    app.mount("/", StaticFiles(directory=DIST_DIR, html=True), name="static")
else:
    @app.get("/")
    def index() -> dict:
        return {
            "message": "前端未构建。开发模式：在 webui/ 里 npm run dev（Vite 5173 代理到本服务）；"
            "生产模式：在 webui/ 里 npm run build 后重启本服务。",
            "docs": "API 见 README",
        }
