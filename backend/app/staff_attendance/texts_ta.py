"""Every text a staff member reads, in Tamil (i18n.py picks the language). {name} is filled in. A key missing here is shown in English.
Names, leave types, offices, times, dates and the English words people say at work (check-in, permission, shift) stay as they are."""
# ruff: noqa: E501
from app.staff_attendance.clock import num

TEXTS: dict = {
    "btn.in": "Check-in",
    "btn.out": "Check-out",
    "btn.leave": "லீவு",
    "btn.menu": "மெனு",
    "btn.day": "இன்றைய விவரம்",
    "btn.inAgain": "மீண்டும் Check-in",
    "btn.agree": "சம்மதம்",
    "btn.lang": "மொழி / Language",
    "btn.brk": "இடைவேளை",
    "btn.bkend": "இடைவேளை முடிவு",
    # hello: below
    "greet.done": "{hello} {name}! இன்றைக்கு check-out ஆகிவிட்டீர்கள்.",
    "greet.ask": "{hello} {name}! என்ன செய்ய வேண்டும்?",
    "paused": "{company} attendance இப்போது நிறுத்தி வைக்கப்பட்டுள்ளது. உங்கள் மேனேஜரிடம் சொல்லுங்கள்.",

    # 2026-12-10 (audit BOT-05 / BOT-15): new, needs the manager's review like the rest
    "notStaff": "இந்த WhatsApp எண் {company} ஊழியர்களின் attendance-க்கு மட்டும். நீங்கள் இங்கே வேலை செய்தால், உங்கள் எண்ணைச் சேர்க்க admin-இடம் சொல்லுங்கள்.",
    "media.hi": "இங்கே type செய்த வார்த்தைகளையும் button-களையும் மட்டுமே படிக்க முடியும். மெனுவுக்கு *Hi* என்று அனுப்புங்கள்.",
    "lang.set": "சரி, இனி செய்திகள் தமிழில் வரும்.",
    # consent: below
    "consent.first": "முதல் check-in-க்கு முன், இதைப் படித்து சம்மதம் தெரிவியுங்கள்.",
    "consent.thanks": "நன்றி! எல்லாம் தயார்.",
    "leave.menu": "லீவு பற்றி என்ன வேண்டும்?",
    "leave.apply": "லீவு கேட்க",
    "leave.balance": "மீதி லீவு",
    "leave.status": "லீவு நிலை",
    # leave.link: below
    "leave.linkBtn": "📝 லீவு கேட்க",
    "menu.body": "மெனு\nஎன்ன பார்க்க வேண்டும்?",
    "menu.button": "மெனு திற",
    "menu.att": "என் வருகை",
    "menu.att.d": "இந்த மாதம், உங்கள் dashboard link",
    "menu.day": "இன்றைய விவரம்",
    "menu.day.d": "இன்றைய check-in, check-out, வேலை நேரம்",
    "menu.perm": "Permission (1-2 மணி)",
    "menu.perm.d": "ஓரிரு மணி நேரம் வெளியே போக, எ.கா. 3 PM – 4 PM",
    "menu.fix": "நேரம் திருத்த",
    "menu.fix.d": "Check-in / check-out மறந்துவிட்டீர்களா? நேரத்தைத் திருத்தக் கேளுங்கள்",
    "menu.sal": "சம்பள விவரம்",
    "menu.sal.d": "உங்கள் வருகையின்படி உங்கள் சம்பளம்",
    "menu.req": "வேறு கோரிக்கை",
    "menu.req.d": "மேனேஜரிடம் வேறு ஏதாவது, உங்கள் வார்த்தைகளில்",
    "menu.rqs": "என் கோரிக்கைகள்",
    "menu.rqs.d": "Permission, திருத்தம், மற்றவை: காத்திருப்பவை / முடிவானவை",
    "menu.lang": "மொழி / Language",
    "cancel.ask": "காத்திருக்கும் கோரிக்கையை ரத்து செய்யவா?",
    # cancel.req: below
    "cancel.pick": "தேர்வு செய்யுங்கள்",
    "cancel.leave": "ரத்து {day}",
    "qr.bad": "❌ இந்த office code பழையது, அல்லது உங்கள் office-உடையது அல்ல. Office screen-ல் உள்ள QR-ஐ மீண்டும் scan செய்யுங்கள் (30 விநாடிக்கு ஒருமுறை மாறும்).",
    "already.in": "நீங்கள் ஏற்கனவே {time}-க்கு check-in செய்துவிட்டீர்கள்.",
    "already.out": "நீங்கள் ஏற்கனவே {time}-க்கு check-out செய்துவிட்டீர்கள்.",
    # checkLink: below
    "checkBtn.in": "✅ இப்போ Check-in",
    "checkBtn.out": "🏁 இப்போ Check-out",
    # remind.out: below
    # brk.started: below
    "brk.already": "{time} முதல் நீங்கள் இடைவேளையில் இருக்கிறீர்கள்.",
    # brk.ended: below
    "brk.notIn": "முதலில் check-in செய்யுங்கள். Check-in ஆன பிறகுதான் இடைவேளை தொடங்க முடியும்.",
    "brk.none": "நீங்கள் இடைவேளையில் இல்லை.",
    "brk.off": "உங்கள் shift-ல் இடைவேளை பதிவு இல்லை. நீண்ட இடைவேளைக்கு check-out செய்து மீண்டும் check-in செய்யுங்கள்.",
    "myday.onBreak": "☕ {time} முதல் இடைவேளையில்",
    # myday.break: below
    "menu.wk": "என் வாரம் & விடுமுறை",
    "menu.wk.d": "இந்த வார shift-கள், வார விடுமுறை, வரவிருக்கும் விடுமுறைகள்",
    "wk.head": "🗓 *என் shift-கள் · {from} – {to}*",
    "wk.off": "வார விடுமுறை",
    "wk.hol": "விடுமுறை: {name}",
    "wk.leave": "லீவு ({type})",
    "wk.today": "(இன்று)",
    # status: below
    # days: below
    "myday.head": "📅 *இன்றைய விவரம் · {day}*",
    "myday.notIn": "இன்னும் check-in செய்யவில்லை.",
    # myday.worked: below
    # myday.status: below
    "myday.review": "🟠 மேனேஜர் சரிபார்க்க அனுப்பப்பட்டது.",
    "ms.present": "வருகை",
    "ms.late": "தாமதம்",
    "ms.field": "வெளிப்பணி",
    "ms.offwork": "விடுமுறை நாளில் வேலை",
    "ms.early": "முன்னதாகச் சென்றது",
    "ms.outside": "அலுவலகத்துக்கு வெளியே",
    "ms.rejected": "ஏற்கப்படவில்லை",
    "mf.noLoc": "இருப்பிடம் கிடைக்கவில்லை",
    "mf.weak": "இருப்பிடம் துல்லியமில்லை (±{m} m)",
    "mf.noOffice": "அலுவலக இருப்பிடம் சேமிக்கப்படவில்லை",
    "mf.far": "{office}-இலிருந்து {d}",
    "mf.unclear": "இருப்பிடம் உறுதியில்லை: {office}-இலிருந்து {d}, GPS ±{m} m",
    "mf.wifi": "அலுவலக WiFi-ல் இல்லை",
    "mf.sameGps": "{day} அன்று இருந்த அதே GPS இடம்",
    "mf.qr": "அலுவலக QR ஸ்கேன் செய்யவில்லை",
    "mf.photo": "புகைப்படத்தைப் படிக்க முடியவில்லை",
    "mf.photoLost": "புகைப்படத்தைச் சேமிக்க முடியவில்லை",
    "mf.lateOut": "கடைசி நேரம் கடந்து check-out",
    "mf.outNoIn": "check-in இல்லாமல் check-out",
    "mf.forgot": "check-out செய்ய மறந்தது",
    "mf.fix": "திருத்தம்: {by} approve செய்தார்",
    "mf.perm": "அனுமதி {time}: {by} approve செய்தார்",
    "att.head": "📊 *என் வருகை · {month}* ({up_to} வரை)",
    "att.none": "இந்த மாதம் இன்னும் எதுவும் இல்லை.",
    "att.ontime": "✅ சரியான நேரம்",
    "att.leave": "📝 லீவு",
    "att.absent": "❌ வரவில்லை",
    "att.offwork": "💼 விடுமுறை நாளில் வேலை",
    "att.off": "🏖 வார விடுமுறை / விடுமுறை",
    "att.worked": "⏱ வேலை நேரம்: {h}",
    "att.last": "*கடைசி நாட்கள்*",
    "hol.head": "🎉 *விடுமுறை பட்டியல்*",
    "hol.none": "வரவிருக்கும் விடுமுறை எதுவும் இல்லை. உங்கள் நிறுவனம் இன்னும் சேர்க்கவில்லை.",
    "sal.head": "💰 *சம்பள விவரம்*",
    "sal.notSet": "உங்கள் சம்பளம் இன்னும் attendance system-ல் சேர்க்கப்படவில்லை. HR-இடம் கேளுங்கள்.",
    "sal.off": "உங்கள் நிறுவனத்தில் சம்பள விவரம் WhatsApp-ல் காட்டப்படுவதில்லை. HR-இடம் கேளுங்கள்.",
    "sal.upTo": " ({day} வரை)",
    "sal.days": "சம்பள நாட்கள்: {paid} · சம்பளம் இல்லாத நாட்கள்: {not_paid}",
    "sal.extra": "கூடுதல் சம்பளம் (விடுமுறை நாள் வேலை): {amt}",
    "sal.soFar": "இதுவரை (தோராயமாக)",
    "sal.total": "சம்பளம் (இறுதி)",
    "sal.notFinal": "*{month}*: இன்னும் இறுதி செய்யப்படவில்லை. HR இறுதி செய்ததும் இங்கே தெரியும்.",
    "sal.note": "_உங்கள் வருகையிலிருந்து கணக்கிடப்பட்டது. இறுதித் தொகையை HR சொல்வார்கள்._",
    "fl.cancel": "ரத்து",
    "fl.today": "இன்று",
    "fl.tomorrow": "நாளை",
    "fl.yesterday": "நேற்று",
    "fl.another": "வேறு நாள்",
    "fl.btn.in": "Check-in நேரம்",
    "fl.btn.out": "Check-out நேரம்",
    "fl.btn.both": "இரண்டும்",
    "fl.timeHelp": "*3 pm - 4 pm* அல்லது *15:00 - 16:30* மாதிரி type செய்யுங்கள்.",
    "fl.perm.start": "⏱ *Permission* (அதிகபட்சம் {max})\nஎந்த நாள்?",
    "fl.fix.start": "✏️ *நேரம் திருத்த* (check-in / check-out மறந்துவிட்டீர்களா)\nஎந்த நாள்?",
    "fl.other.start": "📝 *வேறு கோரிக்கை*\nமேனேஜருக்கான உங்கள் கோரிக்கையை ஒரே message-ல் type செய்யுங்கள்.\nஎ.கா. \"Salary advance வேண்டும்\" அல்லது \"என் shift-ஐ 10 AM-க்கு மாற்றுங்கள்\".\n\nநிறுத்த *cancel* என்று type செய்யுங்கள்.",
    "fl.noIn": "{day} அன்று check-in இல்லை.",
    # fl.has: below
    "fl.perm.range": "Permission இன்றைக்கோ அடுத்த 30 நாட்களுக்குள்ளோ தான் கேட்க முடியும். வேறு தேதி type செய்யுங்கள், எ.கா. 28 Nov.",
    "fl.perm.time": "{day}: எத்தனை மணியிலிருந்து எத்தனை மணி வரை?\n{help}",
    "fl.fix.range": "திருத்தம் இன்றைக்கோ கடந்த 7 நாட்களுக்குள்ளோ தான் கேட்க முடியும். வேறு தேதி type செய்யுங்கள், எ.கா. 28 Nov.",
    "fl.fix.what": "{marks}\nஎதைத் திருத்த வேண்டும்?",
    "fl.failed": "❌ {msg}\n\nமீண்டும் முயற்சிக்க மெனுவைத் திறங்கள்.",
    "fl.typeDate": "தேதியை type செய்யுங்கள், எ.கா. *28 Nov* அல்லது *28/11*.",
    "fl.tapDay": "ஒரு நாளை அழுத்துங்கள், அல்லது தேதியை type செய்யுங்கள், எ.கா. *28 Nov*.",
    "fl.badDate": "அந்தத் தேதி புரியவில்லை. *28 Nov* அல்லது *28/11* மாதிரி type செய்யுங்கள்.",
    "fl.ampm": "காலையா மாலையா? AM அல்லது PM சேர்த்து type செய்யுங்கள்.\n{help}",
    "fl.badTime": "அந்த நேரம் புரியவில்லை.\n{help}",
    "fl.toAfter": "\"வரை\" நேரம் \"இருந்து\" நேரத்துக்குப் பிறகு இருக்க வேண்டும்.\n{help}",
    "fl.tooLong": "Permission அதிகபட்சம் {max} தான் (நீங்கள் கேட்டது {asked}). குறைவான நேரம் type செய்யுங்கள், அல்லது லீவு பட்டனில் அரை நாள் லீவு கேளுங்கள்.",
    "fl.perm.reason": "{day}, {from} – {to}.\nஎதற்காக? சில வார்த்தைகள் type செய்யுங்கள் (எ.கா. Bank வேலை), அல்லது Skip அழுத்துங்கள்.",
    "fl.fewWords": "சில வார்த்தைகள் type செய்யுங்கள், அல்லது Skip அழுத்துங்கள்.",
    "fl.fix.tapWhat": "Check-in நேரம், Check-out நேரம், இரண்டும் — இதில் ஒன்றை அழுத்துங்கள்.",
    # fl.fix.typeTime: below
    "fl.fix.ampm": "காலையா மாலையா? AM அல்லது PM சேர்த்து type செய்யுங்கள், எ.கா. *9:02 am*.",
    "fl.fix.badTime": "அந்த நேரம் புரியவில்லை. *{ex}* மாதிரி type செய்யுங்கள்.",
    "fl.fix.nowOut": "Check-in {time}. இப்போது check-out நேரத்தை type செய்யுங்கள், எ.கா. *6:30 pm*.",
    "fl.fix.why": "ஏன்? சில வார்த்தைகள் type செய்யுங்கள், எ.கா. *Check-in மறந்துவிட்டேன்* அல்லது *Phone battery தீர்ந்துவிட்டது*.",
    "fl.fix.needWhy": "ஏன் என்று type செய்யுங்கள், எ.கா. *Check-in மறந்துவிட்டேன்*.",
    "fl.other.empty": "உங்கள் கோரிக்கையை ஒரே message-ல் type செய்யுங்கள், அல்லது *cancel* என்று type செய்யுங்கள்.",
    "fl.stopped": "சரி, நிறுத்தப்பட்டது. எதுவும் அனுப்பப்படவில்லை.\nமெனுவுக்கு Hi அனுப்புங்கள்.",
    # half: below
    "lv.pickType": "பட்டியலில் இருந்து லீவு வகையைத் தேர்ந்தெடுங்கள்.",
    "lv.pickDates": "தேதிகளை மீண்டும் தேர்ந்தெடுங்கள் (To தேதி From தேதி அன்றோ அதற்குப் பிறகோ இருக்க வேண்டும்).",
    "lv.tooOld": "கடந்த 7 நாட்கள் வரை தான் லீவு கேட்க முடியும். உங்கள் மேனேஜரிடம் பேசுங்கள்.",
    "lv.tooLong": "ஒரே முறையில் அதிகபட்சம் 60 நாள் லீவு தான் கேட்க முடியும்.",
    "lv.overlap": "இந்தத் தேதிகளில் ஏற்கனவே லீவு கேட்டிருக்கிறீர்கள் அல்லது approve ஆகியிருக்கிறது. \"லீவு நிலை\" பாருங்கள்.",
    "lv.noDays": "அந்தத் தேதிகள் எல்லாம் வார விடுமுறை அல்லது விடுமுறை நாட்கள், அதனால் லீவு தேவையில்லை.",
    "link.used": "இந்த link ஏற்கனவே பயன்படுத்தப்பட்டது. புதிய link-க்கு WhatsApp-ல் Hi அனுப்புங்கள்.",
    # lv.sent: below
    # lv.first: below
    # lv.decided: below
    "bal.head": "📊 *மீதி லீவு · {year}*",
    # bal.line: below
    # bal.taken: below
    "bal.none": "இந்த வருடம் லீவு எடுக்கவில்லை. உங்கள் நிறுவனம் வருட லீவு எண்ணிக்கை அமைக்கவில்லை.",
    "st.head": "📋 *லீவு நிலை · {name}*",
    "st.waiting": "⏳ Approval-க்காகக் காத்திருப்பவை:",
    "st.step": " ({by} முதல் OK கொடுத்தார், இறுதி OK-க்காகக் காத்திருக்கிறது)",
    "st.nothing": "⏳ Approval-க்காக எதுவும் காத்திருக்கவில்லை.",
    "st.upcoming": "✅ Approve ஆனவை, வரவிருப்பவை:",
    "st.recent": "🗂 கடந்த 30 நாட்கள்:",
    "st.approved": "approve ஆனது",
    "st.rejected": "approve ஆகவில்லை",
    "st.cancelled": "ரத்து செய்யப்பட்டது",
    "st.pending": "காத்திருக்கிறது",
    "lv.notFound": "லீவு கிடைக்கவில்லை.",
    "lv.cantCancel": "இந்த லீவு ஏற்கனவே {status}, அதனால் இங்கே ரத்து செய்ய முடியாது. உங்கள் மேனேஜரிடம் சொல்லுங்கள்.",
    "cancelled": "ரத்து செய்யப்பட்டது: {what}.",
    "lv.adminCancelled": "❌ உங்கள் லீவு ரத்து செய்யப்பட்டது: {what}. செய்தவர்: {by}. காரணம்: {reason}",
    # kind: below
    "rq.unknown": "தெரியாத கோரிக்கை.",
    "rq.date": "தேதியை மீண்டும் தேர்ந்தெடுங்கள்.",
    "rq.times": "நேரங்களை மீண்டும் தேர்ந்தெடுங்கள்.",
    "rq.perm.range": "Permission இன்றைக்கோ அடுத்த 30 நாட்களுக்குள்ளோ தான் கேட்க முடியும்.",
    "rq.perm.fromTo": "From, To நேரங்களைத் தேர்ந்தெடுங்கள் (To, From-க்குப் பிறகு).",
    "rq.perm.max": "Permission அதிகபட்சம் {max} தான். அதற்கு மேல் என்றால் லீவு (அரை நாள்) கேளுங்கள்.",
    "rq.perm.dup": "அந்த நேரத்துக்கு ஏற்கனவே permission கேட்டிருக்கிறீர்கள்.",
    "rq.fix.range": "திருத்தம் இன்றைக்கோ கடந்த 7 நாட்களுக்குள்ளோ தான் கேட்க முடியும்.",
    "rq.fix.none": "Check-in நேரம், check-out நேரம், அல்லது இரண்டையும் கொடுங்கள்.",
    "rq.fix.order": "Check-out நேரம் check-in நேரத்துக்குப் பிறகு இருக்க வேண்டும்.",
    "rq.fix.why": "ஏன் என்று எழுதுங்கள் (எ.கா. \"Check-in மறந்துவிட்டேன்\").",
    "rq.fix.future": "அந்த நேரம் இன்னும் வரவில்லை.",
    "rq.fix.noIn": "{day} அன்று check-in இல்லை. இரண்டு நேரத்தையும் கேளுங்கள் (check-in, check-out).",
    "rq.fix.dup": "{day} அன்றுக்கு ஏற்கனவே திருத்தம் கேட்டிருக்கிறீர்கள். மேனேஜருக்காகக் காத்திருங்கள், அல்லது \"என் கோரிக்கைகள்\"-ல் ரத்து செய்யுங்கள்.",
    "rq.other.empty": "உங்கள் கோரிக்கையை எழுதுங்கள்.",
    # rq.sent: below
    "rq.first": "👍 {by} உங்கள் {label}-ஐ approve செய்தார். இப்போது HR-இன் இறுதி OK தேவை.",
    "rq.no": "❌ Approve ஆகவில்லை: {label}. முடிவு: {by}.",
    "rq.yes": "✅ Approve ஆனது: {label}. முடிவு: {by}.{what}",
    "rq.yes.perm": "\nஅந்த நேரத்துக்கு late / சீக்கிரம் கிளம்பியது என்று பதிவாகாது, surprise check-ம் வராது.",
    "rq.yes.fix": "\n{day} அன்றைய உங்கள் வருகை திருத்தப்பட்டது.",
    "rq.notFound": "கோரிக்கை கிடைக்கவில்லை.",
    "rq.cantCancel": "இந்தக் கோரிக்கை ஏற்கனவே {status}. உங்கள் மேனேஜரிடம் சொல்லுங்கள்.",
    "rqs.head": "📋 *என் கோரிக்கைகள்*",
    "rqs.waiting": "⏳ காத்திருப்பவை:",
    "rqs.first": " ({by} முதல் OK கொடுத்தார்)",
    "rqs.nothing": "⏳ எதுவும் காத்திருக்கவில்லை.",
    "pg.expired.title": "Link காலாவதி",
    "pg.expired.h": "⏱ இந்த link காலாவதியானது",
    "pg.used.h": "✅ இந்த link ஏற்கனவே பயன்படுத்தப்பட்டது",
    "pg.expired.p": "புதிய link-க்கு WhatsApp-க்குச் சென்று <b>Hi</b> அனுப்புங்கள்.",
    "pg.in": "Check-in",
    "pg.out": "Check-out",
    "pg.wifi": " · office WiFi-லேயே இருங்கள்",
    "pg.take": "📸 Selfie எடு",
    "pg.retake": "மீண்டும் எடு",
    "pg.locating": "📍 உங்கள் location கண்டுபிடிக்கிறது…",
    "pg.confirm": "நான் office-ல் இருக்கிறேன்",
    "pg.camera": "இந்த page-க்கு camera-வை allow செய்து, link-ஐ மீண்டும் திறங்கள்.",
    "pg.found": "📍 Location கிடைத்தது (±{m} m)",
    "pg.finding": "📍 உங்கள் location கண்டுபிடிக்கிறது… ±{m} m ({of}-ல் {n})",
    "pg.again": "↻ Location மீண்டும் பார்",
    "pg.k.office": "Office-க்குள்: பார்க்கிறது…",
    "pg.k.loc": "Location: கண்டுபிடிக்கிறது…",
    "pg.k.locOk": "Location கிடைத்தது (±{m} m)",
    "pg.k.inside": "Office-க்குள் ({radius} m) · {dist}",
    "pg.k.unsure": "Office: தெளிவாக இல்லை ({dist} தொலைவு, GPS ±{acc} m). அனுப்பலாம்; மேனேஜர் சரிபார்ப்பார்.",
    "pg.k.outside": "Office-க்கு வெளியே: {office}-லிருந்து {dist}. அனுப்பலாம்; மேனேஜர் சரிபார்ப்பார்.",
    "pg.k.outsideNo": "Office-க்கு வெளியே: {office}-லிருந்து {dist}. இங்கிருந்து check-in ஏற்கப்படாது.",
    "pg.k.noOffice": "Office location சேமிக்கப்படவில்லை. மேனேஜர் சரிபார்ப்பார்.",
    "pg.k.netOk": "Office internet · சரி",
    "pg.k.netBad": "Office internet-ல் இல்லை. Office WiFi-ல் சேர்ந்து இந்த page-ஐ reload செய்யுங்கள் (அனுப்பலாம்; மேனேஜருக்குப் போகும்).",
    "pg.k.link": "புதிய link · சரி ({time}-க்குள் அனுப்புங்கள்)",
    "pg.k.selfie": "Selfie: கீழே எடுங்கள்",
    "pg.k.selfieOk": "Selfie எடுத்தாச்சு",
    "pg.k.note": "நீங்கள் அனுப்பும்போது இறுதி சரிபார்ப்பு நடக்கும்.",
    "pg.allowLoc": "📍 இந்த page-க்கு location-ஐ allow செய்யுங்கள் (phone Settings › Location), பிறகு link-ஐ மீண்டும் திறங்கள்.",
    "pg.sending": "அனுப்புகிறது…",
    "pg.close": "இந்த page-ஐ மூடலாம். இதே செய்தி WhatsApp-லும் வரும்.",
    "pg.noNet": "Internet இல்லை. மீண்டும் முயற்சி செய்யுங்கள்.",
    "ck.expired": "இந்த link காலாவதியானது, அல்லது ஏற்கனவே பயன்படுத்தப்பட்டது. புதிய link-க்கு WhatsApp-ல் Hi அனுப்புங்கள்.",
    "ck.expired2": "இந்த link காலாவதியானது. புதிய link-க்கு WhatsApp-ல் Hi அனுப்புங்கள்.",
    "ck.noSelfie": "Selfie இல்லை. Selfie எடுத்து, மீண்டும் பட்டனை அழுத்துங்கள்.",
    "ck.refused": "❌ Check-in ஏற்கப்படவில்லை. நீங்கள் {office}-லிருந்து {dist} தொலைவில் இருக்கிறீர்கள். Office-க்குச் சென்று மீண்டும் Hi அனுப்புங்கள். இது தவறு என்றால் மேனேஜரிடம் சொல்லுங்கள்.",
    # ck.late: below
    "ck.early": "Shift முடிவதற்கு ({time}) {min} நிமிடம் முன்பே கிளம்பினீர்கள்.",
    # ck.worked: below
    # ck.done: below
    "ck.ontime": "சரியான நேரம். இன்றைய நாள் நல்லதாக அமையட்டும்!",
    "ck.goodday": "இன்றைய நாள் நல்லதாக அமையட்டும்!",
    "lp.title": "லீவு கேட்க",
    "lp.year": "இந்த வருடம்",
    "lp.left": "{t}: {allowed}-ல் {left} மீதி",
    "lp.type": "லீவு வகை",
    "lp.from": "From (தொடக்கம்)",
    "lp.to": "To (முடிவு)",
    "lp.half": "அரை நாள் (From, To ஒரே நாள் என்றால் மட்டும்)",
    "lp.full": "இல்லை, முழு நாள்",
    "lp.first": "முதல் பாதி லீவு (break-க்குப் பிறகு வருவேன்)",
    "lp.second": "இரண்டாம் பாதி லீவு (break-ல் கிளம்புவேன்)",
    "lp.reason": "காரணம்",
    "lp.eg": "எ.கா. காய்ச்சல்",
    "lp.send": "கோரிக்கை அனுப்பு",
    "lp.close": "இந்த page-ஐ மூடலாம்.",
    "sp.ask": "⏰ Quick check\n{min} நிமிடத்துக்குள் நீங்கள் office-ல் இருப்பதை உறுதி செய்யுங்கள்.",
    "sp.btn": "இப்போ உறுதி செய்",
    "sp.missed": "⏰ {time}-க்கு அனுப்பிய quick check-க்கு நீங்கள் பதில் அளிக்கவில்லை. மேனேஜருக்குத் தெரிவிக்கப்பட்டது.",
    "sp.closed": "இந்த quick check ஏற்கனவே முடிந்துவிட்டது.",
    "sp.ok": "✅ உறுதி செய்யப்பட்டது {time} · Office-ல்",
    "sp.bad": "🟠 Quick check {time}: {problems}. மேனேஜருக்கு அனுப்பப்பட்டது.",
    "sp.noLoc": "location இல்லை",
    "sp.far": "{office}-லிருந்து {dist}",
    "sp.noWifi": "office WiFi-ல் இல்லை",
    "cal.wd": "திங்,செவ்,புத,வியா,வெள்,சனி,ஞாயி",
    "cal.prev": "‹ முந்தைய மாதம்",
    "cal.next": "அடுத்த மாதம் ›",
    "cal.present": "வந்தது",
    "cal.late": "Late",
    "cal.absent": "வரவில்லை",
    "cal.leave": "லீவு",
    "cal.off": "வார விடுமுறை",
    "cal.holiday": "விடுமுறை",
    "cal.flag": "சரிபார்க்க வேண்டியது (சிவப்பு ஓரம்)",
    "cal.offwork": "விடுமுறை நாளில் வேலை",
    "day.title": "{day} · விவரம்",
    "day.pick": "விவரம் பார்க்க ஒரு நாளைத் தொடுங்கள்.",
    "day.status": "நிலை",
    "day.shift": "Shift",
    "day.in": "Check-in",
    "day.out": "Check-out",
    "day.worked": "வேலை செய்த நேரம்",
    "day.break": "Break",
    "day.longBreak": "நீண்ட break: {min} நிமிடம்",
    "day.ot": "Overtime",
    "day.short": "குறைவான நேரம் ({need} தேவை)",
    "day.dist": "Office-லிருந்து {d}",
    "day.map": "Map",
    "day.wifiOk": "Office internet ✓",
    "day.wifiNo": "Office internet இல்லை",
    "day.review": "சரிபார்ப்புக்குக் காத்திருக்கிறது",
    "day.rejected": "ஏற்கப்படவில்லை",
    "day.approved": "சரிபார்த்து ஏற்கப்பட்டது",
    "day.flags": "ஏன் கவனிக்கப்பட்டது",
    "day.leave": "லீவு",
    "day.req": "கோரிக்கைகள்",
    "day.sc": "Surprise check-கள்",
    "day.breaks": "Break-கள்",
    "day.marks": "Check-in, check-out",
    "day.none": "இந்த நாளில் எதுவும் பதிவாகவில்லை.",
    "day.future": "இந்த நாள் இன்னும் வரவில்லை.",
    "day.notHere": "இந்த நாளில் இங்கு வேலையில் இல்லை.",
    "day.forgot": "Check-out மறந்தது",
    "day.running": "இன்னும் நடக்கிறது",

    # 2026-12-10 (audit BOT-01): calendar letters (short: one cell) and day details; need the manager's review like the rest
    "cal.k.present": "வ",
    "cal.k.late": "L",
    "cal.k.absent": "இல்",
    "cal.k.leave": "லீ",
    "cal.k.off": "வா",
    "cal.k.holiday": "வி",
    "cal.k.offwork": "வே",
    "cal.k.notyet": "…",
    "day.gps": "GPS ±{m} மீ",
    "day.qr": "Office QR scan ஆனது ✓",
    "day.selfie": "Selfie படம்",
    "sc.confirmed": "உறுதி செய்யப்பட்டது",
    "sc.failed": "தோல்வி",
    "sc.missed": "பதில் இல்லை",
    "sc.sent": "பதிலுக்குக் காத்திருக்கிறது",
    "sc.skipped": "அனுப்பப்படவில்லை",
    "sc.scheduled": "திட்டமிடப்பட்டது",
    "rs.pending": "காத்திருக்கிறது",
    "rs.approved": "Approve ஆனது",
    "rs.rejected": "Approve ஆகவில்லை",
    "rs.cancelled": "ரத்து",
    "dash.btn": "என் dashboard",
    "dash.link": "📅 உங்கள் சொந்த dashboard: calendar, நாள் விவரம், லீவு{sal}. இந்த link {min} நிமிடம், ஒரு முறை மட்டும் வேலை செய்யும்.",
    "dash.sal": ", சம்பளம்",
    "dash.off": "உங்கள் நிறுவனம் dashboard-ஐ நிறுத்தி வைத்துள்ளது.",
    "dash.title": "என் dashboard",
    "dash.open": "என் dashboard-ஐத் திற",
    "dash.openP": "உங்கள் வருகையைப் பார்க்க button-ஐத் தொடுங்கள். நீங்கள் மட்டுமே பார்க்க முடியும்.",
    "dash.ended": "உங்கள் dashboard மூடப்பட்டது",
    "dash.endedP": "பாதுகாப்புக்காக {min} நிமிடங்களில் மூடப்படும். புதிய link-க்கு WhatsApp → Menu → என் வருகை.",
    "dash.cal": "என் calendar",
    "dash.bal": "என் லீவு மீதி",
    "dash.lv": "என் லீவு",
    "dash.rq": "என் கோரிக்கைகள்",
    "dash.salary": "என் சம்பளம்",
    "dash.apply": "லீவு கேட்க",
    "dash.cancel": "ரத்து செய்",
    "dash.logout": "Dashboard-ஐ மூடு",
    "dash.none": "இன்னும் எதுவும் இல்லை.",
    "dash.type": "வகை",
    "dash.left": "மீதி",
    "dash.taken": "எடுத்தது",
    "dash.dates": "தேதிகள்",
    "dash.st": "நிலை",
    "dash.what": "என்ன",
    "dash.lop": "இந்த மாதம் சம்பளம் இல்லாத நாட்கள்: {n}",
    "dash.applyP": "லீவு form-ஐத் திறக்கும் (WhatsApp-ல் உள்ளது போலவே).",
    "dash.hi": "வணக்கம் {name}",
    "dash.sub": "{company} · இந்த page-ஐ நீங்கள் மட்டுமே பார்க்க முடியும்",

    # 2026-12-10 (audit GAP-03): new, needs the manager's review like the rest
    "feat.off": "உங்கள் நிறுவனம் இதை நிறுத்தி வைத்துள்ளது.",
}


# ---------- wording that depends on the values ("# <key>: below") ----------

def _days(n) -> str:
    return f"{num(n)} நாள்"


def _consent(name, company, selfie=False) -> str:
    return (f"👋 வணக்கம் {name}! {company} இந்த WhatsApp எண்ணை attendance-க்குப் பயன்படுத்துகிறது.\n\n"
            "நீங்கள் check-in, check-out செய்யும்போது இவை பதிவாகும்:\n• நேரம் (எங்கள் server நேரம்)\n• அந்த நேரத்தில் உங்கள் location"
            f"{chr(10) + '• முன் camera-வில் ஒரு selfie' if selfie else ''}\n\n"
            "இவை attendance-க்கு மட்டுமே; உங்கள் நிறுவனம் மட்டுமே பார்க்கும். தொடங்க *சம்மதம்* அழுத்துங்கள்.")


def _check_link(kind, min, selfie=False, wifi=False, qr_ok=False, qr_mode=False) -> str:
    what = "Check-in" if kind == "in" else "Check-out"
    page = "முன் camera-வில் ஒரு selfie எடுக்கும், உங்கள் location-ஐயும் கேட்கும்" if selfie else "உங்கள் location-ஐக் கேட்கும்"
    tip = (f"\n📷 அடுத்த முறை {what} செய்ய office screen-ல் உள்ள QR-ஐ scan செய்யுங்கள். இல்லையென்றால் மேனேஜர் சரிபார்க்க அனுப்பப்படும்."
           if qr_mode and not qr_ok else "")
    return (f"{'📷 Office code சரி. ' if qr_ok else ''}{what} செய்ய கீழே உள்ள பட்டனை அழுத்துங்கள். அந்த page {page} (Allow கொடுங்கள்)."
            f"{chr(10) + '📶 Office WiFi-லேயே இருங்கள்.' if wifi else ''}{tip}\n\nஇந்த link {min} நிமிடம் மட்டும், ஒரு முறை மட்டும் வேலை செய்யும்.")


def _break_ended(time, took, total=None, many=False, allowed=None, long=False) -> str:
    return (f"✅ {time}-க்கு இடைவேளை முடிந்தது. இந்த இடைவேளை: {took}.{f' இன்று மொத்தம்: {total}.' if many else ''}"
            + (f"\nஅனுமதித்த {allowed}-ஐ விட அதிகம்; மேனேஜர் பார்ப்பார்." if long else ""))


def _status(status, late_min=None) -> str:
    if status == "Present":
        return "சரியான நேரம்"
    if status == "Late":
        return f"{late_min} நிமிடம் late"
    fixed = {"Absent": "வரவில்லை", "Weekly off": "வார விடுமுறை", "Not yet": "இன்னும் வரவில்லை", "Off-day work": "விடுமுறை நாளில் வேலை"}.get(status)
    if fixed:
        return fixed
    s = str(status)
    for start, ta in (("Holiday (", "விடுமுறை ("), ("Leave (", "லீவு (")):
        if s.startswith(start):
            s = ta + s[len(start):]
    for end, ta in ((", first half)", ", முதல் பாதி)"), (", second half)", ", இரண்டாம் பாதி)"), (", half day)", ", அரை நாள்)")):
        if s.endswith(end):
            s = s[: -len(end)] + ta
    return s


def _leave_sent(type, dates, sent, left=None, beyond=0, unpaid=False) -> str:
    return (f"📨 லீவு கோரிக்கை {'உங்கள் மேனேஜருக்கு அனுப்பப்பட்டது' if sent else 'சேமிக்கப்பட்டது; admin panel-ல் பார்ப்பார்'}: {type}, {dates}."
            + ("" if left is None else f"\n{type} மீதி: {_days(left)}")
            + (f"\n⚠️ மீதிக்கு மேல் உள்ள {_days(beyond)} சம்பளம் இல்லாத லீவு (loss of pay)." if beyond else "")
            + ("\nஇந்த லீவு சம்பளம் இல்லாதது (loss of pay)." if unpaid else "") + "\nமுடிவானதும் WhatsApp-ல் தெரிவிப்போம்.")


def _leave_decided(ok, type, dates, by, left=None, lop=0, unpaid=False) -> str:
    return (f"{'✅ லீவு approve ஆனது' if ok else '❌ லீவு approve ஆகவில்லை'}: {type}, {dates}. முடிவு: {by}."
            + (f"\n{type} மீதி இப்போது: {_days(left)}" if ok and left is not None else "")
            + (f" ({_days(lop)} loss of pay)" if ok and lop else "")
            + ("\nஇந்த லீவு சம்பளம் இல்லாதது (loss of pay)." if ok and unpaid else ""))


def _checked(kind, time, field=False, flagged=False, outside=False, dist=None, unsure=False, wifi_bad=False) -> str:
    label = "Check-in" if kind == "in" else "Check-out"
    wifi = " நீங்கள் office WiFi-ல் இல்லை." if wifi_bad else ""
    if unsure:
        return f"பதிவானது ✅ ({time}-க்கு {label}), ஆனால் உங்கள் location தெளிவாக இல்லை, அதனால் மேனேஜருக்கு அனுப்பப்பட்டது.{wifi}"
    return (f"{'🟠' if flagged else '✅'} {time}-க்கு {label} ஆனது{' (field)' if field else ''}."
            f"{f' நீங்கள் office-லிருந்து {dist} தொலைவில் இருக்கிறீர்கள்.' if outside else ''}{wifi}{' மேனேஜர் சரிபார்க்க அனுப்பப்பட்டது.' if flagged else ''}")


TEXTS |= {
    "hello": lambda part=None: {"morning": "காலை வணக்கம்", "afternoon": "மதிய வணக்கம்", "evening": "மாலை வணக்கம்"}.get(part, "வணக்கம்"),
    "consent": _consent,
    "leave.link": lambda min, bal=None: "கீழே உள்ள பட்டனை அழுத்தி சின்ன form-ஐ நிரப்புங்கள் (லீவு வகை, தேதிகள், காரணம்)."
        f"{chr(10) + 'உங்கள் மீதி லீவு form-லேயே தெரியும்.' if bal else ''}\n\nஇந்த link {min} நிமிடம் மட்டும், ஒரு முறை மட்டும் வேலை செய்யும்.",
    "cancel.req": lambda kind, day, time=None: f"{ {'permission': 'அனுமதி', 'correction': 'திருத்தம்', 'other': 'கோரிக்கை'}[kind]} {day}{f' {time}' if time else ''}",
    "checkLink": _check_link,
    "remind.out": lambda name, time, flexible=False: f"வணக்கம் {name}, "
        f"{f'இன்றைய உங்கள் வேலை நேரம் {time}-க்கு முடிந்தது' if flexible else f'உங்கள் shift {time}-க்கு முடிந்தது'}. இன்னும் check-out செய்யவில்லை.",
    "brk.started": lambda time, allowed=None: f"☕ {time}-க்கு இடைவேளை தொடங்கியது.{f' அனுமதி: {allowed}.' if allowed else ''}\nதிரும்பி வந்ததும் *இடைவேளை முடிவு* அழுத்துங்கள்.",
    "brk.ended": _break_ended,
    "status": _status,
    "days": lambda n: _days(n),
    "myday.worked": lambda h, of=None, still=False: f"இன்று வேலை செய்தது: {h}{f' / {of}' if of else ''}{' (இன்னும் check-in-ல் இருக்கிறீர்கள்)' if still else ''}",
    "myday.status": lambda s, short=False: f"நிலை: {s}{' · நேரம் குறைவு' if short else ''}",
    "myday.break": lambda h, long=False: f"இடைவேளை: {h}{' (அனுமதியை விட அதிகம்)' if long else ''}",
    "fl.has": lambda day, in_t, out_t=None: f"{day} அன்று: in {in_t}{f', out {out_t}' if out_t else ', check-out இல்லை'}.",
    "fl.fix.typeTime": lambda which, day: f"{day} அன்று உங்கள் check-out நேரத்தை type செய்யுங்கள், எ.கா. *6:30 pm*." if which == "out"
        else f"{day} அன்று உங்கள் check-in நேரத்தை type செய்யுங்கள், எ.கா. *9:02 am*.",
    "half": lambda half=None: {"first": " (முதல் பாதி)", "second": " (இரண்டாம் பாதி)"}.get(half, " (அரை நாள்)"),
    "lv.sent": _leave_sent,
    "lv.first": lambda by, type, dates, next=False: f"👍 {by} உங்கள் லீவை approve செய்தார் ({type}, {dates}). "
        f"{'இப்போது HR-இன் இறுதி OK தேவை.' if next else 'இறுதி OK-க்காகக் காத்திருக்கிறது.'}",
    "lv.decided": _leave_decided,
    "bal.line": lambda t, left, taken, allowed: f"• {t}: {_days(left)} மீதி ({num(allowed)}-ல் {num(taken)} எடுத்தது)",
    "bal.taken": lambda t, n, paid: f"• {t}: {_days(n)} எடுத்தது{'' if paid else ' (loss of pay)'}",
    "kind": lambda kind: {"permission": "Permission", "correction": "நேரத் திருத்தம்", "other": "கோரிக்கை"}[kind],
    "rq.sent": lambda kind, sent, when, kind_name=None: f"📨 {'உங்கள் கோரிக்கை' if kind == 'other' else f'{kind_name} கோரிக்கை'} "
        f"{'உங்கள் மேனேஜருக்கு அனுப்பப்பட்டது' if sent else 'சேமிக்கப்பட்டது; admin panel-ல் பார்ப்பார்'}: {when}.\nமுடிவானதும் WhatsApp-ல் தெரிவிப்போம்.",
    "ck.late": lambda min, until, flexible=False: f"⏰ {min} நிமிடம் late ({f'{until}-க்குள் வர வேண்டும்' if flexible else f'shift {until}-க்குத் தொடங்கும்'}).",
    "ck.worked": lambda h, need=None, short=False: f"இன்று வேலை செய்தது: {h} / {need}{' (நேரம் குறைவு)' if short else ''}." if need else f"இன்று வேலை செய்தது: {h}.",
    "ck.done": _checked,
}
