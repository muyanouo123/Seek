"""影刀RPA 桥接：一次调用触发深度研究，阻塞等到报告落盘，返回报告全文。

用法（影刀侧二选一，都能用）：
  1) 影刀「运行Python脚本」指令：Python 路径填 %CD%\.venv\Scripts\python.exe，
     脚本路径填本文件，参数 = 研究主题
  2) 影刀「运行命令行」指令：python rpa\run_research.py "研究主题"

stdout 只输出一行 JSON（影刀侧 json.loads 解析）：
  {"code": 0, "msg": "ok",
   "data": {"job_id": "...", "path": "...", "content": "报告全文 md", "stats": {...}}}
  code!=0 表示失败，msg 是错误说明。

只用了标准库（urllib），影刀自带的精简 Python 环境也能直接跑，无需 pip install。

注意：调用前 Web 服务要先启动（run.bat 选 2，或 python -m uvicorn web.app:app --port 8001）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Optional

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8001
DEFAULT_TIMEOUT = 600  # 研究最长等 10 分钟


def _setup_console() -> None:
    """Windows 控制台默认 GBK，JSON 输出统一强制 UTF-8，影刀侧才能稳定解析。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_setup_console()


def _out(code: int, msg: str, data: Optional[dict] = None) -> int:
    """stdout 输出标准 JSON（影刀靠它拿结果），进度写 stderr 不污染 stdout。"""
    payload = {"code": code, "msg": msg, "data": data or {}}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    return code


def _http_json(method: str, url: str, payload: Optional[dict] = None,
               timeout: float = 30) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _wait_for_saved(base: str, job_id: str, timeout: float):
    """读 SSE 事件流，等到 saved（报告已落盘）/ error / cancelled / end。

    SSE 每 0.3s 有心跳，urllib 的 readline 会持续返回，不会假死。
    """
    url = f"{base}/api/research/{job_id}/events?since=0"
    req = urllib.request.Request(url, method="GET")
    req.add_header("Accept", "text/event-stream")
    deadline = time.time() + timeout

    with urllib.request.urlopen(req, timeout=max(60, timeout)) as resp:
        buf = ""
        while time.time() < deadline:
            line = resp.readline().decode("utf-8", errors="replace").rstrip("\n")
            if not line:
                continue
            if line.startswith("data: "):
                buf += line[len("data: "):] + "\n"
            elif line == "" and buf.strip():
                ev_text, buf = buf, ""
                try:
                    ev = json.loads(ev_text.strip())
                except json.JSONDecodeError:
                    continue
                t = ev.get("type")
                if t == "saved":
                    return ev, None
                if t in ("error", "cancelled", "end"):
                    return None, ev
                # 其余事件（plan/tool_call/final_delta…）只是进度，继续等
    return None, None  # 超时


def main() -> int:
    parser = argparse.ArgumentParser(description="触发深度研究并等待报告")
    parser.add_argument("query", help="研究主题，例如 MCP 是什么")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                        help=f"最长等待秒数（默认 {DEFAULT_TIMEOUT}）")
    args = parser.parse_args()

    if not args.query.strip():
        return _out(1, "研究主题不能为空")

    base = f"http://{args.host}:{args.port}"

    # 1) 服务是否在线
    try:
        _http_json("GET", f"{base}/api/health", timeout=5)
    except Exception as e:  # noqa: BLE001
        return _out(1, f"Web 服务没起来（{type(e).__name__}: {e}）。"
                        f"先运行 run.bat 选 2 启动，或 python -m uvicorn web.app:app --port {args.port}")

    # 2) 创建研究任务（后台线程，立即返回 job_id）
    try:
        res = _http_json("POST", f"{base}/api/research", {"query": args.query})
    except urllib.error.HTTPError as e:
        return _out(1, f"创建任务失败 HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
    except Exception as e:  # noqa: BLE001
        return _out(1, f"创建任务失败：{type(e).__name__}: {e}")
    job_id = res["job_id"]
    sys.stderr.write(f"[rpa] 任务已创建 job_id={job_id}，等待研究报告（最多 {args.timeout}s）\n")

    # 3) 阻塞等报告落盘
    ev, end_ev = _wait_for_saved(base, job_id, args.timeout)
    if ev is None:
        reason = (end_ev or {}).get("type", "timeout")
        msg = end_ev.get("message") if end_ev else "等待超时，研究还没完成"
        return _out(1, f"研究未产出报告（{reason}）：{msg or '未知原因'}")

    path = ev.get("path") or ""
    if not path:
        return _out(1, "服务端返回了 saved 事件但没有文件路径")

    # 4) 读报告全文
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError as e:
        return _out(1, f"报告文件读取失败：{e}")

    data = {
        "job_id": job_id,
        "path": path,
        "content": content,
        "stats": ev.get("stats", {}),
    }
    sys.stderr.write(f"[rpa] 完成，报告 {len(content)} 字符 -> {path}\n")
    return _out(0, "ok", data)


if __name__ == "__main__":
    sys.exit(main())
