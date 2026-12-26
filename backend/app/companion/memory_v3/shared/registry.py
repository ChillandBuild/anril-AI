"""Configurable memory-writer models. Nothing here calls a provider.

Every id is as the lead supplied it. Limits, structured-output support and prices are
NOT verified against any provider: None means unknown, never "unlimited" or "free".
Entries are not production-ready until a live evaluation says so. No entry falls back
to another unless a FallbackPolicy names it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace

ENGINES = ("ninai", "mem0_oss")
CATEGORIES = ("semantic", "episodic", "procedural")
WRITER_MODES = ("single", "specialised")
EXTRACTION_MODES = ("single", "batch", "hybrid")
EMBEDDING_MODEL = "gemini-embedding-2"
EMBEDDING_DIMS = 768
USD_TO_INR = 90.0  # same constant as evals/replies/run_eval.py; override in cost reports


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 2  # only for failures confirmed to be unbilled
    backoff_seconds: float = 2.0


@dataclass(frozen=True)
class Pricing:
    input_usd_per_1m: float | None = None
    output_usd_per_1m: float | None = None
    cached_input_usd_per_1m: float | None = None
    source: str = "unknown"
    verified: bool = False

    def estimate_usd(self, input_tokens: int, output_tokens: int) -> float | None:
        if self.input_usd_per_1m is None or self.output_usd_per_1m is None:
            return None
        return (
            input_tokens * self.input_usd_per_1m
            + output_tokens * self.output_usd_per_1m
        ) / 1_000_000


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    provider: str
    service_tier: str | None = None
    structured_output: str = "unverified"  # json_schema | json_object | none | unverified
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    reasoning: dict = field(default_factory=lambda: {"effort": None, "verified": False})
    timeout_seconds: float = 60.0
    retry: RetryPolicy = RetryPolicy()
    pricing: Pricing = Pricing()
    enabled: bool = True  # selectable offline
    evaluation_status: str = "not_evaluated"
    production_ready: bool = False


def _price(inp, out):
    return Pricing(inp, out, source="earlier planning thread, not checked")


_SPECS = (
    ModelSpec("thinkingmachines/inkling-2-mini", "openrouter", pricing=_price(0.02475, 0.099)),
    ModelSpec("thinkingmachines/inkling-2-small", "openrouter", pricing=_price(0.15, 0.50)),
    ModelSpec("deepseek/deepseek-v4.1-flash-1214", "openrouter", pricing=_price(0.036, 0.35)),
    ModelSpec("openai/gpt-6-luna", "openrouter", service_tier="flex", pricing=_price(0.05, 0.25)),
    ModelSpec("meta/muse-ember-1.1", "openrouter", pricing=_price(0.07, 0.35)),
    ModelSpec("meta/muse-glimmer-1.5", "openrouter", pricing=_price(0.30, 1.20)),
    ModelSpec("gemini-3.5-flash-lite", "google"),
    ModelSpec("anthropic/claude-haiku-5.5", "openrouter"),
)


class Registry:
    def __init__(self, specs=_SPECS):
        self._specs = {s.model_id: s for s in specs}
        if len(self._specs) != len(specs):
            raise ValueError("Duplicate model id")

    def ids(self):
        return tuple(self._specs)

    def get(self, model_id: str) -> ModelSpec:
        try:
            return self._specs[model_id]
        except KeyError:
            raise ValueError(f"Unknown writer model: {model_id}") from None

    def with_spec(self, spec: ModelSpec) -> Registry:
        """A new registry with one entry added or replaced (for example new pricing)."""
        return Registry(tuple({**self._specs, spec.model_id: spec}.values()))

    def disable(self, model_id: str) -> Registry:
        return self.with_spec(replace(self.get(model_id), enabled=False))


def _is_model_id(value) -> bool:
    return isinstance(value, str) and value.strip() != ""


@dataclass(frozen=True)
class MemoryConfig:
    """One agent's memory settings.

    single (default): writer_model handles every category.
    specialised: specialised_writers names one model per category.
    """

    engine: str
    writer_model: str | None = None  # single mode only; None is allowed in specialised mode
    reply_model: str | None = None  # chosen independently of the writer
    fallback_models: tuple[str, ...] = ()  # empty: never switch models by itself
    embedding_model: str = EMBEDDING_MODEL
    embedding_dims: int = EMBEDDING_DIMS
    writer_mode: str = field(default="single", kw_only=True)
    specialised_writers: dict | None = field(default=None, kw_only=True)
    extraction_mode: str | None = field(default=None, kw_only=True)  # None: coordinator default

    def __post_init__(self):
        if self.engine not in ENGINES:
            raise ValueError(f"Unsupported memory engine: {self.engine}")
        if (self.embedding_model, self.embedding_dims) != (EMBEDDING_MODEL, EMBEDDING_DIMS):
            raise ValueError("The embedding model and size are fixed")
        if self.writer_mode not in WRITER_MODES:
            raise ValueError(f"Unknown writer mode: {self.writer_mode}")
        if self.extraction_mode is not None and self.extraction_mode not in EXTRACTION_MODES:
            raise ValueError(f"Unknown extraction mode: {self.extraction_mode}")
        if self.writer_mode == "single":
            if not _is_model_id(self.writer_model):
                raise ValueError("Single writer mode needs writer_model")
            if self.specialised_writers is not None:
                raise ValueError("Single writer mode must not set specialised_writers")
        else:
            if self.writer_model is not None:
                raise ValueError("Specialised writer mode must not set writer_model")
            writers = self.specialised_writers
            if not isinstance(writers, dict) or set(writers) != set(CATEGORIES):
                raise ValueError("Specialised writers need exactly: semantic, episodic, procedural")
            if not all(_is_model_id(model_id) for model_id in writers.values()):
                raise ValueError("Each specialised writer needs a non-empty model id")
            object.__setattr__(self, "specialised_writers", dict(writers))

    def writer_for(self, category: str) -> str:
        if category not in CATEGORIES:
            raise ValueError(f"Unknown memory category: {category}")
        if self.writer_mode == "single":
            return self.writer_model
        return self.specialised_writers[category]

    def writer_ids(self) -> tuple[str, ...]:
        """Distinct writer model ids, in category order."""
        if self.writer_mode == "single":
            return (self.writer_model,)
        return tuple(dict.fromkeys(self.specialised_writers[c] for c in CATEGORIES))


class ConfigStore:
    """Tenant default with per-agent override. Backend contract only; no UI."""

    def __init__(self, registry: Registry):
        self.registry = registry
        self._configs: dict[tuple[str, str | None], MemoryConfig] = {}
        self._versions: dict[tuple[str, str | None], int] = {}
        self._seq = 0  # global counter: every set() gets a larger number than the last

    def set(self, tenant_id: str, config: MemoryConfig, agent_id: str | None = None):
        if not tenant_id:
            raise ValueError("tenant_id is required")
        for model_id in (*config.writer_ids(), *config.fallback_models):
            spec = self.registry.get(model_id)  # unknown id raises ValueError
            if not spec.enabled:
                raise ValueError(f"Writer model is disabled: {model_id}")
            if spec.structured_output == "none":
                raise ValueError(f"Writer model has no structured output: {model_id}")
        key = (tenant_id, agent_id)
        self._seq += 1
        self._configs[key] = config
        self._versions[key] = self._seq

    def _resolved_key(self, tenant_id: str, agent_id: str | None):
        if (tenant_id, agent_id) in self._configs:
            return (tenant_id, agent_id)
        if (tenant_id, None) in self._configs:
            return (tenant_id, None)
        return None

    def resolve(self, tenant_id: str, agent_id: str) -> MemoryConfig | None:
        """None means memory writing is not configured, so nothing is sent anywhere.

        Also None when any writer or fallback of the config is disabled.
        """
        key = self._resolved_key(tenant_id, agent_id)
        if key is None:
            return None
        config = self._configs[key]
        for model_id in (*config.writer_ids(), *config.fallback_models):
            if not self.registry.get(model_id).enabled:
                return None
        return config

    def version(self, tenant_id: str, agent_id: str | None) -> int:
        """Version of the config resolve() would return; 0 when resolve() returns None."""
        if self.resolve(tenant_id, agent_id) is None:
            return 0
        return self._versions[self._resolved_key(tenant_id, agent_id)]


def spec_to_dict(spec: ModelSpec) -> dict:
    return asdict(spec)


def spec_from_dict(data: dict) -> ModelSpec:
    fields = dict(data)
    fields["retry"] = RetryPolicy(**fields["retry"])
    fields["pricing"] = Pricing(**fields["pricing"])
    fields["reasoning"] = dict(fields["reasoning"])
    return ModelSpec(**fields)


def spec_fingerprint(spec: ModelSpec) -> str:
    payload = json.dumps(spec_to_dict(spec), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
