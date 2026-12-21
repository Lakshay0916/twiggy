"""A scripted stand-in for a tool-calling chat model."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

Step = Callable[[list[BaseMessage]], AIMessage]


class FakeChat:
    """Each call returns the next scripted message; "Done." once the script runs out."""

    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.tool_names: set[str] = set()
        self.seen: list[list[BaseMessage]] = []  # the messages of every call

    def bind_tools(self, tools: list[Any]) -> FakeChat:
        self.tool_names = {t.name for t in tools}
        return self

    async def ainvoke(self, messages: list[BaseMessage]) -> AIMessage:
        self.seen.append(list(messages))
        return self.steps.pop(0)(messages) if self.steps else AIMessage("Done.")


def call(name: str, **args: Any) -> Step:
    return lambda _: AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}])


def say(text: str) -> Step:
    return lambda _: AIMessage(text)


def tool_body(m: ToolMessage) -> dict[str, Any]:
    """The envelope in a tool message (a plain lead may come before the JSON block)."""
    content = m.content if isinstance(m.content, str) else m.content[-1]["text"]  # type: ignore[index]
    return dict(json.loads(content))


def last_tool(messages: list[BaseMessage], name_hint: str = "") -> dict[str, Any]:
    for m in reversed(messages):
        if isinstance(m, ToolMessage) and name_hint in str(m.content):
            return tool_body(m)
    raise AssertionError(f"no tool result containing {name_hint!r}")
