# -*- coding: utf-8 -*-
"""RAG 记忆库单测 —— 纯本地，零 LLM / 零网关 / 零网络。

覆盖：分词、BM25 检索排序、去重、截断、清空、提示词注入、
压缩时 facts 持久化（fake LLM）、研究循环开局检索注入（fake LLM）。

跑法（建议用项目虚拟环境，保证 agent 依赖齐全）：
    python tests/test_memory_store.py
或  .venv\\Scripts\\python tests\\test_memory_store.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.memory_store import MemoryStore, tokenize  # noqa: E402

PASSED = 0


def _prepare_console() -> None:
    """Windows 控制台默认 GBK，✓/✗/中文会编码失败，统一切 UTF-8 + 替换。"""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass


_prepare_console()


def ok(name: str, cond: bool) -> None:
    global PASSED
    assert cond, f"✗ {name}"
    PASSED += 1
    print(f"  ✓ {name}")


def test_tokenize() -> None:
    print("\n[1] 分词")
    toks = tokenize("DeepSeek 蒸馏技术特点 2024")
    ok("ASCII 整词小写", "deepseek" in toks and "2024" in toks)
    ok("CJK 相邻双字", set(toks) >= {"蒸馏", "馏技", "技术", "术特", "特点"})
    ok("无单字噪音", "特" not in toks and "技" not in toks)


def test_search_rank() -> None:
    print("\n[2] BM25 检索与排序")
    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "mem.db")
        store.add_fact("PPR管材国家标准", "PP-R 管材执行 GB/T 18742，冷热水管耐压等级 S4/S3.2/S2.5")
        store.add_fact("DeepSeek R1 特点", "DeepSeek-R1 用强化学习训练推理模型，思维链显著变长")
        store.add_fact("MCP 是什么", "MCP 是 Anthropic 提出的模型上下文协议，统一工具调用标准")
        store.add_report(
            "PPR管材国家标准",
            "## 结论摘要\nPP-R 管材执行 GB/T 18742，属无规共聚聚丙烯管。\n## 正文\n耐压等级、连接方式。",
        )

        hits = store.search("PPR 管材 执行 标准", top_facts=2, top_reports=1)
        ok("管材查询命中管材事实", hits and hits[0]["type"] == "fact" and "PP-R" in hits[0]["text"])
        ok("报告语料参与检索", any(h["type"] == "report" for h in hits))

        hits2 = store.search("DeepSeek R1 推理", top_facts=2, top_reports=1)
        ok("DeepSeek 查询命中 R1 条目", hits2 and hits2[0]["query"] == "DeepSeek R1 特点")

        hits3 = store.search("焊接工艺", top_facts=4, top_reports=2)
        ok("无关主题检索为空", hits3 == [])


def test_dedup_and_snippet() -> None:
    print("\n[3] 去重与截断")
    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "mem.db")
        f = "PP-R 管材执行 GB/T 18742，冷热水管耐压等级 S4/S3.2/S2.5"
        store.add_fact("PPR管材国家标准", f)
        store.add_fact("PPR管材国家标准", f)  # 重复
        ok("重复 fact 不重复入库", store.count()["facts"] == 1)

        store.add_fact("长文本", "长文本" + "很" * 1000)
        h = store.search("长文本", top_facts=1, top_reports=0)
        ok("长文本按上限截断", h and h[0]["text"].endswith("…") and len(h[0]["text"]) <= 301)


def test_clear() -> None:
    print("\n[4] 清空")
    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "mem.db")
        store.add_fact("x", "内容")
        store.add_report("y", "报告")
        store.clear()
        ok("清空后两表归零", store.count() == {"facts": 0, "reports": 0})


def test_prompt_injection() -> None:
    print("\n[5] 提示词注入")
    from agent.prompts import build_system_prompt

    p = build_system_prompt(plan_text="子问题", memory_text="[事实·来自「PPR管材国家标准」] PP-R 执行 GB/T 18742")
    ok("注入后含记忆段", "已有研究积累" in p and "GB/T 18742" in p)
    p2 = build_system_prompt()
    ok("无记忆时不出现记忆段", "已有研究积累" not in p2)


def test_compact_persists_facts() -> None:
    print("\n[6] 压缩时 facts 持久化（fake LLM，不联网）")
    from agent.memory import compact_history

    class FakeSummaryLLM:
        def chat(self, messages, tools=None, temperature=0.2):  # noqa: D102
            class R:
                content = (
                    '{"facts": ["PP-R 执行 GB/T 18742", "冷热水管耐压等级 S4/S3.2/S2.5"], '
                    '"sources": [], "open_questions": []}'
                )

            return R()

    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "mem.db")
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "PPR管材国家标准"},
            {
                "role": "assistant",
                "content": "x",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": '{"q":"a"}'}}
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "结果"},
            {"role": "assistant", "content": "y"},
        ]
        new, info = compact_history(FakeSummaryLLM(), messages, trigger_chars=0, keep_turns=1, db_path=str(store.db_path))
        ok("压缩确实发生", info is not None)
        ok("消息配对不破坏（system+user+摘要+保留回合）", [m["role"] for m in new] == ["system", "user", "user", "assistant"])
        ok("facts 写入记忆库", store.count()["facts"] == 2)


def test_loop_retrieval_injection() -> None:
    print("\n[7] 研究循环开局检索注入（fake LLM，不联网）")
    from agent.llm import LLMReply
    from agent.loop import run_research_stream
    from config import Config

    class FakeResearchLLM:
        def __init__(self) -> None:
            self.first_messages: list[dict] | None = None

        def chat_stream(self, messages, tools=None, temperature=0.2, on_delta=None):  # noqa: D102
            if self.first_messages is None:
                self.first_messages = list(messages)
            if on_delta:
                on_delta("测试报告")
            return LLMReply(content="测试报告", tool_calls=[])

    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "mem.db")
        store.add_fact("MCP 协议是什么", "MCP 是 Anthropic 的模型上下文协议，统一工具调用标准")
        store.add_report("MCP 深度研究", "## 结论摘要\nMCP 统一了工具调用接口\n## 参考资料\n- [MCP](https://modelcontextprotocol.io)")

        cfg = Config(
            base_url="http://127.0.0.1:1", api_key="test", model="fake", search_backend="auto",
            fetch_timeout=1, max_iterations=2, max_tool_result_chars=200,
            reports_dir=Path(d) / "reports",
            rag_enabled=True, rag_top_facts=4, rag_top_reports=2,
            memory_db_path=store.db_path,
        )
        fake = FakeResearchLLM()
        events: list[dict] = []
        report = run_research_stream(fake, "介绍 MCP 协议", plan=None, on_event=events.append, cfg=cfg)

        sys_prompt = fake.first_messages[0]["content"]
        ok("开局系统提示词含记忆段", "已有研究积累" in sys_prompt)
        ok("检索到的 MCP 内容进入提示词", "MCP" in sys_prompt and "统一" in sys_prompt)
        ok("memory_hits 事件已发出", any(e["type"] == "memory_hits" for e in events))
        ok("研究正常返回报告", report == "测试报告")


def test_disabled_rag() -> None:
    print("\n[8] RAG_ENABLED=0 时无注入")
    from agent.llm import LLMReply
    from agent.loop import run_research_stream
    from config import Config

    class FakeResearchLLM:
        def __init__(self) -> None:
            self.first_messages: list[dict] | None = None

        def chat_stream(self, messages, tools=None, temperature=0.2, on_delta=None):  # noqa: D102
            if self.first_messages is None:
                self.first_messages = list(messages)
            if on_delta:
                on_delta("报告")
            return LLMReply(content="报告", tool_calls=[])

    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "mem.db")
        store.add_fact("MCP 协议是什么", "MCP 是 Anthropic 的模型上下文协议，统一工具调用标准")

        cfg = Config(
            base_url="http://127.0.0.1:1", api_key="test", model="fake", search_backend="auto",
            fetch_timeout=1, max_iterations=2, max_tool_result_chars=200,
            reports_dir=Path(d) / "reports",
            rag_enabled=False, rag_top_facts=4, rag_top_reports=2,
            memory_db_path=store.db_path,
        )
        fake = FakeResearchLLM()
        run_research_stream(fake, "介绍 MCP 协议", plan=None, on_event=lambda _: None, cfg=cfg)
        ok("关闭后系统提示词无记忆段", "已有研究积累" not in fake.first_messages[0]["content"])


def test_full_research_report_saved() -> None:
    print("\n[9] run_full_research 完成后报告入库（fake LLM，不联网）")
    from agent.llm import LLMReply
    import agent.research
    from config import Config

    class FakeFullLLM:
        def chat(self, messages, tools=None, temperature=0.2):  # noqa: D102
            class R:
                content = None  # 计划阶段直接失败跳过，走纯研究

            return R()

        def chat_stream(self, messages, tools=None, temperature=0.2, on_delta=None):  # noqa: D102
            if on_delta:
                on_delta("最终报告")
            return LLMReply(content="## 结论摘要\nMCP 协议统一了工具调用接口\n## 正文\n这是最终报告正文。", tool_calls=[])

    with tempfile.TemporaryDirectory() as d:
        store = MemoryStore(Path(d) / "mem.db")
        cfg = Config(
            base_url="http://127.0.0.1:1", api_key="test", model="fake", search_backend="auto",
            fetch_timeout=1, max_iterations=2, max_tool_result_chars=200,
            reports_dir=Path(d) / "reports",
            rag_enabled=True, rag_top_facts=4, rag_top_reports=2,
            memory_db_path=store.db_path,
        )
        fake = FakeFullLLM()
        original_llm = agent.research.LLM
        agent.research.LLM = lambda *a, **kw: fake  # run_full_research 内部自建 LLM，换成 fake
        try:
            stats = agent.research.run_full_research(
                "介绍 MCP 协议", on_event=lambda _: None, cfg=cfg, with_plan=True
            )
        finally:
            agent.research.LLM = original_llm

        ok("报告落盘成功", stats["path"] is not None)
        ok("报告写入记忆库", store.count()["reports"] == 1)
        hits = store.search("MCP 协议", top_facts=0, top_reports=1)
        ok("新报告可被检索", hits and hits[0]["type"] == "report" and "最终报告" in hits[0]["text"])


def main() -> None:
    global PASSED
    tests = [
        test_tokenize,
        test_search_rank,
        test_dedup_and_snippet,
        test_clear,
        test_prompt_injection,
        test_compact_persists_facts,
        test_loop_retrieval_injection,
        test_disabled_rag,
        test_full_research_report_saved,
    ]
    for t in tests:
        try:
            t()
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ {t.__name__} 失败: {e}")
            raise SystemExit(1)
    print(f"\n全部通过：{PASSED} 项断言，未调用任何 LLM。")
    print("提示：真实跑一次研究（会正常消耗 token）验证闭环：")
    print('  python main.py "PPR管材国家标准"   # 先跑一次沉淀记忆')
    print('  python main.py "PPR管材执行标准"    # 再跑一次应直接复用上一条记忆')


if __name__ == "__main__":
    main()
