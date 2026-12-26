# Feature map

Which files make up each feature, under every name it goes by.
Search it: `grep -n -i "<word>" .agents/context/feature-map.md`, read that one block, then grep the code.
When the map and the code disagree, the code wins: fix the map.

Hand-written fields: Module (key in frontend/lib/operatorModules.ts), Also called, Does, Pages, Menu,
Routers, Also runs from, Timers (periodic_id in backend/app/queue/tasks.py), Core code, Watch out.
Paths are full and repo-relative. Notes go in brackets after a space,
with no commas. A field goes on over lines that start with two spaces.
The lines between the generated markers come from `python3 scripts/feature_map.py --write`.
Tables means "at least these": a table name held in a variable is missed.

`scripts/feature_map.py --check` runs in the pre-commit hook and in CI. It fails when a path is gone,
any page under frontend/app/, router or timer belongs to no block, a module key has no block,
or generated lines are stale.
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
Timers: scheduled-broadcasts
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
Timers: auto-messages, reengagement-rules, silence-nudge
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
Timers: journeys, journey-starts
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
Timers: scheduled-templates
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
Also called: Orders & payments, deals, bills, New bill, quotes, invoices, day closing, Form answers, intake, consultations, payment links, pay page, WhatsApp shop orders
Does: make quotes and bills, take and track payments and refunds, move orders through stages, close the day
Pages: frontend/app/dashboard/deals/, frontend/app/dashboard/intake/ (redirect only), frontend/app/dashboard/consultations/ (redirect only),
  frontend/app/bill/ (public bill page), frontend/app/pay/ (public pay page: Razorpay Checkout with the phone filled in), frontend/app/shop/ (public shop)
Menu: frontend/components/nav/navSections.ts (key deals), frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/orders.py, backend/app/routes/deals.py, backend/app/routes/intake.py (form answers and Razorpay webhook),
  backend/app/routes/shop_public.py
Also runs from: backend/app/routes/intake.py (Razorpay payment webhooks),
  backend/app/queue/tasks.py (order-payment-reminders and intake-staleness-sweep and shop-cod-timeout and shop-accept-timeout and razorpay-refund-check and pay-page-sweep),
  backend/app/routes/webhook.py (shop carts and buttons), backend/app/client_mcp/tools_read_money.py, backend/app/owner_wa/actions/shop.py
Timers: order-payment-reminders, razorpay-refund-check, astro-push-reconcile, intake-staleness-sweep, pay-page-sweep
Core code: backend/app/services/orders.py, backend/app/services/deals.py, backend/app/services/payment_razorpay.py, backend/app/services/pay_page.py,
  backend/app/services/deal_turn.py
Watch out: real money and real sends. The UI says Orders but code and URLs say deals. A Link bill writes the order before the Razorpay link.
  Traps: subsystem-notes.md "Offline billing" and "Deal lifecycle" and "WhatsApp shop step 2"
<!-- generated:start -->
API: /api/v1/deals, /api/v1/expert-handoff, /api/v1/intake, /api/v1/orders, /api/v1/public/bills
Tables: app_audit_logs, app_settings, bookings, callers, catalog_item_variants, catalog_items, coupon_uses, deal_counters, deal_item_batches, deal_items, deal_messages,
  deal_payments, deal_refunds, deals, fee_plan_reminders, intake_sessions, leads, message_templates, messages, tenant_users, tenants
Tests: backend/tests/test_booking_orders.py, backend/tests/test_deal_turn.py, backend/tests/test_deal_turn_send_menu.py, backend/tests/test_deal_turn_written_calls.py,
  backend/tests/test_deals_board_summary.py, backend/tests/test_deals_list_filters.py, backend/tests/test_deals_reports.py, backend/tests/test_deals_service.py,
  backend/tests/test_intake_astro_column.py, backend/tests/test_intake_bridge_auth_alert.py, backend/tests/test_intake_csv.py, backend/tests/test_intake_deal_label.py,
  backend/tests/test_intake_language.py, backend/tests/test_intake_partner_config.py, backend/tests/test_intake_partner_send.py, backend/tests/test_intake_sessions_route.py,
  backend/tests/test_intake_stats.py, backend/tests/test_orders.py, backend/tests/test_pay_page.py, backend/tests/test_payment_razorpay.py, backend/tests/test_shop_orders.py,
  backend/tests/test_shop_public.py, frontend/app/dashboard/deals/new-bill/BillTypePicker.test.tsx, frontend/app/dashboard/deals/new-bill/prefill.test.ts,
  frontend/app/dashboard/deals/new-bill/unpaidHint.test.ts, frontend/app/dashboard/deals/orders/StageViews.test.tsx, frontend/app/dashboard/deals/orders/billMath.test.ts,
  frontend/app/dashboard/deals/orders/orderStages.test.ts, frontend/app/dashboard/deals/orders/orderSteps.test.ts, frontend/app/dashboard/deals/orders/refundReason.test.ts,
  frontend/app/shop/[token]/_parts/AddressForm.test.ts, frontend/app/shop/[token]/_parts/cartStore.test.ts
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
Timers: booking-release-holds, booking-reminders, booking-call-now, unmarked-bookings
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
Routers: backend/app/routes/webhook.py (inbound WhatsApp), backend/app/routes/messages.py,
  backend/app/routes/conversations.py, backend/app/routes/chat_handovers.py, backend/app/routes/chat_actions.py,
  backend/app/routes/leads.py (send and assign and archive), backend/app/routes/media.py (chat files)
Also runs from: backend/app/routes/webhook.py (inbound WhatsApp messages and AI auto-reply),
  backend/app/routes/instagram.py, backend/app/routes/facebook.py, backend/app/routes/telegram.py,
  backend/app/queue/tasks.py (handover-stale-alert and alert-sweeps and silence-nudge and auto-archive-idle),
  backend/app/client_mcp/tools_read.py, backend/app/client_mcp/tools_send.py (send_reply),
  backend/app/admin_mcp/tools_client.py, backend/app/owner_wa/actions/chats.py
Timers: handover-stale-alert, auto-archive-idle
Core code: backend/app/services/ai_reply.py, backend/app/services/deal_turn.py, backend/app/services/automation_guards.py,
  backend/app/services/handover_alerts.py
Watch out: sends real messages. The AI does not pause when a chat is handed to a person.
  Traps: subsystem-notes.md "Chat escalation" and "Settings > Auto-Reply switches" and "Conversations UI"
<!-- generated:start -->
API: /api/v1/chat-handovers, /api/v1/chats, /api/v1/conversations, /api/v1/leads, /api/v1/messages, /webhook/whatsapp
Tables: ad_campaigns, app_settings, broadcast_lead_scores, broadcast_recipients, broadcast_tags, call_logs, callers, catalog_item_variants, catalog_items, chat_handovers,
  customer_group_members, customer_groups, deal_items, deals, follow_up_jobs, handover_reminders, intake_sessions, lead_conversation_state, lead_stage_events, lead_tag_interest,
  lead_tag_opt_outs, leads, message_templates, messages, phone_numbers, platform_defaults, scheduled_broadcasts, template_send_log, tenant_users
Tests: backend/tests/test_ai_reply_intake_disabled.py, backend/tests/test_ai_reply_intake_guard.py, backend/tests/test_ai_reply_lang_detection.py,
  backend/tests/test_ai_reply_language.py, backend/tests/test_ai_reply_line_scope.py, backend/tests/test_ai_reply_llm_wiring.py, backend/tests/test_ai_reply_persist_flag.py,
  backend/tests/test_ai_reply_quota_enforcement.py, backend/tests/test_auto_messages.py, backend/tests/test_automation_guards.py, backend/tests/test_booking_messages.py,
  backend/tests/test_catalog_media_stock.py, backend/tests/test_chat_actions.py, backend/tests/test_chat_handovers_count.py, backend/tests/test_conversations_last_sender.py,
  backend/tests/test_deal_turn.py, backend/tests/test_deal_turn_send_menu.py, backend/tests/test_deal_turn_written_calls.py, backend/tests/test_inbound_media.py,
  backend/tests/test_leads_broadcast_filters.py, backend/tests/test_leads_call_logs_sim_gate.py, backend/tests/test_leads_clear_chat.py, backend/tests/test_leads_date_filter.py,
  backend/tests/test_leads_list_filters.py, backend/tests/test_leads_search.py, backend/tests/test_media_store.py, backend/tests/test_message_media.py,
  backend/tests/test_owner_wa_messages.py, backend/tests/test_recent_thread_media_note.py, backend/tests/test_social_media_messages.py, backend/tests/test_webhook_bookings.py,
  backend/tests/test_webhook_bsuid.py, backend/tests/test_webhook_cross_tenant_entries.py, backend/tests/test_webhook_expert_handoff_routing.py,
  backend/tests/test_webhook_feedback.py, backend/tests/test_whatsapp_audio_webhook.py, backend/tests/test_whatsapp_coexistence_contact_sync_webhook.py,
  backend/tests/test_whatsapp_coexistence_echo_webhook.py, backend/tests/test_whatsapp_coexistence_history_webhook.py, backend/tests/test_whatsapp_inbound_media.py,
  backend/tests/test_whatsapp_media_keep.py
<!-- generated:end -->

### SMS
Module: sms
Also called: Anril SMS, Bulk9, DLT, Send SMS, Address Book, Delivery Reports, Transactions, Dev API, SMS wallet
Does: set up DLT details and send bulk SMS through the client's own Bulk9 account, with delivery reports and credit
Pages: frontend/app/dashboard/sms/
Menu: frontend/components/nav/navSections.ts (keys sms and sms-setup to sms-developer)
Routers: backend/app/routes/sms.py, backend/app/routes/sms_contacts.py, backend/app/routes/sms_webhooks.py (Bulk9 delivery webhook)
Also runs from: backend/app/queue/tasks.py (sms-send every minute and sms-reconcile plus sms-balance-sync every 15 minutes),
  backend/app/routes/sms_webhooks.py (Bulk9 delivery webhook),
  backend/app/routes/operator_sms.py (Operator Console),
  backend/app/client_mcp/tools_read_setup.py (sms_overview and sms_messages)
Timers: sms-send, sms-reconcile, sms-balance-sync
Core code: backend/app/services/sms_campaigns.py, backend/app/services/bulk9_client.py, backend/app/services/sms_delivery.py,
  backend/app/services/sms_wallet.py
Watch out: sends real SMS that cost money. bulk9_client.py and the Bulk9 key are shared with OTP.
  Traps: subsystem-notes.md "SMS through Bulk9"
<!-- generated:start -->
API: /api/v1/sms
Tables: app_settings, leads, otp_requests, sms_campaigns, sms_contact_groups, sms_contacts, sms_delivery_events, sms_messages, sms_templates, sms_wallet, sms_wallet_events, tenants
Tests: backend/tests/test_sms_contacts.py, backend/tests/test_sms_contacts_export.py, backend/tests/test_sms_delivery.py, backend/tests/test_sms_wallet.py,
  backend/tests/test_sms_webhooks.py, frontend/app/dashboard/sms/DashboardCards.test.ts, frontend/app/dashboard/sms/apiLogs.test.ts, frontend/app/dashboard/sms/dltSetup.test.ts,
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
Timers: otp-sweep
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
  backend/app/routes/lead_notes.py, backend/app/routes/voice_campaigns.py, backend/app/routes/voice_numbers.py,
  backend/app/routes/voice_campaign_hooks.py (Piopiy webhooks), backend/app/routes/voice_ai.py
Also runs from: backend/app/routes/calls.py (public TeleCMI CDR and events webhooks plus SIM call reports),
  backend/app/routes/voice_campaign_hooks.py (Piopiy webhooks), backend/app/routes/voice_ai.py, voice-agent/, android/,
  backend/app/queue/tasks.py (voice-campaign-dispatch and callback-notifications every minute plus call-ai-sweep),
  backend/app/client_mcp/tools_read.py (calling_stats), backend/app/client_mcp/tools_read_setup.py (calling_setup and call_scripts),
  backend/app/admin_mcp/tools_client.py (client_telecalling), backend/app/admin_mcp/tools_gaps.py (client_calling_provider)
Timers: callback-notifications, voice-campaign-dispatch, call-recordings-sweep, call-alert-summary, call-break-limits, campaign-morning-summary
Core code: backend/app/services/telecmi_client.py, backend/app/services/assignment.py,
  backend/app/services/voice_campaign_dispatcher.py, backend/app/services/piopiy_client.py
Watch out: places real calls. Click-to-call uses TeleCMI but Bulk Calls uses TeleCMI Piopiy on Anril's paid account.
  Scripts is a tab of the Upload page. Traps: subsystem-notes.md "Bulk Calls: recorded-message calls through TeleCMI Piopiy"
<!-- generated:start -->
API: /api/v1/call-scripts, /api/v1/callers, /api/v1/calls, /api/v1/follow-ups, /api/v1/lead-notes, /api/v1/telecalling-upload, /api/v1/voice-ai, /api/v1/voice-campaigns,
  /api/v1/voice-campaigns/hooks, /api/v1/voice-numbers
Tables: app_settings, call_alerts, call_logs, call_scripts, caller_status_logs, callers, follow_up_jobs, lead_notes, lead_stage_events, leads, messages, push_subscriptions,
  telecalling_upload_batches, tenant_users, voice_numbers
Tests: backend/tests/test_assignment_engine.py, backend/tests/test_assignment_leave.py, backend/tests/test_assignment_offers.py, backend/tests/test_bulk_calls_access.py,
  backend/tests/test_callers_call_logs_sim_gate.py, backend/tests/test_callers_my_stats.py, backend/tests/test_calls_queue_priority.py, backend/tests/test_calls_recent.py,
  backend/tests/test_calls_scoring_routes.py, backend/tests/test_dial_lookup.py, backend/tests/test_follow_ups_ai_gate.py, backend/tests/test_piopiy_client.py,
  backend/tests/test_telecalling_upload_rules.py, backend/tests/test_telecalling_upload_undo.py, backend/tests/test_v92_scheduled_calls.py, backend/tests/test_voice_ai_door.py,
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
Timers: recycle-contacts, pending-whatsapp-alerts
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
Timers: assignment-sweep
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
Timers: number-quality-sync, numbers-pool-sync, token-health-check, send-log-prune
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
Routers: backend/app/routes/app_settings.py, backend/app/routes/business_lines.py (businesses on one number),
  backend/app/routes/connections_overview.py (Settings > Connections), backend/app/routes/system.py
<!-- generated:start -->
API: /api/v1/business-lines, /api/v1/connections, /api/v1/settings, /api/v1/system
Tables: app_settings, business_lines, callers, leads, phone_numbers
Tests: backend/tests/test_business_lines_routes.py, frontend/app/dashboard/settings/OwnerWhatsappPanel.test.tsx, frontend/app/dashboard/settings/ReminderHourRow.test.tsx,
  frontend/app/dashboard/settings/alerts/alertsDraft.test.ts, frontend/app/dashboard/settings/auto-reply/connected.test.ts,
  frontend/app/dashboard/settings/businesses/switchNote.test.ts, frontend/app/dashboard/settings/connect-channels/channels.test.ts,
  frontend/app/dashboard/settings/connect-channels/disconnect.test.ts, frontend/app/dashboard/settings/connect-channels/metaSignupMode.test.ts,
  frontend/app/dashboard/settings/connect-channels/tiles.test.ts, frontend/app/dashboard/settings/meta-charges/chargesText.test.ts,
  frontend/app/dashboard/settings/parseSilenceDelays.test.ts, frontend/app/dashboard/settings/payments/advanceText.test.ts,
  frontend/app/dashboard/settings/payments/paymentsDraft.test.ts, frontend/app/dashboard/settings/target/targetLogic.test.ts,
  frontend/app/dashboard/settings/telecalling-behavior/CallingOverviewCard.test.tsx
<!-- generated:end -->

### Anril Brain, scoring and teach
Module: brain
Also called: Aira Brain, AI setup, Test Anril, sandbox, Couldn't answer, AI report card, Questions and scoring, Teach and offers, hot warm cold, lead segment, weekly digest
Does: show what the AI knows and is waiting on, test it, teach it words and offers, and score leads hot, warm or cold
Pages: frontend/app/dashboard/brain/, frontend/app/dashboard/teach/
Menu: frontend/components/nav/navSections.ts (keys anril-brain couldnt-answer ai-report-card questions-scoring teach-offers)
Routers: backend/app/routes/brain.py, backend/app/routes/brain_sandbox.py, backend/app/routes/ai_setup.py,
  backend/app/routes/ai_teach.py, backend/app/routes/operator_brain.py
Also runs from: backend/app/queue/tasks.py (brain-weekly-digest timer Monday 09:00 IST),
  backend/app/services/ai_reply.py (scores the lead), backend/app/client_mcp/tools_read_ai.py
Timers: brain-weekly-digest
Core code: backend/app/services/brain_overview.py, backend/app/services/scoring_engine.py, backend/app/services/teach.py,
  backend/app/services/brain_sandbox.py
Watch out: the Operator Console reuses the Brain components in frontend/components/brain/. There is no numeric score any more: the AI picks the segment.
  Traps: subsystem-notes.md "Anril Brain page and alerts panel", "Aira Brain", "Scoring"
<!-- generated:start -->
API: /api/v1/ai-setup, /api/v1/ai-teach, /api/v1/brain, /api/v1/operator
Tables: ad_creatives, ai_teach_items, broadcast_lead_scores, chat_handovers, knowledge_documents, leads, messages, platform_defaults
Tests: backend/tests/test_ai_setup.py, backend/tests/test_ai_teach.py, backend/tests/test_brain_overview.py, backend/tests/test_brain_sandbox.py,
  backend/tests/test_brain_waiting.py, backend/tests/test_scoring_engine.py, backend/tests/test_scoring_engine_v3.py, frontend/app/dashboard/teach/teachLogic.test.ts
<!-- generated:end -->

### Knowledge base
Module: knowledge
Also called: knowledge-base, RAG, documents, uploads, business description, profile, ai-tune, Situations, Things that disagree, consistency, knowledge gaps
Does: upload files and website links, write the business description and situation cards that the AI answers from
Pages: frontend/app/dashboard/knowledge/
Menu: frontend/components/nav/navSections.ts (key knowledge-base), frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/knowledge.py, backend/app/routes/knowledge_extras.py, backend/app/routes/ai_tune.py,
  backend/app/routes/situations.py, backend/app/routes/consistency.py
Also runs from: backend/app/services/ai_reply.py (reads knowledge and situations on each reply),
  backend/app/client_mcp/tools_read_ai.py
Core code: backend/app/services/knowledge_service.py, backend/app/services/knowledge_docs.py, backend/app/services/situations.py,
  backend/app/services/consistency.py
Watch out: long files are silently cut at 50000 characters. companion_kb.py is the separate Anril Agents knowledge, not this.
  Traps: subsystem-notes.md "Knowledge base"
<!-- generated:start -->
API: /api/v1/ai-tune, /api/v1/consistency, /api/v1/knowledge, /api/v1/situations
Tables: ai_teach_items, business_lines, catalog_items, knowledge_chunks, knowledge_documents, knowledge_versions
Tests: backend/tests/test_ai_tune_profile_sections.py, backend/tests/test_ai_tune_routes.py, backend/tests/test_consistency.py, backend/tests/test_consistency_bulk.py,
  backend/tests/test_consistency_guard.py, backend/tests/test_knowledge_docs.py, backend/tests/test_knowledge_extras.py, backend/tests/test_knowledge_line_scope.py,
  backend/tests/test_knowledge_routes.py, backend/tests/test_knowledge_service.py, backend/tests/test_knowledge_storage_key.py, backend/tests/test_knowledge_upload_no_sort.py,
  backend/tests/test_knowledge_versions.py, backend/tests/test_reply_situations.py, backend/tests/test_situations.py, backend/tests/test_situations_routes.py,
  frontend/app/dashboard/knowledge/descriptionDiff.test.ts, frontend/app/dashboard/knowledge/profileSections.test.ts, frontend/app/dashboard/knowledge/situationsParse.test.ts
<!-- generated:end -->

### Anril Agents
Also called: companions, Aira Companion, characters, chat widget, companion-widget, public chat API, Playground, companion memory, diary, chart guard, API keys
Does: chat characters that businesses run inside their own apps or websites through a public chat API. Not WhatsApp
Pages: frontend/app/dashboard/agents/, frontend/app/companion-widget/
Menu: frontend/components/agents/agentsNav.ts, frontend/components/nav/products.ts (Sales and Agents switch)
Routers: backend/app/routes/companions.py, backend/app/routes/companion_kb.py, backend/app/routes/companion_public.py,
  backend/app/routes/config_changes.py, backend/app/routes/playground_setups.py, backend/app/routes/release_b_config.py
Also runs from: backend/app/queue/tasks.py (companion memory and diary and clean-up timers),
  frontend/public/companion-widget.js (script a website embeds)
Timers: companion-memory, companion-diary, companion-kb-ingest, companion-kb-learning, companion-grade-sample, companion-app-data-prune, companion-chips-prune
Core code: backend/app/companion/engine.py, backend/app/companion/prompt.py, backend/app/companion/memory.py,
  backend/app/companion/kb/
Watch out: every finished public reply is billed, Playground replies are not. Anril's own website assistant also runs on this.
  Traps: subsystem-notes.md "Companion memory", "Chart guard", "Assistant on Anril's own website"
<!-- generated:start -->
API: /api/v1/companion, /api/v1/companion-kb, /api/v1/companions
Tables: tenants
Tests: backend/tests/test_companion_engine.py, backend/tests/test_companion_kb_reply.py, backend/tests/test_companion_kb_routes.py, backend/tests/test_companion_kb_whole_main.py,
  backend/tests/test_companion_memory.py, backend/tests/test_companion_memory_owner_delete.py, backend/tests/test_companion_memory_pilot.py,
  backend/tests/test_companion_memory_router.py, backend/tests/test_companion_memory_routes.py, backend/tests/test_companion_memory_scope.py,
  backend/tests/test_companion_memory_v2.py, backend/tests/test_companion_prompt.py, backend/tests/test_config_changes_routes.py, backend/tests/test_phase2_prompt.py,
  backend/tests/test_playground_setups.py, backend/tests/test_playground_setups_isolation.py, backend/tests/test_release_b_memory_privacy.py,
  frontend/app/companion-widget/links.test.ts
<!-- generated:end -->

### Call reviews and Call IQ
Module: call-reviews
Also called: CallIQ, Call Review, call notes, Live board, Evaluation, Results, telecaller score, call report, calling rules, call teams, transcript
Does: watch who is on a call, review and AI-score telecaller calls, and see calls turn into orders
Pages: frontend/app/dashboard/call-iq/, frontend/app/dashboard/call-reviews/, frontend/app/dashboard/notes/,
  frontend/app/dashboard/settings/calling-rules/
Menu: frontend/components/nav/navSections.ts (keys call-reviews call-iq-live call-iq-evaluation call-iq-results)
Routers: backend/app/routes/call_iq_reports.py, backend/app/routes/call_iq_settings.py, backend/app/routes/call_review.py,
  backend/app/routes/call_teams.py, backend/app/routes/call_translate.py, backend/app/routes/calls.py
Also runs from: backend/app/queue/tasks.py (call AI sweep and CRM cut-off timers),
  backend/app/client_mcp/tools_read_setup.py
Timers: call-ai-sweep, crm-cutoff-sweep
Core code: backend/app/services/call_ai_pipeline.py, backend/app/services/call_evaluation.py, backend/app/services/call_review.py,
  backend/app/services/call_iq_reports.py
Watch out: calls under 30 seconds and SIM calls are never scored. /dashboard/notes is now only a redirect but holds the Call Review screen code.
  Traps: subsystem-notes.md "Call evaluation", "Call Review"
<!-- generated:start -->
API: /api/v1/call-iq, /api/v1/call-iq-settings, /api/v1/call-review, /api/v1/call-teams, /api/v1/call-translate, /api/v1/calls
Tables: app_audit_logs, bookings, call_alerts, call_logs, caller_status_logs, callers, deals, follow_up_jobs, lead_notes, leads, messages, push_subscriptions, tenant_users, tenants
Tests: backend/tests/test_call_ai_pipeline.py, backend/tests/test_call_evaluation.py, backend/tests/test_call_iq_reports.py, backend/tests/test_call_review.py,
  backend/tests/test_call_teams.py, backend/tests/test_call_translate.py, backend/tests/test_calls_queue_priority.py, backend/tests/test_calls_recent.py,
  backend/tests/test_calls_scoring_routes.py
<!-- generated:end -->

### AI reply setup
Module: brain
Also called: Replies and handover, auto-reply, after-hours message, open hours, handover, escalation, reply feedback, thumbs down, inbox settings
Does: choose when the AI replies, when a chat goes to a person, and what is sent after hours
Pages: frontend/app/dashboard/settings/auto-reply/, frontend/app/dashboard/settings/inbox/
Menu: frontend/components/nav/navSections.ts (key replies-handover)
Routers: backend/app/routes/reply_settings.py, backend/app/routes/ai_setup.py
Also runs from: backend/app/client_mcp/tools_read_ai.py
Core code: backend/app/services/ai_reply.py, backend/app/services/after_hours.py
Watch out: the old Handover address redirects to this one page. Traps: subsystem-notes.md "Chat escalation", "Reply source check, double replies, prompt conflicts"
<!-- generated:start -->
API: /api/v1/ai-setup, /api/v1/reply-settings
Tables: app_settings, broadcast_tags, call_logs, catalog_item_variants, catalog_items, chat_handovers, lead_conversation_state, lead_tag_interest, leads, messages,
  platform_defaults, tenant_users
Tests: backend/tests/test_ai_reply_intake_disabled.py, backend/tests/test_ai_reply_intake_guard.py, backend/tests/test_ai_reply_lang_detection.py,
  backend/tests/test_ai_reply_language.py, backend/tests/test_ai_reply_line_scope.py, backend/tests/test_ai_reply_llm_wiring.py, backend/tests/test_ai_reply_persist_flag.py,
  backend/tests/test_ai_reply_quota_enforcement.py, backend/tests/test_ai_setup.py, backend/tests/test_v92_handover_and_reply_settings.py,
  frontend/app/dashboard/settings/auto-reply/connected.test.ts
<!-- generated:end -->

### Catalogue and stock
Module: catalogue
Also called: Products, Services, packages, items, Shop & godown, Move stock, stock count, Batches & expiry, barcodes, labels, price list, public item page
Does: keep the products and services a business sells, with photos, AI rules, stock per place, batches, counts and barcodes
Pages: frontend/app/dashboard/catalog/, frontend/app/dashboard/services/, frontend/app/item/
Menu: frontend/components/nav/navSections.ts (key catalogue), frontend/app/dashboard/catalog/CatalogueTabs.tsx
Routers: backend/app/routes/catalog.py, backend/app/routes/stock_places.py, backend/app/routes/stock_batches.py,
  backend/app/routes/stock_counts.py, backend/app/routes/barcodes.py, backend/app/routes/app_settings.py
Also runs from: backend/app/queue/tasks.py (batch-expiry bells 9:30 AM IST), backend/app/client_mcp/tools_read_ai.py
Timers: batch-expiry, meta-catalogue-sync
Core code: backend/app/services/catalog_retrieval.py, backend/app/services/stock_places.py, backend/app/services/stock_batches.py,
  backend/app/services/stock_counts.py
Watch out: never write stock_levels directly, all stock goes through one writer. Services packages save through app_settings.py intake-config.
  Traps: subsystem-notes.md "Commerce stock" and "Catalog AI disambiguation"
<!-- generated:start -->
API: /api/v1/catalog, /api/v1/public/items, /api/v1/settings
Tables: app_notifications, app_settings, callers, catalog_item_variants, catalog_items, catalog_media, catalog_variant_groups, deal_item_batches, phone_numbers, stock_batches,
  stock_codes, stock_count_lines, stock_counts, stock_levels, stock_move_lines, stock_movements, stock_moves, stock_places, stock_waitlist, suppliers, tenant_users
Tests: backend/tests/test_catalog.py, backend/tests/test_catalog_media_stock.py, backend/tests/test_catalog_retrieval.py, backend/tests/test_meta_catalog.py,
  backend/tests/test_stock_batches.py, backend/tests/test_stock_counts.py, backend/tests/test_stock_places.py, frontend/app/dashboard/catalog/CodConfirmNote.test.tsx,
  frontend/app/dashboard/catalog/courses/coursesLogic.test.ts, frontend/app/dashboard/catalog/offers/offersLogic.test.ts, frontend/app/dashboard/services/gst.test.ts,
  frontend/app/dashboard/services/packageKeys.test.ts, frontend/app/dashboard/services/packageNodeEdits.test.ts
<!-- generated:end -->

### Offers and coupons
Module: catalogue
Also called: Offers tab, sales, coupon codes, discounts
Does: set up sale prices and coupon codes
Pages: frontend/app/dashboard/catalog/offers/
Menu: frontend/components/nav/navSections.ts (key catalogue), frontend/app/dashboard/catalog/CatalogueTabs.tsx
Routers: backend/app/routes/coupons.py, backend/app/routes/catalog.py
Core code: backend/app/services/coupons.py
Watch out: sales live under /api/v1/catalog/sales in catalog.py, only coupons are in coupons.py. Teach & offers is a different feature
<!-- generated:start -->
API: /api/v1/catalog, /api/v1/public/items
Tables: app_settings, catalog_item_variants, catalog_items, catalog_media, catalog_variant_groups, coupon_sends, coupon_uses, coupons, stock_movements, stock_waitlist
Tests: backend/tests/test_catalog.py, backend/tests/test_catalog_media_stock.py, backend/tests/test_coupons.py, backend/tests/test_coupons_routes.py,
  backend/tests/test_meta_catalog.py, frontend/app/dashboard/catalog/offers/offersLogic.test.ts
<!-- generated:end -->

### Courses and fee instalments
Module: catalogue
Also called: Courses & batches, education, enrol, waitlist, fee plan, fee reminders, receipt
Does: run courses and batches, enrol students and collect fees in parts
Pages: frontend/app/dashboard/catalog/courses/
Menu: frontend/app/dashboard/catalog/CatalogueTabs.tsx (shown only when courses are enabled)
Routers: backend/app/routes/courses.py
Also runs from: backend/app/queue/tasks.py (course-waitlist-seats every 15 minutes and fee-reminders 10 AM IST),
  backend/app/owner_wa/actions/listings.py
Timers: course-waitlist-seats, fee-reminders
Core code: backend/app/services/courses.py, backend/app/services/fee_plans.py, backend/app/services/course_fees.py
Watch out: reminders message real students or parents. Fee part links are deliberately separate from order payment links.
  Traps: subsystem-notes.md "Course fee pay links"
<!-- generated:start -->
API: /api/v1/courses
Tables: batch_enrolments, batch_waitlist, booking_services, booking_settings, bookings, catalog_items, course_batches, deal_payments, deals, fee_plan_payments, fee_plan_reminders,
  fee_plans, leads, message_templates, messages, tenant_users, tenants
Tests: backend/tests/test_course_fees.py, backend/tests/test_courses.py, backend/tests/test_fee_plans.py, frontend/app/dashboard/catalog/courses/coursesLogic.test.ts
<!-- generated:end -->

### Properties
Module: catalogue
Also called: real estate, listings, site visits
Does: keep property listings and their site visits for real estate businesses
Pages: frontend/app/dashboard/catalog/properties/
Menu: frontend/app/dashboard/catalog/CatalogueTabs.tsx (shown only when properties are enabled)
Routers: backend/app/routes/properties.py
Also runs from: backend/app/owner_wa/actions/listings.py
Timers: visit-loan-followup
Core code: backend/app/services/properties.py, backend/app/services/properties_summary.py, backend/app/services/property_visit_messages.py
Watch out: site visits are ordinary Bookings under the Site visit service. Prices are hidden from people without deals.view
<!-- generated:start -->
API: /api/v1/properties
Tables: booking_services, booking_settings, bookings, callers, catalog_files, catalog_items, catalog_media, course_batches, deal_items, deals, lead_tag_opt_outs, leads,
  message_templates, property_details, property_visits, tenants
Tests: backend/tests/test_properties.py, backend/tests/test_properties_summary.py, backend/tests/test_property_visit_messages.py
<!-- generated:end -->

### WhatsApp online shop
Also called: Online shop tab, web shop, chat ordering, cart, checkout, COD confirm, Accept orders first
Does: let a customer order from the catalogue on a shop web page or inside the WhatsApp chat
Pages: frontend/app/shop/, frontend/app/dashboard/catalog/OnlineShopTab.tsx
Menu: frontend/app/dashboard/catalog/CatalogueTabs.tsx
Routers: backend/app/routes/shop.py, backend/app/routes/shop_public.py
Also runs from: backend/app/routes/webhook.py (chat ordering), backend/app/queue/tasks.py (shop-cod-timeout and shop-accept-timeout)
Timers: shop-cod-timeout, shop-accept-timeout
Core code: backend/app/services/shop_orders.py, backend/app/services/shop_chat.py, backend/app/services/shop_links.py,
  backend/app/services/shop_settings.py
Watch out: messages real customers. The shop link token is the customer's only credential.
  Traps: subsystem-notes.md "WhatsApp shop step 2: ordering inside the chat"
<!-- generated:start -->
API: (none found)
Tables: app_settings, catalog_items, customer_addresses, deal_items, deals, leads, qr_links, shop_links
Tests: backend/tests/test_shop_accept.py, backend/tests/test_shop_cart.py, backend/tests/test_shop_chat.py, backend/tests/test_shop_chat_checkout.py,
  backend/tests/test_shop_chat_menu.py, backend/tests/test_shop_chat_settings.py, backend/tests/test_shop_chat_whatsapp_cart.py, backend/tests/test_shop_cod.py,
  backend/tests/test_shop_cod_template.py, backend/tests/test_shop_coupon.py, backend/tests/test_shop_final_fixes.py, backend/tests/test_shop_full_flow.py,
  backend/tests/test_shop_links.py, backend/tests/test_shop_offer_routes.py, backend/tests/test_shop_orders.py, backend/tests/test_shop_pay_online.py,
  backend/tests/test_shop_pricing.py, backend/tests/test_shop_product_link.py, backend/tests/test_shop_public.py, backend/tests/test_shop_sale_prices.py,
  backend/tests/test_shop_settings.py, backend/tests/test_shop_settings_routes.py, frontend/app/shop/[token]/_parts/AddressForm.test.ts,
  frontend/app/shop/[token]/_parts/cartStore.test.ts
<!-- generated:end -->

### Expenses
Module: expenses
Also called: spending, repeating expenses, rent and salary, real profit
Does: record what the business spends and show real profit
Pages: frontend/app/dashboard/expenses/
Menu: frontend/components/nav/navSections.ts (key expenses)
Routers: backend/app/routes/expenses.py
Also runs from: backend/app/queue/tasks.py (expense-repeats 6:15 AM IST)
Timers: expense-repeats
Core code: backend/app/services/expenses.py, backend/app/services/cost_privacy.py
Watch out: when only the owner may see costs, staff answers carry no amounts at all
<!-- generated:start -->
API: (none found)
Tables: ad_insights_daily, cash_expenses, catalog_item_variants, catalog_items, day_closings, deal_refunds, deals, expense_repeats, stock_ins, stock_movements, supplier_payments,
  suppliers, tenant_subscriptions
Tests: backend/tests/test_cost_privacy.py, backend/tests/test_cost_privacy_routes.py, backend/tests/test_expenses.py
<!-- generated:end -->

### Purchases and suppliers
Module: purchases
Also called: purchase orders, PO, stock in, supplier bill, supplier dues, reorder
Does: order from suppliers, take stock in and track what is owed
Pages: frontend/app/dashboard/purchases/
Menu: frontend/components/nav/navSections.ts (key purchases), frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/purchases.py
Also runs from: backend/app/routes/webhook.py (supplier Confirm or Change date buttons), backend/app/client_mcp/tools_read_money.py
Core code: backend/app/services/purchases.py, backend/app/services/cost_privacy.py
Watch out: sends WhatsApp to real suppliers. A message or file from a supplier's number can be kept away from the AI in webhook.py
<!-- generated:start -->
API: (none found)
Tables: catalog_item_variants, catalog_items, leads, message_templates, purchase_order_lines, purchase_orders, stock_in_lines, stock_ins, stock_movements, stock_places,
  stock_waitlist, supplier_payments, supplier_returns, suppliers
Tests: backend/tests/test_cost_privacy.py, backend/tests/test_cost_privacy_routes.py, backend/tests/test_purchases.py, backend/tests/test_purchases_bill_batch_expiry.py,
  backend/tests/test_purchases_bill_sizes.py, frontend/app/dashboard/purchases/stock-in/expiry.test.ts
<!-- generated:end -->

### QR and links
Module: qr-links
Also called: QR codes, QR & links, wa.me link, came from, Q-code tag
Does: make printable QR codes and links that open a WhatsApp chat and record where the lead came from
Pages: frontend/app/dashboard/qr-links/, frontend/app/q/
Menu: frontend/components/nav/navSections.ts (key qr-links)
Routers: backend/app/routes/qr_links.py
Also runs from: backend/app/routes/webhook.py (reads the Q tag in the first message)
Core code: backend/app/services/qr_links.py
Watch out: printed codes point at /q/CODE so that URL must keep working. Permissions are numbers.view and numbers.manage
<!-- generated:start -->
API: /api/v1/public/qr, /api/v1/qr-links
Tables: deals, leads, phone_numbers, qr_events, qr_links, stock_places
Tests: backend/tests/test_qr_links.py
<!-- generated:end -->

### Staff Attendance
Module: staff-attendance
Also called: attendance, check-in, selfie, office QR screen, leave, roster, shifts, salary, surprise checks
Does: record all staff attendance over WhatsApp with leave, shifts, salary and reports
Pages: frontend/app/dashboard/staff-attendance/, frontend/app/attendance/
Menu: frontend/components/nav/navSections.ts (key staff-attendance)
Routers: backend/app/routes/staff_attendance.py, backend/app/routes/attendance_public.py
Also runs from: backend/app/routes/webhook.py (messages to the attendance number), backend/app/queue/tasks.py (staff-attendance timer every minute)
Timers: staff-attendance
Core code: backend/app/services/staff_attendance.py, backend/app/staff_attendance/checkin.py, backend/app/staff_attendance/inbound.py,
  backend/app/staff_attendance/jobs.py
Watch out: not the telecaller attendance under Team. Own database schema reached only over DATABASE_URL.
  Traps: subsystem-notes.md "Staff Attendance"
<!-- generated:start -->
API: /api/v1/operator, /api/v1/public/attendance, /api/v1/staff-attendance
Tables: app_settings, callers, phone_numbers, tenant_users, tenants
Tests: backend/tests/staff_attendance/test_checkin.py, backend/tests/test_staff_attendance.py, backend/tests/test_staff_attendance_pages.py, frontend/app/attendance/check.test.tsx,
  frontend/app/attendance/dashboard.test.tsx, frontend/app/attendance/leave.test.tsx, frontend/app/attendance/location.test.ts, frontend/app/attendance/screen.test.tsx,
  frontend/app/dashboard/staff-attendance/AttendanceShell.test.tsx, frontend/app/dashboard/staff-attendance/calendar/calendar.test.tsx,
  frontend/app/dashboard/staff-attendance/context.test.tsx, frontend/app/dashboard/staff-attendance/features/page.test.tsx,
  frontend/app/dashboard/staff-attendance/leave/leave.test.tsx, frontend/app/dashboard/staff-attendance/log/page.test.tsx,
  frontend/app/dashboard/staff-attendance/offices/offices.test.tsx, frontend/app/dashboard/staff-attendance/print/print.test.tsx,
  frontend/app/dashboard/staff-attendance/reports/reports.test.tsx, frontend/app/dashboard/staff-attendance/roster/roster.test.tsx,
  frontend/app/dashboard/staff-attendance/salary/salary.test.tsx, frontend/app/dashboard/staff-attendance/settings/page.test.tsx,
  frontend/app/dashboard/staff-attendance/staff/staff.test.tsx, frontend/app/dashboard/staff-attendance/today.test.tsx, frontend/app/dashboard/staff-attendance/users/page.test.tsx
<!-- generated:end -->

### Team and roles
Module: team
Also called: Team & roles, users, telecallers, teams, shift hours, daily targets, permissions, RBAC, Activity log
Does: manage team logins, what each role may see, telecaller teams and their attendance
Pages: frontend/app/dashboard/team/, frontend/app/dashboard/roles/
Menu: frontend/components/nav/navSections.ts (key team), frontend/components/settingsNavigation.ts, frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/team.py, backend/app/routes/rbac.py, backend/app/routes/call_teams.py, backend/app/routes/callers.py
Also runs from: backend/app/client_mcp/tools_read.py, backend/app/admin_mcp/tools_gaps.py
Core code: backend/app/services/rbac.py, backend/app/services/call_teams.py, backend/app/services/attendance.py,
  backend/app/dependencies/tenant.py
Watch out: /api/v1/team/me also drives which menu items everyone sees. Giving a role telecalling.dialer creates a caller profile.
  Traps: subsystem-notes.md "Client RBAC roles and user management"
<!-- generated:start -->
API: /api/v1/call-teams, /api/v1/callers, /api/v1/rbac, /api/v1/team
Tables: app_audit_logs, booking_services, call_logs, call_team_leaders, call_teams, caller_attendance_overrides, caller_status_logs, callers, chat_handovers, follow_up_jobs, leads,
  system_admins, tenant_roles, tenant_users, tenants
Tests: backend/tests/team_fixture.py, backend/tests/test_attendance_service.py, backend/tests/test_call_teams.py, backend/tests/test_callers_call_logs_sim_gate.py,
  backend/tests/test_callers_my_stats.py, backend/tests/test_rbac_audit_log_endpoint.py, backend/tests/test_rbac_audit_log_wave6.py, backend/tests/test_rbac_delete_audit.py,
  backend/tests/test_rbac_new_page_permissions.py, backend/tests/test_rbac_role_grid.py, backend/tests/test_rbac_seat_enforcement.py, backend/tests/test_rbac_service.py,
  backend/tests/test_staff_attendance_pages.py, backend/tests/test_team_leader_scope.py, backend/tests/test_team_list_extras.py, backend/tests/test_team_me_booking_services.py,
  frontend/app/dashboard/team/TeamsPanel.test.tsx
<!-- generated:end -->

### Inbound leads
Module: inbound-leads
Also called: Inbound Leads, IndiaMART, JustDial, marketplace leads, website leads, Meta form leads, inbound insights
Does: list people who came to the business on their own, with source, result and tags, and send them a template
Pages: frontend/app/dashboard/inbound-leads/
Menu: frontend/components/nav/navSections.ts (key inbound-leads)
Routers: backend/app/routes/inbound_leads.py, backend/app/routes/marketplace_intake.py
Also runs from: backend/app/queue/tasks.py (inbound stopped replying sweep),
  backend/app/routes/webhook.py, backend/app/routes/instagram.py, backend/app/routes/facebook.py, backend/app/routes/telegram.py
Timers: inbound-stopped-replying
Core code: backend/app/services/inbound_leads_logic.py, backend/app/services/marketplace_leads.py, backend/app/services/inbound_lead.py
Watch out: inbound_leads.py also serves the Meta Ads report routes under /meta-ads. INBOUND_SOURCES also holds indiamart, justdial,
  meta_form and qr, so the router's header comment listing four channels is stale.
<!-- generated:start -->
API: /api/v1/inbound-leads, /api/v1/marketplace
Tables: ad_campaigns, ad_creatives, app_settings, callers, deals, lead_notes, leads, message_templates, meta_ad_registry, phone_numbers
Tests: backend/tests/test_inbound_lead.py, backend/tests/test_inbound_leads_keywords.py, backend/tests/test_inbound_leads_list.py, backend/tests/test_inbound_leads_logic.py,
  frontend/app/dashboard/inbound-leads/followUpStops.test.ts, frontend/app/dashboard/inbound-leads/sendTemplateAudience.test.ts
<!-- generated:end -->

### Customers and groups
Module: customers
Also called: Customers, segments, All people, Groups, Said stop, opted out, lead tags, customer profile, /dashboard/leads
Does: list every contact, group and tag them, show one customer's history and manage who asked to stop
Pages: frontend/app/dashboard/leads/
Menu: frontend/components/nav/navSections.ts (key segments), frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/record_files.py (customer files),
  backend/app/routes/leads.py, backend/app/routes/customer_groups.py, backend/app/routes/customer_profile.py,
  backend/app/routes/said_stop.py, backend/app/routes/lead_tags.py, backend/app/routes/segments.py,
  backend/app/routes/lead_details_share.py, backend/app/routes/customer_feedback.py
Also runs from: backend/app/routes/webhook.py (STOP replies), backend/app/client_mcp/leads.py, backend/app/client_mcp/tools_read.py
Timers: customer-files-sweep, feedback-ask
Core code: backend/app/services/said_stop.py, backend/app/services/group_rules.py, backend/app/services/lead_tags.py,
  backend/app/services/segmentation.py
Watch out: the menu says Customers, the nav key is segments and the URL is /dashboard/leads. Rule groups are worked out on each read.
  Traps: subsystem-notes.md "Customers page" and "Segment classification, definitions and no-decay rule"
<!-- generated:start -->
API: /api/v1/customer-feedback, /api/v1/customer-files, /api/v1/customer-groups, /api/v1/customer-profile, /api/v1/lead-tags, /api/v1/leads, /api/v1/said-stop, /api/v1/segments
Tables: ad_campaigns, app_settings, bookings, broadcast_lead_scores, broadcast_recipients, broadcast_tags, call_logs, callers, chat_handovers, customer_feedback,
  customer_group_members, customer_groups, deal_items, deal_refunds, deals, follow_up_jobs, lead_notes, lead_stage_events, lead_tag_opt_outs, lead_tags, leads, message_templates,
  messages, scheduled_broadcasts, segment_templates, tenant_users
Tests: backend/tests/test_customer_feedback.py, backend/tests/test_customer_groups.py, backend/tests/test_customer_groups_from_chats.py, backend/tests/test_lead_tags.py,
  backend/tests/test_leads_broadcast_filters.py, backend/tests/test_leads_call_logs_sim_gate.py, backend/tests/test_leads_clear_chat.py, backend/tests/test_leads_date_filter.py,
  backend/tests/test_leads_list_filters.py, backend/tests/test_leads_search.py, backend/tests/test_partner_said_stop.py, backend/tests/test_record_files_routes.py,
  backend/tests/test_said_stop_groups_profile.py, backend/tests/test_segmentation.py, frontend/app/dashboard/leads/campaignLogic.test.ts,
  frontend/app/dashboard/leads/feedbackHighlight.test.ts, frontend/app/dashboard/leads/leadReplyLogic.test.ts, frontend/app/dashboard/leads/reengagementDelay.test.ts
<!-- generated:end -->

### Meta Ads
Module: meta-ads
Also called: Meta Ads, Facebook ads, Instagram ads, click to WhatsApp ads, CTWA, All ads, Instant forms, lead ads, Ad performance
Does: show Meta ad spend and which chats and leads each ad brought, and pull in Instant form leads
Pages: frontend/app/dashboard/meta-ads/
Menu: frontend/components/nav/navSections.ts (key meta-ads)
Routers: backend/app/routes/instant_forms.py, backend/app/routes/inbound_leads.py
Also runs from: backend/app/queue/tasks.py (ad insights sync and Instant forms catch-up),
  backend/app/routes/webhook.py, backend/app/routes/facebook.py (leadgen events), backend/app/client_mcp/tools_read_money.py
Timers: ad-insights-sync, instant-forms-catch-up
Core code: backend/app/services/meta_ads_insights_sync.py, backend/app/services/meta_lead_forms.py,
  backend/app/services/ad_performance.py, backend/app/services/meta_ctwa_attribution.py
Watch out: most All ads report routes live in inbound_leads.py, not in a meta_ads router.
  Traps: subsystem-notes.md "Meta Ads Insights / Ad Performance attribution" and "Inbound Ad Performance account scope"
<!-- generated:start -->
API: /api/v1/inbound-leads, /api/v1/instant-forms
Tables: ad_campaigns, ad_creatives, ad_insights_daily, ad_sets, app_settings, callers, deals, lead_consents, lead_meta_ad_attributions, lead_notes, leads, message_templates,
  messages, meta_ad_registry, meta_form_leads, meta_lead_forms, phone_numbers, tenants
Tests: backend/tests/test_ad_performance.py, backend/tests/test_inbound_leads_keywords.py, backend/tests/test_inbound_leads_list.py, backend/tests/test_instant_forms_batch_h.py,
  backend/tests/test_meta_ads_insights_sync.py, backend/tests/test_meta_ctwa_attribution.py, backend/tests/test_meta_lead_forms.py,
  frontend/app/dashboard/meta-ads/AdJourney.test.ts, frontend/app/dashboard/meta-ads/adAdvice.test.ts, frontend/app/dashboard/meta-ads/allAdsReport.test.ts,
  frontend/app/dashboard/meta-ads/dateRanges.test.ts, frontend/app/dashboard/meta-ads/instantFormsDelivery.test.ts
<!-- generated:end -->

### Google Ads
Module: google-ads
Also called: Google Ads, Google campaigns, tracked WhatsApp link, gclid, campaign report upload
Does: make tracked WhatsApp links for Google campaigns and compare uploaded spend with chats, calls and payments
Pages: frontend/app/dashboard/google-ads/
Menu: frontend/components/nav/navSections.ts (key google-ads)
Routers: backend/app/routes/google_ads.py
Also runs from: backend/app/routes/webhook.py (reads the Google tag in the first message), backend/app/client_mcp/tools_read_money.py
Core code: backend/app/services/google_ads_report.py, backend/app/services/google_ads_attribution.py
Watch out: Google does not send spend: the client uploads or types a campaign report. The page uses the meta_ads permissions.
  Traps: subsystem-notes.md "Ad attribution"
<!-- generated:start -->
API: /api/v1/google-ads
Tables: ad_campaigns, call_logs, deals, google_ads_spend, leads, qr_links
Tests: backend/tests/test_google_ads_attribution.py, backend/tests/test_google_ads_page.py, frontend/app/dashboard/google-ads/googleAdsLogic.test.ts,
  frontend/app/dashboard/google-ads/googleAdsSummary.test.ts
<!-- generated:end -->

### Reports
Module: reports
Also called: Reports, analytics, /dashboard/analytics, accountant download, Ask tab, pinned reports
Does: read-only reports on money, customers, ads, team, items and campaigns, with downloads and questions in words
Pages: frontend/app/dashboard/analytics/
Menu: frontend/components/nav/navSections.ts (key analytics), frontend/components/nav/headerTabs.ts
Routers: backend/app/routes/reports.py, backend/app/routes/analytics.py, backend/app/routes/ask.py
Also runs from: backend/app/queue/tasks.py (monthly report bells), backend/app/client_mcp/tools_read_money.py
Timers: reports-monthly-bells
Core code: backend/app/services/reports_overview.py, backend/app/services/reports_money.py,
  backend/app/services/reports_common.py, backend/app/services/reports_people.py
Watch out: the menu says Reports but the URL and permission say analytics. analytics.py also feeds the dashboard home and telecalling figures.
<!-- generated:start -->
API: /api/v1, /api/v1/analytics, /api/v1/reports
Tables: broadcast_recipients, call_logs, caller_status_logs, callers, cash_expenses, customer_feedback, day_closings, deal_payments, deal_refunds, deals, leads, messages,
  stock_ins, tenant_users
Tests: backend/tests/reports_seed.py, backend/tests/test_analytics_compare_routes.py, backend/tests/test_analytics_custom_range.py, backend/tests/test_analytics_export_sim_gate.py,
  backend/tests/test_analytics_money_gate.py, backend/tests/test_analytics_overview.py, backend/tests/test_analytics_overview_rpc_retry.py,
  backend/tests/test_analytics_qa_queue.py, backend/tests/test_analytics_returning_ad_leads.py, backend/tests/test_analytics_telecalling_sim_gate.py,
  backend/tests/test_analytics_truncation.py, backend/tests/test_ask_reports.py, backend/tests/test_reports_common.py, backend/tests/test_reports_customers_ads.py,
  backend/tests/test_reports_customers_wave5.py, backend/tests/test_reports_money_team_items.py, backend/tests/test_reports_money_wave5.py,
  backend/tests/test_reports_overview_campaigns_people.py, backend/tests/test_reports_overview_wave5.py, backend/tests/test_reports_people_file.py,
  backend/tests/test_reports_routes.py, frontend/app/dashboard/analytics/CompareTab.test.tsx, frontend/app/dashboard/analytics/accountantMonth.test.ts,
  frontend/app/dashboard/analytics/askExamples.test.ts, frontend/app/dashboard/analytics/customersPresentation.test.ts, frontend/app/dashboard/analytics/newChatsGrowth.test.ts,
  frontend/app/dashboard/analytics/overviewCardOrder.test.ts, frontend/app/dashboard/analytics/overviewPresentation.test.ts, frontend/app/dashboard/analytics/reportsUi.test.tsx
<!-- generated:end -->

### WhatsApp forms
Also called: Forms, WhatsApp Flows, Meta Flows, form designs, form answers
Does: build a form that opens inside WhatsApp, choose when to send it and read the answers
Pages: frontend/app/dashboard/forms/
Menu: frontend/app/dashboard/catalog/CatalogueTabs.tsx
Routers: backend/app/routes/whatsapp_form_designs.py
Also runs from: backend/app/routes/webhook.py (answers coming back), backend/app/client_mcp/tools_read_setup.py
Core code: backend/app/services/whatsapp_forms.py, backend/app/services/whatsapp_form_reach.py,
  backend/app/services/whatsapp_live_forms.py
Watch out: works only when the Anril team switched WhatsApp Forms on for the client. The Orders tab called Form answers is a different thing.
  Traps: subsystem-notes.md "WhatsApp Forms"
<!-- generated:start -->
API: /api/v1/whatsapp-forms, /api/v1/whatsapp-forms/data
Tables: ad_creatives, catalog_items, intake_sessions, lead_consents, lead_notes, leads, message_templates, messages, tenants, whatsapp_flow_keys, whatsapp_form_bookings,
  whatsapp_form_designs, whatsapp_form_responses, whatsapp_form_sends, whatsapp_forms
Tests: backend/tests/test_whatsapp_forms.py, backend/tests/test_whatsapp_forms_phase2.py, backend/tests/test_whatsapp_forms_phase3.py, backend/tests/test_whatsapp_forms_phase4.py
<!-- generated:end -->

### Channels and Private Send
Also called: Channels, Connect channels, Instagram, Facebook Messenger, Telegram, Anril in WhatsApp, owner assistant, Private Send
Does: connect the places customers message from, the owner's own phone and sending from the client's own server
Pages: frontend/app/dashboard/channels/, frontend/app/dashboard/settings/connect-channels/,
  frontend/app/dashboard/settings/owner-whatsapp/, frontend/app/dashboard/developer/
Menu: frontend/components/settingsNavigation.ts, frontend/components/sidebar.tsx
Routers: backend/app/routes/app_settings.py, backend/app/routes/instagram.py, backend/app/routes/facebook.py,
  backend/app/routes/telegram.py, backend/app/routes/owner_whatsapp.py, backend/app/routes/private_send.py,
  backend/app/routes/private_send_keys.py
Also runs from: backend/app/queue/tasks.py (token health check and Private Send reconcile and owner alerts),
  backend/app/routes/webhook.py (owner messages go to app/owner_wa)
Timers: private-send-meta-reconcile, owner-whatsapp-alerts
Core code: backend/app/services/private_send.py, backend/app/services/social_media_messages.py, backend/app/owner_wa/
Watch out: /dashboard/channels only redirects to Settings. Private Send gets counts only, never names or phone numbers.
  Traps: subsystem-notes.md "Connectivity Hub / connect-channels" and "Private Send"
<!-- generated:start -->
API: /api/v1/private-send, /api/v1/settings, /webhook/facebook, /webhook/instagram, /webhook/telegram
Tables: app_settings, auto_message_rules, callers, lead_conversation_state, leads, message_templates, messages, phone_numbers, private_send_keys, private_send_meta_daily,
  private_send_usage, tenant_subscription_items, tenants
Tests: backend/tests/test_facebook.py, backend/tests/test_facebook_embedded_signup.py, backend/tests/test_instagram.py, backend/tests/test_operator_owner_whatsapp_mode.py,
  backend/tests/test_private_send.py, backend/tests/test_private_send_keys.py, backend/tests/test_social_media_messages.py, backend/tests/test_telegram.py,
  backend/tests/test_telegram_settings.py, frontend/app/dashboard/settings/connect-channels/channels.test.ts, frontend/app/dashboard/settings/connect-channels/disconnect.test.ts,
  frontend/app/dashboard/settings/connect-channels/metaSignupMode.test.ts, frontend/app/dashboard/settings/connect-channels/tiles.test.ts
<!-- generated:end -->

### Automations
Also called: Automations, Alerts and automations, evening summary, come-back offer, quiet time
Does: one list of everything that runs by itself, with on and off switches, owner alerts and the come-back offer
Pages: frontend/app/dashboard/automations/
Menu: frontend/components/settingsNavigation.ts
Routers: backend/app/routes/automations.py
Also runs from: backend/app/queue/tasks.py (evening summary 8 PM IST and hourly come-back offers)
Timers: comeback-offers, evening-summary, alert-sweeps
Core code: backend/app/services/automation_list.py, backend/app/services/comeback_offer.py,
  backend/app/services/evening_summary.py, backend/app/services/alert_catalog.py
Watch out: sends real WhatsApp messages; evening summary and come-back offer are off until switched on.
  automation_guards.py is the Settings Auto-Reply switches, not this page.
<!-- generated:start -->
API: /api/v1/automations
Tables: ad_insights_daily, app_settings, auto_message_events, auto_message_rules, bookings, broadcast_recipients, call_logs, comeback_offer_sends, customer_feedback, day_closings,
  deal_payments, deal_refunds, deals, leads, message_templates, messages, reengagement_steps, scheduled_template_sends, tenants
Tests: backend/tests/test_automation_list_reminders.py, backend/tests/test_automations_pauses.py, backend/tests/test_automations_routes.py, backend/tests/test_evening_summary_v2.py
<!-- generated:end -->

### Operator Console (clients and client view)
Also called: Admin console, Anril staff console, super admin, system admin, operator, fleet, Clients, client view, Master Prompt, AI Spend, Modules
Does: Anril staff create and manage client businesses, see one client's chats and setup, edit the shared master prompt and watch AI cost
Pages: frontend/app/operator/(console)/page.tsx, frontend/app/operator/(console)/layout.tsx, frontend/app/operator/(console)/clients/,
  frontend/app/operator/(console)/client/, frontend/app/operator/(console)/prompt-template/, frontend/app/operator/(console)/ai-spend/,
  frontend/app/operator/(console)/components/, frontend/app/operator/login/
Menu: frontend/app/operator/(console)/components/console-nav.ts
Routers: backend/app/routes/operator.py, backend/app/routes/operator_brain.py, backend/app/routes/operator_broadcasts.py,
  backend/app/routes/operator_leads.py, backend/app/routes/operator_modules.py, backend/app/routes/operator_sms.py
Also runs from: backend/app/admin_mcp/ [calls these route handlers directly]
Core code: backend/app/services/operator_modules.py, backend/app/services/operator_brain.py, backend/app/dependencies/system_admin.py
Watch out: not under /dashboard. Changing an operator handler signature can break an admin MCP tool.
  Traps: subsystem-notes.md "Operator console (separate from /dashboard)" and "AI Spend metering (operator console)"
<!-- generated:start -->
API: /api/v1/operator
Tables: app_audit_logs, app_settings, call_logs, callers, chat_handovers, conversations, feature_catalog, follow_up_jobs, incidents, knowledge_chunks, knowledge_documents,
  knowledge_versions, lead_notes, leads, message_templates, messages, otp_requests, phone_numbers, plans, platform_defaults, provider_model_rates, sms_messages,
  subscription_requests, system_admins, telecalling_upload_batches, tenant_roles, tenant_subscription_items, tenant_subscriptions, tenant_usage_counters, tenant_users, tenants
Tests: backend/tests/test_operator_alerts.py, backend/tests/test_operator_attention.py, backend/tests/test_operator_brain.py, backend/tests/test_operator_broadcasts.py,
  backend/tests/test_operator_bulk_calls.py, backend/tests/test_operator_clear_data.py, backend/tests/test_operator_client_config.py,
  backend/tests/test_operator_client_entitlements.py, backend/tests/test_operator_client_health.py, backend/tests/test_operator_client_overview.py,
  backend/tests/test_operator_client_roles.py, backend/tests/test_operator_client_team.py, backend/tests/test_operator_client_token_usage.py,
  backend/tests/test_operator_delete_client.py, backend/tests/test_operator_fleet_token_usage.py, backend/tests/test_operator_leads.py, backend/tests/test_operator_list_clients.py,
  backend/tests/test_operator_master_prompt.py, backend/tests/test_operator_mcp_clients.py, backend/tests/test_operator_me.py, backend/tests/test_operator_modules.py,
  backend/tests/test_operator_owner_whatsapp_mode.py, backend/tests/test_operator_provider_rates.py, backend/tests/test_operator_queue_scheduler.py,
  backend/tests/test_operator_sms.py, backend/tests/test_operator_subscription_requests.py, backend/tests/test_operator_what_aira_saw.py,
  frontend/app/operator/(console)/client/[id]/PolicyModelsTable.test.tsx, frontend/app/operator/(console)/client/[id]/components/report.test.ts,
  frontend/app/operator/(console)/client/[id]/nav.test.ts, frontend/app/operator/(console)/client/[id]/views/config/setup.test.ts
<!-- generated:end -->

### Operator attention, requests and audit log
Also called: Needs attention, alerts bell, Password help, setup help, Audit Log, report a bug, wrong reply
Does: one staff list of everything waiting on an admin, plus password and setup requests, bug report buttons and the log of operator actions
Pages: frontend/app/operator/(console)/attention/, frontend/app/operator/(console)/password-help/, frontend/app/operator/(console)/audit-log/
Menu: frontend/app/operator/(console)/components/console-nav.ts
Routers: backend/app/routes/feedback.py (in-app feedback from owners),
  backend/app/routes/operator_attention.py, backend/app/routes/operator_bugs.py, backend/app/routes/password_help.py,
  backend/app/routes/setup_help.py, backend/app/routes/operator.py
Timers: password-help-prune
Core code: backend/app/services/operator_attention.py, backend/app/services/audit_log.py
Watch out: bugs are only filed here. They are read in the Developer console.
<!-- generated:start -->
API: /api/v1/feedback, /api/v1/operator, /api/v1/password-help, /api/v1/setup-help
Tables: app_audit_logs, app_settings, call_logs, callers, chat_handovers, conversations, feature_catalog, follow_up_jobs, incidents, knowledge_chunks, knowledge_documents,
  lead_notes, leads, message_templates, messages, otp_requests, phone_numbers, plans, platform_defaults, provider_model_rates, subscription_requests, system_admins,
  telecalling_upload_batches, tenant_feedback, tenant_roles, tenant_subscription_items, tenant_subscriptions, tenant_usage_counters, tenant_users, tenants
Tests: backend/tests/test_audit_log_retry.py, backend/tests/test_feedback_routes.py, backend/tests/test_operator_alerts.py, backend/tests/test_operator_attention.py,
  backend/tests/test_operator_bulk_calls.py, backend/tests/test_operator_clear_data.py, backend/tests/test_operator_client_config.py,
  backend/tests/test_operator_client_entitlements.py, backend/tests/test_operator_client_health.py, backend/tests/test_operator_client_overview.py,
  backend/tests/test_operator_client_roles.py, backend/tests/test_operator_client_team.py, backend/tests/test_operator_client_token_usage.py,
  backend/tests/test_operator_delete_client.py, backend/tests/test_operator_fleet_token_usage.py, backend/tests/test_operator_list_clients.py,
  backend/tests/test_operator_master_prompt.py, backend/tests/test_operator_me.py, backend/tests/test_operator_owner_whatsapp_mode.py,
  backend/tests/test_operator_provider_rates.py, backend/tests/test_operator_queue_scheduler.py, backend/tests/test_operator_subscription_requests.py,
  backend/tests/test_setup_help.py
<!-- generated:end -->

### Developer console
Also called: /developer, Server health, Logs, Schedulers, Bugs, bug list, scheduled jobs, timers
Does: Anril developers see server health, stored failures, scheduled jobs and the bug list
Pages: frontend/app/developer/
Menu: frontend/app/developer/nav.ts
Routers: backend/app/routes/developer.py, backend/app/routes/operator_bugs.py, backend/app/routes/client_errors.py
Also runs from: backend/app/queue/tasks.py [bug-scan timer], backend/app/queue/safety.py [files a bug when a job fails]
Timers: bug-scan, rescue-stalled, queue-cleanup, scheduler-runs-prune
Core code: backend/app/services/scheduler_console.py, backend/app/services/developer_logs.py, backend/app/services/bug_reports.py,
  backend/app/services/backend_health.py
Watch out: its own login: a system admin is not a developer. frontend/app/dashboard/developer/ is the client's API page, not this.
  Traps: subsystem-notes.md "Developer console"
<!-- generated:start -->
API: /api/v1/client-errors, /api/v1/operator
Tables: bug_reports, client_error_reports, incidents, messages, otp_status_events, razorpay_webhook_events, scheduler_runs, sms_delivery_events, tenants
Tests: backend/tests/test_backend_health.py, backend/tests/test_bug_reports.py, backend/tests/test_developer_access.py, backend/tests/test_developer_logs.py,
  frontend/app/developer/(console)/bugs/bugs.test.ts, frontend/app/developer/(console)/health/health.test.ts, frontend/app/developer/(console)/schedulers/labels.test.ts,
  frontend/app/developer/nav.test.ts
<!-- generated:end -->

### Home, notifications and search
Also called: Today, Dashboard, Edit Today, home boxes, bell, alerts, push notifications, to-do, todos, calendar panel, global search
Does: the first screen with today's numbers, the notification bell and phone push, personal to-dos and the top-bar search
Pages: frontend/app/dashboard/page.tsx, frontend/app/dashboard/DashboardClient.tsx, frontend/app/dashboard/home/,
  frontend/components/dashboard/, frontend/components/search/, frontend/components/bell/, frontend/components/NotificationBell.tsx,
  frontend/components/CalendarPanel.tsx, frontend/app/dashboard/settings/notifications/
Menu: frontend/components/nav/phoneTabs.ts [tab key today]
Routers: backend/app/routes/home.py, backend/app/routes/notifications.py, backend/app/routes/push.py, backend/app/routes/todos.py,
  backend/app/routes/global_search.py
Also runs from: backend/app/queue/tasks.py [alert-sweeps and callback-notifications timers]
Core code: backend/app/services/home_today.py, backend/app/services/notify.py, backend/app/services/web_push.py,
  backend/app/services/global_search.py
Watch out: notification settings block only the phone push, the in-app bell row is always written. Traps: subsystem-notes.md "Web Push"
<!-- generated:start -->
API: /api/v1/home, /api/v1/notifications, /api/v1/push, /api/v1/search, /api/v1/todos
Tables: app_notifications, bookings, callers, cash_expenses, catalog_items, chat_handovers, customer_feedback, deals, employee_todos, follow_up_jobs, home_layouts, leads, messages,
  push_subscriptions, tenant_users, tenants
Tests: backend/tests/test_global_search.py, backend/tests/test_home_today.py, backend/tests/test_notify_service.py, backend/tests/test_push_routes.py,
  frontend/app/dashboard/home/MoneyLine.test.tsx, frontend/app/dashboard/home/growthLabel.test.ts, frontend/app/dashboard/home/homeCharts.test.ts,
  frontend/app/dashboard/home/homeReady.test.ts, frontend/app/dashboard/home/quickActions.test.ts, frontend/app/dashboard/home/todayLayout.test.ts,
  frontend/components/bell/alertGroups.test.ts, frontend/components/bell/alertKinds.test.ts, frontend/components/dashboard/TrendBadge.test.ts,
  frontend/components/search/searchLogic.test.ts
<!-- generated:end -->

### Onboarding, first setup and business details
Also called: onboarding, First setup, setup wizard, starters, AI interview, Business details and bills, GSTIN, My business,
  payments and advance, sales target, WhatsApp disconnected banner, Let the Anril team do it
Does: create a new business, walk through the first setup steps, save bill details and warn when the WhatsApp number drops
Pages: frontend/app/dashboard/onboarding/, frontend/components/first-setup/, frontend/components/business-details/,
  frontend/app/dashboard/settings/business/, frontend/app/dashboard/settings/target/, frontend/components/WhatsAppDisconnectedBanner.tsx
Menu: frontend/components/settingsNavigation.ts
Routers: backend/app/routes/onboarding.py, backend/app/routes/first_setup.py, backend/app/routes/business_details.py,
  backend/app/routes/my_business.py, backend/app/routes/connection_status.py, backend/app/routes/setup_help.py
Also runs from: backend/app/client_mcp/tools_read_ai.py [reads business details]
Core code: backend/app/services/business_details.py, backend/app/services/business_profile.py, backend/app/services/setup_help.py
Watch out: frontend/app/dashboard/layout.tsx sends a user with no business to onboarding and a system admin to the Operator Console.
<!-- generated:start -->
API: /api/v1/business-details, /api/v1/connection-status, /api/v1/first-setup, /api/v1/my-business, /api/v1/onboarding, /api/v1/operator, /api/v1/setup-help
Tables: app_settings, callers, leads, phone_numbers, system_admins, tenant_users, tenants, vertical_starters
Tests: backend/tests/test_business_profile.py, backend/tests/test_first_setup.py, backend/tests/test_onboarding_interview.py, backend/tests/test_onboarding_owner_only.py,
  backend/tests/test_onboarding_starters.py, backend/tests/test_setup_help.py, frontend/app/dashboard/settings/target/targetLogic.test.ts,
  frontend/components/business-details/FinishBusinessDetailsCard.test.tsx, frontend/components/business-details/billNumbers.test.ts,
  frontend/components/business-details/taxSplit.test.ts, frontend/components/business-details/validate.test.ts, frontend/components/first-setup/helpers.test.ts
<!-- generated:end -->

### Subscriptions and plans
Also called: Plans & subscription, Choose your plan, cart, add-on, top-up, Subscription requests, pricing catalog, packages, entitlements, enabled_features
Does: a client builds a cart and requests it, Anril staff price the catalog and approve, and approval switches features on
Pages: frontend/app/dashboard/subscription/, frontend/app/dashboard/subscriptions/,
  frontend/app/operator/(console)/subscription/, frontend/app/operator/(console)/subscription-requests/
Menu: frontend/components/settingsNavigation.ts, frontend/app/operator/(console)/components/console-nav.ts
Routers: backend/app/routes/subscriptions.py, backend/app/routes/operator.py
Also runs from: backend/app/admin_mcp/tools_fleet.py
Core code: backend/app/services/subscription_requests.py, backend/app/services/entitlements.py
Watch out: frontend/app/dashboard/ClientLayout.tsx locks the whole dashboard on the status from /subscriptions/me.
  Traps: subsystem-notes.md "Operator Console — Itemized Subscriptions" and "Subscription billing addendum"
<!-- generated:start -->
API: /api/v1/operator, /api/v1/subscriptions
Tables: app_audit_logs, app_settings, call_logs, callers, chat_handovers, conversations, feature_catalog, follow_up_jobs, incidents, knowledge_chunks, knowledge_documents,
  lead_notes, leads, message_templates, messages, otp_requests, phone_numbers, plans, platform_defaults, provider_model_rates, subscription_requests, system_admins,
  telecalling_upload_batches, tenant_roles, tenant_subscription_items, tenant_subscriptions, tenant_usage_counters, tenant_users, tenants
Tests: backend/tests/test_operator_alerts.py, backend/tests/test_operator_bulk_calls.py, backend/tests/test_operator_clear_data.py, backend/tests/test_operator_client_config.py,
  backend/tests/test_operator_client_entitlements.py, backend/tests/test_operator_client_health.py, backend/tests/test_operator_client_overview.py,
  backend/tests/test_operator_client_roles.py, backend/tests/test_operator_client_team.py, backend/tests/test_operator_client_token_usage.py,
  backend/tests/test_operator_delete_client.py, backend/tests/test_operator_fleet_token_usage.py, backend/tests/test_operator_list_clients.py,
  backend/tests/test_operator_master_prompt.py, backend/tests/test_operator_me.py, backend/tests/test_operator_owner_whatsapp_mode.py,
  backend/tests/test_operator_provider_rates.py, backend/tests/test_operator_queue_scheduler.py, backend/tests/test_operator_subscription_requests.py,
  backend/tests/test_resolve_entitlements.py, backend/tests/test_subscription_requests.py, backend/tests/test_subscriptions_routes.py
<!-- generated:end -->

### Anril AI for Claude (owner's connector)
Also called: Anril AI, client MCP, /client/mcp, Claude connector, consent screen, daily sending cap, settings claude, connector icon
Does: a business owner connects their own Claude app to their own account to read data and send messages
Pages: frontend/app/dashboard/settings/claude/, frontend/app/operator/oauth/, frontend/components/claude-consent-views.tsx
Menu: frontend/components/settingsNavigation.ts [feature key claude]
Routers: backend/app/routes/claude_connector.py, backend/app/routes/operator_mcp.py, backend/app/routes/brand_icon.py
Also runs from: backend/app/client_mcp/, backend/app/main.py [gateway mounted when MCP_CLIENT_ENABLED is on]
Core code: backend/app/client_mcp/server.py, backend/app/client_mcp/wrapper.py, backend/app/services/client_claude.py
Watch out: owner only and can send real messages. The consent page under /operator/oauth/ serves both connectors.
<!-- generated:start -->
API: /api/v1/claude, /api/v1/operator
Tables: app_audit_logs, app_settings, claude_send_days, tenant_users, tenants
Tests: backend/tests/test_operator_mcp_clients.py
<!-- generated:end -->

### Anril Admin connector (staff MCP)
Also called: admin MCP, Claude Access, MCP page, anril admin, /mcp, MCP_ENABLED
Does: a read-only Claude connector over the Operator Console, and the page where staff allow or switch off connectors
Pages: frontend/app/operator/(console)/mcp/, frontend/app/operator/(console)/claude-access/, frontend/app/operator/oauth/
Menu: frontend/app/operator/(console)/components/console-nav.ts
Routers: backend/app/routes/operator_mcp.py, backend/app/routes/brand_icon.py
Also runs from: backend/app/admin_mcp/, backend/app/main.py [gateway mounted when MCP_ENABLED is on]
Core code: backend/app/admin_mcp/server.py, backend/app/admin_mcp/wrapper.py, backend/app/services/mcp_connections.py
Watch out: a tool that writes while reading is refused by the read-only guard. claude-access only redirects to mcp.
  Traps: subsystem-notes.md "Claude Access: the read-only admin MCP"
<!-- generated:start -->
API: /api/v1/operator
Tables: app_audit_logs, app_settings, claude_send_days, tenants
Tests: backend/tests/test_operator_mcp_clients.py
<!-- generated:end -->

### Sign-in and accounts
Also called: login, Forgot password, password help, change password, reset password, passkey, Your account, session
Does: client users sign in with password or passkey, change passwords and ask the Anril team for help if locked out
Pages: frontend/app/(auth)/, frontend/app/auth/callback/, frontend/app/dashboard/settings/your-account/,
  frontend/app/dashboard/profile/PasskeySettings.tsx, frontend/components/auth/
Routers: backend/app/routes/password_help.py, backend/app/routes/first_setup.py
Also runs from: backend/app/queue/tasks.py [password-help-prune timer]
Core code: frontend/middleware.ts, backend/app/dependencies/auth.py, backend/app/services/password_help.py,
  backend/app/services/password_change.py
Watch out: forgot password sends a request to Anril staff, not a reset email. Operator and Developer logins use separate cookies.
  Traps: subsystem-notes.md "Auth login"
<!-- generated:start -->
API: /api/v1/first-setup, /api/v1/password-help
Tables: app_settings, leads, password_help_requests
Tests: backend/tests/test_first_setup.py, backend/tests/test_password_change.py, backend/tests/test_password_help.py
<!-- generated:end -->

### Public website and legal pages
Also called: marketing site, landing page, /new, pricing, product, industries, about, blog, website audit, demo form, site assistant,
  contact, privacy policy, terms, data deletion, offline, PWA
Does: the public Anril website with demo and audit forms, legal pages and the installed-app offline screen
Pages: frontend/app/new/, frontend/app/page.tsx, frontend/app/components/landing/, frontend/app/contact/, frontend/app/privacy-policy/,
  frontend/app/terms-and-conditions/, frontend/app/data-deletion/, frontend/app/offline/, frontend/app/manifest.webmanifest/,
  frontend/components/site/, frontend/components/legal/
Routers: backend/app/routes/auto_messages.py, backend/app/routes/companion_public.py
Also runs from: backend/app/companion/site_visitor.py [website assistant limits]
Core code: frontend/next.config.mjs, frontend/public/sw.js
Watch out: frontend/app/page.tsx is no longer reached because / rewrites to /new. The demo form posts into a live auto-message inbound link.
  Traps: subsystem-notes.md "Marketing site" and "PWA support"
<!-- generated:start -->
API: /api/v1/auto-messages, /api/v1/companion
Tables: app_audit_logs, app_settings, auto_message_events, auto_message_rules, auto_message_sends, message_templates
Tests: backend/tests/test_auto_messages.py, backend/tests/test_auto_messages_v2.py, frontend/components/site/articles.test.ts, frontend/components/site/audit-request.test.ts,
  frontend/components/site/google-ads.test.ts, frontend/components/site/site-assistant.test.ts
<!-- generated:end -->

### Profile, notes and More menu
Also called: My Profile, Overview, telecaller profile, My stats, Notes, All Notes board, More, phone menu
Does: a telecaller's own stats page, notes on leads and the phone's list of every page
Pages: frontend/app/dashboard/profile/, frontend/app/dashboard/notes/, frontend/app/dashboard/more/
Menu: frontend/components/ProfileMenu.tsx, frontend/components/MobileDashboardNav.tsx, frontend/components/nav/phoneTabs.ts
Routers: backend/app/routes/callers.py, backend/app/routes/lead_notes.py
Watch out: /dashboard/notes only redirects to call-reviews, which renders NotesGate from the notes folder.
  Owners get Call Review there and telecallers get notes.
<!-- generated:start -->
API: /api/v1/callers, /api/v1/lead-notes
Tables: call_logs, caller_status_logs, callers, follow_up_jobs, lead_notes, leads, tenant_users
Tests: backend/tests/test_callers_call_logs_sim_gate.py, backend/tests/test_callers_my_stats.py
<!-- generated:end -->
