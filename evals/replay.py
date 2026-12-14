"""A replay transport: recorded SYNTHETIC model outputs served at the client-wrapper seam.

Recordings (`evals/recorded/*.json`) are written against the synthetic messy pack. They name
evidence by the words of the quote, not by ref, because refs depend on prompt order:

* ``{"quote": Q}``            ref = the block whose text contains Q; the model "says" Q
* ``{"find": S, "quote": Q}`` ref = the block containing S; the model says Q (to test rejection)
* ``{"ref": R, "quote": Q}``  literal ref (to test invented refs)
* strings starting with ``@`` (owner, question_refs, commitment_refs) are resolved the same way

The replay never touches the network and holds no client text.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from typing import Any

from src.ai.client import ModelRequest, RawResponse, ToolCall
from src.contracts import MODEL_ROUTES, LlmPurpose, LlmUsage

_BLOCK = re.compile(
    r'<untrusted_data nonce="[0-9a-f]+"((?: [a-z_]+="[^"]*")*)>\n'
    r"(.*?)"
    r'\n</untrusted_data nonce="[0-9a-f]+">',
    re.DOTALL,
)
_ATTR = re.compile(r'([a-z_]+)="([^"]*)"')


def blocks_in(text: str) -> list[tuple[dict[str, str], str]]:
    found = []
    for m in _BLOCK.finditer(text):
        attrs = {k: html.unescape(v) for k, v in _ATTR.findall(m.group(1))}
        found.append((attrs, m.group(2)))
    return found


def _texts(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, str):
            parts.append(node)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for key in ("content", "text"):
                if key in node:
                    walk(node[key])

    for message in messages:
        if message.get("role") != "system":
            walk(message.get("content"))
    return "\n".join(parts)


class ReplayTransport:
    """Serves `recording` for every request. Unrecorded scopes return an empty valid output."""

    def __init__(self, recording: Mapping[str, Any], *, tokens_per_char: float = 0.25) -> None:
        self.recording = recording
        self.tokens_per_char = tokens_per_char
        self.requests: list[ModelRequest] = []

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _ref(blocks: list[tuple[dict[str, str], str]], needle: str, prefix: str = "E") -> str:
        for attrs, text in blocks:
            ref = attrs.get("ref", "")
            if ref.startswith(prefix) and needle in text:
                return ref
        return f"{prefix}999"  # not in the prompt: the pipeline must reject it

    def _quote(
        self, item: Mapping[str, Any], blocks: list[tuple[dict[str, str], str]]
    ) -> dict[str, str]:
        quote = str(item["quote"])
        if "ref" in item:
            return {"ref": str(item["ref"]), "quote": quote}
        return {"ref": self._ref(blocks, str(item.get("find", quote))), "quote": quote}

    def _resolve(self, value: Any, blocks: list[tuple[dict[str, str], str]], prefix: str) -> Any:
        if isinstance(value, str) and value.startswith("@"):
            return self._ref(blocks, value[1:], prefix)
        return value

    # ------------------------------------------------------------------ purposes

    def _extract(self, scope: str, blocks: list[tuple[dict[str, str], str]]) -> dict[str, Any]:
        key = scope.removeprefix("extract:")
        items = []
        for raw in self.recording.get("extract", {}).get(key, {}).get("items", []):
            item = dict(raw)
            item["owner"] = self._resolve(item.get("owner"), blocks, "P")
            item["evidence"] = [self._quote(e, blocks) for e in item.get("evidence", [])]
            for name in ("due_text", "due_date", "review_text"):
                item.setdefault(name, None)
            item.setdefault("confidence", 0.9)
            items.append(item)
        return {"items": items}

    def _analyze(self, scope: str, blocks: list[tuple[dict[str, str], str]]) -> dict[str, Any]:
        question = scope.split(":")[1]
        answers = []
        for raw in self.recording.get("analyze", {}).get(question, {}).get("answers", []):
            ref = self._ref(blocks, str(raw["find"]))
            answers.append(
                {
                    "ref": ref,
                    "claim": raw.get("claim"),
                    "stance": raw.get("stance", "neutral"),
                    "quote": raw.get("quote"),
                    "self_identifying": bool(raw.get("self_identifying", False)),
                    "sensitive": bool(raw.get("sensitive", False)),
                    "detected_lang": raw.get("detected_lang", "en"),
                    "gloss_en": raw.get("gloss_en"),
                }
            )
        return {"answers": answers}

    def _synthesize(self, blocks: list[tuple[dict[str, str], str]]) -> dict[str, Any]:
        out = []
        for raw in self.recording.get("synthesize", {}).get("candidates", []):
            cand = dict(raw)
            cand["leadership_evidence"] = [
                self._quote(e, blocks) for e in raw["leadership_evidence"]
            ]
            cand["team_evidence"] = [self._quote(e, blocks) for e in raw["team_evidence"]]
            cand["question_refs"] = [
                self._resolve(v, blocks, "Q") for v in raw.get("question_refs", [])
            ]
            cand["commitment_refs"] = [
                self._resolve(v, blocks, "C") for v in raw.get("commitment_refs", [])
            ]
            out.append(cand)
        return {"candidates": out}

    def _judge(self, scope: str) -> dict[str, Any]:
        if scope.startswith("repair:"):
            repairs: Mapping[str, Any] = self.recording.get("repair", {})
            title = scope.split(":", 2)[2]
            return {"summary": str(repairs.get(title, "Restated from the quotes."))}
        title = scope.removeprefix("rejudge:").removeprefix("judge:")
        for needle, verdict in self.recording.get("judge", {}).items():
            if needle in title:
                return dict(verdict)
        return {"leadership_supported": True, "team_supported": True, "verdict": "pass"}

    # ------------------------------------------------------------------ ask

    def _ask(self, request: ModelRequest) -> RawResponse:
        convo = _texts(request.messages)
        first = str(request.messages[0]["content"])
        scripts = self.recording.get("ask", [])
        script = next((s for s in scripts if str(s["question"]) in first), None)
        if script is None:
            return self._wrap(
                request,
                json.dumps(
                    {"status": "insufficient_evidence", "sentences": [], "missing": "no script"}
                ),
            )
        index = sum(1 for m in request.messages if m.get("role") == "assistant")
        steps = script["steps"]
        step = steps[min(index, len(steps) - 1)]
        blocks = blocks_in(convo)
        if "refusal" in step:
            return self._wrap(request, "", stop="refusal")
        if "max_tokens" in step:
            return self._wrap(request, "", stop="max_tokens")
        if "raw_text" in step:
            return self._wrap(request, str(step["raw_text"]))
        if "tool_calls" in step and request.tool_choice != {"type": "none"}:
            calls = [
                ToolCall(f"toolu_{index}_{i}", c["name"], dict(c["input"]))
                for i, c in enumerate(step["tool_calls"])
            ]
            content = [
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls
            ]
            return self._wrap(request, "", stop="tool_use", calls=tuple(calls), content=content)
        final = dict(
            step.get("final", {"status": "insufficient_evidence", "sentences": [], "missing": None})
        )
        sentences = []
        for sentence in final.get("sentences", []):
            sentences.append(
                {
                    "text": sentence["text"],
                    "citations": [self._quote(c, blocks) for c in sentence["citations"]],
                }
            )
        final["sentences"] = sentences
        final.setdefault("missing", None)
        return self._wrap(request, json.dumps(final))

    # ------------------------------------------------------------------ transport API

    def create(self, request: ModelRequest) -> RawResponse:
        self.requests.append(request)
        if request.purpose is LlmPurpose.ASK_STEP:
            return self._ask(request)
        blocks = blocks_in(_texts(request.messages))
        if request.purpose is LlmPurpose.EXTRACT:
            payload = self._extract(request.scope, blocks)
        elif request.purpose is LlmPurpose.ANALYZE_ANSWERS:
            payload = self._analyze(request.scope, blocks)
        elif request.purpose is LlmPurpose.SYNTHESIZE:
            payload = self._synthesize(blocks)
        else:
            payload = self._judge(request.scope)
        return self._wrap(request, json.dumps(payload))

    def _wrap(
        self,
        request: ModelRequest,
        text: str,
        *,
        stop: str = "end_turn",
        calls: tuple[ToolCall, ...] = (),
        content: list[dict[str, Any]] | None = None,
    ) -> RawResponse:
        prompt_chars = len(request.system) + len(_texts(request.messages))
        usage = LlmUsage(
            input_tokens=int(prompt_chars * self.tokens_per_char),
            output_tokens=max(1, int(len(text) * self.tokens_per_char)),
        )
        return RawResponse(
            stop_reason=stop,
            text=text,
            tool_calls=calls,
            content=content if content is not None else [{"type": "text", "text": text}],
            usage=usage,
            model=MODEL_ROUTES[request.purpose].model,
        )
