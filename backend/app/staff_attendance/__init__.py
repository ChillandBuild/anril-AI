"""Staff Attendance: check-in, leave and salary for ALL of a client's staff, on WhatsApp. A feature the Anril team switches
on per client (services/staff_attendance.py). NOT the telecallers' attendance (Team > Attendance, caller_attendance).

The client's staff write to the client's own spare WhatsApp number, which is attendance only. The owner, HR and branch
managers use the Staff Attendance page in Anril or the same WhatsApp number.

  pg.py, db.py     the connection to our "attendance" schema, and every query
  clock.py         India time; numbers as text
  access.py        who may do what (Owner / HR / Branch manager)
  wa.py, i18n.py   messages to WhatsApp; staff text in English and Tamil
  bot.py           one WhatsApp message in: staff menu (flows, requests, leave ...) or employer menu (employer.py)
  checkin.py       the camera check-in page's answers; surprise.py: "are you in the office?"
  days.py          the one place that decides each person's status for each day
  jobs.py          what runs every minute: reminders, summaries, surprise checks, selfies to Google Drive

All of it is blocking code: call it from plain `def` routes, queue tasks via asyncio.to_thread."""
