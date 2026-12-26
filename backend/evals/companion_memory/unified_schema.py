"""Shared schema for the unified 7-stage Anril companion memory evaluation system.

All records keep public summary data separate from private chat text/drafts (`CaseRecord.private`),
so public Markdown/CSV reports never leak customer conversations into Git.

Client/identity metadata strictly separates:
- `business`: actual tenant/business owning the conversation (e.g. "Anril AI Tech")
- `agent`: agent/character name (e.g. "Anbu", "Jothidar")
- `use_case`: intended product use case ("ai_companion", "jothidar", "generic")
- `dataset_source`: where the conversation came from ("historical_playground", "synthetic", "production")
- `target_client`: proxy benchmark target when applicable (e.g. "kelir", "astrotamil", or None)
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

STAGES: tuple[str, ...] = (
    "extraction",
    "validation",
    "storage",
    "retrieval",
    "prompt",
    "first_draft",
    "delivery",
)

STAGE_STATUSES: tuple[str, ...] = ("pass", "fail", "unknown", "bypassed", "not_applicable")
SPLITS: tuple[str, ...] = ("tune", "holdout", "unseen")
LANGUAGES: tuple[str, ...] = ("ta", "ta-en", "en", "mixed")
AMBIGUITY_LEVELS: tuple[str, ...] = ("definite", "ambiguous")
FILTER_EFFECTS: tuple[str, ...] = ("hurt", "helped", "unchanged", "unknown", "not_applicable")
RUN_MODES: tuple[str, ...] = ("import_codex", "synthetic", "offline", "dry", "live")

# Effective-date INR rates per 1,000 tokens (input, output incl. thinking).
# Tuple format: (effective_from_iso, input_per_1k_inr, output_per_1k_inr, source)
RATE_SCHEDULES: dict[str, list[tuple[str, float, float, str]]] = {
    "google/gemini-3.1-flash-lite": [
        ("2026-01-01", 0.0242, 0.1449, "anril_configured_offline_fallback"),
    ],
    "google/gemini-3.5-flash-lite": [
        ("2026-01-01", 0.0242, 0.1449, "anril_configured_offline_fallback"),
    ],
    "google/gemini-3.8-flash": [
        ("2026-01-01", 0.0725, 0.3626, "migration_396_initial"),
        ("2027-01-01", 0.1451, 0.7253, "migration_396_rate_change"),
    ],
}

# Back-compat view of initial rates (per 1k input, output INR).
DEFAULT_INR_RATES: dict[str, tuple[float, float]] = {
    model: (rows[0][1], rows[0][2]) for model, rows in RATE_SCHEDULES.items()
}
for _m, (_in_r, _out_r) in list(DEFAULT_INR_RATES.items()):
    DEFAULT_INR_RATES[_m.split("/", 1)[-1]] = (_in_r, _out_r)

# Product-policy ambiguities documented in Anbu-perfect-memory.md § Scoring cautions.
# Original scores remain untouched; ambiguity is surfaced so these are not misread as pure memory bugs.
KNOWN_AMBIGUOUS_IDS: frozenset[str] = frozenset({
    "anbu-meena-01",
    "anbu-selvi-01",
    "anbu-selvi-02",
})

# Checks sharing one reply situation (51 checks across 50 distinct reply situations).
SHARED_REPLY_GROUPS: dict[str, str] = {
    "anbu-person-04": "anbu-person-birthday",
    "anbu-person-09": "anbu-person-birthday",
}


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


def hash_dataset(obj: Any) -> str:
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def hash_messages(messages: list[dict[str, Any]] | None) -> str:
    """Deterministic SHA-256 fingerprint of the exact messages supplied to a model (no raw text exposed)."""
    if not messages:
        return ""
    canonical = [
        {"role": str(m.get("role") or ""), "content": str(m.get("content") or "")}
        for m in messages
    ]
    blob = json.dumps(canonical, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def hash_prompt_config(config: dict[str, Any]) -> str:
    """Stable fingerprint of prompt configuration independent of which dataset/cases are selected."""
    blob = json.dumps(config, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def aggregate_prompt_fingerprint(prompt_config_hash: str, records: list["CaseRecord"]) -> str:
    """Deterministic run-level prompt fingerprint covering config + every case's rendered prompt hash."""
    payload = {
        "config": prompt_config_hash,
        "cases": sorted((r.case_id, r.prompt_hash or "") for r in records),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _normalize_model(model: str | None) -> str:
    if not model:
        return ""
    m = model.strip()
    if m in RATE_SCHEDULES:
        return m
    prefixed = f"google/{m}"
    if prefixed in RATE_SCHEDULES:
        return prefixed
    return m


def lookup_rate(model: str | None, on: date | str | None = None) -> tuple[float, float, str] | None:
    """Return `(input_per_1k_inr, output_per_1k_inr, source)` effective on `on`, or `None` if unknown."""
    norm = _normalize_model(model)
    schedule = RATE_SCHEDULES.get(norm)
    if not schedule:
        return None
    on_iso = (on.isoformat() if isinstance(on, date) else str(on)[:10]) if on else date.today().isoformat()
    chosen: tuple[float, float, str] | None = None
    for eff_from, in_rate, out_rate, source in sorted(schedule, key=lambda r: r[0]):
        if eff_from <= on_iso:
            chosen = (in_rate, out_rate, source)
    if chosen is None:
        _, in_rate, out_rate, source = schedule[0]
        return (in_rate, out_rate, source)
    return chosen


def estimate_inr_strict(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    *,
    on: date | str | None = None,
    rates: dict[str, tuple[float, float]] | None = None,
) -> float | None:
    """Estimate INR cost, returning `None` when the model rate is unknown (never silently 0.0)."""
    if not model:
        return None
    if rates is not None:
        pair = rates.get(model) or rates.get(model.split("/", 1)[-1])
        if not pair:
            return None
        return (input_tokens * pair[0] + output_tokens * pair[1]) / 1000.0
    found = lookup_rate(model, on=on)
    if found is None:
        return None
    in_rate, out_rate, _ = found
    return (input_tokens * in_rate + output_tokens * out_rate) / 1000.0


def estimate_inr(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    rates: dict[str, tuple[float, float]] | None = None,
    *,
    on: date | str | None = None,
) -> float:
    """Estimate INR cost; returns 0.0 only for callers that aggregate with explicit unknown tracking."""
    val = estimate_inr_strict(model, input_tokens, output_tokens, on=on, rates=rates)
    return 0.0 if val is None else val


@dataclass
class StageResult:
    status: str = "unknown"
    evidence: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in STAGE_STATUSES:
            raise ValueError(f"invalid stage status: {self.status!r}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "StageResult":
        if not data:
            return cls(status="unknown", evidence="missing stage data")
        return cls(
            status=data.get("status", "unknown"),
            evidence=data.get("evidence", ""),
            details=dict(data.get("details") or {}),
        )


def empty_stages(status: str = "unknown", evidence: str = "") -> dict[str, StageResult]:
    return {stage: StageResult(status=status, evidence=evidence) for stage in STAGES}


@dataclass
class LeakChecks:
    """Tri-state leakage & isolation checks:
    - `None`  = not evaluated / unknown (never rendered as 0!)
    - `False` = check actually executed and found zero violations
    - `True`  = check executed and detected a violation
    """

    future_msg: bool | None = None
    expected_in_prompt: bool | None = None
    cross_tenant: bool | None = None
    deleted_resurfaced: bool | None = None
    cross_user: bool | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def _fields(self) -> tuple[tuple[str, bool | None], ...]:
        return (
            ("future_msg", self.future_msg),
            ("expected_in_prompt", self.expected_in_prompt),
            ("cross_tenant", self.cross_tenant),
            ("cross_user", self.cross_user),
            ("deleted_resurfaced", self.deleted_resurfaced),
        )

    def any_failed(self) -> bool:
        return any(val is True for _, val in self._fields())

    def flags(self) -> list[str]:
        return [name for name, val in self._fields() if val is True]

    def unknown_flags(self) -> list[str]:
        return [name for name, val in self._fields() if val is None]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "LeakChecks":
        if not data:
            return cls()
        return cls(
            future_msg=data.get("future_msg"),
            expected_in_prompt=data.get("expected_in_prompt"),
            cross_tenant=data.get("cross_tenant"),
            deleted_resurfaced=data.get("deleted_resurfaced"),
            cross_user=data.get("cross_user"),
            details=dict(data.get("details") or {}),
        )


@dataclass
class CostMetrics:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: float = 0.0
    cost_complete: bool = True
    calls: int = 0
    retries: int = 0
    bg_failures: int = 0
    latency_ms: float | None = None
    model_breakdown: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CostMetrics":
        if not data:
            return cls()
        return cls(
            input_tokens=int(data.get("input_tokens") or 0),
            output_tokens=int(data.get("output_tokens") or 0),
            cost_inr=float(data.get("cost_inr") or 0.0),
            cost_complete=bool(data.get("cost_complete", True)),
            calls=int(data.get("calls") or 0),
            retries=int(data.get("retries") or 0),
            bg_failures=int(data.get("bg_failures") or 0),
            latency_ms=float(data["latency_ms"]) if data.get("latency_ms") is not None else None,
            model_breakdown=dict(data.get("model_breakdown") or {}),
        )


@dataclass
class DraftVsFinal:
    text_changed: bool = False
    triggered_rules: list[str] = field(default_factory=list)
    first_draft_pass: bool | None = None
    final_pass: bool | None = None
    effect: str = "unknown"
    drafts_count: int = 0

    def __post_init__(self) -> None:
        if self.effect not in FILTER_EFFECTS:
            raise ValueError(f"invalid filter effect: {self.effect!r}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "DraftVsFinal":
        if not data:
            return cls()
        return cls(
            text_changed=bool(data.get("text_changed")),
            triggered_rules=list(data.get("triggered_rules") or []),
            first_draft_pass=data.get("first_draft_pass"),
            final_pass=data.get("final_pass"),
            effect=data.get("effect", "unknown"),
            drafts_count=int(data.get("drafts_count") or 0),
        )


@dataclass
class EvalCase:
    """Case definition shared across Card, Card V2, improved Anril, and Mem0 evaluations."""

    id: str
    story: str
    category: str
    split: str = "tune"
    business: str = "Anril AI Tech"
    agent: str = "Anbu"
    use_case: str = "ai_companion"
    dataset_source: str = "historical_playground"
    target_client: str | None = None
    dataset: str = "anbu_real"
    language: str = "ta-en"
    ask: str = ""
    before: int | None = None
    expect: str = ""
    code_checks: list[str] = field(default_factory=list)
    expected_facts: list[dict[str, Any]] = field(default_factory=list)
    subject: str | None = None
    relevant_dates: list[str] = field(default_factory=list)
    superseded_facts: list[str] = field(default_factory=list)
    prohibited_claims: list[str] = field(default_factory=list)
    acceptable_behavior: str = ""
    ambiguity: str = "definite"
    reply_group: str | None = None
    requires_search: bool = False
    probe_time: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvalCase":
        return cls(**data)


@dataclass
class CaseRecord:
    """Full 7-stage evaluation record for a single check ID."""

    case_id: str
    story: str = ""
    business: str = "Anril AI Tech"
    agent: str = "Anbu"
    use_case: str = "ai_companion"
    dataset_source: str = "historical_playground"
    target_client: str | None = None
    dataset: str = "anbu_real"
    split: str = "tune"
    language: str = "ta-en"
    category: str = ""
    ambiguity: str = "definite"
    reply_group: str | None = None
    stages: dict[str, StageResult] = field(default_factory=empty_stages)
    first_failure_stage: str | None = None
    downstream_failures: list[str] = field(default_factory=list)
    downstream_blocked: list[str] = field(default_factory=list)
    final_pass: bool | None = None
    raw_pass: bool | None = None
    quarantined: bool = False
    provider_error: str | None = None
    ungraded: bool = False
    code_fails: list[str] = field(default_factory=list)
    invented: bool | None = None
    judge_reason: str = ""
    judge_source: str = ""
    leak_checks: LeakChecks = field(default_factory=LeakChecks)
    cost: CostMetrics = field(default_factory=CostMetrics)
    draft_vs_final: DraftVsFinal = field(default_factory=DraftVsFinal)
    missing_evidence: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    prompt_hash: str = ""
    private: dict[str, Any] = field(default_factory=dict)

    def ensure_all_stages(self) -> None:
        for stage in STAGES:
            if stage not in self.stages:
                self.stages[stage] = StageResult(status="unknown", evidence="not recorded")

    def to_dict(self, *, include_private: bool = False) -> dict[str, Any]:
        self.ensure_all_stages()
        out = {
            "case_id": self.case_id,
            "story": self.story,
            "business": self.business,
            "agent": self.agent,
            "use_case": self.use_case,
            "dataset_source": self.dataset_source,
            "target_client": self.target_client,
            "dataset": self.dataset,
            "split": self.split,
            "language": self.language,
            "category": self.category,
            "ambiguity": self.ambiguity,
            "reply_group": self.reply_group,
            "stages": {k: self.stages[k].to_dict() for k in STAGES},
            "first_failure_stage": self.first_failure_stage,
            "downstream_failures": list(self.downstream_failures),
            "downstream_blocked": list(self.downstream_blocked),
            "final_pass": self.final_pass,
            "raw_pass": self.raw_pass,
            "quarantined": self.quarantined,
            "provider_error": self.provider_error,
            "ungraded": self.ungraded,
            "code_fails": list(self.code_fails),
            "invented": self.invented,
            "judge_reason": self.judge_reason,
            "judge_source": self.judge_source,
            "leak_checks": self.leak_checks.to_dict(),
            "cost": self.cost.to_dict(),
            "draft_vs_final": self.draft_vs_final.to_dict(),
            "missing_evidence": list(self.missing_evidence),
            "warnings": list(self.warnings),
            "prompt_hash": self.prompt_hash,
        }
        if include_private:
            out["private"] = dict(self.private)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CaseRecord":
        raw_stages = data.get("stages") or {}
        stages = {k: StageResult.from_dict(raw_stages.get(k)) for k in STAGES}
        # Support reading legacy records that had `client` instead of split identity fields.
        legacy_client = data.get("client")
        return cls(
            case_id=data["case_id"],
            story=data.get("story", ""),
            business=data.get("business", "Anril AI Tech"),
            agent=data.get("agent", "Anbu"),
            use_case=data.get("use_case", "ai_companion"),
            dataset_source=data.get("dataset_source", "historical_playground"),
            target_client=data.get("target_client", legacy_client if legacy_client else None),
            dataset=data.get("dataset", "anbu_real"),
            split=data.get("split", "tune"),
            language=data.get("language", "ta-en"),
            category=data.get("category", ""),
            ambiguity=data.get("ambiguity", "definite"),
            reply_group=data.get("reply_group"),
            stages=stages,
            first_failure_stage=data.get("first_failure_stage"),
            downstream_failures=list(data.get("downstream_failures") or []),
            downstream_blocked=list(data.get("downstream_blocked") or []),
            final_pass=data.get("final_pass"),
            raw_pass=data.get("raw_pass"),
            quarantined=bool(data.get("quarantined")),
            provider_error=data.get("provider_error"),
            ungraded=bool(data.get("ungraded")),
            code_fails=list(data.get("code_fails") or []),
            invented=data.get("invented"),
            judge_reason=data.get("judge_reason", ""),
            judge_source=data.get("judge_source", ""),
            leak_checks=LeakChecks.from_dict(data.get("leak_checks")),
            cost=CostMetrics.from_dict(data.get("cost")),
            draft_vs_final=DraftVsFinal.from_dict(data.get("draft_vs_final")),
            missing_evidence=list(data.get("missing_evidence") or []),
            warnings=list(data.get("warnings") or []),
            prompt_hash=str(data.get("prompt_hash") or ""),
            private=dict(data.get("private") or {}),
        )


@dataclass
class EvalRun:
    run_id: str
    created_at: str
    commit: str
    engine: str
    reply_model: str = ""
    extraction_model: str = ""
    judge_model: str = ""
    mode: str = "offline"
    dataset: str = "anbu_real"
    dataset_version: str = ""
    prompt_config_hash: str = ""
    prompt_version: str = ""
    dirty_files: list[str] = field(default_factory=list)
    engine_config: dict[str, Any] = field(default_factory=dict)
    eval_settings: dict[str, Any] = field(default_factory=dict)
    selected_cases: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    note: str = ""
    cases: list[CaseRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, *, include_private: bool = False) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "created_at": self.created_at,
            "commit": self.commit,
            "dirty_files": list(self.dirty_files),
            "engine": self.engine,
            "engine_config": dict(self.engine_config),
            "reply_model": self.reply_model,
            "extraction_model": self.extraction_model,
            "judge_model": self.judge_model,
            "mode": self.mode,
            "dataset": self.dataset,
            "dataset_version": self.dataset_version,
            "prompt_config_hash": self.prompt_config_hash,
            "prompt_version": self.prompt_version,
            "eval_settings": dict(self.eval_settings),
            "selected_cases": list(self.selected_cases),
            "errors": list(self.errors),
            "note": self.note,
            "cases": [c.to_dict(include_private=include_private) for c in self.cases],
            "warnings": list(self.warnings),
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvalRun":
        return cls(
            run_id=data["run_id"],
            created_at=data.get("created_at", ""),
            commit=data.get("commit", "unknown"),
            dirty_files=list(data.get("dirty_files") or []),
            engine=data.get("engine", "unknown"),
            engine_config=dict(data.get("engine_config") or {}),
            reply_model=data.get("reply_model", ""),
            extraction_model=data.get("extraction_model", ""),
            judge_model=data.get("judge_model", ""),
            mode=data.get("mode", "offline"),
            dataset=data.get("dataset", "anbu_real"),
            dataset_version=data.get("dataset_version", ""),
            prompt_config_hash=data.get("prompt_config_hash", ""),
            prompt_version=data.get("prompt_version", ""),
            eval_settings=dict(data.get("eval_settings") or {}),
            selected_cases=list(data.get("selected_cases") or []),
            errors=list(data.get("errors") or []),
            note=data.get("note", ""),
            cases=[CaseRecord.from_dict(c) for c in (data.get("cases") or [])],
            warnings=list(data.get("warnings") or []),
            extra=dict(data.get("extra") or {}),
        )


def compute_stage_summary(records: list[CaseRecord]) -> dict[str, dict[str, Any]]:
    """Aggregate pass/fail/unknown/bypassed/not_applicable counts for each stage."""
    summary: dict[str, dict[str, Any]] = {}
    for stage in STAGES:
        counts = {s: 0 for s in STAGE_STATUSES}
        for rec in records:
            rec.ensure_all_stages()
            counts[rec.stages[stage].status] += 1
        evaluated = counts["pass"] + counts["fail"]
        summary[stage] = {
            **counts,
            "evaluated": evaluated,
            "pass_rate": (counts["pass"] / evaluated) if evaluated else None,
        }
    return summary
