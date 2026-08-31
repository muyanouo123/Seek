"""配置加载：从 .env / 环境变量读取。所有模型走 OpenAI 兼容接口，所以只有一组配置。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass  # 没装 dotenv 时直接读环境变量

BASE_DIR = Path(__file__).resolve().parent


@dataclass
class Config:
    base_url: str
    api_key: str
    model: str
    search_backend: str
    fetch_timeout: int
    max_iterations: int
    max_tool_result_chars: int
    reports_dir: Path
    # 上下文压缩
    memory_compact_chars: int = 60000
    memory_keep_turns: int = 2
    memory_hard_cap_chars: int = 120000
    # 跨会话研究记忆（RAG）：检索历史事实/报告注入开局提示词
    rag_enabled: bool = True
    rag_top_facts: int = 4
    rag_top_reports: int = 2
    memory_db_path: Path = BASE_DIR / "data" / "agent_memory.db"
    # Web 服务（默认 8001：8000 常被其他本地服务占用）
    web_host: str = "127.0.0.1"
    web_port: int = 8001


def get_config() -> Config:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit(
            "缺少 OPENAI_API_KEY。\n"
            "请把 .env.example 复制为 .env，并填入你的 API Key（见 README）。"
        )
    return Config(
        base_url=os.getenv("OPENAI_BASE_URL", "https://api.deepseek.com/v1").rstrip("/"),
        api_key=api_key,
        model=os.getenv("OPENAI_MODEL", "deepseek-chat"),
        search_backend=os.getenv("SEARCH_BACKEND", "auto").strip().lower(),
        fetch_timeout=int(os.getenv("FETCH_TIMEOUT", "15")),
        max_iterations=int(os.getenv("MAX_ITERATIONS", "20")),
        max_tool_result_chars=int(os.getenv("MAX_TOOL_RESULT_CHARS", "6000")),
        reports_dir=BASE_DIR / "reports",
        memory_compact_chars=int(os.getenv("MEMORY_COMPACT_CHARS", "60000")),
        memory_keep_turns=int(os.getenv("MEMORY_KEEP_TURNS", "2")),
        memory_hard_cap_chars=int(os.getenv("MEMORY_HARD_CAP_CHARS", "120000")),
        rag_enabled=os.getenv("RAG_ENABLED", "1").strip().lower() not in ("0", "false", "no", ""),
        rag_top_facts=int(os.getenv("RAG_TOP_FACTS", "4")),
        rag_top_reports=int(os.getenv("RAG_TOP_REPORTS", "2")),
        memory_db_path=Path(os.getenv("MEMORY_DB_PATH", str(BASE_DIR / "data" / "agent_memory.db"))),
        web_host=os.getenv("WEB_HOST", "127.0.0.1"),
        web_port=int(os.getenv("WEB_PORT", "8001")),
    )
