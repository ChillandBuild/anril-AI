"""What a template send saves on its `messages` row (migration 394).

Every path that sends a WhatsApp template and logs it in the chat adds `**template_fields(...)` (or
`template_fields_by_name`) to its insert, so the row carries:
  template_id       Anril's message_templates.id (primary way to find every send of a template)
  meta_template_id  Meta's id for the same template
  template_name     its name
  template_text     the exact words the customer got, blanks filled -- what Chats shows
`content` keeps whatever the path wrote before ("[Template: name]" labels are matched by the Sent page).
"""
import logging

from app.services.template_params import render_body

logger = logging.getLogger(__name__)


def template_fields(template: dict | None, *, words: str | None, name: str | None = None) -> dict:
    t = template or {}
    return {
        "template_id": t.get("id"),
        "meta_template_id": t.get("meta_template_id"),
        "template_name": t.get("name") or name,
        "template_text": words or None,
    }


def words_from_components(body_text: str | None, components: list[dict] | None) -> str:
    """The body as sent: its {{n}} filled from the Meta send components' body parameters."""
    params: list[dict] = []
    for comp in components or []:
        if (comp.get("type") or "").lower() == "body":
            params = [{"text": p.get("text", "")} for p in comp.get("parameters") or [] if p.get("type") == "text"]
    return render_body(body_text, params)


def template_fields_by_name(db, tenant_id: str, name: str, *, words: str | None = None,
                            values: list[str] | None = None) -> dict:
    """template_fields for a caller that only knows the template's name. Never raises: a failed
    lookup still saves the name and the words, and never stops the send being logged."""
    row = None
    try:
        rows = (db.table("message_templates").select("id,meta_template_id,name,body_text")
                .eq("tenant_id", tenant_id).eq("name", name).limit(1).execute().data) or []
        row = rows[0] if rows else None
    except Exception as e:
        logger.warning("template_log: lookup of template %r failed for tenant %s: %s", name, tenant_id, e)
    if not words and row and values is not None:
        words = render_body(row.get("body_text"), [{"text": str(v)} for v in values])
    return template_fields(row, words=words, name=name)
