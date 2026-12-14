"""The ONLY place that calls the Anthropic SDK (D-53, SPEC §6).

Layers:

* `AnthropicTransport`: builds the request (route, effort, max_tokens, structured output,
  prompt caching) and maps the SDK response into a plain `RawResponse`. Never sends sampling
  parameters. Tests and the offline eval gate swap in a replay transport at this seam.
* `LlmClient`: budget check, `llm_cache` lookup, telemetry (`llm_calls` row, `TraceEvent`),
  validation of the structured output, `input_to` lineage, and bounded parallel batches.

Nothing here logs prompts, outputs or customer text; failures log `error_type` only.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from src.contracts import (
    MODEL_ROUTES,
    LineageRelation,
    LlmPurpose,
    LlmStatus,
    LlmUsage,
    NodeType,
    Settings,
    TraceEvent,
    cost_usd,
    new_opaque_id,
    node_key,
    utc_now_iso,
)

from .schemas import schema_for, schema_hash

_TRACE = logging.getLogger("ft.trace")
_SDK_LOG_ENV = "ANTHROPIC_LOG"  # the SDK debug switch; it would write prompts to the log
PARALLEL_CALLS = 4
REQUEST_TIMEOUT_S = 60.0
CONNECT_TIMEOUT_S = 5.0


# --------------------------------------------------------------------------- request / response


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """One model call, independent of the SDK. `scope` is for tests and replay only."""

    purpose: LlmPurpose
    scope: str
    model: str
    effort: str
    max_tokens: int
    system: str
    messages: list[dict[str, Any]]
    schema: dict[str, Any] | None
    tools: list[dict[str, Any]] | None = None
    tool_choice: dict[str, str] | None = None
    cache_conversation: bool = False  # top-level cache_control (growing Ask conversation)
    timeout_s: float | None = None  # hard wall-clock bound for this one call (Ask deadline)


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RawResponse:
    stop_reason: str | None
    text: str
    tool_calls: tuple[ToolCall, ...]
    content: list[dict[str, Any]]  # assistant blocks as plain dicts, to replay in a tool loop
    usage: LlmUsage
    model: str


class Transport(Protocol):
    def create(self, request: ModelRequest) -> RawResponse: ...


# --------------------------------------------------------------------------- the SDK transport


def map_usage(usage: Any) -> LlmUsage:
    """SDK usage -> LlmUsage, splitting cache writes by TTL when the API reports it."""
    total_writes = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    detail = getattr(usage, "cache_creation", None)
    w5 = getattr(detail, "ephemeral_5m_input_tokens", None)
    w1 = getattr(detail, "ephemeral_1h_input_tokens", None)
    if w5 is None and w1 is None:
        w5, w1 = total_writes, 0
    return LlmUsage(
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        cache_write_5m_tokens=int(w5 or 0),
        cache_write_1h_tokens=int(w1 or 0),
        cache_read_tokens=int(getattr(usage, "cache_read_input_tokens", 0) or 0),
    )


class AnthropicTransport:
    """Zero-config SDK client. `api_key` comes from `contracts.Settings().anthropic_api_key`;
    when None the SDK resolves its own credentials (an `ant auth login` profile)."""

    def __init__(self, api_key: str | None = None, *, sdk: Any | None = None) -> None:
        self._api_key = api_key
        self._sdk = sdk

    def _client(self) -> Any:
        if self._sdk is None:
            if os.environ.get(_SDK_LOG_ENV, "").lower() == "debug":
                raise RuntimeError("SDK debug logging would write prompts and is not allowed")
            import anthropic

            timeout = anthropic.Timeout(REQUEST_TIMEOUT_S, connect=CONNECT_TIMEOUT_S)
            self._sdk = (
                anthropic.Anthropic(api_key=self._api_key, timeout=timeout, max_retries=2)
                if self._api_key
                else anthropic.Anthropic(timeout=timeout, max_retries=2)
            )
        return self._sdk

    @staticmethod
    def build_kwargs(request: ModelRequest) -> dict[str, Any]:
        """Exactly what is sent. No sampling parameters, no explicit thinking setting."""
        output_config: dict[str, Any] = {"effort": request.effort}
        if request.schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.schema}
        kwargs: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            # Stable prefix first: instructions, then (per call) the customer-data blocks.
            "system": [
                {
                    "type": "text",
                    "text": request.system,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": request.messages,
            "output_config": output_config,
        }
        if request.tools:
            kwargs["tools"] = request.tools
        if request.tool_choice is not None:
            kwargs["tool_choice"] = request.tool_choice
        if request.cache_conversation:
            kwargs["cache_control"] = {"type": "ephemeral"}
        return kwargs

    def create(self, request: ModelRequest) -> RawResponse:
        client = self._client()
        if request.timeout_s is not None:  # no SDK retries inside a deadline-bound call
            client = client.with_options(timeout=request.timeout_s, max_retries=0)
        message = client.messages.create(**self.build_kwargs(request))
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        content: list[dict[str, Any]] = []
        for block in message.content:
            content.append(block.model_dump(mode="json", exclude_none=True))
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(block.id, block.name, dict(block.input)))
        return RawResponse(
            stop_reason=message.stop_reason,
            text="".join(text_parts),
            tool_calls=tuple(calls),
            content=content,
            usage=map_usage(message.usage),
            model=str(message.model),
        )


# --------------------------------------------------------------------------- the client


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """One input of a call: its lineage node and a fingerprint of its content."""

    node: str
    sha256: str


@dataclass(frozen=True, slots=True)
class CallSpec:
    purpose: LlmPurpose
    scope: str  # opaque label used by tests and replay; never sent, never logged
    system: str
    user: str
    schema_model: type[BaseModel]
    prompt_version: str
    inputs: Sequence[Fingerprint]
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class CallResult:
    status: LlmStatus
    parsed: BaseModel | None
    cache_key: str
    served_from_cache: bool
    cost_usd: float = 0.0


def cache_key_for(spec: CallSpec, model: str) -> str:
    """SPEC §6.2: purpose | model | prompt version | schema hash | ordered inputs | params.
    Never the rendered prompt and never the nonce."""
    parts = [
        spec.purpose.value,
        model,
        spec.prompt_version,
        schema_hash(spec.schema_model),
        ",".join(f"{f.node}@{f.sha256}" for f in spec.inputs),
        json.dumps(dict(spec.params), sort_keys=True, separators=(",", ":")),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


class LlmClient:
    """Budgeted, cached, telemetered access to the model for one derive run or Ask answer."""

    def __init__(
        self,
        conn: Any,
        *,
        transport: Transport,
        budget_usd: float,
        run_id: str | None = None,
        request_id: str | None = None,
        cache_enabled: bool = True,
        parallel: int = PARALLEL_CALLS,
    ) -> None:
        self.conn = conn
        self.transport = transport
        self.budget_usd = budget_usd
        self.run_id = run_id
        self.request_id = request_id
        self.cache_enabled = cache_enabled
        self.parallel = max(1, parallel)
        self.spent_usd = 0.0
        self.api_calls = 0
        self.budget_hit = False
        self.call_ids: list[str] = []

    # ------------------------------------------------------------------ telemetry

    def _record(
        self,
        *,
        purpose: LlmPurpose,
        model: str,
        status: LlmStatus,
        usage: LlmUsage,
        latency_ms: int,
        cached: bool,
        step: int | None = None,
    ) -> float:
        usd, known = (0.0, True) if cached else cost_usd(model, usage)
        call_id = new_opaque_id()
        self.conn.execute(
            "INSERT INTO llm_calls (call_id, run_id, request_id, purpose, model, step,"
            " input_tokens, output_tokens, cache_write_tokens, cache_read_tokens, cost_usd,"
            " price_known, latency_ms, served_from_cache, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                call_id,
                self.run_id,
                self.request_id,
                purpose.value,
                model,
                step,
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_write_5m_tokens + usage.cache_write_1h_tokens,
                usage.cache_read_tokens,
                usd,
                int(known),
                latency_ms,
                int(cached),
                status.value,
                utc_now_iso(),
            ),
        )
        self.conn.commit()
        self.call_ids.append(call_id)
        self.spent_usd += usd
        self._trace(purpose, model, status, usage, latency_ms, usd)
        return usd

    def _trace(
        self,
        purpose: LlmPurpose,
        model: str,
        status: LlmStatus,
        usage: LlmUsage,
        latency_ms: int,
        usd: float,
        error_type: str | None = None,
    ) -> None:
        try:
            event = TraceEvent(
                event="budget_exceeded" if status is LlmStatus.BUDGET_EXCEEDED else "llm_call",
                ts=utc_now_iso(),
                request_id=self.request_id,
                run_id=self.run_id,
                purpose=purpose,
                model=model,
                outcome=status.value,
                error_type=error_type,
                duration_ms=latency_ms,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_5m_tokens + usage.cache_write_1h_tokens,
                cost_usd=usd,
            )
        except ValidationError:
            return
        _TRACE.info(event.to_log())

    # ------------------------------------------------------------------ budget and execution

    def over_budget(self) -> bool:
        return self.spent_usd >= self.budget_usd

    def execute(
        self,
        request: ModelRequest,
        *,
        schema_model: type[BaseModel] | None,
        step: int | None = None,
        allow_tool_calls: bool = False,
    ) -> tuple[LlmStatus, RawResponse | None, BaseModel | None]:
        """Budget check, one transport call, status mapping, validation, one llm_calls row."""
        route_model = request.model
        if self.over_budget():
            self.budget_hit = True
            self._record(
                purpose=request.purpose,
                model=route_model,
                status=LlmStatus.BUDGET_EXCEEDED,
                usage=LlmUsage(),
                latency_ms=0,
                cached=False,
                step=step,
            )
            return LlmStatus.BUDGET_EXCEEDED, None, None
        started = time.monotonic()
        try:
            raw = self._create(request)
        except Exception as exc:  # noqa: BLE001  # SDK, network or replay failure: never crash
            latency = int((time.monotonic() - started) * 1000)
            self._record(
                purpose=request.purpose,
                model=route_model,
                status=LlmStatus.ERROR,
                usage=LlmUsage(),
                latency_ms=latency,
                cached=False,
                step=step,
            )
            self._trace(
                request.purpose,
                route_model,
                LlmStatus.ERROR,
                LlmUsage(),
                latency,
                0.0,
                error_type=type(exc).__name__,
            )
            return LlmStatus.ERROR, None, None
        return self._finish(request, raw, started, schema_model, step, allow_tool_calls)

    def _create(self, request: ModelRequest) -> RawResponse:
        """One transport call; with `timeout_s` it is also bounded here, whatever the transport."""
        if request.timeout_s is None:
            return self.transport.create(request)
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(self.transport.create, request)
        try:
            return future.result(timeout=max(0.0, request.timeout_s))
        except FutureTimeout as exc:
            raise TimeoutError("deadline reached") from exc
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _finish(
        self,
        request: ModelRequest,
        raw: RawResponse,
        started: float,
        schema_model: type[BaseModel] | None,
        step: int | None,
        allow_tool_calls: bool,
    ) -> tuple[LlmStatus, RawResponse | None, BaseModel | None]:
        latency = int((time.monotonic() - started) * 1000)
        parsed: BaseModel | None = None
        if raw.stop_reason == "refusal":
            status = LlmStatus.REFUSAL
        elif raw.stop_reason == "max_tokens":
            status = LlmStatus.MAX_TOKENS
        elif (allow_tool_calls and raw.tool_calls) or schema_model is None:
            status = LlmStatus.OK
        else:
            try:
                parsed = schema_model.model_validate_json(raw.text)
                status = LlmStatus.OK
            except ValidationError:
                status = LlmStatus.INVALID_OUTPUT
        self.api_calls += 1
        self._record(
            purpose=request.purpose,
            model=raw.model or request.model,
            status=status,
            usage=raw.usage,
            latency_ms=latency,
            cached=False,
            step=step,
        )
        return status, raw, parsed

    # ------------------------------------------------------------------ cached structured calls

    def request_for(self, spec: CallSpec) -> ModelRequest:
        route = MODEL_ROUTES[spec.purpose]
        return ModelRequest(
            purpose=spec.purpose,
            scope=spec.scope,
            model=route.model,
            effort=route.effort,
            max_tokens=route.max_tokens,
            system=spec.system,
            messages=[{"role": "user", "content": spec.user}],
            schema=schema_for(spec.schema_model),
        )

    def _lookup(self, spec: CallSpec, key: str) -> BaseModel | None:
        if not self.cache_enabled:
            return None
        row = self.conn.execute(
            "SELECT response_json FROM llm_cache WHERE cache_key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        try:
            return spec.schema_model.model_validate_json(row[0])
        except ValidationError:
            return None

    def _store(self, spec: CallSpec, key: str, model: str, parsed: BaseModel) -> None:
        self.conn.execute(
            "INSERT INTO llm_cache (cache_key, purpose, model, prompt_version, response_json,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (cache_key) DO UPDATE SET response_json = excluded.response_json,"
            " model = excluded.model, created_at = excluded.created_at",
            (
                key,
                spec.purpose.value,
                model,
                spec.prompt_version,
                parsed.model_dump_json(),
                utc_now_iso(),
            ),
        )

    def link_inputs(self, key: str, inputs: Sequence[Fingerprint]) -> None:
        """Call-level lineage (D-26, SPEC §6.5): every input -> llm:<key>."""
        child = node_key(NodeType.LLM, key)
        self.conn.executemany(
            "INSERT INTO lineage_edges (parent, child, relation) VALUES (?, ?, ?)"
            " ON CONFLICT DO NOTHING",
            [(f.node, child, LineageRelation.INPUT_TO.value) for f in inputs],
        )

    def run_calls(self, specs: Sequence[CallSpec]) -> list[CallResult]:
        """Run structured calls: cache hits first, then bounded parallel API calls.

        Only the transport runs in worker threads; the database is touched on this thread.
        The budget is checked before each request is submitted, not per wave.
        """
        results: dict[int, CallResult] = {}
        pending: list[tuple[int, CallSpec, str, ModelRequest]] = []
        for index, spec in enumerate(specs):
            request = self.request_for(spec)
            key = cache_key_for(spec, request.model)
            hit = self._lookup(spec, key)
            if hit is not None:
                self._record(
                    purpose=spec.purpose,
                    model=request.model,
                    status=LlmStatus.OK,
                    usage=LlmUsage(),
                    latency_ms=0,
                    cached=True,
                )
                self.link_inputs(key, spec.inputs)
                self.conn.commit()
                results[index] = CallResult(LlmStatus.OK, hit, key, True)
            else:
                pending.append((index, spec, key, request))
        self._run_pending(pending, results)
        return [results[i] for i in range(len(specs))]

    def _run_pending(
        self,
        pending: list[tuple[int, CallSpec, str, ModelRequest]],
        results: dict[int, CallResult],
    ) -> None:
        """Sliding window of at most `parallel` in-flight calls. The budget is checked before
        each request is submitted and again as every call settles, so one slow wave cannot
        overshoot it. Only the transport runs in threads; the database stays on this one."""
        queue = list(pending)
        inflight: dict[Future[tuple[RawResponse | None, float, str | None]], tuple[Any, ...]] = {}
        with ThreadPoolExecutor(max_workers=self.parallel) as pool:
            while queue or inflight:
                while queue and len(inflight) < self.parallel:
                    if self.over_budget():
                        break
                    index, spec, key, request = queue.pop(0)
                    inflight[pool.submit(self._one, request)] = (index, spec, key, request)
                if not inflight:  # over budget: record the rest as budget_exceeded
                    for index, spec, key, request in queue:
                        status, _, _ = self.execute(request, schema_model=spec.schema_model)
                        results[index] = CallResult(status, None, key, False)
                    return
                done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for future in done:
                    index, spec, key, request = inflight.pop(future)
                    raw, started, failure = future.result()
                    results[index] = self._settle(spec, key, request, raw, started, failure)

    def _one(self, request: ModelRequest) -> tuple[RawResponse | None, float, str | None]:
        started = time.monotonic()
        try:
            return self.transport.create(request), started, None
        except Exception as exc:  # noqa: BLE001  # recorded as status error by the caller
            return None, started, type(exc).__name__

    def _settle(
        self,
        spec: CallSpec,
        key: str,
        request: ModelRequest,
        raw: RawResponse | None,
        started: float,
        failure: str | None,
    ) -> CallResult:
        if raw is None:
            latency = int((time.monotonic() - started) * 1000)
            self._record(
                purpose=spec.purpose,
                model=request.model,
                status=LlmStatus.ERROR,
                usage=LlmUsage(),
                latency_ms=latency,
                cached=False,
            )
            self._trace(
                spec.purpose,
                request.model,
                LlmStatus.ERROR,
                LlmUsage(),
                latency,
                0.0,
                error_type=failure,
            )
            return CallResult(LlmStatus.ERROR, None, key, False)
        before = self.spent_usd
        status, _, parsed = self._finish(request, raw, started, spec.schema_model, None, False)
        spent = round(self.spent_usd - before, 6)
        if status is LlmStatus.OK and parsed is not None:
            self._store(spec, key, raw.model or request.model, parsed)
            self.link_inputs(key, spec.inputs)
            self.conn.commit()
        return CallResult(status, parsed, key, False, spent)


def make_transport(settings: Settings) -> Transport:
    """The one place a real transport is built from settings (D-53)."""
    key = settings.anthropic_api_key
    return AnthropicTransport(key.get_secret_value() if key else None)


TransportFactory = Callable[[], Transport]
