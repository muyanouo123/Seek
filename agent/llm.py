"""LLM 封装：只做一件事——把「消息 + 工具列表」发给模型，返回模型消息。

刻意保持最小：不含任何 agent 逻辑，agent 逻辑都在 loop.py 里。
换供应商/换 SDK 只改这个文件。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from openai import OpenAI


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON 字符串，执行时解析


@dataclass
class LLMReply:
    content: Optional[str]
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning_content: Optional[str] = None  # DeepSeek 思考模型的思维链，回传时必须原样带上

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


def _extra_field(obj, name: str) -> Optional[str]:
    """读 OpenAI SDK 对象的扩展字段（如 DeepSeek 的 reasoning_content）。

    SDK 对供应商扩展字段有两种暴露方式：直接属性 或 model_extra，都兼容。
    """
    v = getattr(obj, name, None)
    if v is None:
        try:
            v = obj.model_extra.get(name) if obj.model_extra else None
        except AttributeError:
            v = None
    return v


class LLM:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.model = model
        self.client = OpenAI(base_url=base_url, api_key=api_key, timeout=120)

    def chat(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        temperature: float = 0.2,
    ) -> LLMReply:
        kwargs: dict = {"model": self.model, "messages": messages, "temperature": temperature}
        if tools:
            kwargs["tools"] = tools
        resp = self.client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        calls = [
            ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments)
            for tc in (msg.tool_calls or [])
        ]
        return LLMReply(
            content=msg.content,
            tool_calls=calls,
            reasoning_content=_extra_field(msg, "reasoning_content"),
        )

    def chat_stream(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        temperature: float = 0.2,
        on_delta: Optional[Callable[[str], None]] = None,
    ) -> LLMReply:
        """流式版 chat：正文增量即时回调 on_delta，工具调用增量按 index 拼接后整体返回。

        网关在流式模式下的工具调用格式是分片的：
        - 第一片带 id/name/index，之后每片只有 arguments 增量；
        - 需要按 index 累积 arguments，否则拼出非法 JSON。
        结果与 chat() 一致（LLMReply），调用方无需区分流式与否。
        """
        kwargs: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
        stream = self.client.chat.completions.create(**kwargs)

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_acc: dict[int, dict] = {}  # index -> {id, name, args_parts}
        order: list[int] = []

        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta is None:
                continue
            if delta.content:
                content_parts.append(delta.content)
                if on_delta:
                    on_delta(delta.content)
            rc = _extra_field(delta, "reasoning_content")
            if rc:
                reasoning_parts.append(rc)
            for tc in delta.tool_calls or []:
                idx = tc.index if tc.index is not None else 0
                acc = tool_acc.get(idx)
                if acc is None:
                    acc = {"id": "", "name": "", "args_parts": []}
                    tool_acc[idx] = acc
                    order.append(idx)
                if tc.id:
                    acc["id"] = tc.id
                if tc.function and tc.function.name:
                    acc["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    acc["args_parts"].append(tc.function.arguments)

        calls = [
            ToolCall(
                id=acc["id"],
                name=acc["name"],
                arguments="".join(acc["args_parts"]),
            )
            for idx in order
            for acc in (tool_acc[idx],)
        ]
        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        return LLMReply(content=content or None, tool_calls=calls, reasoning_content=reasoning or None)
