# AI 深度研究 Agent

一个**手写**的（零 agent 框架）深度研究 Agent：给它一个主题，它自己制定研究计划、反复搜索和阅读网页、最后输出一篇带引用链接的 Markdown 研究报告。

> 这个项目的目的是**搞懂 agent 原理**，所以核心的工具调用循环只有十几行、全部逻辑都在本地，你可以从第一行读到最后一行，不需要依赖任何编排平台。唯一的"平台依赖"就是模型 API 本身。

## 三种用法

```bash
# 1. 命令行：跑一次完整研究，报告打印到终端（也会存到 reports/）
python main.py "介绍一下 MCP（Model Context Protocol）是什么，为什么重要"

# 2. Web 界面：浏览器里输入主题，实时看计划/工具调用/报告流式生成
python -m uvicorn web.app:app --host 127.0.0.1 --port 8001
# 打开 http://127.0.0.1:8001
#   前端开发模式（改样式热更新）：
#     cd webui && npm install && npm run dev   # Vite 默认 5173，/api 已代理到 8001

# 3. MCP 服务器：把 agent 包装成 MCP 工具，供 Claude 等客户端调用
python mcp_server.py
#   Claude Desktop / Claude Code 配置（以 Claude Code 为例）：
#   claude mcp add deep-research -- python "G:\Aiagent1\mcp_server.py"
```

## 快速开始

```bash
# 1. 建虚拟环境并安装依赖（Windows）
python -m venv .venv
.venv\Scripts\activate        # PowerShell 用 .venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. 配置模型：复制 .env.example 为 .env，填上你的 API Key
copy .env.example .env

# 3. 前端依赖（只 Web 用法需要）
cd webui && npm install && cd ..
```

## 目录结构

```
Aiagent1/
├── main.py                 # 入口：命令行运行一次完整研究
├── config.py               # 从 .env 读取配置（模型/搜索/压缩/Web）
├── agent/
│   ├── llm.py              # LLM 封装：流式 + function calling（最小封装）
│   ├── prompts.py          # 系统提示词模板
│   ├── planner.py          # 研究计划：先想清楚要查什么（JSON 解析在 parsing.py）
│   ├── parsing.py          # 公共 JSON 解析（planner/memory/scoring 共用）
│   ├── loop.py             # ★ 核心：事件驱动的工具调用循环
│   ├── memory.py           # 上下文压缩：长研究不爆 context（第 3 步）
│   ├── memory_store.py     # 跨会话研究记忆（RAG）：facts/报告入库 + BM25 检索
│   ├── research.py         # 完整研究编排：计划→循环→落盘→事件收尾
│   └── tools.py            # 工具注册表：名字 <-> JSON Schema <-> 执行函数
├── tools/
│   ├── search.py           # 搜索工具（duckduckgo / bing / auto 三后端）
│   ├── web.py              # 网页正文读取（httpx + selectolax）
│   └── filesystem.py       # 笔记 + 报告落盘/查询（save_report/list_reports/read_report）
├── web/
│   └── app.py              # FastAPI 后端：SSE 事件流 + JobManager 线程管理（第 5 步）
├── webui/                  # Vue 3 + Vite + TS 前端（第 5 步）
├── eval/
│   ├── questions.py        # 评测用固定问题集
│   ├── scoring.py          # 结构/引用/裁判 三维评分（第 4 步）
│   └── run_eval.py         # 跑问题集 → 每题分数 → eval_output/results.json
├── mcp_server.py           # MCP 服务器：deep_research / list_reports / get_report（第 5 步）
├── reports/                # 自动生成的研究报告
├── data/                   # 跨会话记忆库（agent_memory.db，运行时生成，已 gitignore）
├── eval_output/            # 评测轨迹（JSONL）+ 分数（results.json）
└── .env.example            # 配置模板（复制为 .env 使用）
```

## 核心：循环长什么样

`agent/loop.py` 里的 `run_research_stream()`，骨架就这些：

```python
for step in range(max_iterations):
    reply = llm.chat_stream(messages, tools=TOOL_SCHEMAS)  # ① 流式发，让模型决定：答 or 调工具
    messages.append(assistant_message(reply))

    if not reply.tool_calls:                      # ② 模型不再调工具 -> 这就是最终答案
        return reply.content

    for tc in reply.tool_calls:                   # ③ 逐个执行工具，把结果喂回去
        result = dispatch_tool(tc.name, tc.arguments)
        messages.append(tool_message(tc.id, result))  #    （带 tool_call_id，模型才能对上）

    messages, info = compact_history(llm, messages, ...)  # ④ 太长就压缩早期回合
```

这就是"agent 循环"的全部机制：**发消息 → 执行工具 → 回填结果 → 再发**，直到模型认为信息够了。所谓"Agentic"，本质就是这个循环 + 设计良好的工具。

## 智能化的三块（学习路径）

### ① 上下文压缩（agent/memory.py）
长研究把每轮完整消息（含工具结果）都发给模型，context 会被撑爆。压缩 = 把最早几轮**整块折叠**成一条摘要（facts/sources/open_questions），只留最近 2 轮细节。

最高危的不变量：**消息配对**——assistant 的 tool_calls 必须和随后的 tool 消息成对出现（OpenAI 格式硬性要求），所以压缩只能"整块删"：一个回合的边界是 `[带 tool_calls 的 assistant] + 连续 tool 消息`。删除后插入一条 `role:"user"` 摘要（用 user 而非 assistant 是因为 DeepSeek 思考模式要求回传时带 reasoning_content，我们用注入信息规避）。

### ② eval 评分（eval/scoring.py）
总分 = 0.3×结构分 + 0.3×引用分 + 0.4×裁判分。结构分看"结论摘要/正文/参考资料"是否齐全；引用分看去重来源 URL 数量；裁判分让模型自己当评审给覆盖度/事实性打分。跑 `python -m eval.run_eval`，输出每题分数 + 平均分，量化"改一行提示词到底有没有变好"。

### ③ 前端 + MCP（web/ + webui/ + mcp_server.py）
- **Web**：FastAPI 每任务一个后台线程，事件 append 到列表（GIL 安全），SSE 流式推给前端；支持 `Last-Event-ID` 断线重连回放；关掉页面研究不中断，报告照存。
- **MCP**：`deep_research`（带进度上报）/ `list_reports` / `get_report` 三个工具，stdio 传输。⚠️ MCP 下 stdout 只能走 JSON-RPC，所以所有调试日志都走 stderr（search.py 已处理）。

### ④ 跨会话研究记忆（agent/memory_store.py，第 6 步）
研究**会忘事**：每次研究都是空白的，之前查过的事实、写过的报告下次还要从头搜。RAG 的闭环是：

- **写入侧**：① 上下文压缩时，从摘要里抠出的 `facts` 逐条存入 sqlite（`data/agent_memory.db`）；② 每次完成的最终报告也整体存一份。
- **检索侧**：新一轮研究开局，用 **BM25** 按当前主题检索最相关的历史 facts/报告片段，作为"已有研究积累"注入系统提示词，告诉模型"相关且可信就直接复用、别再搜一遍"。
- **为什么用 BM25 不用向量**：内网网关（DeepSeek 系）不提供 `/embeddings`，本地再挂 BGE 对个人项目是额外负担；记忆条目都是短文本，中文 bigram + ASCII 整词的关键词命中已经够准，而且**检索零 token、零网络、离线可用**。
- **开关**：`RAG_ENABLED=0` 完全关闭（恢复旧行为）；CLI 直接 `python main.py --no-rag "主题"`。注入数量用 `RAG_TOP_FACTS` / `RAG_TOP_REPORTS` 控制。检索到命中时，SSE 会发一条 `memory_hits` 事件（含命中数与来源主题）。

## 配置：支持哪些模型

`.env` 里配的是 **OpenAI 兼容**接口，国内主流供应商都能用：

| 供应商 | `OPENAI_BASE_URL` | `OPENAI_MODEL` 示例 |
| --- | --- | --- |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 豆包（火山方舟） | `https://ark.cn-beijing.volces.com/api/v3` | 你的推理接入点 `ep-xxx` |
| SiliconFlow | `https://api.siliconflow.cn/v1` | `deepseek-ai/DeepSeek-V3` |

搜索后端：`SEARCH_BACKEND=auto`（默认先试 duckduckgo，失败自动回退 bing）。网络环境下某个后端不稳就手动改成 `bing` 或 `duckduckgo`。

## 学习路径（建议按顺序）

- [x] **第 1 步**：读懂 `agent/loop.py` 和 `agent/llm.py`——循环机制本身
- [x] **第 2 步**：在 `tools/` 加你自己的工具（例：读 PDF、查数据库、跑爬虫），然后在 `agent/tools.py` 注册
- [x] **第 3 步**：记忆/状态——`agent/memory.py` 上下文压缩，长研究不爆 context
- [x] **第 4 步**：评测——`eval/scoring.py` 三维评分 + `python -m eval.run_eval`
- [x] **第 5 步**：工具走 MCP 标准（`mcp_server.py`）+ 前端界面（`web/` + `webui/`）
- [x] **第 6 步**：跨会话记忆（RAG）——`agent/memory_store.py` BM25 检索历史 facts/报告，开局注入提示词复用

## 已知局限

- **报告写入端同时只跑一个**：Web 后端与 MCP 若同时落盘报告，文件名靠时间戳+slug 区分，一般不会冲突；但同一个 reports/ 目录若被多个进程写，历史列表可能短暂不一致。
- **RAG 是关键词检索，不是语义检索**：记忆条目越多、主题越宽泛时，`RAG_TOP_FACTS`/`RAG_TOP_REPORTS` 越大，开局注入的提示词越长（会占一点上下文）。对"物料编码/供应商名/专有名词"这类标识符，关键词反而比语义更准；若以后想换成向量检索，`agent/memory_store.py` 的 `search()` 是唯一需要动的点（表结构不变）。
- **前端是生产构建**（vite build 产物挂 FastAPI）；开发时改 `webui/` 用 `npm run dev` 走 5173 端口 + 代理，不需要重启后端。
- **MCP 的 deep_research 是阻塞式调用**：研究跑完才返回报告（过程以进度条形式上报），客户端看不到最终报告前的中间正文。

## 常见问题与扩展思路

- **某些页面读不到正文**（JS 渲染，如小红书、动态站点）：`tools/web.py` 用的是 `httpx` 抓静态 HTML。扩展方向：加一个 Playwright 版 `fetch_url_js`（你本来就熟浏览器自动化）。
- **context 撑爆**：工具结果默认截断到 6000 字符（`MAX_TOOL_RESULT_CHARS`），循环上限 20 轮（`MAX_ITERATIONS`），超了还会触发上下文压缩。
- **老 cmd 里中文乱码**：程序已把 stdout 切到 UTF-8，在 VS Code / Windows Terminal 显示正常；若在旧版 cmd 遇到乱码，先执行 `chcp 65001`。
- **想接公司内部数据**：把 HZERO/APS 查询包成工具注册进来即可——这就是当年 mom_query.py 那条链路的"agent 化"。
- **评测分数低**：先看 results.json 里 structure/citations/judge 哪项低——引用少就督促模型多带 `[来源](url)`，结构乱就改 prompts.py 里的报告模板。
