"""文件工具：笔记保存 + 研究报告落盘与查询（reports/）。"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import get_config


def save_notes(title: str, content: str) -> str:
    cfg = get_config()
    notes_dir = cfg.reports_dir / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)
    path = notes_dir / f"{_safe_slug(title)}.md"
    path.write_text(f"# {title}\n\n{content}\n", encoding="utf-8")
    return f"已保存到 {path}"


def save_report(report: str, query: str) -> Path:
    """把最终研究报告保存到 reports/，返回路径（文件名 = 时间戳 + 主题 slug）。"""
    cfg = get_config()
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = cfg.reports_dir / f"{stamp}_{_safe_slug(query)}.md"
    path.write_text(report, encoding="utf-8")
    return path


def list_reports() -> list[dict]:
    """列出 reports/ 下的研究报告（按修改时间倒序），供 Web/MCP 展示历史。"""
    cfg = get_config()
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    out: list[dict] = []
    for p in sorted(cfg.reports_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
        st = p.stat()
        out.append(
            {
                "name": p.name,
                "size": st.st_size,
                "mtime": st.st_mtime,
                "lines": sum(1 for _ in p.open(encoding="utf-8")),
            }
        )
    return out


def read_report(name: str) -> Optional[str]:
    """按文件名读报告原文。带路径穿越防护：只允许 reports/ 目录内的文件。"""
    cfg = get_config()
    root = cfg.reports_dir.resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _safe_slug(title: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|\s]+", "_", title).strip("_")[:40]
    return s or "note"
