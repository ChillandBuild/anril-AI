"""Settings read from environment variables, and a helper that keeps secrets out of logs."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

# The Gemini Live model Pipecat 1.17 uses by default. Override with VOICE_AGENT_MODEL.
DEFAULT_MODEL = "models/gemini-3.8-live"


@dataclass(frozen=True)
class Config:
    api_url: str          # ANRIL_API_URL, e.g. https://anril-backend.onrender.com
    secret: str           # VOICE_AI_SECRET, sent as "Authorization: Bearer ..."
    role: str             # VOICE_AGENT_ROLE: "primary" or "second"
    model: str            # VOICE_AGENT_MODEL


def load(env=None) -> Config:
    """Read and check the settings. Example: ANRIL_API_URL=https://x.com/ -> api_url "https://x.com"."""
    env = os.environ if env is None else env
    api_url = (env.get("ANRIL_API_URL") or "").strip().rstrip("/")
    secret = (env.get("VOICE_AI_SECRET") or "").strip()
    role = (env.get("VOICE_AGENT_ROLE") or "primary").strip().lower()
    if not api_url or not secret:
        raise RuntimeError("ANRIL_API_URL and VOICE_AI_SECRET must be set")
    if role not in ("primary", "second"):
        raise RuntimeError("VOICE_AGENT_ROLE must be 'primary' or 'second'")
    return Config(api_url, secret, role, (env.get("VOICE_AGENT_MODEL") or DEFAULT_MODEL).strip())


def scrub(text, *secrets: str) -> str:
    """Remove secrets (and any 'Bearer xxx') from text before it is logged or sent.
    Example: scrub("bad key AIza123 used", "AIza123") -> "bad key *** used"."""
    out = str(text)
    for s in secrets:
        if s:
            out = out.replace(s, "***")
    return re.sub(r"(?i)bearer\s+\S+", "Bearer ***", out)
