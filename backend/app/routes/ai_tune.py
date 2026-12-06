import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, field_validator

from app.config_dynamic import get_setting, save_setting, invalidate_cache
from app.db.supabase import get_supabase
from app.dependencies.tenant import get_tenant_id, require_owner
from app.services.gemini_client import gemini_chat_completion
from app.services.knowledge_versions import save_description
from app.services.business_profile import (
    SECTIONS, HARD_WORD_LIMIT, HANDOVER_KEY, HEADING_ALIASES, blank_profile, missing_headings,
    parse, render, validate, word_count,
)

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_owner)])

# Same model the arc scorer itself uses (scoring_engine.py) -- one fewer provider
# key for a tenant to configure. Switched off Groq 2026-09-23: two live tenants
# (Astro Tamil - Co, Astrotamil Pooja) have a gemini_api_key but no groq_api_key,
# so auto-rubric-generation was silently no-op'ing for them (get_groq_client raises,
# caught, returns) every time their description was saved.
_TUNE_MODEL = "gemini-3.1-flash-lite"


class DescriptionUpdate(BaseModel):
    description: str


# The profile is capped at 1,000 words (~6,500 chars, more in Tamil script). The prompt used
# to read only the first 1,500 chars, so a full profile's later sections -- how customers
# buy, the business rules, never-do's -- never reached the rubric. 12,000 leaves room
# for a 1,000-word profile in most scripts and still bounds the request.
_RUBRIC_INPUT_CHARS = 12_000


def _rubric_prompt(description: str) -> str:
    """Build the rubric-generation prompt from the client's business description.

    Input is the DESCRIPTION, not the master prompt: the rubric is meant to capture
    this specific business's conversion signals (a hot lead for an astrologer looks
    nothing like one for a real-estate agent). The master prompt is generic behaviour
    shared across clients and would produce an identical, useless rubric for everyone.
    """
    return f"""You write the examples a lead classifier uses for ONE business.

The classifier already has fixed definitions for every business:
- HOT  = the lead took a buying step (asked the price or how to pay, asked to book /
         visit / get a demo, asked for the sign-up or app link, said they want to buy,
         sent the details the service needs to start, or is blocked while trying to buy).
- WARM = real interest but no buying step yet (asks about the service, describes a need
         or personal question the service answers, compares options, will decide later).
- COLD = no real interest (greetings, one-word replies, unrelated, wrong number, asks for
         something this business does not sell, or withdrew).

Your job: translate those definitions into what they look like for THIS business.
First work out, silently: what exactly does a customer pay for here, how do they
start or book it, and what problems or questions bring people here.

Business description:
{description[:_RUBRIC_INPUT_CHARS]}

Rules:
- Hot must name concrete buying steps for this business (its booking, payment or
  sign-up actions), never a topic. "Asks about marriage" is a topic, so it is Warm.
- Warm must name the questions and needs people here typically have.
- Cold must name the typical non-buyers for this business (e.g. job seekers, people
  wanting a service it does not offer), plus greetings and one-word replies.
- Write in the customer's likely words where useful. Keep each line under 45 words.

Reply with exactly 3 lines and nothing else:
- Hot: ...
- Warm: ...
- Cold: ..."""


def is_old_5band_rubric(rubric: str) -> bool:
    """Detect old numeric 5-band rubric format. Single source: scoring_engine."""
    from app.services.scoring_engine import _is_old_5band_rubric
    return _is_old_5band_rubric(rubric)


async def _auto_generate_rubric(description: str, tenant_id: str, force: bool = False) -> None:
    """Generate a domain-appropriate scoring rubric from the tenant's business
    description. Best-effort: a failure here must never fail the description save."""
    try:
        if not force:
            existing_rubric = get_setting("scoring_rubric", tenant_id=tenant_id)
            if existing_rubric and existing_rubric.strip() and not is_old_5band_rubric(existing_rubric):
                logger.info(f"Scoring rubric already exists for tenant {tenant_id} — skipping auto-generation")
                return

        rubric = (
            await gemini_chat_completion(
                messages=[{"role": "user", "content": _rubric_prompt(description)}],
                model=_TUNE_MODEL,
                temperature=0.2,
                max_tokens=400,
                tenant_id=tenant_id,
                purpose="ai_tune_rubric",
            )
        ).strip()
        if rubric and ("Hot" in rubric or "hot" in rubric):
            save_setting("scoring_rubric", rubric, tenant_id=tenant_id)
            logger.info(f"Auto-generated scoring rubric for tenant {tenant_id}")
        else:
            logger.warning(f"Generated rubric for tenant {tenant_id} does not match expected format")
    except Exception as e:
        logger.warning(f"Auto-rubric generation failed for tenant {tenant_id}: {e}")


@router.get("/description")
async def get_description(tenant_id: str = Depends(get_tenant_id)):
    return {"description": get_setting("business_description", tenant_id=tenant_id) or ""}


def _rubric_auto_update_enabled(tenant_id: str) -> bool:
    """Opt-in per client. Defaults to OFF so saving a description never silently
    overwrites a hand-tuned scoring rubric -- that is the whole point of the toggle."""
    return get_setting("rubric_auto_update", fallback="false", tenant_id=tenant_id) == "true"


def queue_rubric_for_description(tenant_id: str, description: str, *, base_was_empty: bool = False) -> bool:
    """Rubric follow-up for every Description write path (manual save, knowledge
    review apply, restore, document delete). Regenerates when the client opted in to
    auto-update; otherwise fills a missing rubric only when the Description has just
    gone from empty to filled (knowledge auto-sort spec §6.6). Best-effort, never
    blocks the save."""
    if not description:
        return False
    if _rubric_auto_update_enabled(tenant_id):
        force = True
    elif base_was_empty:
        force = False
    else:
        return False
    task = asyncio.create_task(_auto_generate_rubric(description, tenant_id, force=force))
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
    return True


@router.put("/description")
async def update_description(
    payload: DescriptionUpdate,
    tenant_id: str = Depends(get_tenant_id),
    ctx: dict = Depends(require_owner),
):
    description = payload.description.strip()
    words = word_count(description)
    if words > HARD_WORD_LIMIT:
        raise HTTPException(
            status_code=422,
            detail=f"Your Profile is {words} words; the most is {HARD_WORD_LIMIT:,}. Shorten it, then save.",
        )
    # Versioned write (knowledge auto-sort spec §7) -- every Description save can be undone.
    save_description(get_supabase(), tenant_id, description, "edit", ctx.get("user_id"))
    rubric_queued = queue_rubric_for_description(tenant_id, description)
    return {"description": description, "rubric_queued": rubric_queued}


# ─── Business Profile endpoints ────────────────────────────────────────────


class ProfileSection(BaseModel):
    key: str
    heading: str
    label: str
    hint: str
    word_limit: int
    text: str = ""
    words: int = 0


class ProfileResponse(BaseModel):
    sections: list[ProfileSection]
    other: str = ""
    total_words: int
    hard_limit: int
    is_structured: bool
    missing: list[str] = []
    template: str = ""
    aliases: dict[str, str] = {}


class ProfileUpdatePayload(BaseModel):
    sections: dict[str, str] = {}
    other: str = ""
    
    @field_validator('sections')
    def validate_section_keys(cls, v):
        """Ensure only known section keys."""
        from app.services.business_profile import _SECTION_BY_KEY
        for key in v.keys():
            if key not in _SECTION_BY_KEY:
                raise ValueError(f"Unknown section key: {key}")
        return v


@router.get("/profile")
async def get_profile(tenant_id: str = Depends(get_tenant_id)):
    """Get current profile sections and metadata."""
    current = get_setting("business_description", tenant_id=tenant_id) or ""
    parsed = parse(current)
    
    sections_list = []
    for section in SECTIONS:
        text = parsed.sections.get(section.key, "")
        words = word_count(text)
        sections_list.append(ProfileSection(
            key=section.key,
            heading=section.heading,
            label=section.label,
            hint=section.hint,
            word_limit=section.word_limit,
            text=text,
            words=words,
        ))
    
    total = sum(word_count(s.text) for s in sections_list) + word_count(parsed.other)
    
    return ProfileResponse(
        sections=sections_list,
        other=parsed.other,
        total_words=total,
        hard_limit=HARD_WORD_LIMIT,
        is_structured=bool(parsed.sections) and not parsed.other.strip(),
        missing=missing_headings(current),
        template=blank_profile(),
        aliases=dict(HEADING_ALIASES),
    )


@router.put("/profile")
async def update_profile(
    payload: ProfileUpdatePayload,
    background_tasks: BackgroundTasks,
    tenant_id: str = Depends(get_tenant_id),
    ctx: dict = Depends(require_owner),
):
    """Update profile sections.
    
    Validates total word count and saves via save_description with reason 'edit'.
    Returns 422 if validation fails.
    """
    # Merge, not replace: a section key missing from the payload keeps its current text
    # (a stale frontend that knows only 6 sections must not wipe the other two), while a
    # key sent as "" clears it. The word cap is checked on the merged result.
    current = parse(get_setting("business_description", tenant_id=tenant_id) or "").sections
    merged = {**current, **payload.sections}
    if HANDOVER_KEY in merged and not merged[HANDOVER_KEY].strip() and HANDOVER_KEY not in current:
        # The editor sends every section, so a blank handover box on a Description that never
        # had the heading is not a "clear": leave the heading out and the legacy line still applies.
        merged = {key: text for key, text in merged.items() if key != HANDOVER_KEY}
    errors = validate(merged, payload.other)
    if errors:
        raise HTTPException(status_code=422, detail="; ".join(errors))

    text = render(merged, payload.other)
    save_description(get_supabase(), tenant_id, text, "edit", ctx.get("user_id"))
    queue_rubric_for_description(tenant_id, text)
    from app.services.consistency import run_check_safely
    background_tasks.add_task(run_check_safely, tenant_id)
    
    # Return updated profile
    parsed = parse(text)
    sections_list = []
    for section in SECTIONS:
        text_val = parsed.sections.get(section.key, "")
        words = word_count(text_val)
        sections_list.append(ProfileSection(
            key=section.key,
            heading=section.heading,
            label=section.label,
            hint=section.hint,
            word_limit=section.word_limit,
            text=text_val,
            words=words,
        ))
    
    total = sum(word_count(s.text) for s in sections_list) + word_count(parsed.other)
    
    return {
        "sections": sections_list,
        "other": parsed.other,
        "total_words": total,
        "hard_limit": HARD_WORD_LIMIT,
        "is_structured": bool(parsed.sections) and not parsed.other.strip(),
        "rubric_queued": True,
    }
