# Feature map

Which files make up each feature, under every name it goes by.
Search it: `grep -n -i "<word>" .agents/context/feature-map.md`, read that one block, then grep the code.
When the map and the code disagree, the code wins: fix the map.

Hand-written fields: Module (key in frontend/lib/operatorModules.ts), Also called, Does, Pages, Menu,
Routers, Also runs from, Core code, Watch out. Paths are full and repo-relative. Notes go in brackets,
with no commas. A field goes on over lines that start with two spaces.
The lines between the generated markers come from `python3 scripts/feature_map.py --write`.
Tables means "at least these": a table name held in a variable is missed.

`scripts/feature_map.py --check` runs in the pre-commit hook and in CI. It fails when a path is gone,
a dashboard page or router belongs to no block, a module key has no block, or generated lines are stale.
New work goes in a block, or under ### Unmapped until it gets one.

### Reach (Broadcasts)
Module: reach
Also called: Broadcast Message, Broadcast History, Tags, Opted-Out, outbound leads, outbound-leads, bulk send, bulk-send, campaign, scheduled broadcast
Does: send a WhatsApp template to many people, now or at a set time, then track delivery, replies and stops
Pages: frontend/app/dashboard/outbound-leads/
Menu: frontend/components/nav/navSections.ts (key outbound-leads), frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/upload.py, backend/app/routes/tags.py
Also runs from: backend/app/queue/tasks.py (scheduled-broadcasts timer every minute),
  backend/app/main.py (_process_scheduled_broadcasts), backend/app/routes/webhook.py (delivery status and stop replies),
  backend/app/client_mcp/tools_send.py (owner's Claude connector)
Core code: backend/app/services/broadcast_executor.py, backend/app/services/reach_audience.py, backend/app/services/reach_results.py,
  backend/app/services/delivery_status.py
Watch out: sends real messages. upload.py also serves /parse for the Telecalling Upload page.
  operator_broadcasts.py is the Operator Console view. Traps: subsystem-notes.md "Broadcast delivery & retry"
<!-- generated:start -->
API: /api/v1/broadcast-tags, /api/v1/upload
Tables: app_settings, broadcast_lead_scores, broadcast_recipients, broadcast_tags, customer_groups, deals, lead_tag_interest, lead_tag_opt_outs, leads, message_templates, messages,
  scheduled_broadcasts
Tests: backend/tests/test_broadcast_executor_paging.py, backend/tests/test_broadcast_executor_resume.py, backend/tests/test_reach_audience.py, backend/tests/test_reach_results.py,
  frontend/app/dashboard/outbound-leads/ReachOfferBox.test.ts, frontend/app/dashboard/outbound-leads/leftOut.test.ts, frontend/app/dashboard/outbound-leads/reachCoupon.test.ts,
  frontend/app/dashboard/outbound-leads/reachSchedule.test.ts, frontend/app/dashboard/outbound-leads/reachSources.test.ts
<!-- generated:end -->

### Auto-messages and follow-ups
Module: auto-messages
Also called: Auto-Messages, When something happens, Follow-ups, One-time sends, Sent, scheduled templates, Lead Reply follow-ups,
  Campaign follow-ups, quick nudge, silence nudge, re-engagement, reengagement
Does: messages that go out by themselves on a website or API event, after silence, after a broadcast, or at a picked time
Pages: frontend/app/dashboard/auto-messages/, frontend/app/dashboard/settings/follow-ups/, frontend/app/dashboard/scheduled-templates/
Menu: frontend/components/nav/navSections.ts (key auto-messages)
Routers: backend/app/routes/auto_messages.py, backend/app/routes/auto_messages_sent.py, backend/app/routes/scheduled_overview.py,
  backend/app/routes/lead_reply_followups.py, backend/app/routes/campaign_followups.py, backend/app/routes/reengagement.py,
  backend/app/routes/app_settings.py
Also runs from: backend/app/routes/auto_messages.py (public website and API intake /in/{token}),
  backend/app/routes/leads.py (creates one-time sends),
  backend/app/queue/tasks.py (auto-messages and scheduled-templates and reengagement-rules and silence-nudge timers),
  backend/app/services/ai_reply.py (arms the silence nudge), backend/app/routes/webhook.py (cancels nudges and marks failed sends)
Core code: backend/app/services/auto_messages.py, backend/app/services/reengagement_service.py,
  backend/app/services/silence_nudge.py, backend/app/services/scheduled_templates.py
Watch out: backend/app/routes/follow_ups.py is Telecalling callbacks and not this page.
  The Follow-ups page parts live in frontend/app/dashboard/leads/. Lead Reply and Campaign engines run inside
  the reengagement-rules job. Traps: subsystem-notes.md "Campaign follow-ups" and "Scheduled templates"
<!-- generated:start -->
API: /api/v1/auto-messages, /api/v1/campaign-followups, /api/v1/lead-reply-followups, /api/v1/reengagement, /api/v1/scheduled-overview, /api/v1/settings
Tables: app_audit_logs, app_settings, auto_message_events, auto_message_rules, auto_message_sends, callers, campaign_followups, chat_handovers, customer_groups, intake_sessions,
  lead_notes, lead_reply_followup_sends, lead_reply_followups, leads, message_templates, messages, meta_lead_forms, phone_numbers, reengagement_logs, reengagement_steps,
  scheduled_broadcasts, scheduled_template_sends, silence_nudge_jobs
Tests: backend/tests/test_auto_messages.py, backend/tests/test_auto_messages_note.py, backend/tests/test_auto_messages_sent.py, backend/tests/test_auto_messages_v2.py,
  backend/tests/test_campaign_followups.py, backend/tests/test_campaign_followups_api.py, backend/tests/test_lead_reply_followups.py, backend/tests/test_reengagement_service.py,
  backend/tests/test_reengagement_stops.py, backend/tests/test_scheduled_overview.py, backend/tests/test_scheduled_templates.py, backend/tests/test_silence_nudge.py,
  backend/tests/test_silence_nudge_copy.py, frontend/app/dashboard/auto-messages/sent/sentText.test.ts, frontend/app/dashboard/auto-messages/shared.test.ts,
  frontend/app/dashboard/scheduled-templates/exportCsv.test.ts
<!-- generated:end -->

### Journeys
Module: journeys
Also called: journey, journey runs, ready-made journeys, cart reminder, birthday journey, next visit
Does: a multi-step message ladder that starts from an event such as a payment, booking, delivery, cart or birthday
Pages: frontend/app/dashboard/journeys/
Menu: frontend/components/nav/navSections.ts (key journeys)
Routers: backend/app/routes/journeys.py
Also runs from: backend/app/queue/tasks.py (journeys timer every minute and journey-starts every 10 minutes),
  backend/app/services/deals.py, backend/app/services/orders.py, backend/app/services/bookings.py,
  backend/app/services/interested_in.py, backend/app/services/ai_reply.py (items shown)
Core code: backend/app/services/journeys.py, backend/app/services/journey_runs.py, backend/app/services/journey_starts.py
Watch out: sends real messages and the journeys job is never retried. Frontend calls go through frontend/lib/journeysApi.ts.
  Shares the daily limit in backend/app/services/daily_limit.py
<!-- generated:start -->
API: /api/v1/journeys
Tables: app_audit_logs, booking_services, bookings, catalog_items, coupon_sends, coupon_uses, deals, item_asks, journey_runs, journey_sends, journeys, leads, message_templates,
  messages, shop_carts
Tests: backend/tests/test_journey_runs.py, backend/tests/test_journey_starts.py, backend/tests/test_journeys_report.py, backend/tests/test_journeys_routes.py,
  backend/tests/test_journeys_validate.py, frontend/app/dashboard/journeys/journeysLogic.test.ts
<!-- generated:end -->

### Templates
Module: templates
Also called: WhatsApp templates, message templates, Set up templates, template builder, carousel, AI writer, sync from Meta, WABA
Does: write, submit to Meta, sync and manage the approved WhatsApp message templates used by every sender
Pages: frontend/app/dashboard/templates/
Menu: frontend/components/nav/navSections.ts (key templates)
Routers: backend/app/routes/templates.py, backend/app/routes/template_setup.py
Also runs from: backend/app/routes/webhook.py (Meta template status updates),
  backend/app/client_mcp/tools_read.py, backend/app/admin_mcp/tools_gaps.py
Core code: backend/app/services/template_setup.py, backend/app/services/template_rules.py,
  backend/app/services/template_params.py, backend/app/services/meta_cloud.py
Watch out: templates of another Meta account are hidden and not deleted. Screen rules mirror the server:
  frontend/app/dashboard/templates/template-rules.ts. Traps: subsystem-notes.md "Template builder" and "Set up templates"
<!-- generated:start -->
API: /api/v1/templates, /api/v1/templates/setup
Tables: message_templates, meta_lead_forms, stock_waitlist, whatsapp_sent_cards
Tests: backend/tests/test_attendance_templates_setup.py, backend/tests/test_meta_cloud_interactive_buttons.py, backend/tests/test_meta_cloud_list_message.py,
  backend/tests/test_meta_cloud_list_waba_phone_numbers.py, backend/tests/test_meta_cloud_recipient.py, backend/tests/test_meta_cloud_session_routing.py,
  backend/tests/test_order_template_rules.py, backend/tests/test_template_params.py, backend/tests/test_template_rules.py, backend/tests/test_template_setup.py,
  backend/tests/test_templates.py, frontend/app/dashboard/templates/ai-writer-model.test.ts, frontend/app/dashboard/templates/carousel-rules.test.ts,
  frontend/app/dashboard/templates/setup/setupDraft.test.ts, frontend/app/dashboard/templates/template-card-model.test.ts,
  frontend/app/dashboard/templates/template-english.test.ts, frontend/app/dashboard/templates/template-excel.test.ts, frontend/app/dashboard/templates/template-filters.test.ts,
  frontend/app/dashboard/templates/template-format.test.ts
<!-- generated:end -->

### Orders and payments
Module: orders
Also called: Orders & payments, deals, bills, New bill, quotes, invoices, day closing, Form answers, intake, consultations, payment links, WhatsApp shop orders
Does: make quotes and bills, take and track payments and refunds, move orders through stages, close the day
Pages: frontend/app/dashboard/deals/, frontend/app/dashboard/intake/ (redirect only), frontend/app/dashboard/consultations/ (redirect only),
  frontend/app/bill/ (public bill page), frontend/app/shop/ (public shop)
Menu: frontend/components/nav/navSections.ts (key deals), frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/orders.py, backend/app/routes/deals.py, backend/app/routes/intake.py (form answers and Razorpay webhook),
  backend/app/routes/shop_public.py
Also runs from: backend/app/routes/intake.py (Razorpay payment webhooks),
  backend/app/queue/tasks.py (order-payment-reminders and intake-staleness-sweep and shop-cod-timeout and shop-accept-timeout and razorpay-refund-check),
  backend/app/routes/webhook.py (shop carts and buttons), backend/app/client_mcp/tools_read_money.py, backend/app/owner_wa/actions/shop.py
Core code: backend/app/services/orders.py, backend/app/services/deals.py, backend/app/services/payment_razorpay.py,
  backend/app/services/deal_turn.py
Watch out: real money and real sends. The UI says Orders but code and URLs say deals. A Link bill writes the order before the Razorpay link.
  Traps: subsystem-notes.md "Offline billing" and "Deal lifecycle" and "WhatsApp shop step 2"
<!-- generated:start -->
API: /api/v1/deals, /api/v1/expert-handoff, /api/v1/intake, /api/v1/orders, /api/v1/public/bills
Tables: app_audit_logs, app_settings, bookings, callers, catalog_item_variants, catalog_items, coupon_uses, deal_counters, deal_item_batches, deal_items, deal_messages,
  deal_payments, deal_refunds, deals, intake_sessions, leads, message_templates, messages, tenant_users
Tests: backend/tests/test_booking_orders.py, backend/tests/test_deal_turn.py, backend/tests/test_deal_turn_send_menu.py, backend/tests/test_deal_turn_written_calls.py,
  backend/tests/test_deals_board_summary.py, backend/tests/test_deals_list_filters.py, backend/tests/test_deals_reports.py, backend/tests/test_deals_service.py,
  backend/tests/test_intake_astro_column.py, backend/tests/test_intake_bridge_auth_alert.py, backend/tests/test_intake_csv.py, backend/tests/test_intake_deal_label.py,
  backend/tests/test_intake_partner_config.py, backend/tests/test_intake_partner_send.py, backend/tests/test_intake_sessions_route.py, backend/tests/test_intake_stats.py,
  backend/tests/test_orders.py, backend/tests/test_payment_razorpay.py, backend/tests/test_shop_orders.py, backend/tests/test_shop_public.py,
  frontend/app/dashboard/deals/new-bill/BillTypePicker.test.tsx, frontend/app/dashboard/deals/new-bill/prefill.test.ts, frontend/app/dashboard/deals/new-bill/unpaidHint.test.ts,
  frontend/app/dashboard/deals/orders/StageViews.test.tsx, frontend/app/dashboard/deals/orders/billMath.test.ts, frontend/app/dashboard/deals/orders/orderStages.test.ts,
  frontend/app/dashboard/deals/orders/orderSteps.test.ts, frontend/app/dashboard/deals/orders/refundReason.test.ts, frontend/app/shop/[token]/_parts/AddressForm.test.ts,
  frontend/app/shop/[token]/_parts/cartStore.test.ts
<!-- generated:end -->


### Bookings
Module: bookings
Also called: appointments, slots, site visits, next visit, booking link, book page
Does: take appointments by staff or customer link or chat, send reminders, mark who came
Pages: frontend/app/dashboard/bookings/, frontend/app/book/ (public booking page)
Menu: frontend/components/nav/navSections.ts (key bookings)
Routers: backend/app/routes/bookings.py, backend/app/routes/catalog.py (services list),
  backend/app/routes/chat_actions.py (book from a chat)
Also runs from: backend/app/queue/tasks.py (booking-release-holds and booking-reminders and booking-call-now and visit-loan-followup and unmarked-bookings),
  backend/app/routes/webhook.py (booking messages and buttons), backend/app/routes/intake.py (Razorpay advance webhook),
  backend/app/owner_wa/actions/bookings.py
Core code: backend/app/services/bookings.py, backend/app/services/booking_messages.py, backend/app/services/booking_chat.py
Watch out: reminders send real WhatsApp messages and an unpaid held slot is released after 15 minutes.
  The unmarked-bookings timer lives in inbound_auto_results.py. Traps: subsystem-notes.md "Bookings: next visit"
<!-- generated:start -->
API: /api/v1/bookings, /api/v1/catalog, /api/v1/chats, /api/v1/public/bookings, /api/v1/public/items
Tables: app_settings, booking_leave, booking_resources, booking_service_resources, booking_services, booking_settings, bookings, catalog_item_variants, catalog_items,
  catalog_media, catalog_variant_groups, deals, leads, message_templates, messages, phone_numbers, property_visits, record_files, stock_movements, stock_waitlist, tenant_roles,
  tenant_users, tenants
Tests: backend/tests/test_booking_chat.py, backend/tests/test_booking_messages.py, backend/tests/test_bookings_api.py, backend/tests/test_bookings_engine.py,
  backend/tests/test_bookings_free_slots.py, backend/tests/test_catalog.py, backend/tests/test_catalog_media_stock.py, backend/tests/test_chat_actions.py,
  backend/tests/test_meta_catalog.py, backend/tests/test_webhook_bookings.py, frontend/app/dashboard/bookings/NextVisit.test.tsx,
  frontend/app/dashboard/bookings/bookingsLogic.test.ts, frontend/app/dashboard/bookings/dayList.test.ts
<!-- generated:end -->


### Chats
Module: conversations
Also called: Conversations, Shared Inbox, inbox, handovers, escalations, AI replies, auto-reply
Does: read and reply to customer chats, with AI answering automatically and handing over to a person
Pages: frontend/app/dashboard/conversations/
Menu: frontend/components/nav/navSections.ts (key conversations)
Routers: backend/app/routes/conversations.py, backend/app/routes/chat_handovers.py, backend/app/routes/chat_actions.py,
  backend/app/routes/leads.py (send and assign and archive), backend/app/routes/media.py (chat files)
Also runs from: backend/app/routes/webhook.py (inbound WhatsApp messages and AI auto-reply),
  backend/app/routes/instagram.py, backend/app/routes/facebook.py, backend/app/routes/telegram.py,
  backend/app/queue/tasks.py (handover-stale-alert and alert-sweeps and silence-nudge and auto-archive-idle),
  backend/app/client_mcp/tools_read.py, backend/app/client_mcp/tools_send.py (send_reply),
  backend/app/admin_mcp/tools_client.py, backend/app/owner_wa/actions/chats.py
Core code: backend/app/services/ai_reply.py, backend/app/services/deal_turn.py, backend/app/services/automation_guards.py,
  backend/app/services/handover_alerts.py
Watch out: sends real messages. The AI does not pause when a chat is handed to a person.
  Traps: subsystem-notes.md "Chat escalation" and "Settings > Auto-Reply switches" and "Conversations UI"
<!-- generated:start -->
API: /api/v1/chat-handovers, /api/v1/chats, /api/v1/conversations, /api/v1/leads
Tables: ad_campaigns, app_settings, broadcast_lead_scores, broadcast_recipients, broadcast_tags, call_logs, callers, catalog_item_variants, catalog_items, chat_handovers,
  customer_group_members, customer_groups, deal_items, deals, follow_up_jobs, handover_reminders, lead_conversation_state, lead_stage_events, lead_tag_interest, leads,
  message_templates, messages, phone_numbers, platform_defaults, scheduled_broadcasts, tenant_users
Tests: backend/tests/test_ai_reply_intake_disabled.py, backend/tests/test_ai_reply_intake_guard.py, backend/tests/test_ai_reply_lang_detection.py,
  backend/tests/test_ai_reply_language.py, backend/tests/test_ai_reply_line_scope.py, backend/tests/test_ai_reply_llm_wiring.py, backend/tests/test_ai_reply_persist_flag.py,
  backend/tests/test_ai_reply_quota_enforcement.py, backend/tests/test_automation_guards.py, backend/tests/test_catalog_media_stock.py, backend/tests/test_chat_actions.py,
  backend/tests/test_chat_handovers_count.py, backend/tests/test_conversations_last_sender.py, backend/tests/test_deal_turn.py, backend/tests/test_deal_turn_send_menu.py,
  backend/tests/test_deal_turn_written_calls.py, backend/tests/test_inbound_media.py, backend/tests/test_leads_broadcast_filters.py, backend/tests/test_leads_call_logs_sim_gate.py,
  backend/tests/test_leads_clear_chat.py, backend/tests/test_leads_date_filter.py, backend/tests/test_leads_list_filters.py, backend/tests/test_leads_search.py,
  backend/tests/test_message_media.py, backend/tests/test_recent_thread_media_note.py, backend/tests/test_social_media_messages.py, backend/tests/test_whatsapp_inbound_media.py
<!-- generated:end -->

### SMS
Module: sms
Also called: Anril SMS, Bulk9, DLT, Send SMS, Address Book, Delivery Reports, Transactions, Dev API, SMS wallet
Does: set up DLT details and send bulk SMS through the client's own Bulk9 account, with delivery reports and credit
Pages: frontend/app/dashboard/sms/
Menu: frontend/components/nav/navSections.ts (keys sms and sms-setup to sms-developer)
Routers: backend/app/routes/sms.py, backend/app/routes/sms_contacts.py
Also runs from: backend/app/queue/tasks.py (sms-send every minute and sms-reconcile plus sms-balance-sync every 15 minutes),
  backend/app/routes/sms_webhooks.py (Bulk9 delivery webhook),
  backend/app/routes/operator_sms.py (Operator Console),
  backend/app/client_mcp/tools_read_setup.py (sms_overview and sms_messages)
Core code: backend/app/services/sms_campaigns.py, backend/app/services/bulk9_client.py, backend/app/services/sms_delivery.py,
  backend/app/services/sms_wallet.py
Watch out: sends real SMS that cost money. bulk9_client.py and the Bulk9 key are shared with OTP.
  Traps: subsystem-notes.md "SMS through Bulk9"
<!-- generated:start -->
API: /api/v1/sms
Tables: app_settings, leads, otp_requests, sms_campaigns, sms_contact_groups, sms_contacts, sms_delivery_events, sms_messages, sms_templates, sms_wallet, sms_wallet_events, tenants
Tests: backend/tests/test_sms_contacts.py, backend/tests/test_sms_contacts_export.py, backend/tests/test_sms_delivery.py, backend/tests/test_sms_wallet.py,
  frontend/app/dashboard/sms/DashboardCards.test.ts, frontend/app/dashboard/sms/apiLogs.test.ts, frontend/app/dashboard/sms/dltSetup.test.ts,
  frontend/app/dashboard/sms/helpers.test.ts, frontend/app/dashboard/sms/sendTabs.test.ts, frontend/app/dashboard/sms/ui.test.ts
<!-- generated:end -->

### OTP
Module: otp
Also called: Anril OTP, Send & check, OTP history, Rules, Connect your website, OTP API, otp-console, otp_requests
Does: send and verify one-time codes by SMS or WhatsApp, from the dashboard or a client's own website through an API key
Pages: frontend/app/dashboard/otp/
Menu: frontend/components/nav/navSections.ts (keys otp-overview and otp and otp-history and otp-settings)
Routers: backend/app/routes/otp.py, backend/app/routes/otp_overview.py
Also runs from: backend/app/queue/tasks.py (otp-sweep every minute sends overdue backups),
  backend/app/routes/webhook.py (WhatsApp statuses and the not-requested button),
  backend/app/services/sms_delivery.py (Bulk9 delivery reports for OTP SMS),
  backend/app/client_mcp/tools_read_setup.py (otp_overview)
Core code: backend/app/services/otp.py, backend/app/services/otp_overview.py, backend/app/services/bulk9_client.py
Watch out: otp.py has two routers: the public client API at /api/v1/otp and the dashboard at /api/v1/otp-console.
  Its own menu section and not gated on SMS. Real sends cost money. Docs: docs/otp-api.md
<!-- generated:start -->
API: /api/v1/otp, /api/v1/otp-console, /api/v1/otp-overview
Tables: message_templates, otp_api_keys, otp_requests, otp_settings, otp_status_events, sms_templates, sms_wallet, tenants
Tests: backend/tests/test_otp_overview.py, frontend/app/dashboard/otp/otpShared.test.ts, frontend/app/dashboard/otp/otpUi.test.ts,
  frontend/app/dashboard/otp/overview/overviewText.test.ts
<!-- generated:end -->

### Calling and bulk calls
Module: calling
Also called: telecalling, Call IQ, Dialer, Call from the queue, Leads to call, Call lists, Scheduled calls, call scripts, TeleCMI,
  Piopiy, voice campaigns, Bulk Calls, Interested, AI agent calls, SIM Basic, Aira Sync
Does: telecallers call leads from a queue or by hand, and a whole list can be phoned with a recording or an AI agent
Pages: frontend/app/dashboard/telecalling/, frontend/app/dashboard/call-iq/bulk-calls/
Menu: frontend/components/nav/navSections.ts (keys calling and leads-to-call and bulk-calls and bulk-calls-interested)
Routers: backend/app/routes/calls.py, backend/app/routes/callers.py, backend/app/routes/call_scripts.py,
  backend/app/routes/telecalling_upload.py, backend/app/routes/dial_lookup.py, backend/app/routes/follow_ups.py,
  backend/app/routes/lead_notes.py, backend/app/routes/voice_campaigns.py, backend/app/routes/voice_numbers.py
Also runs from: backend/app/routes/calls.py (public TeleCMI CDR and events webhooks plus SIM call reports),
  backend/app/routes/voice_campaign_hooks.py (Piopiy webhooks), backend/app/routes/voice_ai.py, voice-agent/, android/,
  backend/app/queue/tasks.py (voice-campaign-dispatch and callback-notifications every minute plus call-ai-sweep),
  backend/app/client_mcp/tools_read.py (calling_stats), backend/app/client_mcp/tools_read_setup.py (calling_setup and call_scripts),
  backend/app/admin_mcp/tools_client.py (client_telecalling), backend/app/admin_mcp/tools_gaps.py (client_calling_provider)
Core code: backend/app/services/telecmi_client.py, backend/app/services/assignment.py,
  backend/app/services/voice_campaign_dispatcher.py, backend/app/services/piopiy_client.py
Watch out: places real calls. Click-to-call uses TeleCMI but Bulk Calls uses TeleCMI Piopiy on Anril's paid account.
  Scripts is a tab of the Upload page. Traps: subsystem-notes.md "Bulk Calls: recorded-message calls through TeleCMI Piopiy"
<!-- generated:start -->
API: /api/v1/call-scripts, /api/v1/callers, /api/v1/calls, /api/v1/follow-ups, /api/v1/lead-notes, /api/v1/telecalling-upload, /api/v1/voice-campaigns, /api/v1/voice-numbers
Tables: app_settings, call_alerts, call_logs, call_scripts, caller_status_logs, callers, follow_up_jobs, lead_notes, lead_stage_events, leads, messages, push_subscriptions,
  telecalling_upload_batches, tenant_users, voice_numbers
Tests: backend/tests/test_assignment_engine.py, backend/tests/test_assignment_leave.py, backend/tests/test_assignment_offers.py, backend/tests/test_bulk_calls_access.py,
  backend/tests/test_callers_call_logs_sim_gate.py, backend/tests/test_callers_my_stats.py, backend/tests/test_calls_queue_priority.py, backend/tests/test_calls_recent.py,
  backend/tests/test_calls_scoring_routes.py, backend/tests/test_dial_lookup.py, backend/tests/test_follow_ups_ai_gate.py, backend/tests/test_piopiy_client.py,
  backend/tests/test_telecalling_upload_rules.py, backend/tests/test_telecalling_upload_undo.py, backend/tests/test_v92_scheduled_calls.py,
  backend/tests/test_voice_campaign_dispatcher.py, backend/tests/test_voice_campaigns_routes.py, frontend/app/dashboard/telecalling/components/wrapup/quickTimes.test.ts,
  frontend/app/dashboard/telecalling/lib/assignmentReason.test.ts, frontend/app/dashboard/telecalling/lib/claimRule.test.ts,
  frontend/app/dashboard/telecalling/lib/dialCheck.test.ts, frontend/app/dashboard/telecalling/lib/dialLookup.test.ts,
  frontend/app/dashboard/telecalling/lib/message-display.test.ts, frontend/app/dashboard/telecalling/lib/pickCallbackJobId.test.ts,
  frontend/app/dashboard/telecalling/lib/queue-priority.test.ts, frontend/app/dashboard/telecalling/lib/send-details.test.ts,
  frontend/app/dashboard/telecalling/lib/sim-timing.test.ts, frontend/app/dashboard/telecalling/lib/telecalling-access.test.ts,
  frontend/app/dashboard/telecalling/lib/wrapup-draft.test.ts, frontend/app/dashboard/telecalling/scheduled/CallInDialerLink.test.tsx,
  frontend/app/dashboard/telecalling/scheduled/keptOnTime.test.ts, frontend/app/dashboard/telecalling/upload/takenOut.test.ts
<!-- generated:end -->

### Leads and scoring
Also called: leads, lead list, hot/warm/cold, lead score
Does: the lead list and the hot/warm/cold score each lead carries
Pages: frontend/app/dashboard/leads/
Routers: backend/app/routes/leads.py
Core code: backend/app/services/scoring_engine.py
Watch out: many features write to the leads table, so check who else writes a field before changing it
<!-- generated:start -->
API: /api/v1/leads
Tables: ad_campaigns, ad_creatives, app_settings, broadcast_lead_scores, broadcast_recipients, broadcast_tags, call_logs, callers, chat_handovers, customer_group_members,
  customer_groups, deals, follow_up_jobs, lead_stage_events, leads, message_templates, messages, scheduled_broadcasts
Tests: backend/tests/test_leads_broadcast_filters.py, backend/tests/test_leads_call_logs_sim_gate.py, backend/tests/test_leads_clear_chat.py,
  backend/tests/test_leads_date_filter.py, backend/tests/test_leads_list_filters.py, backend/tests/test_leads_search.py, backend/tests/test_scoring_engine.py,
  backend/tests/test_scoring_engine_v3.py, frontend/app/dashboard/leads/campaignLogic.test.ts, frontend/app/dashboard/leads/feedbackHighlight.test.ts,
  frontend/app/dashboard/leads/leadReplyLogic.test.ts, frontend/app/dashboard/leads/reengagementDelay.test.ts
<!-- generated:end -->


### Lead reassignment (round-robin)
Also called: assignment, round-robin, reassign, assignment log, assignment offers
Does: hands new or unanswered leads to team members in turn
Routers: backend/app/routes/assignment_log.py, backend/app/routes/assignment_offers.py
Also runs from: backend/app/queue/tasks.py (assignment-sweep timer every 2 minutes)
Core code: backend/app/services/assignment.py
<!-- generated:start -->
API: /api/v1/assignment-log, /api/v1/assignment-offers
Tables: app_settings, call_logs, callers, lead_stage_events, leads, tenant_users
Tests: backend/tests/test_assignment_engine.py, backend/tests/test_assignment_leave.py, backend/tests/test_assignment_log_scope.py, backend/tests/test_assignment_offers.py
<!-- generated:end -->


### Numbers pool and incidents
Module: numbers
Also called: numbers pool, phone numbers, failover, incidents, banned number
Does: the business's WhatsApp numbers and what happens when one is blocked
Pages: frontend/app/dashboard/numbers/
Menu: frontend/components/nav/navSections.ts (key numbers-pool)
Routers: backend/app/routes/numbers.py, backend/app/routes/incidents.py
Core code: backend/app/services/failover.py
<!-- generated:start -->
API: /api/v1/incidents, /api/v1/numbers
Tables: app_settings, incidents, phone_number_quality_history, phone_numbers
Tests: backend/tests/test_number_failover.py, backend/tests/test_numbers_hourly.py, backend/tests/test_numbers_locking_routes.py, backend/tests/test_numbers_pool_enforcement.py,
  backend/tests/test_numbers_sync_from_meta.py, frontend/app/dashboard/numbers/LimitPanel.test.ts, frontend/app/dashboard/numbers/NumberJobsPanel.test.ts
<!-- generated:end -->


### Settings and health
Module: settings
Also called: settings, app settings, system health
Pages: frontend/app/dashboard/settings/
Menu: frontend/components/nav/navSections.ts (key settings)
Routers: backend/app/routes/app_settings.py
<!-- generated:start -->
API: /api/v1/settings
Tables: app_settings, callers, phone_numbers
Tests: frontend/app/dashboard/settings/OwnerWhatsappPanel.test.tsx, frontend/app/dashboard/settings/ReminderHourRow.test.tsx,
  frontend/app/dashboard/settings/alerts/alertsDraft.test.ts, frontend/app/dashboard/settings/auto-reply/connected.test.ts,
  frontend/app/dashboard/settings/businesses/switchNote.test.ts, frontend/app/dashboard/settings/connect-channels/channels.test.ts,
  frontend/app/dashboard/settings/connect-channels/disconnect.test.ts, frontend/app/dashboard/settings/connect-channels/metaSignupMode.test.ts,
  frontend/app/dashboard/settings/connect-channels/tiles.test.ts, frontend/app/dashboard/settings/meta-charges/chargesText.test.ts,
  frontend/app/dashboard/settings/parseSilenceDelays.test.ts, frontend/app/dashboard/settings/payments/advanceText.test.ts,
  frontend/app/dashboard/settings/payments/paymentsDraft.test.ts, frontend/app/dashboard/settings/target/targetLogic.test.ts,
  frontend/app/dashboard/settings/telecalling-behavior/CallingOverviewCard.test.tsx
<!-- generated:end -->

### Unmapped
Modules: brain, call-reviews, catalogue, customers, expenses, google-ads, inbound-leads, knowledge, meta-ads, purchases, qr-links, reports, staff-attendance, team
Pages: frontend/app/dashboard/agents/, frontend/app/dashboard/analytics/, frontend/app/dashboard/automations/, frontend/app/dashboard/brain/, frontend/app/dashboard/call-iq/,
  frontend/app/dashboard/call-reviews/, frontend/app/dashboard/catalog/, frontend/app/dashboard/channels/, frontend/app/dashboard/developer/, frontend/app/dashboard/expenses/,
  frontend/app/dashboard/forms/, frontend/app/dashboard/google-ads/, frontend/app/dashboard/inbound-leads/, frontend/app/dashboard/knowledge/, frontend/app/dashboard/meta-ads/,
  frontend/app/dashboard/more/, frontend/app/dashboard/notes/, frontend/app/dashboard/onboarding/, frontend/app/dashboard/page.tsx, frontend/app/dashboard/profile/,
  frontend/app/dashboard/purchases/, frontend/app/dashboard/qr-links/, frontend/app/dashboard/roles/, frontend/app/dashboard/services/, frontend/app/dashboard/staff-attendance/,
  frontend/app/dashboard/subscription/, frontend/app/dashboard/subscriptions/, frontend/app/dashboard/teach/, frontend/app/dashboard/team/
Routers: backend/app/routes/ai_setup.py, backend/app/routes/ai_teach.py, backend/app/routes/ai_tune.py, backend/app/routes/analytics.py, backend/app/routes/ask.py,
  backend/app/routes/attendance_public.py, backend/app/routes/automations.py, backend/app/routes/barcodes.py, backend/app/routes/brain.py, backend/app/routes/brain_sandbox.py,
  backend/app/routes/brand_icon.py, backend/app/routes/business_details.py, backend/app/routes/business_lines.py, backend/app/routes/call_iq_reports.py,
  backend/app/routes/call_iq_settings.py, backend/app/routes/call_review.py, backend/app/routes/call_teams.py, backend/app/routes/call_translate.py,
  backend/app/routes/claude_connector.py, backend/app/routes/client_errors.py, backend/app/routes/companion_kb.py, backend/app/routes/companion_public.py,
  backend/app/routes/companions.py, backend/app/routes/connection_status.py, backend/app/routes/connections_overview.py, backend/app/routes/consistency.py,
  backend/app/routes/coupons.py, backend/app/routes/courses.py, backend/app/routes/customer_feedback.py, backend/app/routes/customer_groups.py,
  backend/app/routes/customer_profile.py, backend/app/routes/developer.py, backend/app/routes/expenses.py, backend/app/routes/facebook.py, backend/app/routes/feedback.py,
  backend/app/routes/first_setup.py, backend/app/routes/global_search.py, backend/app/routes/google_ads.py, backend/app/routes/home.py, backend/app/routes/inbound_leads.py,
  backend/app/routes/instagram.py, backend/app/routes/instant_forms.py, backend/app/routes/knowledge.py, backend/app/routes/knowledge_extras.py,
  backend/app/routes/lead_details_share.py, backend/app/routes/lead_tags.py, backend/app/routes/marketplace_intake.py, backend/app/routes/messages.py,
  backend/app/routes/my_business.py, backend/app/routes/notifications.py, backend/app/routes/onboarding.py, backend/app/routes/operator.py,
  backend/app/routes/operator_attention.py, backend/app/routes/operator_brain.py, backend/app/routes/operator_broadcasts.py, backend/app/routes/operator_bugs.py,
  backend/app/routes/operator_leads.py, backend/app/routes/operator_mcp.py, backend/app/routes/operator_modules.py, backend/app/routes/operator_sms.py,
  backend/app/routes/owner_whatsapp.py, backend/app/routes/password_help.py, backend/app/routes/private_send.py, backend/app/routes/private_send_keys.py,
  backend/app/routes/properties.py, backend/app/routes/purchases.py, backend/app/routes/push.py, backend/app/routes/qr_links.py, backend/app/routes/rbac.py,
  backend/app/routes/record_files.py, backend/app/routes/reply_settings.py, backend/app/routes/reports.py, backend/app/routes/said_stop.py, backend/app/routes/segments.py,
  backend/app/routes/setup_help.py, backend/app/routes/shop.py, backend/app/routes/situations.py, backend/app/routes/sms_webhooks.py, backend/app/routes/staff_attendance.py,
  backend/app/routes/stock_batches.py, backend/app/routes/stock_counts.py, backend/app/routes/stock_places.py, backend/app/routes/subscriptions.py, backend/app/routes/system.py,
  backend/app/routes/team.py, backend/app/routes/telegram.py, backend/app/routes/todos.py, backend/app/routes/voice_ai.py, backend/app/routes/voice_campaign_hooks.py,
  backend/app/routes/webhook.py, backend/app/routes/whatsapp_form_designs.py
