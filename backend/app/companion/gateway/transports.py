"""Production-capable httpx HTTP transports for Release B UnifiedGateway.

All HTTP calls go through ``httpx.Client(follow_redirects=False, trust_env=False)``
so the repository's ``app.services.outbound_guard`` intercepts live writes in dry-run
mode and offline tests can inject ``httpx.MockTransport`` with real sockets blocked.

Routes covered by ``build_http_adapters()``:
- ``openrouter``            -> ``OpenRouterHTTPTransport``
- ``openrouter_standard``   -> ``OpenRouterHTTPTransport`` (forces ``service_tier="default"`` + ``only=["openai"]`` for Luna)
- ``google_byok``           -> ``OpenRouterHTTPTransport`` (forces ``only=["google"]``)
- ``anthropic_byok``        -> ``OpenRouterHTTPTransport`` (forces ``only=["anthropic"]``)
- ``direct_google``         -> ``DirectGoogleHTTPTransport``
- ``direct_anthropic``      -> ``DirectAnthropicHTTPTransport``

Security & billing invariants:
- 4 MB incremental response size cap (blocks oversized payloads before JSON parse).
- Zero implicit retries (single-attempt dispatch).
- Zero invented prices: direct Google/Anthropic responses lack USD cost fields on
  the wire. Unless the caller supplies a verified ``cost_estimator`` callback,
  ``MissingUsageError("missing_cost")`` fails closed and holds the reservation.
- OpenRouter payer verification caveat: OpenRouter BYOK routing does NOT guarantee
  a funding source by itself. ``OpenRouterHTTPTransport`` NEVER sets
  ``payer_owner_type`` and NEVER synthesizes ``usage.is_byok``; the adapter strictly
  requires explicit ``usage.is_byok == True`` for ``customer_byok`` and
  ``usage.is_byok == False`` for ``anril_managed`` (otherwise raises
  ``PayerMismatchError`` and holds the reservation ``unresolved``).
- Direct endpoint caveat: Google and Anthropic direct APIs do not return an
  OpenRouter-style ``is_byok`` payer indicator on the wire. ``DirectGoogleHTTPTransport``
  and ``DirectAnthropicHTTPTransport`` attach ``payer_owner_type`` matching the
  vault-resolved credential used to authenticate the direct host connection.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Mapping

import httpx

from .. import config_catalog as catalog
from ..config_catalog import FIXED_EMBEDDING_DIMS, FIXED_EMBEDDING_MODEL, RouteId
from .adapters import (
    LUNA_MODEL_ID,
    AdapterCapabilityError,
    AdapterPolicyError,
    AdapterRawResponse,
    AdapterRequest,
    DirectAnthropicAdapter,
    DirectGoogleAdapter,
    MissingUsageError,
    OpenRouterAdapter,
    ProviderAdapter,
    ProviderHttpError,
    RouteCapabilities,
    enforce_luna_wire_policy,
)
from .credentials import scrub_secrets

MAX_RESPONSE_BYTES = 4_000_000
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"
GOOGLE_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"

CostEstimator = Callable[[str, dict[str, Any]], float | int | None]

_SAFE_PROVIDER_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")
_INTERNAL_BODY_KEYS = frozenset({"expected_funding_source", "allow_fallbacks", "data_collection"})


def _is_finite_nonneg_num(val: Any) -> bool:
    return (
        not isinstance(val, bool)
        and isinstance(val, (int, float))
        and math.isfinite(val)
        and val >= 0
    )


def _is_nonneg_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val >= 0


def _safe_provider_str(val: Any) -> str | None:
    if isinstance(val, str):
        cleaned = val.strip()
        if _SAFE_PROVIDER_RE.match(cleaned):
            return cleaned
    return None


def _sanitize_numeric_dict(raw: Any) -> dict[str, int | float]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int | float] = {}
    for k, v in raw.items():
        if isinstance(k, str) and _is_finite_nonneg_num(v):
            out[k] = v
    return out


def _read_bounded_bytes(response: httpx.Response, *, max_bytes: int = MAX_RESPONSE_BYTES) -> bytes:
    buf = bytearray()
    for chunk in response.iter_bytes():
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise MissingUsageError("response_too_large")
    return bytes(buf)


def _try_parse_json_dict(raw: bytes) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_sse_events(raw: bytes) -> list[dict[str, Any]]:
    """Parse SSE ``data:`` lines into JSON dicts; stops at ``[DONE]``."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MissingUsageError("malformed_sse_encoding") from exc

    events: list[dict[str, Any]] = []
    data_lines: list[str] = []

    def _flush() -> bool:
        if not data_lines:
            return False
        payload_str = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload_str:
            return False
        if payload_str == "[DONE]":
            return True
        try:
            obj = json.loads(payload_str)
        except ValueError as exc:
            raise MissingUsageError("malformed_sse_json") from exc
        if not isinstance(obj, dict):
            raise MissingUsageError("malformed_sse_event")
        events.append(obj)
        return False

    for line in text.splitlines():
        if not line.strip():
            if _flush():
                break
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    else:
        _flush()

    return events


def _try_extract_structured(content: Any) -> dict[str, Any] | list[Any] | None:
    if not isinstance(content, str):
        return None
    stripped = content.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    if isinstance(parsed, (dict, list)):
        return parsed
    return None


def _wants_json_output(body: dict[str, Any]) -> bool:
    rf = body.get("response_format")
    if isinstance(rf, dict) and rf.get("type") in ("json_object", "json_schema"):
        return True
    gen_cfg = body.get("generationConfig")
    if isinstance(gen_cfg, dict) and gen_cfg.get("responseMimeType") == "application/json":
        return True
    out_cfg = body.get("output_config")
    if isinstance(out_cfg, dict) and isinstance(out_cfg.get("format"), dict):
        return True
    return False


_CUT_OFF = frozenset({"length", "max_tokens", "max_output_tokens"})
_DONE = frozenset({"stop", "end_turn", "stop_sequence"})


def _finish_reason(raw: Any) -> str | None:
    """The provider's stop reason in one spelling: "length" when it stopped at the output limit (OpenAI and
    OpenRouter "length", Google "MAX_TOKENS", Anthropic "max_tokens"), "stop" when it finished, otherwise the
    reason lower-cased ("safety"). None when the provider gave none."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    reason = raw.strip().lower()
    return "length" if reason in _CUT_OFF else "stop" if reason in _DONE else reason


def _strip_model_prefix(model_id: str, prefix: str) -> str:
    if model_id.startswith(prefix):
        return model_id[len(prefix):]
    return model_id


def _apply_cost_estimator(
    usage: dict[str, Any],
    *,
    model_id: str,
    cost_estimator: CostEstimator | None,
) -> dict[str, Any]:
    if "cost" in usage or "cost_usd" in usage or "actual_usd" in usage:
        return usage
    if cost_estimator is None:
        return usage
    estimated = cost_estimator(model_id, dict(usage))
    if estimated is None:
        return usage
    if not _is_finite_nonneg_num(estimated):
        raise MissingUsageError("invalid_estimated_cost")
    usage["cost"] = estimated
    return usage


def _post_and_read(
    *,
    url: str,
    headers: dict[str, str],
    json_body: dict[str, Any],
    timeout: float,
    httpx_transport: httpx.BaseTransport | None,
    expect_sse: bool,
    api_key: str,
) -> tuple[int, bytes, str, dict[str, str]]:
    """Single-attempt POST through httpx.Client (guarded by outbound_guard in live app)."""
    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=httpx_transport,
        ) as client:
            with client.stream("POST", url, json=json_body, headers=headers) as response:
                raw = _read_bounded_bytes(response)
                content_type = response.headers.get("content-type", "").lower()
                safe_headers: dict[str, str] = {}
                for hk in ("x-request-id", "request-id", "retry-after", "x-ratelimit-remaining"):
                    hv = response.headers.get(hk)
                    if hv is not None:
                        safe_headers[hk] = scrub_secrets(hv, (api_key,))
                if expect_sse and response.status_code == 200 and "event-stream" not in content_type and "json" not in content_type:
                    # Allow mock transports that omit content-type header when returning SSE lines.
                    pass
                return response.status_code, raw, content_type, safe_headers
    except httpx.TimeoutException as exc:
        raise TimeoutError("provider_timeout") from exc
    except MissingUsageError:
        raise
    except httpx.HTTPError as exc:
        safe_msg = scrub_secrets(type(exc).__name__, (api_key,))
        raise ProviderHttpError(0, error_code=f"transport_{safe_msg}") from exc


def _normalize_openrouter_usage(raw_usage: Any) -> dict[str, Any] | None:
    if not isinstance(raw_usage, dict):
        return None
    clean: dict[str, Any] = {}
    if "error" in raw_usage and raw_usage["error"] is not None:
        clean["error"] = raw_usage["error"]

    for ik in ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "reasoning_tokens", "embedding_tokens"):
        val = raw_usage.get(ik)
        if _is_nonneg_int(val):
            clean[ik] = val

    ptd = _sanitize_numeric_dict(raw_usage.get("prompt_tokens_details"))
    if ptd:
        clean["prompt_tokens_details"] = ptd
        if "cached_tokens" not in clean and _is_nonneg_int(ptd.get("cached_tokens")):
            clean["cached_tokens"] = ptd["cached_tokens"]

    ctd = _sanitize_numeric_dict(raw_usage.get("completion_tokens_details"))
    if ctd:
        clean["completion_tokens_details"] = ctd
        if "reasoning_tokens" not in clean and _is_nonneg_int(ctd.get("reasoning_tokens")):
            clean["reasoning_tokens"] = ctd["reasoning_tokens"]

    for ck in ("cost", "cost_usd", "actual_usd", "upstream_inference_cost", "gateway_fee_usd", "cache_cost_usd"):
        val = raw_usage.get(ck)
        if _is_finite_nonneg_num(val):
            clean[ck] = val

    cd = _sanitize_numeric_dict(raw_usage.get("cost_details"))
    if cd:
        clean["cost_details"] = cd
        if "upstream_inference_cost" not in clean and _is_finite_nonneg_num(cd.get("upstream_inference_cost")):
            clean["upstream_inference_cost"] = cd["upstream_inference_cost"]

    # Strict payer flag: ONLY copy if explicitly boolean; NEVER synthesize or default!
    if isinstance(raw_usage.get("is_byok"), bool):
        clean["is_byok"] = raw_usage["is_byok"]

    return clean if clean else None


def _is_sse_payload(content_type: str, raw: bytes) -> bool:
    if "text/event-stream" in content_type:
        return True
    stripped = raw.lstrip()
    return stripped.startswith(b"data:") or stripped.startswith(b":")


def _extract_openai_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return ""


class OpenRouterHTTPTransport:
    """HTTP transport for OpenRouter managed, standard (Luna), Google BYOK, and Anthropic BYOK."""

    def __init__(
        self,
        *,
        httpx_transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        app_referer: str | None = None,
        app_title: str | None = None,
    ) -> None:
        self._httpx_transport = httpx_transport
        self._timeout = timeout
        self._app_referer = app_referer
        self._app_title = app_title

    def _headers(self, request: AdapterRequest) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {request.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if request.stream else "application/json",
        }
        if request.request_id:
            headers["X-Request-Id"] = request.request_id
        if self._app_referer:
            headers["HTTP-Referer"] = self._app_referer
        if self._app_title:
            headers["X-Title"] = self._app_title
        return headers

    def _build_wire_body(self, request: AdapterRequest) -> tuple[str, dict[str, Any]]:
        src = dict(request.body)
        for k in _INTERNAL_BODY_KEYS:
            src.pop(k, None)

        provider_cfg = dict(src.get("provider") or {})
        provider_cfg["allow_fallbacks"] = False
        provider_cfg["data_collection"] = "deny"
        entry = catalog.find_model(request.model_id)
        bound = catalog.price_bound(entry) if entry else None
        if bound is not None:
            provider_cfg["max_price"] = {"prompt": bound[0], "completion": bound[1], "request": 0}
        if request.route_id == "google_byok":
            provider_cfg["only"] = ["google"]
        elif request.route_id == "anthropic_byok":
            provider_cfg["only"] = ["anthropic"]

        if request.role == "embedding":
            if request.model_id != FIXED_EMBEDDING_MODEL:
                raise AdapterCapabilityError(
                    f"Embedding model must be {FIXED_EMBEDDING_MODEL!r}, got {request.model_id!r}"
                )
            provider_cfg["max_price"] = {"prompt": catalog.EMBEDDING_TEXT_USD_PER_1M, "request": 0}
            inp = src.get("input", src.get("text"))
            if inp is None:
                raise AdapterCapabilityError("Embedding request requires 'input' or 'text'")
            wire = {
                "model": f"google/{FIXED_EMBEDDING_MODEL}",
                "input": inp,
                "dimensions": FIXED_EMBEDDING_DIMS,
                "encoding_format": "float",
                "provider": provider_cfg,
            }
            return OPENROUTER_EMBEDDINGS_URL, wire

        enforce_luna_wire_policy(request.model_id, request.role, src)
        if request.model_id == LUNA_MODEL_ID:
            provider_cfg["only"] = ["openai"]
        src["model"] = request.model_id
        src["provider"] = provider_cfg
        if request.stream:
            src["stream"] = True
            stream_opts = dict(src.get("stream_options") or {})
            stream_opts["include_usage"] = True
            src["stream_options"] = stream_opts
        return OPENROUTER_CHAT_URL, src

    def _parse_chat_sse(self, raw: bytes, request: AdapterRequest) -> AdapterRawResponse:
        events = _parse_sse_events(raw)
        if not events:
            raise MissingUsageError("empty_sse_stream")

        content_parts: list[str] = []
        tool_calls_by_idx: dict[int, dict[str, Any]] = {}
        seen_model: str | None = None
        upstream_provider: str | None = None
        raw_usage: Any = None
        embedded_error: Any = None
        finish: str | None = None

        for ev in events:
            if ev.get("error") is not None:
                embedded_error = ev["error"]
            ev_model = ev.get("model")
            if isinstance(ev_model, str) and ev_model:
                if seen_model is None:
                    seen_model = ev_model
                elif seen_model == request.model_id and ev_model != request.model_id:
                    # Latch onto any conflicting model ID so ModelMismatchError always triggers.
                    seen_model = ev_model
                elif request.role == "embedding" and ev_model not in (
                    FIXED_EMBEDDING_MODEL,
                    f"google/{FIXED_EMBEDDING_MODEL}",
                ):
                    seen_model = ev_model
            prov = _safe_provider_str(ev.get("provider"))
            if prov is not None:
                upstream_provider = prov
            if isinstance(ev.get("usage"), dict):
                raw_usage = ev["usage"]

            choices = ev.get("choices")
            if not isinstance(choices, list) or not choices:
                continue
            first = choices[0]
            if not isinstance(first, dict):
                continue
            finish = _finish_reason(first.get("finish_reason")) or finish
            delta = first.get("delta")
            if not isinstance(delta, dict):
                continue
            d_content = delta.get("content")
            if isinstance(d_content, str):
                content_parts.append(d_content)
            d_tcs = delta.get("tool_calls")
            if isinstance(d_tcs, list):
                for tc in d_tcs:
                    if not isinstance(tc, dict):
                        continue
                    idx = tc.get("index", 0)
                    if not isinstance(idx, int):
                        idx = 0
                    slot = tool_calls_by_idx.setdefault(
                        idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if isinstance(tc.get("id"), str) and tc["id"]:
                        slot["id"] = tc["id"]
                    if isinstance(tc.get("type"), str) and tc["type"]:
                        slot["type"] = tc["type"]
                    fn = tc.get("function")
                    if isinstance(fn, dict):
                        if isinstance(fn.get("name"), str):
                            slot["function"]["name"] += fn["name"]
                        if isinstance(fn.get("arguments"), str):
                            slot["function"]["arguments"] += fn["arguments"]

        usage = _normalize_openrouter_usage(raw_usage)
        payload: dict[str, Any] = {}
        if seen_model is not None:
            payload["model"] = seen_model
        if embedded_error is not None:
            payload["error"] = embedded_error
        if usage is not None:
            payload["usage"] = usage
        if finish is not None:
            payload["finish_reason"] = finish

        full_text = "".join(content_parts)
        if request.role == "tools":
            payload["tool_calls"] = [tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx)]
            if full_text:
                payload["content"] = full_text
        elif request.role == "writer":
            structured = _try_extract_structured(full_text)
            if structured is not None:
                payload["structured"] = structured
            payload["content"] = full_text
        else:
            payload["content"] = full_text

        # payer_owner_type intentionally omitted: adapter MUST verify explicit usage.is_byok.
        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=None,
            upstream_provider=upstream_provider,
        )

    def _parse_chat_json(self, body: dict[str, Any], request: AdapterRequest) -> AdapterRawResponse:
        upstream_provider = _safe_provider_str(body.get("provider"))
        usage = _normalize_openrouter_usage(body.get("usage"))
        payload: dict[str, Any] = {}
        if body.get("model") is not None:
            payload["model"] = body.get("model")
        if usage is not None:
            payload["usage"] = usage
        if body.get("error") is not None:
            payload["error"] = body["error"]
            return AdapterRawResponse(
                http_status=200,
                payload=payload,
                payer_owner_type=None,
                upstream_provider=upstream_provider,
            )

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return AdapterRawResponse(
                http_status=200,
                payload=payload,
                payer_owner_type=None,
                upstream_provider=upstream_provider,
            )
        message = choices[0].get("message")
        if _finish_reason(choices[0].get("finish_reason")) is not None:
            payload["finish_reason"] = _finish_reason(choices[0].get("finish_reason"))
        if not isinstance(message, dict):
            return AdapterRawResponse(
                http_status=200,
                payload=payload,
                payer_owner_type=None,
                upstream_provider=upstream_provider,
            )

        if request.role == "tools":
            if isinstance(message.get("tool_calls"), list):
                payload["tool_calls"] = message["tool_calls"]
            if message.get("content") is not None:
                payload["content"] = _extract_openai_text(message.get("content"))
        elif request.role == "writer":
            raw_content = _extract_openai_text(message.get("content"))
            structured = _try_extract_structured(raw_content)
            if structured is not None:
                payload["structured"] = structured
                payload["content"] = raw_content
            elif _wants_json_output(request.body):
                raise MissingUsageError("invalid_structured_output")
            else:
                payload["content"] = raw_content
        else:
            payload["content"] = _extract_openai_text(message.get("content"))

        # payer_owner_type intentionally omitted: adapter MUST verify explicit usage.is_byok.
        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=None,
            upstream_provider=upstream_provider,
        )

    def _parse_embedding_json(self, body: dict[str, Any]) -> AdapterRawResponse:
        upstream_provider = _safe_provider_str(body.get("provider"))
        usage = _normalize_openrouter_usage(body.get("usage"))
        if usage is not None and "embedding_tokens" not in usage and _is_nonneg_int(usage.get("prompt_tokens")):
            usage["embedding_tokens"] = usage["prompt_tokens"]
        raw_model = body.get("model")
        if raw_model in (FIXED_EMBEDDING_MODEL, f"google/{FIXED_EMBEDDING_MODEL}"):
            norm_model: Any = FIXED_EMBEDDING_MODEL
        else:
            norm_model = raw_model
        payload: dict[str, Any] = {"model": norm_model}
        if usage is not None:
            payload["usage"] = usage
        if body.get("error") is not None:
            payload["error"] = body["error"]
            return AdapterRawResponse(
                http_status=200,
                payload=payload,
                payer_owner_type=None,
                upstream_provider=upstream_provider,
            )
        data = body.get("data")
        if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
            payload["embedding"] = data[0].get("embedding")
        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=None,
            upstream_provider=upstream_provider,
        )

    def __call__(self, request: AdapterRequest) -> AdapterRawResponse:
        url, wire_body = self._build_wire_body(request)
        headers = self._headers(request)
        status, raw, content_type, safe_headers = _post_and_read(
            url=url,
            headers=headers,
            json_body=wire_body,
            timeout=self._timeout,
            httpx_transport=self._httpx_transport,
            expect_sse=request.stream,
            api_key=request.api_key,
        )
        if status != 200:
            parsed = _try_parse_json_dict(raw)
            if status != 429 and parsed is not None and isinstance(parsed.get("usage"), dict):
                norm_u = _normalize_openrouter_usage(parsed.get("usage"))
                parsed = {**parsed, "usage": norm_u} if norm_u is not None else {k: v for k, v in parsed.items() if k != "usage"}
            return AdapterRawResponse(http_status=status, payload=parsed, raw_headers=safe_headers)

        if request.stream and _is_sse_payload(content_type, raw):
            resp = self._parse_chat_sse(raw, request)
            return AdapterRawResponse(
                http_status=resp.http_status,
                payload=resp.payload,
                payer_owner_type=resp.payer_owner_type,
                upstream_provider=resp.upstream_provider,
                raw_headers=safe_headers,
            )

        body = _try_parse_json_dict(raw)
        if body is None:
            raise MissingUsageError("malformed_json_response")

        if request.role == "embedding":
            resp = self._parse_embedding_json(body)
        else:
            resp = self._parse_chat_json(body, request)
        return AdapterRawResponse(
            http_status=resp.http_status,
            payload=resp.payload,
            payer_owner_type=resp.payer_owner_type,
            upstream_provider=resp.upstream_provider,
            raw_headers=safe_headers,
        )


def _convert_messages_to_gemini(
    messages: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    system_parts: list[dict[str, Any]] = []
    contents: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "user")
        if role == "system":
            text = _extract_openai_text(msg.get("content"))
            if text:
                system_parts.append({"text": text})
            continue
        if role == "tool":
            fn_name = str(msg.get("name") or msg.get("tool_call_id") or "tool")
            raw_resp = msg.get("content")
            if isinstance(raw_resp, str):
                try:
                    parsed_resp = json.loads(raw_resp)
                    resp_obj = parsed_resp if isinstance(parsed_resp, dict) else {"result": parsed_resp}
                except ValueError:
                    resp_obj = {"result": raw_resp}
            elif isinstance(raw_resp, dict):
                resp_obj = raw_resp
            else:
                resp_obj = {"result": raw_resp}
            contents.append({"role": "user", "parts": [{"functionResponse": {"name": fn_name, "response": resp_obj}}]})
            continue

        gem_role = "model" if role == "assistant" else "user"
        parts: list[dict[str, Any]] = []
        text = _extract_openai_text(msg.get("content"))
        if text:
            parts.append({"text": text})
        tool_calls = msg.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                args_raw = fn.get("arguments", "{}")
                try:
                    args = json.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {})
                except ValueError:
                    args = {}
                parts.append({"functionCall": {"name": fn.get("name", ""), "args": args}})
        if parts:
            contents.append({"role": gem_role, "parts": parts})
    system_instruction = {"parts": system_parts} if system_parts else None
    return system_instruction, contents


def _convert_tools_to_gemini(tools: Any) -> list[dict[str, Any]] | None:
    if not isinstance(tools, list) or not tools:
        return None
    if any(isinstance(t, dict) and "functionDeclarations" in t for t in tools):
        return tools
    decls: list[dict[str, Any]] = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if t.get("type") == "function" else t
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        decl: dict[str, Any] = {"name": fn["name"]}
        if fn.get("description"):
            decl["description"] = fn["description"]
        if isinstance(fn.get("parameters"), dict):
            decl["parameters"] = fn["parameters"]
        decls.append(decl)
    return [{"functionDeclarations": decls}] if decls else None


def _normalize_gemini_usage(
    raw_usage_meta: Any,
    *,
    raw_usage_fallback: Any = None,
    is_embedding: bool = False,
    model_id: str,
    cost_estimator: CostEstimator | None,
) -> dict[str, Any] | None:
    usage: dict[str, Any] = {}
    if isinstance(raw_usage_meta, dict):
        if _is_nonneg_int(raw_usage_meta.get("promptTokenCount")):
            usage["prompt_token_count"] = raw_usage_meta["promptTokenCount"]
            if is_embedding:
                usage["embedding_tokens"] = raw_usage_meta["promptTokenCount"]
        if _is_nonneg_int(raw_usage_meta.get("candidatesTokenCount")):
            usage["candidates_token_count"] = raw_usage_meta["candidatesTokenCount"]
        if _is_nonneg_int(raw_usage_meta.get("totalTokenCount")):
            usage["total_tokens"] = raw_usage_meta["totalTokenCount"]
        if _is_nonneg_int(raw_usage_meta.get("cachedContentTokenCount")):
            usage["cached_content_token_count"] = raw_usage_meta["cachedContentTokenCount"]
            usage["cached_tokens"] = raw_usage_meta["cachedContentTokenCount"]
        if _is_nonneg_int(raw_usage_meta.get("thoughtsTokenCount")):
            usage["thoughts_tokens"] = raw_usage_meta["thoughtsTokenCount"]
        if is_embedding and "embedding_tokens" not in usage and _is_nonneg_int(raw_usage_meta.get("tokenCount")):
            usage["embedding_tokens"] = raw_usage_meta["tokenCount"]

    if isinstance(raw_usage_fallback, dict):
        for ck in ("cost", "cost_usd", "actual_usd"):
            if ck not in usage and _is_finite_nonneg_num(raw_usage_fallback.get(ck)):
                usage[ck] = raw_usage_fallback[ck]
        if isinstance(raw_usage_fallback.get("is_byok"), bool):
            usage["is_byok"] = raw_usage_fallback["is_byok"]

    if not usage:
        return None
    return _apply_cost_estimator(usage, model_id=model_id, cost_estimator=cost_estimator)


def _gemini_embedding_cost(model_id: str, usage: dict[str, Any]) -> float | None:
    """Google reports tokens. Booked at the same price the reservation used (catalog.embedding_usd_per_1m);
    no usable price -> None, so the call is held as missing cost."""
    tokens = usage.get("embedding_tokens")
    if model_id != FIXED_EMBEDDING_MODEL or type(tokens) is not int or tokens <= 0:
        return None
    per_1m = catalog.embedding_usd_per_1m()
    if per_1m is None:
        return None
    return float(per_1m * tokens / 1_000_000)


def _gemini_cost(model_id: str, usage: dict[str, Any]) -> float | None:
    """Google's direct API reports tokens, never cost. Embeddings: the fixed embedding charge. Replies and
    writers: tokens x the catalogue's *verified* price (thinking tokens bill as output, cached input is
    charged at the full input rate, so this never under-counts). No verified price -> None, so the call
    is held as missing cost rather than booked as free."""
    if model_id == FIXED_EMBEDDING_MODEL:
        return _gemini_embedding_cost(model_id, usage)
    entry = catalog.find_model(model_id)
    rate = catalog.price_at(entry) if entry is not None else None     # the price in force for this call
    if rate is None:
        return None
    prompt = usage.get("prompt_token_count")
    thoughts = usage.get("thoughts_tokens", 0)
    out = usage.get("candidates_token_count")
    if out is None:
        # Google leaves candidatesTokenCount out when nothing was generated; the total still counts every
        # billed token. Neither count (e.g. a stream cut before its usage block) -> unknown, never zero.
        total = usage.get("total_tokens")
        if type(total) is not int or type(prompt) is not int or type(thoughts) is not int:
            return None
        out = total - prompt - thoughts
    if type(prompt) is not int or type(out) is not int or type(thoughts) is not int or min(prompt, out, thoughts) < 0:
        return None
    from decimal import Decimal
    cost = (Decimal(str(rate[0])) * prompt + Decimal(str(rate[1])) * (out + thoughts)) / 1_000_000
    return float(cost)


class DirectGoogleHTTPTransport:
    """HTTP transport for Google Gemini direct REST API (``generativelanguage.googleapis.com``).

    Note: Google's direct REST API does not emit payer/BYOK metadata in the response
    body. ``payer_owner_type`` reflects the vault-resolved credential used on the
    direct TLS connection unless a contradictory ``is_byok`` flag is present.
    """

    def __init__(
        self,
        *,
        httpx_transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        cost_estimator: CostEstimator | None = None,
    ) -> None:
        self._httpx_transport = httpx_transport
        self._timeout = timeout
        self._cost_estimator = cost_estimator

    def _bare_model(self, model_id: str) -> str:
        m = _strip_model_prefix(model_id, "models/")
        return _strip_model_prefix(m, "google/")

    def _headers(self, request: AdapterRequest) -> dict[str, str]:
        return {
            "x-goog-api-key": request.api_key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if request.stream else "application/json",
        }

    def _build_wire_body(self, request: AdapterRequest) -> tuple[str, dict[str, Any]]:
        src = dict(request.body)
        for k in _INTERNAL_BODY_KEYS:
            src.pop(k, None)
        enforce_luna_wire_policy(request.model_id, request.role, src)

        bare = self._bare_model(request.model_id)
        if request.role == "embedding":
            if request.model_id != FIXED_EMBEDDING_MODEL:
                raise AdapterCapabilityError(
                    f"Embedding model must be {FIXED_EMBEDDING_MODEL!r}, got {request.model_id!r}"
                )
            if isinstance(src.get("content"), dict):
                content = src["content"]
            else:
                text = src.get("input", src.get("text"))
                if not isinstance(text, str):
                    raise AdapterCapabilityError("Embedding request requires string 'input' or 'content'")
                content = {"parts": [{"text": text}]}
            wire: dict[str, Any] = {
                "model": f"models/{FIXED_EMBEDDING_MODEL}",
                "content": content,
                "outputDimensionality": FIXED_EMBEDDING_DIMS,
            }
            # Embedding 2 takes retrieval instructions in the text, unlike Embedding 001.
            parts = content.get("parts")
            if (not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict)
                    or set(parts[0]) != {"text"} or not isinstance(parts[0]["text"], str)):
                raise AdapterCapabilityError("Only a single text embedding is priced")
            if src.get("taskType") is not None:
                from ..memory_v3.provider_http import embedding_text
                wire["content"] = {"parts": [{"text": embedding_text(parts[0]["text"], src["taskType"])}]}
            return f"{GOOGLE_API_BASE}/{FIXED_EMBEDDING_MODEL}:embedContent", wire

        wire = {}
        if isinstance(src.get("contents"), list):
            wire["contents"] = src["contents"]
            if isinstance(src.get("systemInstruction"), dict):
                wire["systemInstruction"] = src["systemInstruction"]
        elif isinstance(src.get("messages"), list):
            sys_inst, contents = _convert_messages_to_gemini(src["messages"])
            wire["contents"] = contents
            if sys_inst is not None:
                wire["systemInstruction"] = sys_inst
        else:
            wire["contents"] = []

        gem_tools = _convert_tools_to_gemini(src.get("tools"))
        if gem_tools is not None:
            wire["tools"] = gem_tools

        gen_cfg = dict(src.get("generationConfig") or {})
        if _is_nonneg_int(src.get("max_tokens")) and "maxOutputTokens" not in gen_cfg:
            gen_cfg["maxOutputTokens"] = src["max_tokens"]
        if isinstance(src.get("temperature"), (int, float)) and not isinstance(src.get("temperature"), bool):
            gen_cfg.setdefault("temperature", src["temperature"])
        rf = src.get("response_format")
        if isinstance(rf, dict) and rf.get("type") in ("json_object", "json_schema"):
            gen_cfg["responseMimeType"] = "application/json"
            js = rf.get("json_schema")
            if isinstance(js, dict) and isinstance(js.get("schema"), dict):
                gen_cfg["responseSchema"] = js["schema"]
        if gen_cfg:
            wire["generationConfig"] = gen_cfg

        if request.stream:
            return f"{GOOGLE_API_BASE}/{bare}:streamGenerateContent?alt=sse", wire
        return f"{GOOGLE_API_BASE}/{bare}:generateContent", wire

    def _normalize_reported_model(self, body: dict[str, Any], request: AdapterRequest) -> str:
        bare = self._bare_model(request.model_id)
        reported = body.get("modelVersion") or body.get("model")
        if reported is None:
            return request.model_id
        if not isinstance(reported, str):
            return str(reported)
        if reported in (request.model_id, bare, f"models/{bare}", f"google/{bare}"):
            return request.model_id
        return reported

    def _extract_parts(self, body: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        candidates = body.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            return "", []
        content = candidates[0].get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            return "", []
        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for idx, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str) and not part.get("thought"):
                texts.append(part["text"])
            fc = part.get("functionCall")
            if isinstance(fc, dict) and isinstance(fc.get("name"), str):
                tool_calls.append({
                    "id": str(fc.get("id") or f"call_{idx}_{fc['name']}"),
                    "type": "function",
                    "function": {
                        "name": fc["name"],
                        "arguments": json.dumps(fc.get("args") or {}),
                    },
                })
        return "".join(texts), tool_calls

    def _parse_stream(self, raw: bytes, request: AdapterRequest) -> AdapterRawResponse:
        events = _parse_sse_events(raw)
        if not events:
            raise MissingUsageError("empty_sse_stream")
        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        reported_model: str = request.model_id
        last_usage_meta: Any = None
        embedded_error: Any = None
        finish_at, usage_at = -1, -1
        finish: str | None = None
        for i, ev in enumerate(events):
            if ev.get("error") is not None:
                embedded_error = ev["error"]
            norm_m = self._normalize_reported_model(ev, request)
            if norm_m != request.model_id:
                reported_model = norm_m
            if isinstance(ev.get("usageMetadata"), dict):
                last_usage_meta = ev["usageMetadata"]
                usage_at = i
            cands = ev.get("candidates")
            if isinstance(cands, list) and any(isinstance(c, dict) and c.get("finishReason") for c in cands):
                finish_at = i
                finish = next(_finish_reason(c.get("finishReason")) for c in cands
                              if isinstance(c, dict) and c.get("finishReason"))
            t, tcs = self._extract_parts(ev)
            if t:
                texts.append(t)
            tool_calls.extend(tcs)
        # The final count comes with (or after) the finishing chunk; a count only from before it is partial.
        finished = finish_at >= 0 and usage_at >= finish_at
        if embedded_error is None and not finished:
            # Each chunk carries the usage so far; only the chunk with a finishReason carries the final count.
            # A stream that stopped before it would be booked short, so it is held for an admin instead.
            raise MissingUsageError("stream_not_finished")

        usage = _normalize_gemini_usage(
            last_usage_meta,
            is_embedding=False,
            model_id=request.model_id,
            cost_estimator=self._cost_estimator,
        )
        payload: dict[str, Any] = {"model": reported_model}
        if embedded_error is not None:
            payload["error"] = embedded_error
        if usage is not None:
            payload["usage"] = usage
        if finish is not None:
            payload["finish_reason"] = finish
        full_text = "".join(texts)
        if request.role == "tools":
            payload["tool_calls"] = tool_calls
            if full_text:
                payload["content"] = full_text
        elif request.role == "writer":
            structured = _try_extract_structured(full_text)
            if structured is not None:
                payload["structured"] = structured
            payload["content"] = full_text
        else:
            payload["content"] = full_text
        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=request.expected_funding_source,
            upstream_provider="google",
        )

    def __call__(self, request: AdapterRequest) -> AdapterRawResponse:
        url, wire_body = self._build_wire_body(request)
        headers = self._headers(request)
        status, raw, content_type, safe_headers = _post_and_read(
            url=url,
            headers=headers,
            json_body=wire_body,
            timeout=self._timeout,
            httpx_transport=self._httpx_transport,
            expect_sse=request.stream,
            api_key=request.api_key,
        )
        if status != 200:
            parsed = _try_parse_json_dict(raw)
            return AdapterRawResponse(
                http_status=status,
                payload=parsed,
                payer_owner_type=request.expected_funding_source,
                upstream_provider="google",
                raw_headers=safe_headers,
            )

        if request.stream and _is_sse_payload(content_type, raw):
            resp = self._parse_stream(raw, request)
            return AdapterRawResponse(
                http_status=resp.http_status,
                payload=resp.payload,
                payer_owner_type=resp.payer_owner_type,
                upstream_provider=resp.upstream_provider,
                raw_headers=safe_headers,
            )

        body = _try_parse_json_dict(raw)
        if body is None:
            raise MissingUsageError("malformed_json_response")

        reported_model = self._normalize_reported_model(body, request)
        usage = _normalize_gemini_usage(
            body.get("usageMetadata"),
            raw_usage_fallback=body.get("usage"),
            is_embedding=(request.role == "embedding"),
            model_id=request.model_id,
            cost_estimator=self._cost_estimator,
        )
        payload: dict[str, Any] = {"model": reported_model}
        if usage is not None:
            payload["usage"] = usage
        if body.get("error") is not None:
            payload["error"] = body["error"]
            return AdapterRawResponse(
                http_status=200,
                payload=payload,
                payer_owner_type=request.expected_funding_source,
                upstream_provider="google",
                raw_headers=safe_headers,
            )

        if request.role == "embedding":
            emb = body.get("embedding")
            if isinstance(emb, dict) and isinstance(emb.get("values"), list):
                payload["embedding"] = emb["values"]
        else:
            cands = body.get("candidates")
            first = cands[0] if isinstance(cands, list) and cands and isinstance(cands[0], dict) else {}
            if _finish_reason(first.get("finishReason")) is not None:
                payload["finish_reason"] = _finish_reason(first.get("finishReason"))
            text, tool_calls = self._extract_parts(body)
            if request.role == "tools":
                payload["tool_calls"] = tool_calls
                if text:
                    payload["content"] = text
            elif request.role == "writer":
                structured = _try_extract_structured(text)
                if structured is not None:
                    payload["structured"] = structured
                    payload["content"] = text
                elif _wants_json_output(request.body):
                    raise MissingUsageError("invalid_structured_output")
                else:
                    payload["content"] = text
            else:
                payload["content"] = text

        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=request.expected_funding_source,
            upstream_provider="google",
            raw_headers=safe_headers,
        )


def _convert_messages_to_anthropic(
    messages: list[dict[str, Any]],
) -> tuple[str | None, list[dict[str, Any]]]:
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "user")
        if role == "system":
            text = _extract_openai_text(msg.get("content"))
            if text:
                system_parts.append(text)
            continue
        if role == "tool":
            out.append({
                "role": "user",
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": str(msg.get("tool_call_id") or ""),
                    "content": _extract_openai_text(msg.get("content")),
                }],
            })
            continue
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            text = _extract_openai_text(msg.get("content"))
            if text:
                blocks.append({"type": "text", "text": text})
            tcs = msg.get("tool_calls")
            if isinstance(tcs, list):
                for tc in tcs:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    args_raw = fn.get("arguments", "{}")
                    try:
                        args = json.loads(args_raw) if isinstance(args_raw, str) else (args_raw or {})
                    except ValueError:
                        args = {}
                    blocks.append({
                        "type": "tool_use",
                        "id": str(tc.get("id") or ""),
                        "name": str(fn.get("name") or ""),
                        "input": args if isinstance(args, dict) else {"value": args},
                    })
            if blocks:
                out.append({"role": "assistant", "content": blocks})
            continue
        content = msg.get("content")
        out.append({"role": "user", "content": content if isinstance(content, (str, list)) else str(content or "")})
    return ("\n\n".join(system_parts) if system_parts else None), out


def _convert_tools_to_anthropic(tools: Any) -> list[dict[str, Any]] | None:
    if not isinstance(tools, list) or not tools:
        return None
    out: list[dict[str, Any]] = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        if "input_schema" in t and "name" in t:
            out.append(t)
            continue
        fn = t.get("function") if t.get("type") == "function" else t
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        tool_def: dict[str, Any] = {
            "name": fn["name"],
            "input_schema": fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {"type": "object", "properties": {}},
        }
        if fn.get("description"):
            tool_def["description"] = fn["description"]
        out.append(tool_def)
    return out or None


def _normalize_anthropic_usage(
    raw_usage: Any,
    *,
    model_id: str,
    cost_estimator: CostEstimator | None,
) -> dict[str, Any] | None:
    if not isinstance(raw_usage, dict):
        return None
    usage: dict[str, Any] = {}
    if _is_nonneg_int(raw_usage.get("input_tokens")):
        usage["input_tokens"] = raw_usage["input_tokens"]
    if _is_nonneg_int(raw_usage.get("output_tokens")):
        usage["output_tokens"] = raw_usage["output_tokens"]
    if _is_nonneg_int(raw_usage.get("cache_read_input_tokens")):
        usage["cached_tokens"] = raw_usage["cache_read_input_tokens"]
    if _is_nonneg_int(raw_usage.get("cache_creation_input_tokens")):
        usage["cache_write_tokens"] = raw_usage["cache_creation_input_tokens"]
    for ck in ("cost", "cost_usd", "actual_usd"):
        if _is_finite_nonneg_num(raw_usage.get(ck)):
            usage[ck] = raw_usage[ck]
    if isinstance(raw_usage.get("is_byok"), bool):
        usage["is_byok"] = raw_usage["is_byok"]
    if not usage:
        return None
    return _apply_cost_estimator(usage, model_id=model_id, cost_estimator=cost_estimator)


class DirectAnthropicHTTPTransport:
    """HTTP transport for Anthropic direct Messages API (``api.anthropic.com/v1/messages``).

    Note: Anthropic's direct Messages API does not emit payer/BYOK metadata in the
    response body. ``payer_owner_type`` reflects the vault-resolved credential used on
    the direct TLS connection unless a contradictory ``is_byok`` flag is present.
    """

    def __init__(
        self,
        *,
        httpx_transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        anthropic_version: str = ANTHROPIC_VERSION,
        cost_estimator: CostEstimator | None = None,
    ) -> None:
        self._httpx_transport = httpx_transport
        self._timeout = timeout
        self._anthropic_version = anthropic_version
        self._cost_estimator = cost_estimator

    def _bare_model(self, model_id: str) -> str:
        return _strip_model_prefix(model_id, "anthropic/")

    def _headers(self, request: AdapterRequest) -> dict[str, str]:
        return {
            "x-api-key": request.api_key,
            "anthropic-version": self._anthropic_version,
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if request.stream else "application/json",
        }

    def _build_wire_body(self, request: AdapterRequest) -> dict[str, Any]:
        if request.role == "embedding":
            raise AdapterCapabilityError("Direct Anthropic route does not support embeddings")
        src = dict(request.body)
        for k in _INTERNAL_BODY_KEYS:
            src.pop(k, None)
        enforce_luna_wire_policy(request.model_id, request.role, src)

        wire: dict[str, Any] = {
            "model": self._bare_model(request.model_id),
            "max_tokens": src.get("max_tokens") if _is_nonneg_int(src.get("max_tokens")) and src.get("max_tokens", 0) > 0 else 1024,
        }
        system_prompt = src.get("system")
        raw_messages = src.get("messages") if isinstance(src.get("messages"), list) else []
        extracted_sys, conv_messages = _convert_messages_to_anthropic(raw_messages)
        if system_prompt is not None:
            wire["system"] = system_prompt
        elif extracted_sys:
            wire["system"] = extracted_sys
        wire["messages"] = conv_messages

        if isinstance(src.get("temperature"), (int, float)) and not isinstance(src.get("temperature"), bool):
            wire["temperature"] = src["temperature"]

        ant_tools = _convert_tools_to_anthropic(src.get("tools"))
        if ant_tools is not None:
            wire["tools"] = ant_tools
        if src.get("tool_choice") is not None:
            wire["tool_choice"] = src["tool_choice"]

        if isinstance(src.get("output_config"), dict):
            wire["output_config"] = src["output_config"]
        else:
            rf = src.get("response_format")
            if isinstance(rf, dict) and rf.get("type") == "json_schema":
                js = rf.get("json_schema")
                schema = js.get("schema") if isinstance(js, dict) else None
                if isinstance(schema, dict):
                    wire["output_config"] = {"format": {"type": "json_schema", "schema": schema}}

        if request.stream:
            wire["stream"] = True
        return wire

    def _normalize_reported_model(self, raw_model: Any, request: AdapterRequest) -> Any:
        bare = self._bare_model(request.model_id)
        if raw_model in (request.model_id, bare):
            return request.model_id
        return raw_model

    def _parse_stream(self, raw: bytes, request: AdapterRequest) -> AdapterRawResponse:
        events = _parse_sse_events(raw)
        if not events:
            raise MissingUsageError("empty_sse_stream")

        text_parts: list[str] = []
        blocks: dict[int, dict[str, Any]] = {}
        usage_accum: dict[str, Any] = {}
        reported_model: Any = None
        embedded_error: Any = None
        finish: str | None = None

        for ev in events:
            ev_type = ev.get("type")
            if ev_type == "error" or ev.get("error") is not None:
                embedded_error = ev.get("error") or {"type": "stream_error"}
            elif ev_type == "message_start":
                msg = ev.get("message")
                if isinstance(msg, dict):
                    if msg.get("model") is not None:
                        cand_model = self._normalize_reported_model(msg.get("model"), request)
                        if reported_model is None or (reported_model == request.model_id and cand_model != request.model_id):
                            reported_model = cand_model
                    if isinstance(msg.get("usage"), dict):
                        usage_accum.update(msg["usage"])
            elif ev_type == "content_block_start":
                idx = ev.get("index", 0)
                cb = ev.get("content_block")
                if isinstance(idx, int) and isinstance(cb, dict):
                    if cb.get("type") == "tool_use":
                        blocks[idx] = {
                            "id": str(cb.get("id") or ""),
                            "name": str(cb.get("name") or ""),
                            "input_parts": [],
                        }
                    elif cb.get("type") == "text" and isinstance(cb.get("text"), str):
                        text_parts.append(cb["text"])
            elif ev_type == "content_block_delta":
                idx = ev.get("index", 0)
                delta = ev.get("delta")
                if isinstance(delta, dict):
                    if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                        text_parts.append(delta["text"])
                    elif delta.get("type") == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                        if idx in blocks:
                            blocks[idx]["input_parts"].append(delta["partial_json"])
            elif ev_type == "message_delta":
                if isinstance(ev.get("usage"), dict):
                    usage_accum.update(ev["usage"])
                if isinstance(ev.get("delta"), dict):
                    finish = _finish_reason(ev["delta"].get("stop_reason")) or finish

        tool_calls: list[dict[str, Any]] = []
        for idx in sorted(blocks):
            b = blocks[idx]
            args_str = "".join(b["input_parts"]) or "{}"
            tool_calls.append({
                "id": b["id"],
                "type": "function",
                "function": {"name": b["name"], "arguments": args_str},
            })

        usage = _normalize_anthropic_usage(
            usage_accum,
            model_id=request.model_id,
            cost_estimator=self._cost_estimator,
        )
        payload: dict[str, Any] = {}
        if reported_model is not None:
            payload["model"] = reported_model
        if embedded_error is not None:
            payload["error"] = embedded_error
        if usage is not None:
            payload["usage"] = usage
        if finish is not None:
            payload["finish_reason"] = finish

        full_text = "".join(text_parts)
        if request.role == "tools":
            payload["tool_calls"] = tool_calls
            if full_text:
                payload["content"] = full_text
        elif request.role == "writer":
            structured = _try_extract_structured(full_text)
            if structured is not None:
                payload["structured"] = structured
            payload["content"] = full_text
        else:
            payload["content"] = full_text

        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=request.expected_funding_source,
            upstream_provider="anthropic",
        )

    def __call__(self, request: AdapterRequest) -> AdapterRawResponse:
        wire_body = self._build_wire_body(request)
        headers = self._headers(request)
        status, raw, content_type, safe_headers = _post_and_read(
            url=ANTHROPIC_MESSAGES_URL,
            headers=headers,
            json_body=wire_body,
            timeout=self._timeout,
            httpx_transport=self._httpx_transport,
            expect_sse=request.stream,
            api_key=request.api_key,
        )
        if status != 200:
            parsed = _try_parse_json_dict(raw)
            return AdapterRawResponse(
                http_status=status,
                payload=parsed,
                payer_owner_type=request.expected_funding_source,
                upstream_provider="anthropic",
                raw_headers=safe_headers,
            )

        if request.stream and _is_sse_payload(content_type, raw):
            resp = self._parse_stream(raw, request)
            return AdapterRawResponse(
                http_status=resp.http_status,
                payload=resp.payload,
                payer_owner_type=resp.payer_owner_type,
                upstream_provider=resp.upstream_provider,
                raw_headers=safe_headers,
            )

        body = _try_parse_json_dict(raw)
        if body is None:
            raise MissingUsageError("malformed_json_response")

        usage = _normalize_anthropic_usage(
            body.get("usage"),
            model_id=request.model_id,
            cost_estimator=self._cost_estimator,
        )
        payload: dict[str, Any] = {}
        if body.get("model") is not None:
            payload["model"] = self._normalize_reported_model(body.get("model"), request)
        if usage is not None:
            payload["usage"] = usage

        if body.get("type") == "error" or body.get("error") is not None:
            payload["error"] = body.get("error") or {"type": "api_error"}
            return AdapterRawResponse(
                http_status=200,
                payload=payload,
                payer_owner_type=request.expected_funding_source,
                upstream_provider="anthropic",
                raw_headers=safe_headers,
            )

        if _finish_reason(body.get("stop_reason")) is not None:
            payload["finish_reason"] = _finish_reason(body.get("stop_reason"))
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        structured_tool_input: Any = None
        content_blocks = body.get("content")
        if isinstance(content_blocks, list):
            for block in content_blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    text_parts.append(block["text"])
                elif block.get("type") == "tool_use":
                    inp = block.get("input")
                    if structured_tool_input is None and isinstance(inp, (dict, list)):
                        structured_tool_input = inp
                    tool_calls.append({
                        "id": str(block.get("id") or ""),
                        "type": "function",
                        "function": {
                            "name": str(block.get("name") or ""),
                            "arguments": json.dumps(inp if inp is not None else {}),
                        },
                    })
        full_text = "".join(text_parts)
        if request.role == "tools":
            payload["tool_calls"] = tool_calls
            if full_text:
                payload["content"] = full_text
        elif request.role == "writer":
            structured = _try_extract_structured(full_text)
            if structured is not None:
                payload["structured"] = structured
                payload["content"] = full_text
            elif structured_tool_input is not None:
                payload["structured"] = structured_tool_input
                payload["content"] = full_text
            elif _wants_json_output(request.body):
                raise MissingUsageError("invalid_structured_output")
            else:
                payload["content"] = full_text
        else:
            payload["content"] = full_text

        return AdapterRawResponse(
            http_status=200,
            payload=payload,
            payer_owner_type=request.expected_funding_source,
            upstream_provider="anthropic",
            raw_headers=safe_headers,
        )


def _resolve_override(
    overrides: Mapping[str, Any] | None,
    route_id: str,
    provider_key: str,
) -> Any:
    if not overrides:
        return None
    if route_id in overrides:
        return overrides[route_id]
    return overrides.get(provider_key)


def build_http_adapters(
    transport_overrides: Mapping[str, httpx.BaseTransport] | None = None,
    *,
    timeout: float = 60.0,
    cost_estimators: Mapping[str, CostEstimator] | None = None,
    capabilities_overrides: dict[RouteId, RouteCapabilities] | None = None,
) -> dict[RouteId, ProviderAdapter]:
    """Construct all 6 Release B route adapters backed by httpx HTTP transports.

    ``transport_overrides`` accepts ``httpx.BaseTransport`` instances keyed by
    route_id (``openrouter``, ``openrouter_standard``, ``google_byok``,
    ``anthropic_byok``, ``direct_google``, ``direct_anthropic``) or provider
    (``openrouter``, ``google``, ``anthropic``).
    """
    if transport_overrides is not None:
        for k, v in transport_overrides.items():
            if not isinstance(v, httpx.BaseTransport):
                raise TypeError(f"transport_overrides[{k!r}] must be an httpx.BaseTransport")

    caps = capabilities_overrides or {}

    def _or_transport(route_id: str) -> OpenRouterHTTPTransport:
        return OpenRouterHTTPTransport(
            httpx_transport=_resolve_override(transport_overrides, route_id, "openrouter"),
            timeout=timeout,
        )

    dg_transport = DirectGoogleHTTPTransport(
        httpx_transport=_resolve_override(transport_overrides, "direct_google", "google"),
        timeout=timeout,
        cost_estimator=_resolve_override(cost_estimators, "direct_google", "google") or _gemini_cost,
    )
    da_transport = DirectAnthropicHTTPTransport(
        httpx_transport=_resolve_override(transport_overrides, "direct_anthropic", "anthropic"),
        timeout=timeout,
        cost_estimator=_resolve_override(cost_estimators, "direct_anthropic", "anthropic"),
    )

    return {
        "openrouter": OpenRouterAdapter(
            route_id="openrouter",
            capabilities=caps.get("openrouter"),
            transport=_or_transport("openrouter"),
        ),
        "openrouter_standard": OpenRouterAdapter(
            route_id="openrouter_standard",
            capabilities=caps.get("openrouter_standard"),
            transport=_or_transport("openrouter_standard"),
        ),
        "google_byok": OpenRouterAdapter(
            route_id="google_byok",
            capabilities=caps.get("google_byok"),
            transport=_or_transport("google_byok"),
        ),
        "anthropic_byok": OpenRouterAdapter(
            route_id="anthropic_byok",
            capabilities=caps.get("anthropic_byok"),
            transport=_or_transport("anthropic_byok"),
        ),
        "direct_google": DirectGoogleAdapter(
            capabilities=caps.get("direct_google"),
            transport=dg_transport,
        ),
        "direct_anthropic": DirectAnthropicAdapter(
            capabilities=caps.get("direct_anthropic"),
            transport=da_transport,
        ),
    }
