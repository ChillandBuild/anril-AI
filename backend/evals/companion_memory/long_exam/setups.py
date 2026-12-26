"""Which models a paid exam uses, and how Claude is called directly at Anthropic.

A Claude answer is turned into the shape of an OpenRouter answer, so the same money rules judge both.
Anthropic does not send a price: it is worked out here from the token counts and the price list.
"""
import httpx

from dataclasses import replace

from ..staging_meter import REPLY, WRITER, Route

ANTHROPIC = "Anthropic"
LUNA = replace(WRITER, slug="openai", rate_in=100, rate_out=500, bound_in=125,
               extra=WRITER.extra | {"service_tier": "default"})
# Claude needs more tokens than the others for the same text, so its limits are higher.
HAIKU = Route("claude-haiku-5-5", "", ANTHROPIC, 2000, 100, 500, 125, {"thinking": {"type": "disabled"}})
# Sonnet always thinks first, and that counts inside its limit.
SONNET = Route("claude-sonnet-5-6", "", ANTHROPIC, 2000, 2000, 10000, 2500, {"output_config": {"effort": "low"}})
SETUPS = {
    "luna": {"writer": LUNA, "reply": replace(REPLY, limit=700)},
    "haiku": {"writer": HAIKU, "reply": replace(HAIKU, limit=1000)},
    "sonnet": {"reply": SONNET},   # answers from the memories another setup saved
}
CACHE_READ = {HAIKU.model: 10, SONNET.model: 100}   # nano USD per token
LONGEST = 100_000   # Haiku costs five times as much for a longer prompt than this


def price(route, usage):
    """Nano USD. input_tokens leaves out what was written to or read from the cache."""
    return (usage["input_tokens"] * route.rate_in + usage.get("cache_creation_input_tokens", 0) * route.bound_in
            + usage.get("cache_read_input_tokens", 0) * CACHE_READ[route.model] + usage["output_tokens"] * route.rate_out)


def ask_claude(key, route, role, body):
    system, *talk = body["messages"]
    if system["role"] != "system" or any(m["role"] not in ("user", "assistant") for m in talk) or talk[-1]["role"] != "user":
        raise ValueError("Claude cannot be sent this conversation")
    block = {"type": "text", "text": system["content"]}
    if role == "writer":   # the same long instructions every time
        block["cache_control"] = {"type": "ephemeral"}
    response = httpx.post("https://api.anthropic.com/v1/messages",
                          json={"model": route.model, "max_tokens": route.limit, "system": [block], "messages": talk, **route.extra},
                          headers={"x-api-key": key, "anthropic-version": "2026-10-21"},
                          timeout=150, follow_redirects=False, trust_env=False)
    if response.status_code in (429, 529):
        error = (response.json() or {}).get("error") or {}
        return {"provider": ANTHROPIC, "error": {"code": response.status_code, "message": error.get("message")}}
    if response.status_code != 200:
        print("Anthropic HTTP status", response.status_code, role, flush=True)
        raise RuntimeError(f"Anthropic status {response.status_code}")
    data = response.json()
    usage = data["usage"]
    prompt = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    if prompt > LONGEST:
        raise RuntimeError("The price of a prompt this long is not covered")
    return {"id": data["id"], "model": data["model"], "provider": ANTHROPIC,
            "usage": usage | {"prompt_tokens": prompt, "completion_tokens": usage["output_tokens"],
                              "cost": price(route, usage) / 10**9, "is_byok": False},
            "choices": [{"finish_reason": "stop" if data["stop_reason"] == "end_turn" else data["stop_reason"],
                         "message": {"content": "".join(b["text"] for b in data["content"] if b["type"] == "text")}}]}
