"""Model palsu untuk unit test yang menjalankan agent tanpa memanggil API."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage


class ScriptedModel(GenericFakeChatModel):
    """Membalas sesuai naskah dan mencatat prompt yang diterimanya di `seen`."""

    seen: list[list[BaseMessage]] = []

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ScriptedModel:
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def scripted(replies: list[AIMessage]) -> ScriptedModel:
    model = ScriptedModel(messages=iter(replies))
    model.seen = []
    return model


def write_call(path: str, content: str) -> AIMessage:
    """Balasan model yang memanggil `write_file`."""
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "write_file",
                "args": {"file_path": path, "content": content},
                "id": f"call-{abs(hash((path, content)))}",
            }
        ],
    )
