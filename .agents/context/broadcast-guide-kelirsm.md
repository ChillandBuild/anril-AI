# Broadcast writing guide: kelirsm (Kelir)

Status: THIN GUIDE. 9 broadcasts have results, and 8 of them use the same template text.
Built 2026-12-05 from the Anril MCP connector for "kelirsm" (read-only, nothing was sent).
Copy comparisons are impossible. The findings compare audience, batch size and send time only.

## 1. Data basis

- Broadcasts listed 2026-10-01 to 2026-12-05: 11. All were sent between 2026-11-20 and 2026-11-27.
- 2 of the 11 failed completely (0 sent). 9 have results. One of those (kelir_launch_reminder) has 1 sent, so it is ignored in rankings.
- Templates used: kelir_host_registration_invitation (10 broadcasts) and kelir_launch_reminder (1).
- Template report (last 366 days) confirms the same 2 templates. It shows 437 "sent". The broadcast list shows 313 sent. The gap of 124 is messages later marked failed. Use the broadcast list.
- Metric used: READ RATE = read / delivered. Reason: "replied" is 0 on every broadcast, so reply rate cannot rank anything.
- Second metric: hot-lead rate = hot leads / delivered. Third: send rate = sent / recipients.
- Totals (9 broadcasts with sends): 445 recipients, 314 sent, 308 delivered, 277 read (89.9%), 25 hot (8.1%), 3 opted out.
- Templates in the account: 11. All APPROVED. None rejected. Only 2 were ever broadcast.
- Could not read: why messages failed, reply counts, per-button clicks, any run before 2026-11-20.

## 2. What worked

Ranked by read rate, 8 broadcasts (reminder excluded). Top 4 vs bottom 4.

| Sent (IST) | Source | Recipients | Read rate | Hot rate | Failed |
|---|---|---|---|---|---|
| 11-24 12:59 | website form | 37 | 100% | 7.1% | 24% |
| 11-23 14:47 | ad click | 19 | 100% | 6.2% | 16% |
| 11-24 14:44 | website form | 26 | 94.1% | 11.8% | 27% |
| 11-24 13:24 | website form | 46 | 91.4% | 5.7% | 17% |
| 11-27 14:51 | website form | 197 | 88.8% | 11.2% | 36% |
| 11-27 10:37 | website form | 34 | 88.0% | 4.0% | 21% |
| 11-23 10:09 | ad click | 74 | 86.0% | 5.3% | 23% |
| 11-27 10:44 | offline event | 6 | 50.0% | 0% | 33% |

Patterns (all weak, small numbers):
1. Small batches read better. Batches of 46 or fewer: 114 read of 121 delivered (94.2%). Batches of 74 or more: 160 of 182 (87.9%).
2. Early afternoon beat morning. Sends from 12:59 to 14:51: 203 of 221 (91.9%). Sends at 10:09 to 10:44: 73 of 86 (84.9%). Source differs too, so this is a hint.
3. Website-form leads were best. 209 of 230 read (90.9%), hot rate 9.1%. Ad-click leads read 89.0%, hot rate 5.5%.
4. A short, stage-aware message gets opened. Example: "You've successfully completed Step 1 of your earning journey!" Overall read rate 89.9%.
5. Every send had the same image header and one button ("Join Kelir"), so their effect is not separable.

## 3. What failed

1. No sender number. The two 11-20 sends (12:28 and 12:57) had number_used empty. 74 of 74 failed each time, 0 sent. A 74-person ad-click send on 11-23 (probably the same list, not confirmed) used number +91 95009 98088 and 57 got through.
2. Delivery failures on live sends: 124 of 445 recipients (27.9%) failed. The biggest batch (197) failed worst at 36%. The reason is not visible in Anril.
3. Offline-event list: 6 people got the invitation (4 sent, 2 failed, 2 read, 0 hot). The reminder to 6 reached 1. Too small to trust, but low yield.
4. Opt-outs: 3, all on 11-24 website-form sends (2, then 1, of 109 recipients). I cannot tell if those people had also received an earlier send.
5. Zero replies on every broadcast. The template asks the reader to tap a button, not to reply, so replies are not a goal here.

## 4. Rules for writing kelirsm broadcasts

1. Check that a sending number is set before any send. If the preview shows no number, stop.
2. Send in batches of about 20 to 50 people, not one big batch. Large batches read worse and failed more.
3. Prefer 12:30 to 15:00 IST. Avoid 10:00 to 11:00 (weak signal, re-test).
4. Open with "Hi {{1}}! 👋" and one line of good news tied to the person's stage ("You completed Step 1").
5. One goal, one button. The button is a verb phrase for the next step (example: "Join Kelir"). Name the same step once in the body.
6. Keep it to about 80 words, 3 to 4 emoji, in English, signed "Team Kelir". Add the image header that was used on every send so far.
7. Do not ask for a reply. Judge a send by read rate and hot leads, because replies are not counted.
8. MARKETING for invites and reminders. UTILITY only for status updates (verified, pending, rejected). Never put a promo in a UTILITY text.
9. Send only to leads with an opt-in source. Treat "offline_event" lists as low yield and call them instead.
10. Do not send the same template twice to the same person within 3 days. Do not use time words ("launching soon", "now live") without checking the launch state.

## 5. Example templates rewritten by the rules (DRAFTS, not submitted to Meta)

### Draft A: registration follow-up (marketing)

Header: the same image as kelir_host_registration_invitation.
Body:
Hi {{1}}! 👋

You are one step away from your first earnings on Kelir. 💙

Finish your host registration in 2 minutes and start connecting through chat, voice and video.

Team Kelir
Button: Finish registration
Category: MARKETING. Language: en. Send to batches of 20 to 50, around 13:00 IST.

### Draft B: host is verified and Kelir is live (marketing)

Body:
Hi {{1}}! 🎉

Kelir is live and your verified host profile is ready.

Open the Kelir Host app, go online and start earning from chats and calls.

Team Kelir
Button: Open Kelir Host
Category: MARKETING. Language: en.
Note: the approved Tanglish version (host_launch_live) has no results yet. Test it on one small batch against this English draft.
