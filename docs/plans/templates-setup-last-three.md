# Set up templates: the last three places (OTP, owner alerts, cash on delivery)

Prem, 2026-12-20: every template Anril needs goes in from the Set up templates page only.
Nine pages already link there. This moves the last three.

Decisions (Prem's answers):
- Owner alerts and cash on delivery: **stop sending them for approval on their own**. Only the Set up templates page sends them.
- OTP: **one Anril item on the page**, name `anril_otp_code`, English. WhatsApp writes the words, so they can't be edited.
  Once it's approved, OTP sends with it unless the business picked another OTP template.
  OTP Settings keeps its picker but loses its "Create new" form, which becomes "Set up in Templates →".

No migration. No teammate commits on these files on origin/main (checked 2026-12-20).

## What the owner sees after this

| Place | Today | After |
|---|---|---|
| Settings → Anril in WhatsApp | The 3 alert templates go in by themselves when the phone is connected | Nothing goes in by itself. While any of the 3 isn't approved, the panel says: "Alerts reach your WhatsApp only after you message Anril, until WhatsApp approves 3 alert messages." with **Set up in Templates →** |
| Shop settings (cash on delivery on) | Saving sends the Confirm message by itself; a refused one says "Press Save to send it again" | Saving sends nothing. The note says WhatsApp hasn't got the Confirm message yet (or refused it / is checking it), with **Set up in Templates →** |
| OTP → Settings | "Create new" opens a name and language form → "Send for approval" | "Create new" becomes **Set up in Templates →**. The picker and preview stay |
| Set up templates page | No OTP item | New group "Login codes" with one item, "Login code (OTP)". It shows WhatsApp's fixed wording read-only: "123456 is your verification code. For your security, do not share this code." / "This code expires in 10 minutes." / Copy code |

The links show only to people allowed to manage templates (the same rule as the other nine).

## Backend

### 1. Owner alerts stop going in by themselves
- `app/routes/owner_whatsapp.py` `confirm()`: remove the `background_tasks.add_task(templates.submit_for, ...)` line and the
  now-unused `background_tasks` parameter.
- `app/owner_wa/templates.py`: delete `submit_for()`; fix the module docstring (line 3).
- `app/routes/owner_whatsapp.py` `status()`: add `"alerts_approved": all(templates.approved(db, tid, k) for k in templates.SPECS)`
  to the `on: True` answer.
- Tests (`tests/test_owner_wa_number.py`):
  - replace the test at ~l.259 with `test_confirming_a_phone_sends_no_template_for_approval` (asserts no background task is added);
  - delete the `submit_for` test at ~l.271;
  - add `test_status_says_whether_all_three_alerts_are_approved` (2 approved → False, 3 → True).

### 2. Cash on delivery stops going in by itself
- `app/routes/shop.py` `put_settings()`: remove the `if saved.get("cod_enabled"): ... submit_missing_templates(...)` block.
  It becomes a plain save. `_cod_confirm_message` stays: the page still shows the status.
- Tests (`tests/test_shop_cod_template.py`): replace
  `test_saving_shop_settings_with_cod_on_submits_and_a_meta_failure_never_blocks_the_save` with
  `test_saving_shop_settings_with_cod_on_submits_nothing`.
  The two `submit_missing_templates` tests stay: Orders still uses that function.

### 3. OTP on the Set up templates page
- `app/services/otp.py`:
  - `OTP_TEMPLATE = "anril_otp_code"`, `OTP_LANGUAGE = "en"`.
  - `async def submit_auth_template(db, tenant_id: str, name: str, language: str) -> str`: moved out of
    `routes/otp.py console_wa_template_create` (the same Meta payload: security line, expiry footer from the settings, Copy code).
    It then saves a `message_templates` row (name, language, category AUTHENTICATION, status PENDING, meta_template_id,
    meta_waba_id, body_text = the fixed wording) so the status webhook and the Templates page follow it.
    Returns the Meta id. Raises `OtpTemplateError(message)` with Meta's own words.
  - `def wa_template(db, tenant_id: str, cfg: dict) -> tuple[str, str] | None`: the picked template if set; else
    `(OTP_TEMPLATE, OTP_LANGUAGE)` when that row is APPROVED; else None.
    `whatsapp_problem` and `_send_whatsapp` use it in place of reading `cfg["wa_template_name"]` directly.
    `whatsapp_problem` gains a `db` argument; update its callers (`mode_problems`, and whatever grep finds).
- `app/routes/otp.py`: delete `POST /whatsapp-templates` (`console_wa_template_create`, `TemplateCreateIn`). The GET list stays.
- `app/services/template_setup.py`:
  - `GROUPS` gains `("codes", "Login codes", "one-time codes for your app or website")`.
  - `Entry("otp_code", "codes", "Login code (OTP)", "Sends a one-time code when someone signs in to your app or website",
    "otp", spec, (), category="AUTHENTICATION", extra={"fixed": True})`, with spec = name `anril_otp_code`, body = the
    fixed wording with `{{1}}` for the code, examples `["123456"]`, footer "This code expires in 10 minutes.",
    buttons Copy code.
  - `features_on`: `"otp": the business has used OTP` (its settings row exists; check the table name when building).
  - `FEATURE_LABELS["otp"] = "Login codes (OTP)"`.
  - `_picked_elsewhere`: for `otp_code`, return the picked OTP template name when one is set (it was picked from
    approved ones).
  - `submit()`: `fixed` entries call `otp.submit_auth_template(db, tid, OTP_TEMPLATE, OTP_LANGUAGE)`; edits are ignored.
    A REJECTED one is sent again under the same name: Meta keeps one template per name, so delete the old row first
    the way `update_template_record` does it for others. Check this when building, and if Meta refuses, say so in plain
    words.
  - `overview()` items gain `"fixed": bool(e.extra.get("fixed"))`.
- Tests:
  - `tests/test_template_setup.py`: `test_otp_item_is_in_login_codes_and_needed_once_otp_is_used`,
    `test_otp_item_reads_as_picked_when_another_otp_template_is_chosen`,
    `test_submitting_otp_sends_the_authentication_payload_and_saves_a_row`, `test_otp_edits_are_ignored`;
    update any test that counts groups or features.
  - `tests/test_otp_*.py` (the file that covers sending): `test_whatsapp_uses_the_picked_template_first`,
    `test_whatsapp_falls_back_to_anril_otp_code_once_approved`, `test_whatsapp_problem_when_neither_is_ready`;
    remove the route tests for the deleted POST, if any.

## Frontend

- `app/dashboard/templates/setup/TemplateItem.tsx` + `setupDraft.ts`: a `fixed` item is selectable and is sent as
  `{ key }` (like `own_page`). Its wording box shows the fixed text read-only (code shown as 123456, footer and the
  Copy code button as in the phone preview) with "WhatsApp writes this message; it can't be changed." Types get `fixed?: boolean`.
- `app/dashboard/otp/SettingsTab.tsx`: the "Create new" button becomes a `Link` "Set up in Templates →" to
  `/dashboard/templates/setup?focus=otp_code`, shown when the person can manage templates. Delete `NewWhatsappTemplate`,
  `CreateTemplateForm` and the `api.otp.createWhatsappTemplate` call (and its type). The description reads
  "Must be an approved authentication template. Anril's own is set up in Templates." With no template picked and
  `anril_otp_code` approved, the picker reads "Anril's login code (approved)" (from the overview's new
  `default_template_status`, added to `otp_overview` from the same `wa_template` helper).
- `app/dashboard/settings/OwnerWhatsappPanel.tsx`: when connected and `alerts_approved === false`, an amber note with the
  text above and a **Set up in Templates →** link to `?focus=owner_customer_waiting` (templates.manage only).
- `app/dashboard/catalog/OnlineShopTab.tsx`: the cash on delivery note:
  - MISSING: "WhatsApp hasn't got your Confirm message yet." + link `?focus=cod_confirm`;
  - REJECTED: "WhatsApp refused your Confirm message." + link;
  - PENDING: unchanged ("WhatsApp is checking…");
  - the "call to confirm" sentence stays on all three.
- Vitest: setupDraft `fixed` item → `{ key }` and no draft problem; OnlineShopTab/owner panel logic only if it sits in a
  `*Logic.ts` already (no new test file just for JSX).

## Order of work (each test first, seen failing)
1. Backend owner alerts → 2. backend COD → 3. backend OTP (otp.py helpers, route removal, template_setup) →
4. frontend setup page `fixed` → 5. OTP Settings → 6. owner panel + shop note →
7. `/code-review`, `/simplify`, full backend + frontend checks → 8. UI QA in the built-in browser
   (Set up templates OTP item, OTP Settings link, owner panel note, shop note; nothing submitted to Meta without Prem's yes).

## Risks
- Businesses that connected their phone or switched on cash on delivery before this already have those templates
  submitted; nothing changes for them.
- A new business that connects its phone gets alerts only after it messages Anril, until it sets up the alert
  templates. The panel note says so.
- OTP businesses that already picked their own template keep sending with it; the fallback only applies when none is picked.
