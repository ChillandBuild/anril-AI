import asyncio
import json
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, BackgroundTasks, Request, Response
from app.db.supabase import get_supabase
from app.owner_wa import inbound as owner_inbound
from app.services import otp as otp_service
from app.services.growth import record_stage_event
from app.services import wa_identity, wa_windows
from app.services.google_ads_attribution import parse_google_ref
from app.services.failover import set_portfolio_limit
from app.services.limit_alerts import handle_account_alert
from app.services.meta_cloud import tier_from_capability_update
from app.services import staff_attendance
from app.staff_attendance import inbound as attendance_inbound
from app.services.meta_webhook_verify import matches_any_tenant_verify_token, verify_meta_signature
from app.services.entitlements import meter
from app.services.segmentation import new_lead_score_and_segment

logger = logging.getLogger(__name__)
router = APIRouter()

# Exact-match opt-out phrases. Checked on every inbound message, not just the first
# reply after a template send -- until 2026-09-09 this only fired inside a broadcast
# window, so "stop" typed mid-conversation (including mid-paid-intake) fell through
# to intake.py's _CANCEL_WORDS instead, which cancels a session but records no
# opted_out flag. The list stays deliberately tiny and exact-match (see
# test_opt_out_keywords.py's documented gap on decorated forms) so a false positive
# here -- silently killing re-engagement for a lead who typed something else -- stays
# effectively impossible.
_STOP_WORDS = frozenset({
    "stop", "unsubscribe", "ஆர்வம் இல்லை",
    # Added 2026-11-25 (owner's list). Still whole-message matches only.
    "stop please", "please stop", "stop sending", "stop messages", "not interested",
    "unsubscribe me", "no more messages", "don't message", "dont message", "remove me",
    "வேண்டாம்", "நிறுத்து", "நிறுத்துங்கள்", "ஆர்வமில்லை", "venam", "vendam", "niruthu",
})

# What the business sends from the WhatsApp Business phone app (coexistence) that the chat shows.
# media_placeholder (history media older than 14 days) has no file left to show and stays skipped.
_ECHO_TYPES = ("text", "image", "video", "audio", "document", "sticker")
# Phones per leads lookup when a coexistence contact sync arrives (keeps the URL short).
_CONTACT_SYNC_CHUNK = 200


def _is_opt_out(body: str) -> bool:
    # Phone keyboards type a curly apostrophe ("don’t"), and spaces can double up.
    normalized = " ".join(body.replace("’", "'").lower().split())
    return normalized in _STOP_WORDS


# Meta delivery error codes that mean the RECIPIENT's number itself is the problem
# (invalid number / not on WhatsApp / blocked the business) — safe to permanently
# exclude that one lead. 131026 matches upload.py's own "undeliverable" mapping.
# Every other failure code (transient throttles like 131049/131048/131056/130472,
# and account-level failures like 131031 "Business Account locked") is NOT
# evidence this specific number is bad — flagging the lead for those would
# wrongly blacklist a healthy contact every time the account itself gets
# rate-limited or restricted.
PERMANENT_UNDELIVERABLE_ERROR_CODES = frozenset({131026})


def _is_recipient_undeliverable_error(code) -> bool:
    try:
        return int(code) in PERMANENT_UNDELIVERABLE_ERROR_CODES
    except (TypeError, ValueError):
        return False


def _delivery_fail_detail(err: dict) -> str:
    """Human-readable detail from a Meta status-webhook error object.

    Mirrors _meta_error_detail() on the send path so broadcast_recipients.fail_detail
    reads the same whether Meta rejected the send synchronously or reported the
    failure later via webhook. error_data.details carries Meta's richest text
    ("Failed to send message because there were one or more errors related to your
    payment method."); title/message are the terse fallbacks.
    """
    if not err:
        return ""
    error_data = err.get("error_data")
    detail = (error_data or {}).get("details") if isinstance(error_data, dict) else None
    detail = (detail or err.get("message") or err.get("title") or "").strip()
    if not detail:
        return ""
    code = err.get("code")
    if code is not None and f"#{code}" not in detail:
        detail = f"(#{code}) {detail}"
    return detail[:300]


def _get_tenant_id_for_meta_number(phone_number_id: str, db) -> str | None:
    try:
        result = db.table("phone_numbers").select("tenant_id").eq("meta_phone_number_id", phone_number_id).maybe_single().execute()
        return (result.data or {}).get("tenant_id") if result else None
    except Exception:
        return None


def _get_tenant_id_for_waba(waba_id: str, db) -> str | None:
    """The one tenant whose connected WABA this is. A WABA shared by several
    tenants is ambiguous, so None -- never guess whose payload it is."""
    try:
        rows = db.table("app_settings").select("tenant_id").eq("key", "meta_waba_id").eq("value", waba_id).execute().data or []
        tenants = {r["tenant_id"] for r in rows if r.get("tenant_id")}
        return tenants.pop() if len(tenants) == 1 else None
    except Exception:
        return None


async def _handle_opt_out(phone: str, tenant_id: str, db, lead_id: str | None = None) -> bool:
    """`phone` is where the reply goes (a phone, or a WhatsApp ID for a user with no phone); the lead is
    `lead_id` when the caller knows it, else found by phone."""
    try:
        if not lead_id:
            lead = db.table("leads").select("id").eq("phone", phone).eq("tenant_id", tenant_id).maybe_single().execute()
            if not lead or not lead.data:
                return False
            lead_id = lead.data["id"]
        await _record_per_broadcast_opt_out(lead_id, phone, tenant_id, db)
        logger.info(f"Lead {lead_id} hard-opted out from {phone}")
        try:
            # A text opt-out is a marketing opt-out, not a refund -- exclude 'paid'
            # (and 'resolved', already outside intake.py's _ACTIVE_STATUSES) so
            # someone who already paid still receives the consultation they bought.
            cancelled_sessions = db.table("intake_sessions").update({"status": "cancelled"}).eq(
                "lead_id", lead_id
            ).eq("tenant_id", tenant_id).in_(
                "status",
                [
                    "offer_pending", "awaiting_package_choice", "awaiting_addon_choice",
                    "collecting", "awaiting_confirmation", "awaiting_payment",
                ],
            ).execute()
            from app.services.deals import sync_intake_session
            for session in cancelled_sessions.data or []:
                sync_intake_session(session, db=db)
        except Exception as e:
            logger.warning(f"Cancelling in-progress intake session on opt-out failed for lead {lead_id}: {e}")
        try:
            from app.services.meta_cloud import send_text_message
            await send_text_message(
                to_number=phone,
                text="நன்றி! உங்கள் விருப்பத்தை மதிக்கிறோம். இனிமேல் நாங்கள் உங்களை தொடர்பு கொள்ள மாட்டோம். 🙏\n\n(Thank you! We respect your preference and will not contact you further.)",
                tenant_id=tenant_id,
            )
        except Exception as e:
            logger.warning(f"Opt-out reply failed for {phone}: {e}")
        return True
    except Exception as e:
        logger.error(f"opt-out DB update failed for {phone}: {e}")
        return False


def _record_shared_number(db, tenant_id: str, value: dict, msg: dict) -> None:
    """A `contacts` message. Only WhatsApp's "Share my number" reply (origin contact_request, sent after the
    team's Ask for number) counts: its verified number goes on the sender's lead (joined into an older lead
    that already has it), and the chat shows it. Any other contact card is ignored, as before."""
    phone = wa_identity.shared_phone(msg)
    sender = wa_identity.sender_from(value, msg)
    if not phone or not sender.user_id:
        return
    lead = wa_identity.resolve_lead(db, tenant_id, wa_identity.WaSender("", sender.user_id, sender.username, ""), "id")
    if not lead:
        logger.info(f"shared number: no lead for this WhatsApp ID tenant={tenant_id}")
        return
    if not wa_identity.asked_for_number(db, tenant_id, lead["id"]):
        # Only the reply to the team's Ask for number counts: a card nobody asked for could carry anyone's number.
        logger.info(f"shared number: lead {lead['id']} was not asked for a number recently, ignored")
        return
    lead_id = wa_identity.attach(db, tenant_id, lead["id"], sender.user_id, phone=phone)
    try:
        db.table("messages").insert({
            "lead_id": lead_id, "tenant_id": tenant_id, "direction": "inbound", "channel": "whatsapp",
            "content": f"Shared their WhatsApp number: {phone}", "is_ai_generated": False,
            "meta_message_id": msg.get("id") or None,
        }).execute()
    except Exception as e:  # a webhook retry: the message id is already saved
        logger.info(f"shared number message not saved for lead {lead_id}: {type(e).__name__}")
    # The customer replied, like at every other inbound site: a pending "you've gone quiet" nudge no longer applies.
    try:
        from app.services.silence_nudge import cancel_pending
        cancel_pending(db, lead_id)
    except Exception:
        logger.exception("Silence nudge cancel failed for lead %s", lead_id)


async def _record_per_broadcast_opt_out(lead_id: str, phone: str, tenant_id: str, db) -> None:
    recipient_row: dict | None = None
    tag_id: str | None = None
    try:
        recent = (
            db.table("broadcast_recipients")
            .select("id, broadcast_id, tag_id, created_at")
            .eq("tenant_id", tenant_id)
            .eq("lead_id", lead_id)
            .eq("send_status", "sent")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        recipient_row = (recent.data or [None])[0] if recent.data else None
        tag_id = recipient_row.get("tag_id") if recipient_row else None
    except Exception as e:
        logger.error(f"Per-broadcast opt-out: recipient lookup failed for {phone}: {e}")

    if recipient_row:
        # opted_out_at is what Broadcast history counts as "said stop". send_status stays 'sent':
        # the message really went out, so it keeps counting as sent / delivered / opened (and for
        # "paid within 7 days"). If the full write fails (e.g. the fail_reason column is missing,
        # as it was in prod until 2026-11-25), retry without fail_reason so the stop still shows.
        stamp = {"opted_out_at": datetime.now(timezone.utc).isoformat()}
        try:
            db.table("broadcast_recipients").update({**stamp, "fail_reason": "opted_out"}) \
                .eq("id", recipient_row["id"]).eq("tenant_id", tenant_id).execute()
        except Exception as e:
            logger.warning(f"Per-broadcast opt-out: full update failed for {phone}, retrying without fail_reason: {e}")
            try:
                db.table("broadcast_recipients").update(stamp) \
                    .eq("id", recipient_row["id"]).eq("tenant_id", tenant_id).execute()
            except Exception as e2:
                logger.error(f"Per-broadcast opt-out: stop NOT recorded on broadcast row for {phone}: {e2}")

    try:
        if tag_id:
            db.table("lead_tag_opt_outs").upsert({
                "tenant_id": tenant_id,
                "lead_id": lead_id,
                "tag_id": tag_id,
                "opted_out_at": datetime.now(timezone.utc).isoformat(),
                "source": "inbound",
            }, on_conflict="tenant_id,lead_id,tag_id").execute()
        else:
            tags = db.table("broadcast_tags").select("id").eq("tenant_id", tenant_id).execute()
            for t in (tags.data or []):
                db.table("lead_tag_opt_outs").upsert({
                    "tenant_id": tenant_id,
                    "lead_id": lead_id,
                    "tag_id": t["id"],
                    "opted_out_at": datetime.now(timezone.utc).isoformat(),
                    "source": "inbound",
                }, on_conflict="tenant_id,lead_id,tag_id").execute()
            try:
                db.table("lead_tag_opt_outs").insert({
                    "tenant_id": tenant_id,
                    "lead_id": lead_id,
                    "tag_id": None,
                    "opted_out_at": datetime.now(timezone.utc).isoformat(),
                    "source": "inbound",
                }).execute()
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"Per-broadcast opt-out: lead_tag_opt_outs insert failed (table missing?): {e}")

    try:
        db.table("leads").update({
            "opted_out": True,
            "opted_out_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
    except Exception as e:
        logger.error(f"Per-broadcast opt-out: leads.opted_out update failed for {phone}: {e}")

    # Customers > Said stop shows how they stopped and which broadcast they answered.
    broadcast_name = None
    if recipient_row and recipient_row.get("broadcast_id"):
        try:
            sb = (db.table("scheduled_broadcasts").select("template_name")
                  .eq("id", recipient_row["broadcast_id"]).eq("tenant_id", tenant_id).limit(1).execute()).data or []
            broadcast_name = sb[0].get("template_name") if sb else None
        except Exception:
            broadcast_name = None
    from app.services.said_stop import record_source
    record_source(db, tenant_id, lead_id, "stop_reply", broadcast_name)

    logger.info(f"Per-broadcast opt-out recorded for {phone} (broadcast_recipient={recipient_row is not None}, tag_id={tag_id})")


def _has_prior_inbound_in_broadcast(lead_id: str, broadcast_sent_at: str | None, tenant_id: str, db, exclude_msg_id: str) -> bool:
    if not broadcast_sent_at:
        return False
    try:
        prior = (
            db.table("messages")
            .select("id")
            .eq("lead_id", lead_id)
            .eq("tenant_id", tenant_id)
            .eq("direction", "inbound")
            .gte("created_at", broadcast_sent_at)
            .neq("meta_message_id", exclude_msg_id)
            .limit(1)
            .execute()
        )
        return bool(prior.data)
    except Exception:
        return False


@router.get("")
async def verify_webhook(request: Request):
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")

    # One address serves every tenant, so any tenant's verify token (or the env one) is accepted.
    if mode == "subscribe" and matches_any_tenant_verify_token(token):
        logger.info("WhatsApp webhook verified")
        return Response(content=challenge, media_type="text/plain")

    logger.warning("Webhook verification failed — token mismatch")
    return Response(content="Forbidden", status_code=403)


def _meta_time(timestamp) -> datetime:
    """When the customer sent the message (Meta's unix seconds); now when missing or unreadable."""
    try:
        return datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(timezone.utc)


# Meta's business-account webhooks: identified by the WABA (entry.id), never a phone number.
ACCOUNT_FIELDS = ("business_capability_update", "phone_number_quality_update", "account_alerts")


def _resolve_tenant_from_payload(payload: dict, db) -> str | None:
    """Extract first phone_number_id from payload and look up its tenant."""
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            phone_id = (
                value.get("metadata", {}).get("phone_number_id")
                or value.get("phone_number_id", "")
            )
            if phone_id:
                tenant = _get_tenant_id_for_meta_number(phone_id, db)
                if tenant:
                    return tenant
    # Business-account events (ACCOUNT_FIELDS) carry no phone number, only the
    # WABA id as entry.id. The signature is still verified against the tenant
    # found here.
    for entry in payload.get("entry", []):
        if entry.get("id") and any(c.get("field") in ACCOUNT_FIELDS for c in entry.get("changes", [])):
            tenant = _get_tenant_id_for_waba(str(entry["id"]), db)
            if tenant:
                return tenant
    # Template events (status, edits) carry the template id, not a phone number.
    from app.routes.templates import tenant_for_template_payload
    return tenant_for_template_payload(db, payload)


async def _transcribe_whatsapp_audio(media_id: str, tenant_id: str) -> tuple[str, str]:
    from app.services.meta_cloud import download_media_from_meta
    from app.services.gemini_client import gemini_speech_to_text

    audio_bytes, mime_type, _media_url = await download_media_from_meta(media_id, tenant_id=tenant_id)
    # WhatsApp keeps a customer's voice note only about a week: keep our own copy for Play (best effort).
    try:
        from app.db.supabase import get_supabase
        from app.services import media_store
        await asyncio.to_thread(media_store.save, get_supabase(), tenant_id, media_id, audio_bytes, mime_type, "audio")
    except Exception as e:
        logger.warning(f"Voice note copy skipped for media {media_id}: {type(e).__name__}")
    transcript = await gemini_speech_to_text(
        audio_bytes=audio_bytes,
        mime_type=mime_type,
        tenant_id=tenant_id,
    )
    return transcript, mime_type


async def _handle_booking_message(db, tenant_id: str, lead_id: str, phone: str, msg_type: str, msg: dict, body: str) -> bool:
    """v9.2 Bookings: a tap on our own booking rows and buttons (bk_yes: / bk_cancel: on a reminder, bkc:... in the
    chat booking lists) or a booking code ("BK-0012", sent from the booking page's WhatsApp button). True = handled:
    the message is already saved in the chat, and it is NOT passed on to the AI. A tap is always handled, even one
    that fails or is stale. Never raises."""
    payload = _button_payload(msg_type, msg)
    if payload.startswith(("bk_", "bkc:")):
        try:
            from app.services import booking_chat
            _stamp_inbound(db, tenant_id, lead_id)
            handle = booking_chat.handle_tap if payload.startswith("bkc:") else booking_chat.handle_reminder_tap
            await handle(db, tenant_id, lead_id, phone, payload)
        except Exception as e:
            logger.error(f"booking tap failed tenant={tenant_id}: {type(e).__name__}: {e}")
        return True
    if msg_type != "text" or "bk" not in (body or "").lower():
        return False
    try:
        from app.services import booking_messages
        return bool(await booking_messages.handle_booking_code(db, tenant_id, lead_id, phone, body))
    except Exception as e:
        logger.error(f"booking message handling failed tenant={tenant_id}: {type(e).__name__}: {e}")
    return False


def _inbound_stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stamp_inbound(db, tenant_id: str, lead_id: str) -> None:
    """The 24-hour window (confirmations, reply buttons) reads leads.last_inbound_at, which otherwise only the AI
    path stamps; a message answered before the AI never reaches it. Never raises."""
    try:
        db.table("leads").update({"last_inbound_at": _inbound_stamp()}).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
    except Exception as e:
        logger.warning(f"last_inbound_at not stamped for lead {lead_id}: {e}")


def _button_payload(msg_type: str, msg: dict) -> str:
    """A template quick-reply tap ("button" .payload) or an in-window reply button ("interactive" .button_reply.id)."""
    if msg_type == "button":
        return ((msg.get("button") or {}).get("payload") or "").strip()
    if msg_type == "interactive":
        reply = (msg.get("interactive") or {})
        return str((reply.get("button_reply") or reply.get("list_reply") or {}).get("id") or "").strip()
    return ""


async def _handle_feedback_message(db, tenant_id: str, lead_id: str, phone: str, msg_type: str, msg: dict, body: str) -> bool:
    """v9.2 Customers › Feedback: a star tap (payload fb:<n>:<id>) or the "what went wrong" answer after 1–3 stars.
    True = handled (already saved in the chat; NOT passed to the AI). Never raises."""
    try:
        from app.services import customer_feedback
        payload = _button_payload(msg_type, msg)
        if payload.startswith("fb:"):
            return bool(await customer_feedback.handle_feedback_button(db, tenant_id, lead_id, phone, payload))
        if msg_type == "text" and body:
            return bool(await customer_feedback.handle_feedback_text(db, tenant_id, lead_id, phone, body))
    except Exception as e:
        logger.error(f"feedback message handling failed tenant={tenant_id}: {type(e).__name__}: {e}")
    return False


async def _handle_business_line_message(db, tenant_id: str, lead_id: str, phone: str, msg_type: str, body: str,
                                        interactive_id: str, phone_number_id: str) -> tuple[str, str | None]:
    """Businesses on one number: ("stop", None) = the "which business?" picker went out (saved in the chat,
    NOT passed to the AI or the shop welcome); ("reply", text) = a picker tap was saved and the AI should now
    answer `text` (the lead's earlier question, else the business's name); ("pass", None) = untouched.
    Only typed text and taps: a voice note or photo is never swallowed by the picker. Never raises."""
    try:
        from app.services import business_lines
        if not business_lines.feature_on(tenant_id):
            return "pass", None
        is_tap = msg_type in ("button", "interactive") and (interactive_id or "").startswith(business_lines.PICK_PREFIX)
        # Only typed text and our own picker taps. Every other tap (Accept quote, PO Confirm, a menu
        # choice, the shop buttons) and every form, photo or voice note goes on to its own handler.
        if msg_type != "text" and not is_tap:
            return "pass", None
        route = business_lines.route_inbound(db, tenant_id, lead_id, body, interactive_id if is_tap else None)
        if route.action == "picked":
            return "reply", route.replay_text or route.line["name"]
        if route.action == "send_picker":
            # The picker is an automatic reply: same rules as the shop welcome (Auto-Reply off,
            # staff took over the chat, and the business's own suppliers get nothing automatic).
            from app.services.shop_chat import _automatic_allowed
            if not _automatic_allowed(db, tenant_id, lead_id, phone):
                return "pass", None
            from app.services.business_line_picker import send_picker
            return ("stop", None) if await send_picker(db, tenant_id, lead_id, phone, phone_number_id) else ("pass", None)
    except Exception as e:
        logger.error(f"business line handling failed tenant={tenant_id}: {type(e).__name__}: {e}")
    return "pass", None


def _order_body(tenant_id: str, msg: dict) -> str:
    """The chat line for a cart sent from WhatsApp's own catalogue ("Sent a cart: 3 items"). Only a business the
    Anril team moved to In chat keeps it; for everyone else it stays dropped, as before (no body = skipped)."""
    from app.services.shop_settings import order_mode
    if order_mode(tenant_id) != "chat":
        return ""
    count = 0
    for p in ((msg.get("order") or {}).get("product_items") or [])[:30]:
        try:
            count += max(int((p or {}).get("quantity") or 0), 0)
        except (TypeError, ValueError):
            continue
    return f"Sent a cart: {count} item{'' if count == 1 else 's'}" if count else ""


async def _handle_shop_message(db, tenant_id: str, lead_id: str, phone: str, msg_type: str, msg: dict, body: str,
                               new_customer: bool) -> bool:
    """WhatsApp shop: the welcome on a brand-new customer's first message, the shop / My orders / Talk to us
    buttons and words, and the COD Confirm / Cancel taps. True = handled (already saved in the chat;
    NOT passed to the AI). Only typed text and button taps: a voice note, photo or file is saved and
    answered by the background task, so it must never be swallowed here. Never raises."""
    try:
        from app.services import shop_chat
        if msg_type not in ("text", "button", "interactive", "order"):
            return False
        payload = _button_payload(msg_type, msg)
        if payload.startswith(("shop:", "cod_yes:", "cod_no:")) or msg_type in ("text", "order"):
            _stamp_inbound(db, tenant_id, lead_id)
        if msg_type == "order":
            # A cart is always the shop's: answered there, and never passed to the AI as "Sent a cart".
            await shop_chat.handle(db, tenant_id, lead_id, phone, "", "", new_customer, order=msg.get("order") or {})
            return True
        if msg_type in ("button", "interactive") and not payload.startswith(("shop:", "cod_yes:", "cod_no:")):
            return False
        text = body if msg_type == "text" else ""
        return bool(await shop_chat.handle(db, tenant_id, lead_id, phone, payload, text, new_customer))
    except Exception as e:
        logger.error(f"shop message handling failed tenant={tenant_id}: {type(e).__name__}: {e}")
        if msg_type == "order":     # a cart is the shop's even when it fails: never the AI's "Sent a cart" to answer
            return True
    return False


async def _process_inbound_message_background(
    lead_id: str,
    tenant_id: str,
    phone: str,
    body: str,
    msg_type: str,
    meta_phone_number_id: str = "",
    meta_message_id: str = "",
    meta_media_id: str = "",
    interactive_id: str = "",
    form_response: str = "",
    referral_ad_id: str = "",
    context_wamid: str = "",
) -> None:
    from app.db.supabase import get_supabase
    db = get_supabase()
    try:
        # Keep our own copy of a photo / video / document / sticker: WhatsApp deletes it after about a
        # week (voice notes are kept by _transcribe_whatsapp_audio). Best effort.
        kept = None
        if msg_type in ("image", "video", "document", "sticker") and meta_media_id:
            kept = await _keep_whatsapp_media(db, tenant_id, meta_media_id, msg_type, meta_message_id)
        if msg_type == "audio" and not body and meta_media_id:
            try:
                body, media_mime_type = await _transcribe_whatsapp_audio(meta_media_id, tenant_id)
                meter(db, tenant_id, "ai_speech_to_text")
            except Exception as audio_err:
                logger.error(f"Audio transcription failed for lead {lead_id} media {meta_media_id}: {audio_err}")
                return
            if not body:
                logger.info(f"Audio message {meta_media_id} produced empty transcript for lead {lead_id}")
                return
            db.table("messages").insert({
                "lead_id": lead_id,
                "direction": "inbound",
                "channel": "whatsapp",
                "content": body,
                "is_ai_generated": False,
                "meta_message_id": meta_message_id or meta_media_id,
                "tenant_id": tenant_id,
                "media_url": f"meta:{meta_media_id}",
                "media_type": "audio",
                "media_mime_type": media_mime_type,
            }).execute()
            # The thread has moved on — drop any pending silence nudge. This is
            # an optimisation only; _thread_unchanged() at fire time is what
            # actually prevents a nudge landing on top of a reply.
            try:
                from app.services.silence_nudge import cancel_pending
                cancel_pending(db, lead_id)
            except Exception:
                logger.exception("Silence nudge cancel failed for lead %s", lead_id)
            try:
                from app.services.notify import notify_assigned_caller_of_reply
                notify_assigned_caller_of_reply(lead_id, tenant_id, db=db)
            except Exception:
                pass
            try:
                db.table("leads").update({"outbound_no_reply_count": 0}).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
            except Exception:
                pass

        # Update conversation state counters
        from app.services.conversation_state import get_or_create_state
        from datetime import datetime, timezone
        conv_state = get_or_create_state(lead_id, tenant_id, db)
        new_count = (conv_state.get("message_count") or 0) + 1

        db.table("lead_conversation_state").update({
            "message_count": new_count,
            "last_activity_at": datetime.now(timezone.utc).isoformat(),
        }).eq("lead_id", lead_id).eq("tenant_id", tenant_id).execute()

        # Check if compaction needed (threshold: 10)
        if new_count >= 10:
            try:
                from app.services.conversation_compactor import compact_conversation
                await compact_conversation(lead_id, tenant_id, db, mode="rolling")
            except Exception as compact_err:
                logger.error(f"Compaction failed for lead {lead_id}: {compact_err}")

        # A photo / video / document / sticker, captioned or not (services/inbound_media.py): read
        # and answered, handed to the team, or the video line. Only a file the AI read as a question
        # goes on to the reply engine below, as its caption plus "[Photo: what the AI saw]".
        if msg_type in ("image", "video", "document", "sticker"):
            from app.services import purchases as purchases_service
            try:
                supplier = purchases_service.supplier_by_phone(db, tenant_id, phone)
            except Exception:
                supplier = None
            if supplier:  # the business's own supplier: never read, never answered
                purchases_service.note_supplier_message(db, tenant_id, lead_id, supplier)
                return
            from app.services import inbound_media
            from app.services.ai_reply import send_whatsapp

            async def send_text(text: str) -> str | None:
                return await send_whatsapp(phone, text, tenant_id=tenant_id, phone_number_id=meta_phone_number_id or None)

            data, mime = kept or (None, None)
            note_line = await inbound_media.handle(
                db, tenant_id=tenant_id, lead_id=lead_id, channel="whatsapp", message_id=meta_message_id,
                media_type=msg_type, mime=mime, data=data, caption=body, send_text=send_text,
            )
            if not note_line:
                return
            body = f"{body}\n{note_line}" if body else note_line

        # Route text-like inbound content, including transcribed audio, a photo / PDF the AI read
        # (above), and a location pin (synthesized to text in the webhook loop above) into the
        # reply engine. Settings > Auto-Reply off = nothing automatic reaches the customer: no
        # typing indicator (generate_reply checks it for the reply itself).
        from app.services.automation_guards import ai_replies_allowed_for_lead
        auto_reply_on = ai_replies_allowed_for_lead(db, tenant_id, "whatsapp", lead_id)
        if msg_type in ("text", "button", "interactive", "audio", "image", "document", "video", "location") and body:
            if meta_message_id and meta_phone_number_id and auto_reply_on:
                try:
                    from app.services.meta_cloud import send_typing_indicator
                    await send_typing_indicator(
                        message_id=meta_message_id,
                        phone_number_id=meta_phone_number_id,
                        tenant_id=tenant_id,
                    )
                except Exception as typing_err:
                    logger.warning(f"Typing indicator failed for lead {lead_id}: {typing_err}")
            # Must run BEFORE route_intake: a consumed turn never reaches
            # generate_reply, so a lead who asks for Tamil mid-intake would
            # otherwise never get the lock set.
            try:
                from app.services.ai_reply import record_tamil_lock_request
                record_tamil_lock_request(db, lead_id, tenant_id, body)
            except Exception as e:
                logger.error(f"Tamil lock check failed for lead {lead_id}: {e}")
            # No pre-AI interception any more: selling packages, collecting the client's
            # required details and sending the payment link are tools the reply brain
            # calls itself (services/deal_turn.py). route_intake stays in intake.py,
            # unused, until the legacy state machine is removed.
            # A submitted WhatsApp Form: package, add-ons and details are saved through the same
            # guarded executors the AI uses and the payment link goes out. Customer-asked, so it
            # runs even with auto-reply off. "continue" = not applied: the AI answers the summary.
            if form_response:
                from app.services import whatsapp_forms
                try:
                    result = await whatsapp_forms.handle_submission(
                        db, tenant_id=tenant_id, lead_id=lead_id, phone=phone, raw=form_response,
                        meta_message_id=meta_message_id, phone_number_id=meta_phone_number_id or None,
                    )
                except Exception:
                    logger.exception("WhatsApp Form submission failed for lead %s -- continuing in chat", lead_id)
                    result = "continue"
                if result in ("handled", "ignored"):
                    return
            # A WhatsApp Form chosen for the ad they came from or the broadcast they answered
            # (whatsapp_form_reach; a typed message can answer a broadcast too, so every
            # message is checked). Automatic, so only with Auto-Reply on; the client picks
            # INSTEAD of Anril's reply or AFTER it. A failure never blocks the reply.
            form_match = None
            if not form_response and auto_reply_on:
                try:
                    from app.services import whatsapp_form_reach
                    form_match = whatsapp_form_reach.inbound_match(
                        db, tenant_id, lead_id, ad_id=referral_ad_id or None, context_wamid=context_wamid or None,
                    )
                    if form_match and form_match["timing"] == "instead":
                        from app.services.intake import note_lead_message
                        note_lead_message(db, tenant_id, lead_id)
                        await whatsapp_form_reach.send_match(
                            db, tenant_id, lead_id, phone, form_match, meta_phone_number_id or None,
                        )
                        return
                except Exception:
                    logger.exception("Form for ad/broadcast failed for lead %s -- replying as usual", lead_id)
                    form_match = None
            # A supplier tapped Confirm / Change date on a purchase order (Purchases): record it,
            # tell the owner, and never let the AI answer a supplier's button.
            from app.services import purchases as purchases_service
            po_button = purchases_service.button_po(interactive_id)
            if po_button:
                try:
                    if await purchases_service.answer_from_supplier(db, tenant_id, phone, *po_button):
                        return
                except Exception as e:
                    logger.error(f"Purchase order button failed for lead {lead_id}: {e}")
                    return
            # Any other message from one of the business's own suppliers: never an AI reply.
            try:
                supplier = purchases_service.supplier_by_phone(db, tenant_id, phone)
            except Exception:
                supplier = None
            if supplier:
                purchases_service.note_supplier_message(db, tenant_id, lead_id, supplier)
                return
            # Accept quote (Orders & payments): it becomes an order and the advance link goes
            # out. Customer-asked, like a payment, so it runs even with auto-reply off.
            from app.services.order_quotes import accept_from_chat, deal_from_button
            quote_deal = deal_from_button(interactive_id)
            if quote_deal:
                try:
                    await accept_from_chat(db, tenant_id, lead_id, quote_deal)
                except Exception as e:
                    logger.error(f"Quote accept failed for lead {lead_id}: {e}")
                return
            # Quick messages in a row get one reply: only the newest one's goes ahead, and it reads
            # the whole thread (services/reply_debounce.py).
            from app.services.reply_debounce import wait_for_quiet
            if not await wait_for_quiet(db, tenant_id, lead_id, "meta_message_id", meta_message_id):
                return
            # "book", "move my booking": the tap list opens without the AI (the owner's switch). Last before the
            # reply, so the shop's steps, star feedback, forms and quotes have all had their turn.
            from app.services import booking_chat
            if await booking_chat.handle_words(db, tenant_id, lead_id, phone, body):
                _stamp_inbound(db, tenant_id, lead_id)
                return
            try:
                from app.services.context_builder import build_scorer_context
                context_block = build_scorer_context(lead_id, db)
                from app.services.ai_reply import generate_reply
                await generate_reply(
                    lead_id=lead_id,
                    message=body,
                    phone=phone,
                    context_block=context_block,
                    phone_number_id=meta_phone_number_id or None,
                    inbound_media_type=msg_type,
                    meta_message_id=meta_message_id or meta_media_id or None,
                    interactive_id=interactive_id or None,
                )
            except Exception as e:
                logger.error(f"Reply routing failed for lead {lead_id}: {e}")
            if form_match and form_match["timing"] == "after":
                try:
                    from app.services import whatsapp_form_reach
                    await whatsapp_form_reach.send_match(
                        db, tenant_id, lead_id, phone, form_match, meta_phone_number_id or None,
                    )
                except Exception:
                    logger.exception("Form after reply failed for lead %s", lead_id)
    except Exception as err:
        logger.error(f"Background inbound message processing failed for lead {lead_id}: {err}")


async def _keep_whatsapp_media(db, tenant_id: str, media_id: str, media_type: str,
                               message_id: str) -> tuple[bytes, str] | None:
    """Save the file to chat-media and note its size on the message (the document card shows it)."""
    from app.services import media_store
    kept = await media_store.keep_from_meta(db, tenant_id, media_id, media_type)
    if kept and message_id:
        try:
            db.table("messages").update({"media_size_bytes": len(kept[0])}).eq("meta_message_id", message_id) \
                .eq("tenant_id", tenant_id).execute()
        except Exception:
            logger.warning("File size not noted for message %s", message_id)
    return kept


def _pause_or_resume_automations(tenant_id: str | None, value: dict) -> None:
    """Alerts & automations (v9.2 #26): a template that is rejected, paused or switched off pauses every
    automation using it (red banner + bell); when it is approved again, only what this paused comes back.
    Never breaks the webhook."""
    try:
        name = str((value or {}).get("message_template_name") or "").strip()
        status = str((value or {}).get("event") or "").strip().upper()
        if not tenant_id or not name or not status:
            return
        from app.services.template_pauses import on_template_status_change
        on_template_status_change(get_supabase(), tenant_id, name, status)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"template status: could not update automations for {tenant_id}: {e}")


def _apply_status_updates(db, tenant_id: str, statuses: list) -> None:
    """Meta delivery receipts (delivered, read, failed). Sync Supabase calls, run in
    a worker thread: every campaign send comes back as several of these, and one
    stalled query on the event loop froze the whole server for 35-45 s (24 and 26
    Oct 2026)."""
    for status_update in statuses:
        message_id = status_update.get("id")
        status = status_update.get("status")

        if message_id and status == "failed":
            # Meta's limit counts delivered messages only, so a template
            # that failed no longer counts against it.
            try:
                db.table("template_send_log").delete()                                 .eq("meta_message_id", message_id).eq("tenant_id", tenant_id).execute()
            except Exception as e:
                logger.warning(f"Un-counting failed template {message_id} failed: {e}")
            # The Auto-Messages log marked this "sent" when Meta accepted it; now say what really happened.
            try:
                from app.services.auto_messages import mark_send_failed
                first_err = (status_update.get("errors") or [{}])[0] or {}
                mark_send_failed(db, tenant_id, message_id, first_err.get("code"),
                                 first_err.get("title") or first_err.get("message"))
            except Exception as e:
                logger.warning(f"Auto-message log update for failed {message_id} failed: {e}")

        if message_id and status in ("delivered", "read", "failed"):
            try:
                update_payload: dict = {"delivery_status": status}
                err_code = None
                err_detail = ""
                # Capture Meta error code + title on failed status — surfaced in failed CSV
                if status == "failed":
                    errs = status_update.get("errors") or []
                    if errs:
                        first = errs[0] or {}
                        err_code = first.get("code")
                        err_title = first.get("title") or first.get("message")
                        err_detail = _delivery_fail_detail(first)
                        if err_code is not None:
                            update_payload["delivery_error_code"] = err_code
                        if err_title:
                            update_payload["delivery_error_title"] = err_title[:200]
                        logger.warning(
                            f"Meta delivery failure msg={message_id} code={err_code} "
                            f"title={err_title!r} detail={err_detail!r}"
                        )
                try:
                    updated = db.table("messages") \
                        .update(update_payload) \
                        .eq("meta_message_id", message_id) \
                        .eq("tenant_id", tenant_id) \
                        .execute()
                except Exception as col_err:
                    # Migration 061 may not be applied yet — retry without error columns
                    if "delivery_error_code" in str(col_err) or "delivery_error_title" in str(col_err):
                        logger.warning(f"Migration 061 not applied — saving status only: {col_err}")
                        updated = db.table("messages") \
                            .update({"delivery_status": status}) \
                            .eq("meta_message_id", message_id) \
                            .eq("tenant_id", tenant_id) \
                            .execute()
                    else:
                        raise
                logger.info(f"Message {message_id} status updated to {status}")
                # Mark lead as undeliverable so it's hidden from active views.
                # Only flag the LEAD for error codes that specifically mean this
                # recipient's number is the problem (e.g. 131026 wrong number).
                # Everything else — transient throttles AND account-level failures
                # like 131031 "Business Account locked" — is not evidence this
                # number is bad, and must not permanently blacklist the lead.
                #
                # broadcast_recipients.send_status is deliberately NOT changed here.
                # The row stays 'sent'; delivery failures are derived from
                # messages.delivery_status (failed CSV, tag counts, segment CSV).
                # Many readers treat send_status='sent' as "this lead was messaged"
                # (leads list, re-engagement, template_performance), so relabelling
                # a row would silently drop healthy leads over account-level
                # failures like 131042 payment issues.
                if status == "failed" and updated.data:
                    failed_lead_id = updated.data[0].get("lead_id")
                    if failed_lead_id:
                        if _is_recipient_undeliverable_error(err_code):
                            db.table("leads").update({"whatsapp_undeliverable": True}) \
                                .eq("id", failed_lead_id).eq("tenant_id", tenant_id).execute()
                        else:
                            logger.info(f"Delivery error {err_code} for lead {failed_lead_id} is not recipient-specific — not flagging undeliverable")
                    # Stamp Meta's own explanation so the failed CSV's fail_detail
                    # column is populated for webhook failures too, not just
                    # synchronous send rejections.
                    if err_detail:
                        try:
                            db.table("broadcast_recipients") \
                                .update({"fail_detail": err_detail}) \
                                .eq("meta_message_id", message_id) \
                                .eq("tenant_id", tenant_id) \
                                .execute()
                        except Exception as _fd_err:
                            logger.warning(f"broadcast_recipients fail_detail update failed: {_fd_err}")
                # A broadcast that never reached them takes no credit for their later chats.
                if status == "failed":
                    try:
                        from app.services import broadcast_scores
                        broadcast_scores.drop_failed(db, tenant_id, message_id)
                    except Exception as _bs_err:
                        logger.warning(f"Removing the broadcast score for failed {message_id} failed: {_bs_err}")
                # Lead proved reachable again — clear any stale undeliverable flag.
                if status in ("delivered", "read") and updated.data:
                    reachable_lead_id = updated.data[0].get("lead_id")
                    if reachable_lead_id:
                        try:
                            db.table("leads").update({"whatsapp_undeliverable": False}) \
                                .eq("id", reachable_lead_id).eq("tenant_id", tenant_id) \
                                .eq("whatsapp_undeliverable", True).execute()
                        except Exception as _wu_err:
                            logger.warning(f"Failed to clear whatsapp_undeliverable for lead {reachable_lead_id}: {_wu_err}")
                # Every delivered message carries the person's WhatsApp ID: saved on the lead now, so a later
                # message with no phone (a username, services/wa_identity.py) still finds this lead.
                if status == "delivered" and updated.data and status_update.get("recipient_user_id"):
                    try:
                        wa_identity.link_from_status(db, tenant_id, updated.data[0].get("lead_id"),
                                                     str(status_update["recipient_user_id"]))
                    except Exception as e:
                        logger.warning(f"WhatsApp ID link failed for {message_id}: {type(e).__name__}")
                # Bot Flow Builder per-node analytics: bump node delivered_count once
                if status == "delivered" and updated.data:
                    step_id = updated.data[0].get("automation_step_id")
                    if step_id:
                        try:
                            db.rpc("bump_automation_step_counter", {
                                "p_step_id": step_id,
                                "p_field": "delivered_count",
                                "p_delta": 1,
                            }).execute()
                        except Exception as e:
                            logger.warning(f"Failed to bump delivered_count for step {step_id}: {e}")
            except Exception as e:
                logger.error(f"Failed to update message {message_id} status to {status}: {e}")
            # v9.2 #18: a Meta Instant-form lead's welcome template. Delivered / read show on the form's
            # leads table; 131026 (no WhatsApp on that number) hands the lead to Call IQ. Never raises.
            try:
                from app.services.meta_lead_forms import apply_delivery_status
                first_err = (status_update.get("errors") or [{}])[0] or {}
                code = first_err.get("code")
                apply_delivery_status(db, tenant_id, message_id, status,
                                      int(code) if str(code or "").isdigit() else None)
            except Exception as e:
                logger.warning(f"form lead delivery status skipped for {message_id}: {type(e).__name__}: {e}")


@router.post("")
async def whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
):
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body)
    except Exception:
        payload = {}

    # Verify Meta X-Hub-Signature-256 (fail-closed: missing or invalid signatures are ignored)
    signature = request.headers.get("x-hub-signature-256")
    if not signature:
        logger.warning("WhatsApp webhook: missing signature — dropping")
        return Response(content="OK", status_code=200)
    db_sig = get_supabase()
    # Sync Supabase reads, off the event loop (see _apply_status_updates).
    tenant_for_sig = await asyncio.to_thread(_resolve_tenant_from_payload, payload, db_sig)
    if not tenant_for_sig:
        # Not yet signature-checked: cap what a stranger can write into the logs.
        fields = sorted({str(c.get("field"))[:40] for e in payload.get("entry", [])[:5] for c in e.get("changes", [])[:5]})
        logger.warning(f"WhatsApp webhook: no tenant for signed payload (fields={fields}) — dropping")
        return Response(content="OK", status_code=200)
    if not await asyncio.to_thread(verify_meta_signature, raw_body, signature, tenant_for_sig):
        logger.warning(f"WhatsApp webhook: invalid signature for tenant={tenant_for_sig} — dropping")
        return Response(content="OK", status_code=200)
    # Staff writing to the client's attendance number: Staff Attendance answers them, never a lead or the AI.
    for_attendance, payload = await asyncio.to_thread(staff_attendance.take, payload, tenant_for_sig)
    if for_attendance:
        background_tasks.add_task(attendance_inbound.handle, tenant_for_sig, for_attendance)
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            field = change.get("field")
            value = change.get("value", {})

            if field in ACCOUNT_FIELDS:
                # Business-account events name no phone number: entry.id is the WABA,
                # and it must be the signed tenant's own (never another client's).
                waba_id = str(entry.get("id") or "")
                if not waba_id or _get_tenant_id_for_waba(waba_id, get_supabase()) != tenant_for_sig:
                    logger.warning(f"{field}: WABA {waba_id} is not tenant {tenant_for_sig}'s -- skipping")
                    continue
                if field == "account_alerts":
                    await asyncio.to_thread(handle_account_alert, get_supabase(), tenant_for_sig, value)
                    continue
                # business_capability_update and phone_number_quality_update both carry the
                # portfolio's limit. Quality itself comes from number_sync (Meta's quality
                # webhook is about throughput and names no number).
                portfolio_tier = tier_from_capability_update(value)
                logger.info(f"{field}: tenant={tenant_for_sig} limit={portfolio_tier}")
                if portfolio_tier:
                    set_portfolio_limit(tenant_for_sig, portfolio_tier)

            if field in ("message_template_status_update", "message_template_components_update"):
                # Status changes and edits for a template. Only the signed
                # tenant's own copy is written.
                from app.routes.templates import apply_template_change
                apply_template_change(get_supabase(), field, value, tenant_id=tenant_for_sig)
                if field == "message_template_status_update":
                    _pause_or_resume_automations(tenant_for_sig, value)

            elif field == "history":
                meta_phone_number_id = value.get("metadata", {}).get("phone_number_id", "")
                db = get_supabase()
                tenant_id = _get_tenant_id_for_meta_number(meta_phone_number_id, db) if meta_phone_number_id else None
                if not tenant_id:
                    logger.warning(f"No tenant for meta phone_number_id={meta_phone_number_id}, dropping history payload")
                    continue
                if tenant_id != tenant_for_sig:
                    logger.warning(
                        f"history: meta_phone_number_id={meta_phone_number_id} belongs to tenant "
                        f"{tenant_id}, not the signed tenant {tenant_for_sig} — dropping"
                    )
                    continue
                for chunk in value.get("history", []):
                    for thread in chunk.get("threads", []):
                        wa_id = thread.get("id", "")
                        phone = f"+{wa_id}" if wa_id and not wa_id.startswith("+") else wa_id
                        if not phone:
                            continue

                        lead = db.table("leads").select("id").eq("phone", phone).eq("tenant_id", tenant_id).limit(1).execute()
                        if not lead.data:
                            logger.info(f"history: no lead for phone={phone} tenant={tenant_id}, skipping thread")
                            continue
                        lead_id = lead.data[0]["id"]

                        for msg in thread.get("messages", []):
                            msg_type = msg.get("type")
                            msg_id = msg.get("id", "")
                            if msg_type != "text":
                                logger.info(f"history: skipping unsupported type={msg_type}")
                                continue
                            body = (msg.get("text") or {}).get("body", "").strip()
                            timestamp = msg.get("timestamp")
                            if not body or not msg_id or not timestamp:
                                continue

                            already = db.table("messages").select("id").eq("meta_message_id", msg_id).eq("tenant_id", tenant_id).limit(1).execute()
                            if already.data:
                                continue

                            direction = "outbound" if msg.get("to") else "inbound"
                            created_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc).isoformat()

                            db.table("messages").insert({
                                "lead_id": lead_id,
                                "tenant_id": tenant_id,
                                "direction": direction,
                                "channel": "whatsapp",
                                "content": body,
                                "is_ai_generated": False,
                                "meta_message_id": msg_id,
                                "created_at": created_at,
                            }).execute()
                            logger.info(f"history: backfilled {direction} message for lead {lead_id}")

            elif field == "smb_app_state_sync":
                meta_phone_number_id = value.get("metadata", {}).get("phone_number_id", "")
                db = get_supabase()
                tenant_id = _get_tenant_id_for_meta_number(meta_phone_number_id, db) if meta_phone_number_id else None
                if not tenant_id:
                    logger.warning(f"No tenant for meta phone_number_id={meta_phone_number_id}, dropping smb_app_state_sync payload")
                    continue
                if tenant_id != tenant_for_sig:
                    logger.warning(
                        f"smb_app_state_sync: meta_phone_number_id={meta_phone_number_id} belongs to "
                        f"tenant {tenant_id}, not the signed tenant {tenant_for_sig} — dropping"
                    )
                    continue
                names_by_phone: dict[str, str] = {}
                for entry_row in value.get("state_sync", []):
                    if entry_row.get("type") != "contact" or entry_row.get("action") == "remove":
                        continue
                    contact = entry_row.get("contact", {})
                    wa_id = contact.get("phone_number", "")
                    full_name = (contact.get("full_name") or "").strip()
                    phone = f"+{wa_id}" if wa_id and not wa_id.startswith("+") else wa_id
                    if phone and full_name:
                        names_by_phone.setdefault(phone, full_name)

                # Meta re-sends the whole contact list every ~27 min: one lookup per contact
                # was ~16k leads requests a day (2026-10-31), so look them up in chunks.
                phones = list(names_by_phone)
                enriched: set[str] = set()
                for i in range(0, len(phones), _CONTACT_SYNC_CHUNK):
                    leads = (
                        db.table("leads").select("id,name,phone")
                        .in_("phone", phones[i:i + _CONTACT_SYNC_CHUNK])
                        .eq("tenant_id", tenant_id).execute()
                    )
                    for lead_row in leads.data or []:
                        phone = lead_row.get("phone")
                        if lead_row.get("name") or phone in enriched or phone not in names_by_phone:
                            continue
                        enriched.add(phone)
                        db.table("leads").update({"name": names_by_phone[phone]}).eq("id", lead_row["id"]).eq("tenant_id", tenant_id).execute()
                        logger.info(f"smb_app_state_sync: enriched name for lead {lead_row['id']}")

            elif field == "smb_message_echoes":
                meta_phone_number_id = value.get("metadata", {}).get("phone_number_id", "")
                db = get_supabase()
                tenant_id = _get_tenant_id_for_meta_number(meta_phone_number_id, db) if meta_phone_number_id else None
                if not tenant_id:
                    logger.warning(f"No tenant for meta phone_number_id={meta_phone_number_id}, dropping smb_message_echoes payload")
                    continue
                if tenant_id != tenant_for_sig:
                    logger.warning(
                        f"smb_message_echoes: meta_phone_number_id={meta_phone_number_id} belongs to "
                        f"tenant {tenant_id}, not the signed tenant {tenant_for_sig} — dropping"
                    )
                    continue
                for echo in value.get("message_echoes", []):
                    echo_type = echo.get("type")
                    echo_id = echo.get("id", "")
                    if echo_type not in _ECHO_TYPES:
                        logger.info(f"smb_message_echoes: skipping unsupported type={echo_type}")
                        continue
                    echo_media = (echo.get(echo_type) or {}) if echo_type != "text" else {}
                    echo_media_id = str(echo_media.get("id") or "").strip()
                    if echo_type == "text":
                        body = (echo.get("text") or {}).get("body", "").strip()
                    else:
                        body = str(echo_media.get("caption") or "").strip() or f"[{echo_type}]"
                    wa_id = echo.get("to", "")
                    phone = f"+{wa_id}" if wa_id and not wa_id.startswith("+") else wa_id
                    # Sent from the phone app to a user Meta shows only by WhatsApp ID.
                    to_user_id = str(echo.get("to_user_id") or "")
                    if not wa_identity.is_bsuid(to_user_id):
                        to_user_id = ""
                    if not (phone or to_user_id) or not body or not echo_id or (echo_type != "text" and not echo_media_id):
                        continue

                    already = db.table("messages").select("id").eq("meta_message_id", echo_id).eq("tenant_id", tenant_id).limit(1).execute()
                    if already.data:
                        continue

                    lead = wa_identity.find(db, tenant_id, to_user_id, phone)
                    if not lead:
                        logger.warning(f"smb_message_echoes: no lead for phone={phone or to_user_id} tenant={tenant_id}, dropping")
                        continue
                    lead_id = lead["id"]

                    echo_row = {
                        "lead_id": lead_id,
                        "tenant_id": tenant_id,
                        "direction": "outbound",
                        "channel": "whatsapp",
                        "content": body,
                        "is_ai_generated": False,
                        "meta_message_id": echo_id,
                    }
                    if echo_media_id:
                        echo_row.update({
                            "media_url": f"meta:{echo_media_id}",
                            "media_type": echo_type,
                            "media_mime_type": str(echo_media.get("mime_type") or ""),
                        })
                        if echo_media.get("filename"):
                            echo_row["media_filename"] = str(echo_media["filename"]).strip()[:255]
                    db.table("messages").insert(echo_row).execute()
                    if echo_media_id:
                        if echo_type == "audio":
                            from app.services import media_store
                            background_tasks.add_task(media_store.keep_from_meta, db, tenant_id, echo_media_id, "audio")
                        else:
                            background_tasks.add_task(_keep_whatsapp_media, db, tenant_id, echo_media_id, echo_type, echo_id)
                    logger.info(f"smb_message_echoes: recorded phone-app {echo_type} for lead {lead_id}")

            elif field == "messages":
                meta_phone_number_id = value.get("metadata", {}).get("phone_number_id", "")
                db = get_supabase()
                tenant_id = (
                    await asyncio.to_thread(_get_tenant_id_for_meta_number, meta_phone_number_id, db)
                    if meta_phone_number_id else None
                )
                if not tenant_id:
                    logger.warning(f"No tenant for meta phone_number_id={meta_phone_number_id}, dropping WhatsApp payload")
                    continue
                if tenant_id != tenant_for_sig:
                    logger.warning(
                        f"messages: meta_phone_number_id={meta_phone_number_id} belongs to tenant "
                        f"{tenant_id}, not the signed tenant {tenant_for_sig} — dropping"
                    )
                    continue
                for msg in value.get("messages", []):
                    msg_type = msg.get("type")
                    msg_id = msg.get("id", "")
                    # Meta's 24-hour window is per business number and starts when the customer sends: record it
                    # here, before any branch below can skip the message (services/wa_windows.py).
                    if msg_type in wa_windows.CUSTOMER_MESSAGE_TYPES:
                        _sender = wa_identity.sender_from(value, msg)
                        await asyncio.to_thread(
                            wa_windows.note_inbound, db, tenant_id, meta_phone_number_id, _sender.phone,
                            _sender.user_id, _meta_time(msg.get("timestamp")),
                        )
                    # The business's own team running Anril from WhatsApp (app/owner_wa), on its primary number.
                    # Never a lead or a chat turn. Anybody who is not a connected team phone (or is one in customer
                    # mode) goes on below as a customer, as before.
                    try:
                        ours, came = await asyncio.to_thread(owner_inbound.claim, db, value, msg, tenant_id)
                    except Exception:  # customers write to this number too: treat it as before
                        logger.exception("owner WhatsApp check failed")
                        ours, came = False, None
                    if came:
                        background_tasks.add_task(owner_inbound.handle, db, came)
                    if ours:
                        continue
                    # WhatsApp's "I didn't request a code" button on an OTP message: cancel that
                    # code and tell the client's server. Never a chat turn: no reply, no AI.
                    if msg_type == "button" and (msg.get("button") or {}).get("payload") == otp_service.NOT_REQUESTED_PAYLOAD:
                        try:
                            await asyncio.to_thread(
                                otp_service.handle_not_requested, db, tenant_id,
                                phone=msg.get("from", ""), context_wamid=(msg.get("context") or {}).get("id"),
                            )
                        except Exception as e:
                            logger.error(f"otp not-requested handling failed tenant={tenant_id}: {type(e).__name__}")
                        continue
                    # image/document/video/sticker: persisted, kept, and handled by
                    # services/inbound_media.py (read and answered, or handed to the
                    # team) in the background, captioned or not.
                    # location: converted to text on the spot, same shape as a
                    # transcribed voice note, so it flows through unchanged --
                    # including mid-intake, where it can answer a field like
                    # "which area" with no field-name special-casing needed.
                    # A WhatsApp user changed number (their WhatsApp ID changes with it): the same lead
                    # takes the new ID, and the new phone when Meta shares it. Never a chat turn.
                    if msg_type == "system":
                        try:
                            await asyncio.to_thread(wa_identity.apply_id_change, db, tenant_id, msg.get("system") or {})
                        except Exception as e:
                            logger.error(f"WhatsApp ID change failed tenant={tenant_id}: {type(e).__name__}")
                        continue
                    # The customer tapped WhatsApp's "Share my number" button (the team's Ask for number).
                    # Only that reply sets a phone; a forwarded contact card is still ignored, as before.
                    if msg_type == "contacts":
                        try:
                            await asyncio.to_thread(_record_shared_number, db, tenant_id, value, msg)
                        except Exception as e:
                            logger.error(f"shared number handling failed tenant={tenant_id}: {type(e).__name__}")
                        continue
                    # v9.2 Bookings: a 👍 on a booking reminder counts as "Yes, coming". Every other
                    # reaction is still ignored, as before.
                    if msg_type == "reaction":
                        try:
                            from app.services import booking_messages
                            reaction = msg.get("reaction") or {}
                            wa_from = msg.get("from", "")
                            if not wa_from:
                                continue  # a user with no phone: bookings are found by phone
                            await booking_messages.handle_booking_reaction(
                                db, tenant_id, f"+{wa_from}" if wa_from and not wa_from.startswith("+") else wa_from,
                                str(reaction.get("message_id") or ""), str(reaction.get("emoji") or ""),
                            )
                        except Exception as e:
                            logger.error(f"booking reaction handling failed tenant={tenant_id}: {type(e).__name__}")
                        continue
                    if msg_type not in (
                        "text", "button", "interactive", "audio",
                        "image", "document", "video", "sticker", "location", "order",
                    ):
                        continue
                    # Meta leaves `from` out for a user with a username it may not share; the WhatsApp ID
                    # (services/wa_identity.py) is always there.
                    sender = wa_identity.sender_from(value, msg)
                    phone = sender.phone
                    media_id = ""
                    media_mime_type = ""
                    media_filename = ""
                    interactive_id = ""
                    form_response = ""
                    is_media_type = msg_type in ("audio", "image", "document", "video", "sticker")
                    if msg_type == "text":
                        body = msg.get("text", {}).get("body", "").strip()
                    elif msg_type == "button":
                        body = msg.get("button", {}).get("text", "").strip()
                        # The quote template's Accept / Ask buttons carry "quote_...:<deal id>".
                        button_payload = (msg.get("button", {}).get("payload") or "").strip()
                        if button_payload.startswith("quote_"):
                            interactive_id = button_payload
                    elif msg_type == "interactive" and (msg.get("interactive") or {}).get("type") == "nfm_reply":
                        # A submitted WhatsApp Form (services/whatsapp_forms.py). The answers are
                        # applied in the background task; the chat saves a readable summary.
                        from app.services import whatsapp_forms
                        form_response = str(((msg.get("interactive") or {}).get("nfm_reply") or {}).get("response_json") or "")
                        body = whatsapp_forms.summary_text(db, tenant_id, phone, form_response) if form_response else ""
                    elif msg_type == "interactive":
                        inter = msg.get("interactive", {})
                        reply = inter.get("button_reply") or inter.get("list_reply") or {}
                        body = (reply.get("title") or "").strip()
                        # The id intake.py's menu-builders set to the package/addon's own
                        # key -- the one value that still matches after a button_label
                        # shortened the title, or a list row got truncated to WhatsApp's
                        # 24-char cap. See match_package's docstring in intake.py.
                        interactive_id = (reply.get("id") or "").strip()
                    elif msg_type == "audio":
                        media_id = (msg.get("audio") or {}).get("id", "").strip()
                        body = ""
                    elif msg_type in ("image", "video", "document"):
                        media_obj = msg.get(msg_type) or {}
                        media_id = (media_obj.get("id") or "").strip()
                        media_mime_type = media_obj.get("mime_type", "")
                        media_filename = str(media_obj.get("filename") or "").strip()[:255]
                        body = (media_obj.get("caption") or "").strip()
                    elif msg_type == "sticker":
                        media_obj = msg.get("sticker") or {}
                        media_id = (media_obj.get("id") or "").strip()
                        media_mime_type = media_obj.get("mime_type", "")
                        body = ""  # WhatsApp stickers never carry a caption
                    elif msg_type == "location":
                        loc = msg.get("location") or {}
                        lat, lng = loc.get("latitude"), loc.get("longitude")
                        label = ", ".join(p for p in (loc.get("name"), loc.get("address")) if p)
                        body = f"Location: {label}" if label else (f"Location: {lat}, {lng}" if lat and lng else "")
                    elif msg_type == "order":
                        body = _order_body(tenant_id, msg)
                    else:
                        body = ""

                    if not (phone or sender.user_id) or (is_media_type and not media_id) or (not is_media_type and not body):
                        continue

                    logger.info(f"Inbound Meta WhatsApp from {phone or sender.user_id}: type={msg_type} body={body!r}")

                    # WhatsApp ID first, then phone; saves what is new and joins a phoneless lead into the
                    # older lead with this phone (services/wa_identity.py).
                    known = await asyncio.to_thread(
                        wa_identity.resolve_lead, db, tenant_id, sender,
                        "id,score,segment,deleted_at,ai_enabled,whatsapp_undeliverable",
                    )
                    if known:
                        lead_id = known["id"]
                        if meta_phone_number_id:
                            # Which of the tenant's numbers this lead talks to, so
                            # out-of-band replies (astrologer) stay in this thread
                            # even after a failover moves the primary.
                            try:
                                db.table("leads").update({"last_inbound_phone_number_id": meta_phone_number_id})                                     .eq("id", lead_id).eq("tenant_id", tenant_id).execute()
                            except Exception as e:
                                logger.warning(f"Failed to record inbound number for lead {lead_id}: {e}")
                        if known.get("deleted_at"):
                            db.table("leads").update({
                                "deleted_at": None,
                                "ai_enabled": True,
                                "needs_human_intervention": False,
                            }).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
                            logger.info(f"Restored soft-deleted lead {lead_id} on inbound message")
                        if known.get("whatsapp_undeliverable"):
                            try:
                                db.table("leads").update({"whatsapp_undeliverable": False}) \
                                    .eq("id", lead_id).eq("tenant_id", tenant_id).execute()
                                logger.info(f"Cleared whatsapp_undeliverable for lead {lead_id} — inbound message proves reachable")
                            except Exception as e:
                                logger.warning(f"Failed to clear whatsapp_undeliverable for lead {lead_id}: {e}")
                    else:
                        initial_score, initial_segment = new_lead_score_and_segment(tenant_id)
                        try:
                            new_lead = db.table("leads").insert({
                                "phone": phone or None,
                                "wa_user_id": sender.user_id or None,
                                "wa_username": sender.username or None,
                                "source": "whatsapp",
                                "score": initial_score,
                                "segment": initial_segment,
                                "tenant_id": tenant_id,
                                "opt_in_source": "whatsapp",
                                "last_inbound_phone_number_id": meta_phone_number_id or None,
                            }).execute()
                        except Exception as insert_err:
                            # Two first messages from a new person at once: the other webhook made the lead a
                            # moment ago (unique phone / WhatsApp ID). This message joins that lead.
                            if not wa_identity.is_unique_violation(insert_err):
                                raise
                            known = await asyncio.to_thread(wa_identity.resolve_lead, db, tenant_id, sender,
                                                            "id,score,segment,deleted_at,ai_enabled,whatsapp_undeliverable")
                            if not known:
                                raise
                            lead_id = known["id"]
                            logger.info(f"Lead {lead_id} was created by a parallel webhook; message joins it")
                        else:
                            lead_id = new_lead.data[0]["id"]
                            record_stage_event(lead_id, to_segment=initial_segment, event_type="created", metadata={"source": "whatsapp"}, tenant_id=tenant_id, db=db)
                            try:
                                from app.services.assignment import maybe_assign_lead
                                maybe_assign_lead(lead_id, tenant_id, initial_segment, "whatsapp", reason="created")
                            except Exception as e:
                                logger.warning(f"Auto-assign failed for lead {lead_id}: {e}")

                    # From here on `phone` is where replies go: the lead's phone, else its WhatsApp ID
                    # (meta_cloud sends a WhatsApp ID as `recipient`).
                    phone = wa_identity.address(known) if known else (phone or sender.user_id)

                    # Meta CTWA: count one lead once per ad. Meta's referral ad
                    # id is primary; the pre-filled [ANRIL:...] (or old [AIRA:...]) code is fallback.
                    ad_attributed = False
                    # Which creative produced THIS message -- distinct from
                    # leads.attributed_ad_creative_id, which is intentionally not
                    # overwritten on repeat contacts and could point to a stale,
                    # different ad. scoring_engine.py needs the creative tied to
                    # this exact message to compare against its real pre-fill text.
                    attributed_creative_id_for_message = None
                    referral = msg.get("referral")
                    referral_ad_id = (
                        (referral or {}).get("source_id", "")
                        if (referral or {}).get("source_type") == "ad"
                        else ""
                    )
                    try:
                        from app.services.meta_ads_insights_sync import get_current_ads_account_id
                        from app.services.meta_ctwa_attribution import (
                            find_creative_for_message,
                            record_lead_ad_attribution,
                        )

                        account_id = get_current_ads_account_id(db, tenant_id)
                        creative_row = None
                        attribution_method = None
                        if account_id:
                            creative_row, attribution_method = find_creative_for_message(
                                db,
                                tenant_id=tenant_id,
                                meta_ad_account_id=account_id,
                                referral_ad_id=referral_ad_id or None,
                                body=body,
                            )

                        resolved_ad_id = (
                            referral_ad_id
                            if attribution_method == "meta_ad_id"
                            else (creative_row or {}).get("meta_ad_id")
                        )
                        if account_id and attribution_method and resolved_ad_id:
                            creative_id = (creative_row or {}).get("id")
                            attributed_creative_id_for_message = creative_id
                            is_new_ad_lead = record_lead_ad_attribution(
                                db,
                                tenant_id=tenant_id,
                                lead_id=lead_id,
                                meta_ad_account_id=account_id,
                                meta_ad_id=resolved_ad_id,
                                ad_creative_id=creative_id,
                                attribution_method=attribution_method,
                            )
                            ad_attributed = True

                            lead_updates: dict = {}
                            if creative_row and creative_row.get("campaign_id"):
                                lead_updates["ad_campaign_id"] = creative_row["campaign_id"]
                            elif referral_ad_id:
                                # Keep the existing campaign-level fallback for
                                # a brand-new ad that has not synced yet.
                                from app.services.growth import get_or_create_campaign

                                ads_ctx = (referral or {}).get("ads_context_data", {})
                                ad_title = (
                                    ads_ctx.get("ad_title")
                                    or (referral or {}).get("headline", "")
                                    or referral_ad_id
                                )
                                campaign = get_or_create_campaign(
                                    db=db,
                                    tenant_id=tenant_id,
                                    platform="whatsapp",
                                    campaign_name=ad_title,
                                    external_campaign_id=referral_ad_id,
                                )
                                if campaign:
                                    lead_updates["ad_campaign_id"] = campaign["id"]

                            if creative_id:
                                current = (
                                    db.table("leads")
                                    .select("attributed_ad_creative_id")
                                    .eq("id", lead_id)
                                    .eq("tenant_id", tenant_id)
                                    .limit(1)
                                    .execute()
                                )
                                if current.data and not current.data[0].get("attributed_ad_creative_id"):
                                    lead_updates["attributed_ad_creative_id"] = creative_id

                            if lead_updates:
                                (
                                    db.table("leads")
                                    .update(lead_updates)
                                    .eq("id", lead_id)
                                    .eq("tenant_id", tenant_id)
                                    .execute()
                                )
                            logger.info(
                                "CTWA attribution: lead %s -> ad %s via %s (%s)",
                                lead_id,
                                resolved_ad_id,
                                attribution_method,
                                "new" if is_new_ad_lead else "repeat",
                            )
                    except Exception as ctwa_err:
                        logger.warning(f"CTWA attribution failed for lead {lead_id}: {ctwa_err}")

                    # Google Ads: attribute via a [GADS:...] tag in the pre-filled
                    # click-to-chat message. Google can't inject Meta's referral
                    # object, so the tag in the first inbound message is our signal.
                    # Only runs when Meta CTWA didn't already claim this lead.
                    if body and not ad_attributed:
                        google_ref = parse_google_ref(body)
                        if google_ref:
                            # The message carries a Google ad tag, so flag it
                            # regardless of what happens to the campaign link
                            # below -- that link is skipped on repeat contacts
                            # (it must not clobber an earlier attribution),
                            # which previously left every returning Google
                            # lead unflagged and uncounted.
                            ad_attributed = True
                            try:
                                from app.services.growth import get_or_create_campaign
                                campaign = get_or_create_campaign(
                                    db=db,
                                    tenant_id=tenant_id,
                                    platform="google",
                                    campaign_name=google_ref.campaign,
                                    external_campaign_id=google_ref.external_campaign_id,
                                )
                                if campaign:
                                    # Don't clobber a prior attribution (e.g. repeat
                                    # contact) — only set when currently unattributed.
                                    current = (
                                        db.table("leads").select("ad_campaign_id")
                                        .eq("id", lead_id).eq("tenant_id", tenant_id)
                                        .limit(1).execute()
                                    )
                                    if current.data and not current.data[0].get("ad_campaign_id"):
                                        db.table("leads").update(
                                            {"ad_campaign_id": campaign["id"]}
                                        ).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
                                        logger.info(
                                            f"Google Ads referral: lead {lead_id} linked to "
                                            f"campaign {campaign['id']} (tag={google_ref.campaign})"
                                        )
                            except Exception as gads_err:
                                logger.warning(f"Google Ads attribution failed for lead {lead_id}: {gads_err}")

                    already = db.table("messages").select("id").eq("meta_message_id", msg_id).eq("tenant_id", tenant_id).limit(1).execute()
                    if already.data:
                        continue

                    # v9.2 QR & links: "(Q-7K2P)" at the end of a QR's first message. After the duplicate check, so a Meta retry is not a second chat. Counts the chat
                    # for that QR; "Came from" is set on first contact only (never over an ad).
                    if body and not ad_attributed and "(q-" in body.lower():
                        try:
                            from app.services.qr_links import handle_inbound_qr
                            await asyncio.to_thread(handle_inbound_qr, db, tenant_id, lead_id, body, is_new_lead=not known)
                        except Exception as qr_err:
                            logger.warning(f"QR attribution failed for lead {lead_id}: {qr_err}")

                    _is_first = (
                        db.table("messages")
                        .select("id")
                        .eq("lead_id", lead_id)
                        .eq("direction", "inbound")
                        .limit(1)
                        .execute()
                    )
                    is_first_message = not bool(_is_first.data)

                    if body and _is_opt_out(body):
                        # Checked on every inbound turn now, not gated to the first
                        # reply after a broadcast -- see _STOP_WORDS docstring. The
                        # "stop" itself is still worth a compliance record even though
                        # it never reaches route_intake/generate_reply below.
                        try:
                            db.table("messages").insert({
                                "lead_id": lead_id, "direction": "inbound", "channel": "whatsapp",
                                "content": body, "is_ai_generated": False, "meta_message_id": msg_id,
                                "tenant_id": tenant_id,
                            }).execute()
                        except Exception as e:
                            logger.warning(f"Failed to log opt-out message for lead {lead_id}: {e}")
                        # Same as every other inbound insert site: the thread moved
                        # on, so a pending "you've gone quiet" nudge no longer applies.
                        try:
                            from app.services.silence_nudge import cancel_pending
                            if lead_id:
                                cancel_pending(db, lead_id)
                        except Exception:
                            logger.exception("Silence nudge cancel failed for lead %s", lead_id)
                        await _handle_opt_out(phone, tenant_id, db, lead_id=lead_id)
                        continue

                    if msg_type != "audio":
                        # A caption becomes the content (text-pipeline-eligible); an
                        # uncaptioned image/document/video/sticker still needs a
                        # readable row in the inbox rather than an empty string.
                        display_content = body or (f"[{msg_type}]" if msg_type in ("image", "video", "document", "sticker") else body)
                        insert_row: dict = {
                            "lead_id": lead_id,
                            "direction": "inbound",
                            "channel": "whatsapp",
                            "content": display_content,
                            "is_ai_generated": False,
                            "meta_message_id": msg_id,
                            "tenant_id": tenant_id,
                            "via_ad_referral": ad_attributed,
                            "attributed_ad_creative_id": attributed_creative_id_for_message,
                        }
                        if media_id:
                            insert_row["media_url"] = f"meta:{media_id}"
                            insert_row["media_type"] = msg_type
                            insert_row["media_mime_type"] = media_mime_type
                            if media_filename:
                                insert_row["media_filename"] = media_filename
                        if interactive_id:
                            insert_row["interactive_id"] = interactive_id
                        db.table("messages").insert(insert_row).execute()

                        # The thread has moved on — drop any pending silence
                        # nudge. Optimisation only; _thread_unchanged() at fire
                        # time is the real guard against a nudge landing on top
                        # of a reply.
                        try:
                            from app.services.silence_nudge import cancel_pending
                            if lead_id:
                                cancel_pending(db, lead_id)
                        except Exception:
                            logger.exception("Silence nudge cancel failed for lead %s", lead_id)

                        try:
                            from app.services.notify import notify_assigned_caller_of_reply
                            if lead_id:
                                notify_assigned_caller_of_reply(lead_id, tenant_id, db=db)
                        except Exception:
                            pass

                        # Reset engagement suppression counter on inbound reply
                        if lead_id:
                            try:
                                db.table("leads").update({"outbound_no_reply_count": 0}).eq("id", lead_id).eq("tenant_id", tenant_id).execute()
                            except Exception:
                                pass

                    if lead_id and await _handle_booking_message(db, tenant_id, lead_id, phone, msg_type, msg, body):
                        continue
                    if lead_id and await _handle_feedback_message(db, tenant_id, lead_id, phone, msg_type, msg, body):
                        continue
                    # Businesses on one number: the "which business?" picker goes before the shop welcome.
                    line_action, line_text = ("pass", None)
                    if lead_id:
                        line_action, line_text = await _handle_business_line_message(
                            db, tenant_id, lead_id, phone, msg_type, body, interactive_id, meta_phone_number_id)
                    if line_action == "stop":
                        continue
                    if line_action == "reply":
                        # The tap is saved; the AI now answers what the lead asked before the picker.
                        body, msg_type, interactive_id = line_text, "text", ""
                    else:
                        # The welcome is for a customer the shop never had: a new lead writing first, not one
                        # who got a broadcast or form message before, and not an ad click (its own form/AI answer).
                        shop_new_customer = is_first_message and not known and not ad_attributed
                        if lead_id and await _handle_shop_message(db, tenant_id, lead_id, phone, msg_type, msg, body,
                                                                  shop_new_customer):
                            continue

                    # Delegate state tracking, compaction, and reply to background task to avoid Meta timeout
                    background_tasks.add_task(
                        _process_inbound_message_background,
                        lead_id=lead_id,
                        tenant_id=tenant_id,
                        phone=phone,
                        body=body,
                        msg_type=msg_type,
                        meta_phone_number_id=meta_phone_number_id,
                        meta_message_id=msg_id,
                        meta_media_id=media_id,
                        interactive_id=interactive_id,
                        form_response=form_response,
                        referral_ad_id=referral_ad_id or "",
                        context_wamid=str((msg.get("context") or {}).get("id") or ""),
                    )

                # Handle message status updates (delivered, read, failed)
                statuses = value.get("statuses") or []
                if statuses:
                    await asyncio.to_thread(_apply_status_updates, db, tenant_id, statuses)
                    try:
                        await asyncio.to_thread(otp_service.apply_whatsapp_statuses, db, tenant_id, statuses)
                    except Exception as e:
                        logger.error(f"otp whatsapp status update failed tenant={tenant_id}: {type(e).__name__}")

    return {"status": "ok"}
