"""跨会话研究记忆库（RAG 检索侧，零 LLM 依赖）。

把历史研究里沉淀的事实（压缩时提取）与最终报告（落盘时）存进 sqlite，
下次研究开局用 BM25 检索相关条目注入系统提示词，实现"复用自己的研究积累，
不重复搜索"。

为什么用 BM25 而不是向量：
- 本项目所有 LLM 走内网网关，DeepSeek 系不提供 /embeddings，本地再挂一个
  BGE 模型对个人项目是额外负担；
- 记忆条目都是短文本（单条 fact、报告片段），关键词+中文 bigram 命中已经够准；
- 检索零 token 消耗、零网络、零新依赖（sqlite3 + 标准库），离线可用。

分词策略（不引 jieba）：
- ASCII 字母数字串 → 整词（小写），覆盖物料编码 / 英文 / URL / 数字；
- 连续 CJK 字符 → 相邻双字（overlapping bigram），中文检索的经典轻量做法。
这样"DeepSeek 蒸馏技术特点" 会被切成
  ["deepseek", "蒸馏", "馏技", "技术", "术特", "特点"]，与内容条目共现即可命中。

线程模型：每个方法自开自关连接（与 engine.py 一致），Web 多线程安全。
"""
from __future__ import annotations

import math
import re
import sqlite3
from pathlib import Path

_DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "agent_memory.db"

# 检索参数（BM25 经典取值）
_K1 = 1.5
_B = 0.75
_FACT_SNIPPET = 300  # 单条 fact 注入 prompt 的最长字符
_REPORT_SNIPPET = 600  # 单份报告片段的最长字符

_CJK_RE = re.compile(r"[一-鿿]+")
_ASCII_RE = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """把一段中英混合文本切成检索 token（ASCII 整词 + CJK 相邻双字）。"""
    text = text.lower()
    tokens: list[str] = []
    pos = 0
    for m in _CJK_RE.finditer(text):
        if m.start() > pos:  # 中间的 ASCII 段
            tokens.extend(_ASCII_RE.findall(text[pos:m.start()]))
        cjk = m.group(0)
        tokens.extend(cjk[i : i + 2] for i in range(len(cjk) - 1))
        pos = m.end()
    if pos < len(text):
        tokens.extend(_ASCII_RE.findall(text[pos:]))
    return tokens


class MemoryStore:
    """研究记忆的存储 + BM25 检索。两个语料：facts（压缩沉淀）、reports（完整报告）。"""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or _DEFAULT_DB)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    # ------------------------------------------------------------ 内部

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query TEXT NOT NULL,
                    fact TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
                );
                CREATE TABLE IF NOT EXISTS reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    query TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
                );
                CREATE INDEX IF NOT EXISTS idx_facts_query ON facts(query);
                CREATE INDEX IF NOT EXISTS idx_reports_query ON reports(query);
                """
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------ 写入

    def add_fact(self, query: str, fact: str) -> bool:
        """存一条事实。内容与已有完全相同的跳过（压缩会反复产生近似事实）。"""
        fact = fact.strip()
        if not fact:
            return False
        conn = self._connect()
        try:
            dup = conn.execute("SELECT 1 FROM facts WHERE fact=?", (fact,)).fetchone()
            if dup:
                return False
            conn.execute(
                "INSERT INTO facts (query, fact) VALUES (?, ?)",
                (query[:500], fact[:2000]),
            )
            conn.commit()
            return True
        finally:
            conn.close()

    def add_report(self, query: str, content: str) -> bool:
        content = content.strip()
        if not content:
            return False
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO reports (query, content) VALUES (?, ?)",
                (query[:500], content),
            )
            conn.commit()
            return True
        finally:
            conn.close()

    # ------------------------------------------------------------ 检索

    def _corpus(self, table: str) -> list[tuple[int, str, str]]:
        """(id, query, text) 列表。两表的正文列名不同（fact / content）。"""
        col = "fact" if table == "facts" else "content"
        conn = self._connect()
        try:
            rows = conn.execute(f"SELECT id, query, {col} AS text FROM {table}").fetchall()
            return [(r["id"], r["query"], r["text"]) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _bm25_scores(query_tokens: list[str], corpus: list[tuple[int, str, str]]) -> list[tuple[int, float]]:
        """对语料算 BM25 得分，返回 (索引, 得分)。"""
        if not query_tokens or not corpus:
            return []
        n = len(corpus)
        tokenized = [tokenize(text) for (_, _, text) in corpus]
        # 文档频率 + 平均长度
        df: dict[str, int] = {}
        total_len = 0
        for toks in tokenized:
            seen: set[str] = set()
            for t in toks:
                seen.add(t)
            for t in seen:
                df[t] = df.get(t, 0) + 1
            total_len += len(toks)
        avgdl = total_len / n if n else 1.0

        scores: list[tuple[int, float]] = []
        for i, toks in enumerate(tokenized):
            dl = len(toks)
            tf: dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            score = 0.0
            for t in set(query_tokens):
                if t not in tf:
                    continue
                # 用 ln(1 + (N-df+0.5)/(df+0.5)) 这种鲁棒 idf：恒非负。
                # 经典 ln((N-df+0.5)/(df+0.5)) 在语料很小（df≈N，如单篇报告）时
                # 算成负数，会把含词的文档整条踢掉——这版不会。
                idf = math.log(1.0 + (n - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5))
                score += idf * (tf[t] * (_K1 + 1)) / (tf[t] + _K1 * (1 - _B + _B * dl / avgdl))
            if score > 0:
                scores.append((i, score))
        scores.sort(key=lambda x: x[1], reverse=True)
        return scores

    def search(
        self,
        query: str,
        top_facts: int = 4,
        top_reports: int = 2,
    ) -> list[dict]:
        """BM25 检索，返回命中列表（结构化，prompt 注入用）。

        每条: {"type": "fact"|"report", "query": 来源主题, "text": 截断后的片段}
        两个语料各自取 top，再按得分整体降序。零相关时返回空（调用方据此跳过注入）。
        """
        q_tokens = tokenize(query)
        if not q_tokens:
            return []

        hits: list[dict] = []
        for table, kind, cap in (("facts", "fact", _FACT_SNIPPET), ("reports", "report", _REPORT_SNIPPET)):
            corpus = self._corpus(table)
            limit = top_facts if kind == "fact" else top_reports
            for idx, score in self._bm25_scores(q_tokens, corpus)[:limit]:
                _, src_query, text = corpus[idx]
                snippet = text if len(text) <= cap else text[:cap] + "…"
                hits.append(
                    {
                        "type": kind,
                        "query": src_query,
                        "text": snippet,
                        "score": round(score, 2),
                    }
                )
        hits.sort(key=lambda h: h["score"], reverse=True)
        return hits

    # ------------------------------------------------------------ 管理

    def count(self) -> dict:
        conn = self._connect()
        try:
            return {
                "facts": conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
                "reports": conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0],
            }
        finally:
            conn.close()

    def clear(self) -> None:
        conn = self._connect()
        try:
            conn.executescript("DELETE FROM facts; DELETE FROM reports;")
            conn.commit()
        finally:
            conn.close()
