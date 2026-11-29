"""Model palsu untuk unit test yang menjalankan agent tanpa memanggil API."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGenerationChunk


class ScriptedModel(GenericFakeChatModel):
    """Membalas sesuai naskah dan mencatat prompt yang diterimanya di `seen`."""

    seen: list[list[BaseMessage]] = []
    # Nama tool yang ditawarkan ke model pada panggilan terakhir.
    bound_tools: list[str] = []

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> ScriptedModel:
        self.bound_tools = [
            getattr(t, "name", None) or t.get("name", "") for t in tools
        ]
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        """Dipakai saat agent di-stream (server). Bawaan GenericFakeChatModel tidak
        bisa men-stream balasan yang hanya berisi tool call."""
        self.seen.append(list(messages))
        message = next(self.messages)
        if isinstance(message, str):
            message = AIMessage(message)
        for chunk in stream_chunks(message):
            if run_manager:
                run_manager.on_llm_new_token(
                    chunk.text, chunk=ChatGenerationChunk(message=chunk)
                )
            yield ChatGenerationChunk(message=chunk)


def stream_chunks(message: AIMessage) -> list[AIMessageChunk]:
    """Pecah balasan jadi potongan per kata; potongan terakhir membawa tool call + usage."""
    words = re.findall(r"\S+\s*|\s+", message.text) or [""]
    chunks = [AIMessageChunk(content=w, id=message.id) for w in words]
    chunks[-1] = AIMessageChunk(
        content=words[-1],
        id=message.id,
        tool_call_chunks=[
            {
                "name": c["name"],
                "args": json.dumps(c["args"]),
                "id": c["id"],
                "index": i,
            }
            for i, c in enumerate(message.tool_calls)
        ],
        usage_metadata=message.usage_metadata,
        chunk_position="last",
    )
    return chunks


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
