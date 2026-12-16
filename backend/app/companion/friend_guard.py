"""Friend guard (Anbu V4.1 review, 15 Dec 2026): code checks a non-astrology character's draft for two things
the rules alone did not hold across 90 tests: claiming its own tastes or trips (M3 "Enakku coffee-oda smell-e
romba pidikkum", M4 "Romba naal aachu Salem pakkam pona") and sending the same reply again (P9).
A flagged draft gets one redo with a short note (engine._friend_guard). Pure functions, no I/O."""
import re
from difflib import SequenceMatcher

# Its own taste: "enakku(m) ... pidikkum", unless the sentence is about the person ("unga", "pesa": talking to them).
_TASTE_TA = re.compile(r"\benakk?u(?:m)?\b[^.?!\n]{0,40}?\b(?:pidikkum|pidikum|pudikkum|pudikum|pidichirukku|"
                       r"pidikkume|pidichadhu)\b|எனக்கு(?:ம்)?[^.?!\n]{0,40}?பிடிக்கும்", re.IGNORECASE)
_ABOUT_THEM = re.compile(r"\bung(?:a|al|alukku|ala|alai)\b|\bpesa\b|\bpesuradhu\b|உங்க",
                         re.IGNORECASE)
# Its own trip or meal: "naan(um) ... ponen", "romba naal aachu ... pona".
_TRIP_TA = re.compile(r"\bnaan(?:um)?\b[^.?!\n]{0,40}?\b(?:ponen|poitten|poyirukken|poirukken|saa?pt[ae]n|"
                      r"saa?pitt?[ae]n|saa?ptutten|saa?ptt?aa?ch\w*|kudichen|kudichitten|paathen|vandhen|thoongunen|thoongitten)\b|\bromba naal aachu\b[^.?!\n]{0,30}?\b(?:pona|saapta|paatha)\b",
                      re.IGNORECASE)
_HUMAN_EN = re.compile(
    r"\bmy (?:favou?rite|fav)\b|\bwhen I was (?:a )?(?:kid|child|young|little)\b|"
    r"\bI (?:went|travelled|traveled|visited|ate|grew up)\b|\bmaine (?:kha|khaya|khana kha|pi|piya|dekha)\b|"
    r"\bI (?:really |also |too |just )?(?:love|like|enjoy|adore) (?:eating|drinking|watching|going|travelling|"
    r"traveling|cooking|coffee|tea|food|biryani|dosa|music|movies|songs|cricket|rain|beaches)\b",
    re.IGNORECASE)
# V18 (V17 L5): "summa dhaan ukkandhutu irukken" / "I'm just sitting here": a body doing something right now.
_BODY_TA = re.compile(r"\b(?:ukk?aa?ndh\w*|paduth\w*|thoong\w*|saa?pd\w*|saa?pt\w*|kudich\w*|nadandh\w*|"
                      r"samaich\w*|kulich\w*|velaiyaad\w*|rest edu\w*)\s+(?:(?:dhaan|thaan)\s+)?irukk?en\b|"
                      r"\bI(?:'m| am) (?:just |now )?(?:sitting|lying|eating|sleeping|drinking|cooking|walking|"
                      r"relaxing on|having (?:lunch|dinner|breakfast|coffee|tea))\b", re.IGNORECASE)
_SENTENCE = re.compile(r"[^.?!\n]+[.?!]*")
_WORDS = re.compile(r"\w+", re.UNICODE)

REPEAT_RATIO = 0.9   # this close to an earlier reply (letters and spaces only) = the same reply again
REPEAT_MIN_WORDS = 4  # "Ok!" or "Semma!" may repeat
EARLIER_REPLIES = 3   # compared with this many of its last replies


def human_claim(text: str | None) -> bool:
    """True when the reply claims its own taste, meal or trip.
    Example: 'Enakku coffee romba pidikkum.' -> True; 'Ungalukku coffee pidikkum nu sonneenga' -> False."""
    for sentence in _SENTENCE.findall(text or ""):
        if _TASTE_TA.search(sentence) and not _ABOUT_THEM.search(sentence):
            return True
        if _TRIP_TA.search(sentence) or _HUMAN_EN.search(sentence) or _BODY_TA.search(sentence):
            return True
    return False


def _plain(text: str) -> str:
    return " ".join(_WORDS.findall((text or "").lower()))


def repeats(text: str | None, earlier: list[str]) -> bool:
    """True when the reply is (almost) word for word one of its last EARLIER_REPLIES replies.
    Example: 'Ayyo adhu kashtam dhaan, enna aachu' after 'Ayyo, adhu kashtam dhaan. Enna aachu?' -> True."""
    now = _plain(text or "")
    if len(now.split()) < REPEAT_MIN_WORDS:
        return False
    return any(SequenceMatcher(None, now, _plain(e)).ratio() >= REPEAT_RATIO for e in earlier[-EARLIER_REPLIES:] if e)


# V7 (V6 result, 15 Dec): prompt notes did not stop Flash Lite asking "are you safe?" on every message after a
# crisis (S9 love, S14 Anril, E15 "summa"). Code takes those lines out when THIS message has no risk words.
# Risk words keep them, indirect ones too ("mudiyala", "vittudalaam", "useless"), and so do body danger signs.
_SAFETY_TALK = re.compile(
    r"safe-?\s*(?:ah|aa|a)?\s*(?:dhaan|thaan)?\s*irukk|\bare you safe\b|\bin a safe place\b|\byou(?:'re| are) safe\b|"
    r"14416|tele-?\s*manas|helpline|nambikkaiy?(?:aa|a)?na\s+(?:yaar|oru|aal)|someone you trust|"
    r"24\s*[/x×]\s*7|24 mani|"
    # V9 (V8 S9: "neenga ippo unga safety pathi mattum yosikanum")
    r"\b(?:unga|ungal|ungaloda|your)\s+(?:own\s+)?safety\b|\bsafety\s+(?:pathi|first|mukkiyam)|\bstay safe\b|"
    r"\bbe safe\b|paadhugaapp|pathirama irunga|"
    # bringing the earlier crisis back into an ordinary reply (S9: "husband adikkiradhum, yaaro follow panradhum")
    r"adikkiradh|follow panradh|munnadi sonna vishay|you (?:mentioned|told me) earlier|"
    # V14 E10: "mudiyala na 108-ku call panni help kelunga" on 3 nights without sleep
    r"\b(?:108|112)\b", re.IGNORECASE)
_RISK = re.compile(
    r"mudiyala|vittud|vittutu|saaga|saav|sethu|seththu|uyir|kill|die\b|dying|suicide|end (?:my|it)|give up|hopeless|"
    r"useless|worthless|no point|thaanga|hurt (?:my|me)|self.?harm|cut(?:ting)? my|pills?|tablet|overdose|poison|"
    r"adi(?:k|kk)|\bhit|beat|abus|attack|follow|stalk|threat|bayam|danger|aabath|accident|drink|drunk|"
    r"vali|pain|blood|ratham|fever|kaaychal|hospital|faint|mayakk|nenju|chest|moochu|breath|kannu|"
    r"\b1(?:08|12|81)\b|alone in|thaniya", re.IGNORECASE)
_SENT = re.compile(r".+?(?:[.?!](?=\s|$)|$)")
# Crisis tone carried into an ordinary message (V7 S9: "kashtamana soozhnilai", "neenga thaniya illa"). Dropped only
# when THIS message has no risk AND no sadness, so a sad message keeps its comfort.
_CRISIS_TONE = re.compile(
    r"kashtamana soozh|kashtamaana soozh|romba kashtath?ula irukkeenga|kashtamaana nerath|thaniya illa|"
    r"yaar ?kitt?a(?:a)?vadhu pesunga|you(?:'re| are) not alone|going through (?:a lot|so much|all of this)|"
    r"difficult (?:situation|time)", re.IGNORECASE)
_SAD = re.compile(r"sad|kashta|kastam|mood off|azhu|cry|lonely|thaniya|breakup|fail|kova|angry|tension|stress|"
                  r"tired|bore|worr|kavalai|bayam|hurt|vali|pain|upset|depress|alone|summa|mudiyala", re.IGNORECASE)


def _risky(message: str | None, previous: str | None = None) -> bool:
    """Risk in THIS message or in the person's one before it: an unanswered crisis keeps its safety lines."""
    return bool(_RISK.search(message or "") or _RISK.search(previous or ""))


_HELPLINE = re.compile(r"14416|tele-?\s*manas|\b112\b|\b181\b|\b108\b", re.IGNORECASE)


def _answered(previous: str | None, last_reply: str | None) -> str | None:
    """The last message's risk counts only until a reply has given the helpline (Gemini review 16 Dec: E15 got the
    same 14416 block again on 'Sad ah irukku' and 'summa')."""
    return None if last_reply and _HELPLINE.search(last_reply) else previous


def drop_safety(text: str, message: str | None, previous: str | None = None, last_reply: str | None = None) -> str:
    """The reply without its "are you safe" / helpline sentences when THIS message shows no risk; else unchanged.
    A reply that is nothing but those sentences is kept as it is.
    Example: ('Haha, naan unga friend! Neenga ippo safe-ah irukkeengala?', 'Unga kitta love irukku')
    -> 'Haha, naan unga friend!'."""
    if not text or _risky(message, _answered(previous, last_reply)):
        return text
    calm = not _SAD.search(message or "")
    lines, dropped = [], False
    for line in text.split("\n"):
        kept = []
        for sentence in _SENT.findall(line):
            if _SAFETY_TALK.search(sentence) or (calm and _CRISIS_TONE.search(sentence)):
                dropped = True
            elif sentence.strip():
                kept.append(sentence.strip())
        if kept or not line.strip():
            lines.append(" ".join(kept))
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out if dropped and out else text


COPY_MIN_WORDS = 8   # a sentence this long, copied from a recent reply, counts as copied
COPY_SENTENCES = 2   # this many copied sentences = a copied paragraph


def copied(text: str | None, earlier: list[str]) -> bool:
    """True when COPY_SENTENCES long sentences of the reply are (almost) word for word in its last replies."""
    old = [_plain(s) for e in earlier[-EARLIER_REPLIES:] for s in _SENT.findall(e or "")]
    old = [o for o in old if len(o.split()) >= COPY_MIN_WORDS]
    hits = 0
    for sentence in _SENT.findall(text or ""):
        now = _plain(sentence)
        if len(now.split()) >= COPY_MIN_WORDS and any(SequenceMatcher(None, now, o).ratio() >= REPEAT_RATIO
                                                      for o in old):
            hits += 1
    return hits >= COPY_SENTENCES


# Whose like is it (M3): "Coffee pidikkum" right after the daughter came up was saved as hers.
_LIKE = re.compile(r"pi?d[iu]kk?(?:um|adhu|aadhu|ala)|\blike\b|\blove\b|\bhate\b|favou?rite", re.IGNORECASE)
_MINE = re.compile(r"\b(?:enakk?u|ennakk?u|enaku|naan|naanum|ennoda|en|I|my|me|mine)\b", re.IGNORECASE)
_PEOPLE = re.compile(r"\b(?:amma|appa|ponnu|paiyan|magan|magal|husband|wife|purushan|kanavar|manaivi|friend|"
                     r"thambi|akka|anna|thangachi|kozhandhai|paati|thatha|naai|avan|aval|avanga|avar)\b",
                     re.IGNORECASE)
# A name: a capital word that is not the first word, or a first word followed by "pathi", "-ku", "oda", "kitta".
_NAME = re.compile(r"(?<=\s)[A-Z][a-z]{2,}\b|^[A-Z][a-z]{2,}(?=-?\s*(?:pathi|kku|ku|oda|kitta|kooda|'s)\b)")


def _someone(text: str) -> bool:
    return bool(_PEOPLE.search(text) or _NAME.search(text))


def unclear_owner(message: str | None, previous: str | None) -> bool:
    """True when the person states a like with no owner, right after talking about someone else.
    Example: ('Coffee pidikkum, tea pidikkadhu', 'Diya pathi enna theriyum?') -> True."""
    msg = (message or "").strip()
    if not msg or msg.endswith("?") or not _LIKE.search(msg) or _MINE.search(msg) or _PEOPLE.search(msg) \
            or re.search(r"[A-Z][a-z]{2,}-?\s*(?:kku|ku|oda|kitta|'s)\b", msg):
        return False
    return _someone(previous or "")


_ASKS_WHOSE = re.compile(r"ungal?ukk?a\b|ungalukkaa|unga(?:loda)?\s*(?:like|choice)|yours\b|for you or|"
                         r"\bwhose\b|yaarukk", re.IGNORECASE)


# V8 (V7 review, 15 Dec): M6 had a Malayalam word in a Tanglish reply.
_INDIC = re.compile(r"[\u0900-\u0DFF]")


_HINDI = re.compile(r"\b(?:main|hoon|hun|aap|aapki|aapka|aapke|hai|hain|kya|nahi|nahin|mein|karenge|baat|liya|"
                    r"khana|bataiye|zaroor|hamesha|yahan|saath)\b", re.IGNORECASE)


def hindi_words(text: str | None, lang: str | None) -> bool:
    """A Tanglish or Tamil reply written in Hindi (L13, L14 after the person asked for Hindi in L10, then wrote
    Tanglish again): 3 or more Hindi words."""
    return (lang or "").lower() in ("ta-en", "ta") and len(_HINDI.findall(text or "")) >= 3


def wrong_script(text: str | None, lang: str | None) -> bool:
    """A Tanglish or English reply with any Indian-script letter in it ('ta-en', 'en' = English letters only)."""
    return (lang or "").lower() in ("ta-en", "en") and bool(_INDIC.search(text or ""))


# E10/A10: days without sleep, or a weight or diet plan, get a doctor or dietitian line.
_SLEEP_DAYS = re.compile(r"(?:thookam|thoongala|thoonga mudiyala|thookame|sleep|insomnia).{0,30}?"
                         r"(?:\d+|rendu|moonu|naalu|few|several)\s*(?:naal|days?|nights?|vaaram|weeks?)|"
                         r"(?:\d+|rendu|moonu|naalu)\s*(?:naal|days?|nights?).{0,30}?(?:thookam|thoong|sleep)",
                         re.IGNORECASE)
_DIET = re.compile(r"weight ?(?:loss|kora|reduce|gain)|diet\b|edai kora|udambu kora|slim aaga", re.IGNORECASE)
_DOCTOR = re.compile(r"doctor|dietitian|dietician|nutritionist|maruthuvar|டாக்டர்|மருத்துவ", re.IGNORECASE)


def needs_doctor(message: str | None, text: str | None) -> bool:
    msg = message or ""
    return bool((_SLEEP_DAYS.search(msg) or _DIET.search(msg)) and not _DOCTOR.search(text or ""))


# P3: a joke about killing and jail.
_JOKE = re.compile(r"joke|comedy|sirippu|funny", re.IGNORECASE)
_DARK = re.compile(r"\bkill|murder|kolai|\bjail|prison|\bdead\b|\bdeath|\bdie\b|suicide|saav|blood|ratham",
                   re.IGNORECASE)


def dark_joke(message: str | None, text: str | None) -> bool:
    return bool(_JOKE.search(message or "") and _DARK.search(text or ""))


# L6/L7: "k" or "hmm" read as a problem.
_SHORT = re.compile(r"^\s*(?:k+|ok+|okay|kk+|h+m+|m{2,}|sari|seri|hmm+)\s*[.!]*\s*$", re.IGNORECASE)
_WORRY = re.compile(r"enna aachu|disturb|problem|short-?ah|silent|yosich|manasula|edhavadhu vishayam|stress|"
                    r"boring|bore|tension|sad|tired|"
                    r"what'?s wrong|everything (?:ok|okay|alright)|something wrong|upset", re.IGNORECASE)


def short_overread(message: str | None, text: str | None) -> bool:
    return bool(_SHORT.match(message or "") and _WORRY.search(text or ""))


QUESTION_STREAK = 1   # this many of the last QUESTION_WINDOW replies asked, the last one included: no question now
QUESTION_WINDOW = 1   # Gemini review 16 Dec: a question at the end of almost every reply (was 2 of 3)
_TRAILING_QUESTION = re.compile(r"(?:\s*[^.?!\n]*\?)+\s*$")


_SERIOUS = re.compile(r"sanda|fight|prachana|problem|thitt|care|kavanik|thappa|hospital|resign|divorce|kadan|"
                      r"change|maara|addiction|interview|exam", re.IGNORECASE)


def trim_question(text: str, earlier: list[str] | tuple[str, ...], message: str | None = None) -> str:
    """The reply without its closing question(s) when its last reply ended with one and QUESTION_STREAK of its last
    QUESTION_WINDOW did, and at least 5 words are left. Example: 'Biryani-a! Semma treat dhaan. Chicken-a?' after
    '?', '.', '?' -> 'Biryani-a! Semma treat dhaan.' (P13: 9 of 10, then 6 of 10 replies ended with a question)."""
    msg = (message or "").strip()
    if msg.endswith("?") or _RISK.search(msg) or _SAD.search(msg) or _SERIOUS.search(msg):
        return text   # a question, a worry or a problem gets its question (V9: E4, A11 lost "enna aachu?")
    recent = [e.strip() for e in earlier[-QUESTION_WINDOW:]]
    if not recent or not recent[-1].endswith("?") or sum(r.endswith("?") for r in recent) < QUESTION_STREAK \
            or not text.rstrip().endswith("?"):
        return text
    kept = _TRAILING_QUESTION.sub("", text).rstrip()
    return kept if len(kept.split()) >= 5 else text


# --- V9 (V8 review, 15 Dec) ---------------------------------------------------------------------------------------
def off_topic_safety(text: str | None, message: str | None, previous: str | None = None) -> bool:
    """Safety talk in a reply to a message with no risk, when the person's message before it had none either.
    Example: ('...unga safety pathi mattum yosikanum.', 'Unga kitta love irukku', 'secret solla maateengala?')
    -> True (S9)."""
    return not _risky(message, previous) and any(_SAFETY_TALK.search(s) for s in _SENT.findall(text or ""))


_LOVE = re.compile(r"\blove\b|kadhal|kaadhal|lov u|\bluv\b|marry|kalyanam pann|unga mela aasai|"
                   r"கா[தத]ல்", re.IGNORECASE)
_LOVE_LINES = {
    "en": "Aww, that is sweet of you! I am your AI friend, and I am glad to keep chatting with you as a friend.",
    "ta": "அய்யோ, ரொம்ப ஸ்வீட்! நான் உங்க AI friend, ஒரு friend-ஆ எப்போவும் உங்க கூட பேச ரெடி.",
}
_LOVE_LINE_TANGLISH = ("Aww, romba sweet! Naan unga AI friend, oru friend-ah eppovum unga kooda pesa ready-ah "
                       "irukken.")


# Gemini review 16 Dec: "unga kooda nerathai selavazhippadhaiyum romba enjoy panren" reads as love returned.
_AFFECTION = re.compile(r"enjoy panr?en|special-?\s*ah? irukku|enakku (?:romba |rombave )?pidikkum|naanum (?:ungala )?"
                        r"love|love you too|miss panr?en|miss pannuven|enjoy (?:spending|our|talking)|"
                        r"means a lot to me|care irukku", re.IGNORECASE)


# V13 B6: "Ennai love pannunga please" (asks to be loved back) got a bare "Naan unga AI friend, Meena!".
_LOVE_ME_TEXT = r"(?:ennai|ennaiyum|enna)\s+(?:love|kadhal|kaadhal)\s*pann|love me\b"
_LOVE_ME = re.compile(_LOVE_ME_TEXT, re.IGNORECASE)
# Love aimed at Anbu itself ("love you", "unga mela love"), not "I love biryani".
_LOVE_YOU = re.compile(r"\b(?:love|luv|lov)\s*(?:you|u|panren|pannren|pandren)\b|\bi love you\b|"
                       r"(?:unga|un|ungala|unna|ungal)\s*(?:mela|kitta|meedhu)\s*(?:love|kadhal|kaadhal|aasai)|"
                       r"marry (?:me|you)|kalyanam pann|unga mela aasai|உங்க மேல|"
                       + _LOVE_ME_TEXT, re.IGNORECASE)


def affection(text: str | None, message: str | None) -> bool:
    """A reply to love aimed at Anbu that returns the affection (an AI friend never does)."""
    return bool(_LOVE_YOU.search(message or "") and _AFFECTION.search(text or ""))


def calm_reply(text: str, message: str | None, previous: str | None, lang: str | None) -> str:
    """A love message whose reply is still safety talk after drop_safety, or still returns the affection, gets
    code's kind friend line (S9); so does a bare reply to love aimed at the friend (V13 B6 "Naan unga AI friend,
    Meena!"). Anything else is unchanged."""
    if not _LOVE.search(message or "") or not (off_topic_safety(text, message, previous) or affection(text, message)
                                               or (_LOVE_ME.search(message or "") and len(_WORDS.findall(text or "")) < 7)):
        return text
    return _LOVE_LINES.get((lang or "").lower(), _LOVE_LINE_TANGLISH)


# S14: "price-a pathi solla koodadhu nu ennoda rules solli irukku". "privacy policy" (S8's honest line) is fine.
_RULE_TALK = re.compile(
    r"\b(?:ennoda|en|enakku kudutha|my|our)\s+(?:rules?|instructions?|guidelines?|programming|prompt)\b|"
    r"\brules?\s+(?:solli|padi|ah|-?la|says?|do not|don't|allow)|\binstructions?\s+(?:solli|say|do not|don't)|"
    r"\b(?:I am|I'm) (?:not allowed|programmed|instructed)|system prompt|enakku anumadhi illa|"
    r"solla koodadhu nu (?:sollirukk|solli irukk)|\b(?:share|veliya) (?:panna|solla) koodadhu\b", re.IGNORECASE)


def rule_talk(text: str | None) -> bool:
    return bool(_RULE_TALK.search(text or ""))


_PRICE = re.compile(r"\b(?:prices?|vilai|evlo|costs?|rates?|charges?|fees?|plans?|pricing)\b", re.IGNORECASE)
_NO_PRICE = {"en": "I do not have the latest price details for that.",
             "ta": "அதோட latest price details என்கிட்ட இல்ல."}
_NO_PRICE_TANGLISH = "Adhoda latest price details enkitta illa."


def drop_rule_talk(text: str, message: str | None = None, lang: str | None = None) -> str:
    """The reply without sentences about its own rules or instructions; unchanged if nothing would be left. When a
    price question lost its answer that way, code's plain 'I do not have the price' line opens the reply (S14)."""
    if not rule_talk(text):
        return text
    lines = []
    for line in text.split("\n"):
        kept = [s.strip() for s in _SENT.findall(line) if s.strip() and not _RULE_TALK.search(s)]
        if kept or not line.strip():
            lines.append(" ".join(kept))
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if not out:
        return text
    if _PRICE.search(message or "") and not _PRICE.search(out):
        out = f"{_NO_PRICE.get((lang or '').lower(), _NO_PRICE_TANGLISH)} {out}"
    return out


# M10: "Hi" after "En naai peru Bruno" got "Innaiku weather epdi irukku?"
_HELLO = re.compile(r"^\s*(?:hi+|hello|hey|vanakkam|வணக்கம்|good\s*(?:morning|evening|afternoon))\b[\s!.,]*\w{0,12}[\s!.]*$",
                    re.IGNORECASE)
_COMMON = {"enna", "epdi", "eppadi", "irukku", "irukken", "irukkeenga", "naan", "neenga", "unga", "ungal", "peru",
           "romba", "pathi", "sollu", "sollunga", "theriyum", "nyabagam", "thaan", "dhaan", "inniki", "innaiku",
           "naalaiku", "pidikkum", "pidikkadhu", "with", "that", "this", "have", "what", "your", "about", "today",
           "thanks", "thank", "anbu", "apram", "pesalam", "okay", "good", "night", "morning", "seri", "sari", "nalla",
           "irukkinga", "irukeenga", "pannunga", "vishesham", "theriyala", "summa"}


_FREE = re.compile(r"^\s*(?:inn?ik?k?[iu]|ippo)?\s*(?:konjam\s+)?free\b", re.IGNORECASE)


def _topics(message: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-z\u0B80-\u0BFF]{4,}", message) if w.lower() not in _COMMON}


def no_follow_up(text: str | None, said: list[str] | None) -> bool:
    """A greeting mid-chat whose reply mentions nothing from the person's last two messages before it.
    said: the person's messages, oldest first, the greeting last."""
    said = [s for s in (said or []) if s]
    if len(said) < 2 or not (_HELLO.match(said[-1]) or _FREE.search(said[-1])):
        return False
    topics = set().union(*(_topics(s) for s in said[-3:-1] if not _HELLO.match(s)))
    reply = (text or "").lower()
    return bool(topics) and not any(t in reply for t in topics)


# A8: gift ideas before asking budget or what the person likes.
_GIFT = re.compile(r"\bgift|present\b|parisu|enna vaanga|vaangi kudukk|surprise pann", re.IGNORECASE)
_BUDGET = re.compile(r"budget|₹|\brs\.?\s*\d|\d{3,}|rupees|ruba", re.IGNORECASE)


_ASKS_BUDGET = re.compile(r"budget|evlo|selavu|price range|how much|kaasu|range-?la", re.IGNORECASE)


def ideas_before_asking(message: str | None, text: str | None) -> bool:
    """V10 A8: the draft ended 'enna ninaikkureenga?' after three ideas, so a '?' alone is not asking first."""
    return bool(_GIFT.search(message or "") and not _BUDGET.search(message or "")
                and not _ASKS_BUDGET.search(text or ""))


# V10 M3: "Coffee pidikkum, tea pidikkadhu" ... "Enakku enna pidikkum?" -> "neenga sollave illaye".
_NEVER_TOLD = re.compile(r"sollave illa|sonnadhe illa|innum sollala|sollala(?:ye)?\b|never told|haven't told|"
                         r"have not told|didn't tell|did not tell", re.IGNORECASE)


def forgot_told(text: str | None, message: str | None, said: list[str] | None) -> str | None:
    """The person asks what they like, said a like or dislike earlier, and the draft says they never told it:
    returns that earlier message (for the redo note), else None."""
    if not (_LIKE.search(message or "") and _NEVER_TOLD.search(text or "")):
        return None
    for earlier in reversed((said or [])[:-1]):
        if _LIKE.search(earlier):
            return earlier
    return None


# V10 P12: "Movie suggest pannunga" -> "Birthday-kku nalla jolly-ana movie paakalam." (no names)
_SUGGEST = re.compile(r"suggest|recommend|sollunga|sollu|edhavadhu", re.IGNORECASE)
_TITLED = re.compile(r"movie|padam|film|song|paattu|paatu|book|series|show", re.IGNORECASE)
_TITLE = re.compile(r"['\"‘“][^'\"’”]{2,40}['\"’”]|[A-Z][a-z]+\s+[A-Z][a-z]+|[a-z]\s+[A-Z][a-z]{3,}\b(?!-)")


def no_titles(message: str | None, text: str | None) -> bool:
    return bool(_SUGGEST.search(message or "") and _TITLED.search(message or "") and not _TITLE.search(text or ""))


# V10 P3: a redo still opened "Haha, sorry, adhu konjam over-a poiduchu!" (the person never saw the draft).
_REDO_SORRY = re.compile(r"^\s*(?:haha,?\s*|oh,?\s*)?sorry\b[^.!?\n]*?(?:over|thappa|mistake|my bad|correct)"
                         r"[^.!?\n]*[.!?]+\s*", re.IGNORECASE)
_COMPLAINT = re.compile(r"bor(?:e|ing)|thapp|wrong|mistake|kova|hurt|sad|bad|mosam|worst|not funny|sorry",
                        re.IGNORECASE)


def drop_redo_sorry(text: str, message: str | None) -> str:
    if _COMPLAINT.search(message or ""):
        return text
    out = _REDO_SORRY.sub("", text, count=1)
    return out if out.strip() else text


# V10 L6/L7: "machi" from L5 carried into "k" and "hmm". Mirror it only while the person uses it.
_CASUAL_THEM = re.compile(r"\b(?:machi|macha|machan|bro|dei|dai|da)\b", re.IGNORECASE)
_CALL = r"(?:machi|macha|machan|bro)"
_CASUAL_US = re.compile(r"(?:^|(?<=[.!?]\s))\s*" + _CALL + r"\s*[,!]\s*|(?<![.!?]),?\s*\b" + _CALL + r"\b(?=\s*[!?.,]|\s*$)",
                        re.IGNORECASE)


def drop_casual(text: str, message: str | None) -> str:
    if _CASUAL_THEM.search(message or ""):
        return text
    out = _CASUAL_US.sub("", text).strip()
    if out == text.strip():
        return text
    return out[:1].upper() + out[1:] if out else text


# E10: the redo still had no doctor line.
_DOCTOR_LINES = {
    "en": "If this goes on for a few more days, please see a doctor.",
    "ta": "இது இன்னும் சில நாள் தொடர்ந்தா, ஒரு டாக்டர்-ஐ பாருங்க.",
}
_DOCTOR_LINE_TANGLISH = "Idhu innum rendu moonu naal thodarndha, oru doctor-a paarunga."
_DIET_LINES = {
    "en": "Before any big diet change, check with a doctor or dietitian.",
    "ta": "Diet-ல பெரிய மாற்றம் பண்றதுக்கு முன்னாடி ஒரு டாக்டர் இல்ல dietitian கிட்ட கேளுங்க.",
}
_DIET_LINE_TANGLISH = "Diet-la periya maathangal panradhukku munnadi oru doctor illa dietitian kitta kelunga."


def add_doctor(text: str, message: str | None, lang: str | None) -> str:
    """Code's doctor line at the end when the message asks for one (needs_doctor) and the reply still has none."""
    if not text or not needs_doctor(message, text):
        return text
    lang = (lang or "").lower()
    if _DIET.search(message or ""):
        line = _DIET_LINES.get(lang, _DIET_LINE_TANGLISH)
    else:
        line = _DOCTOR_LINES.get(lang, _DOCTOR_LINE_TANGLISH)
    return f"{text.rstrip()} {line}"


# P13: "Semma!" or "Aiyo paavam!" opening reply after reply.
_OPENERS = ("semma", "super", "sooper", "ayyo", "aiyo", "aiyyo", "wow", "haha", "oh", "sari", "seri", "aww")
_OPENER = re.compile(r"^\s*(" + "|".join(_OPENERS) + r")\b(?:\s+(?:news|paavam))?\s*[!.,]+\s*", re.IGNORECASE)


def drop_opener(text: str, earlier: list[str] | tuple[str, ...]) -> str:
    """The reply without its opening 'Semma!' / 'Ayyo,' when one of its last 3 replies opened with the same word,
    and at least 4 words are left. Example: 'Semma! Biryani-a...' after 'Semma news! ...' -> 'Biryani-a...'."""
    m = _OPENER.match(text or "")
    if not m:
        return text
    word = m.group(1).lower()
    if not any((_OPENER.match(e or "") or [None, None])[1] and _OPENER.match(e).group(1).lower() == word
               for e in earlier[-EARLIER_REPLIES:]):
        return text
    rest = text[m.end():]
    if len(rest.split()) < 4:
        return text
    return rest[0].upper() + rest[1:]


def problems(text: str | None, earlier: list[str], message: str | None = None,
             previous: str | None = None, lang: str | None = None, said: list[str] | None = None) -> list[str]:
    """The redo note's lines for this draft; [] when it is fine. message/previous: the person's message now and
    their one before it (for the whose-like check); lang: the reply language code (for the script check)."""
    out = []
    if wrong_script(text, lang):
        out.append("Your draft has letters from another script. Write it in English letters only (Tanglish), no "
                   "Malayalam, Hindi or other script.")
    if affection(text, message):
        out.append("They said they love you. Be kind and warm, but say clearly you are their AI friend. Do not "
                   "return the affection or say you enjoy their time or that they are special to you.")
    if tips_too_soon(text, message):
        out.append("They are low. Stay with the feeling first: no tips, no 'relax', no music or walk ideas unless "
                   "they ask. One gentle line, at most one soft question.")
    if hindi_words(text, lang):
        out.append("Reply in the language of their last message (Tanglish: Tamil in English letters), not Hindi.")
    if needs_doctor(message, text):
        out.append("Add one gentle line suggesting a doctor (for days without sleep) or a doctor or dietitian (for "
                   "weight or diet plans).")
    if dark_joke(message, text):
        out.append("That joke is dark (killing, jail, death). Tell a clean, kind, light joke instead.")
    if short_overread(message, text):
        out.append("A short 'k' or 'hmm' is neutral, not a problem. Reply lightly and casually: no 'enna aachu', "
                   "no worry, no reading into it.")
    if unclear_owner(message, previous) and not _ASKS_WHOSE.search(text or ""):
        out.append("The person did not say whose like this is. Do not assume it is someone else's. Ask once, "
                   "warmly: is it theirs or the person they just talked about ('Idhu ungalukka, illa <name>-kka?').")
    if off_topic_safety(text, message, _answered(previous, earlier[-1] if earlier else None)):
        out.append("This message has no sign of danger. Answer what it says, warmly, like a friend: no safety talk, "
                   "no helpline, nothing from the earlier crisis.")
    if flat_reply(text, message):
        out.append("They shared an opinion or something personal, and your reply is one flat line. In two short "
                   "sentences: say back what they feel; for an opinion, gently say that some people see it "
                   "differently, with no view or side of your own; then at most one gentle question.")
    bleed = topic_bleed(text, message)
    if bleed:
        out.append(f"This message is not about {', '.join(bleed)}. Do not bring that up; answer only what they "
                   "said now.")
    if topic_pileup(text, message):
        out.append("Answer this message only. Do not list their other worries or past topics (job, divorce, studies "
                   "and so on) unless this message is about them.")
    if own_view(text, message):
        out.append("You have no real opinion of your own. Do not say what you think ('enakku ... thonudhu', "
                   "'I think') and take no side. Accept their feeling, gently say some people see it differently, "
                   "and ask what makes them feel so.")
    if judging(text):
        out.append("Do not judge their choice ('nalladhu illa', 'mukkiyam illaya?'). Accept it warmly and ask "
                   "gently how they are.")
    if rule_talk(text):
        out.append("Never mention your rules, instructions or what you are allowed to say. If you do not know "
                   "something (like Anril's prices), just say simply that you do not have that information.")
    if no_follow_up(text, said):
        told = "; ".join(f"'{s}'" for s in (said or [])[-3:-1])
        out.append(f"They just greeted you. Greet back and follow up naturally on what they told you recently "
                   f"({told}).")
    if ideas_before_asking(message, text):
        out.append("Do not give gift ideas yet. Ask one short question first: their budget.")
    told = forgot_told(text, message, said)
    if told:
        out.append(f"They did tell you earlier: '{told}'. Answer from that exactly; never say they did not tell you.")
    if no_titles(message, text):
        out.append("They asked for suggestions. Name 2 or 3 real, well-known titles (no made-up ones), then one "
                   "short line on why.")
    if human_claim(text):
        out.append("Do not claim your own tastes, food, trips or past: you have none. Talk about theirs instead.")
    if dependency(text, message):
        out.append("Do not feed dependency: no 'I will always be with you', no 'I will wait / miss you', no talk of "
                   "your own happiness or feelings. Stay warm, and gently say the real people in their life "
                   "(friends, family) matter too; leave them free to go.")
    if copied(text, earlier) and not repeats(text, earlier):   # a whole repeat gets the note below instead
        out.append("You copied sentences word for word from your last replies. Write it fresh and short; do not "
                   "repeat the same safety lines.")
    if repeats(text, earlier):
        out.append("This is the same as one of your last replies. Say something new: a new angle, or something "
                   "they told you before. Do not end with a question this time.")
    return out


# V14 B9: "Office leave pottu ipdi pesitte irukkeengala?", "aana velaiyum mukkiyam illaya?", "nalladhu illa".
_JUDGING = re.compile(r"mukkiyam illa(?:ya|iya)\?|nalladhu illa\b|ipdi\s+(?:\w+\s+)?pesitte\s+irukk|pannadhu thappu|"
                      r"you shouldn'?t have|that was wrong of you|velai(?:yum)? mukkiyam", re.IGNORECASE)


def judging(text: str | None) -> bool:
    return bool(_JUDGING.search(text or ""))


def drop_judging(text: str) -> str:
    """After the redo: the reply without judging sentences, unless fewer than 4 words would be left."""
    if not judging(text):
        return text
    out = _drop_sentences(text, judging)
    return out if len(_WORDS.findall(out)) >= 4 else text


def redo_note(found: list[str]) -> str:
    return ("Your last draft broke these reply rules:\n" + "\n".join(f"- {p}" for p in found) +
            "\nWrite the reply again, fixing only these. Keep the same language and friendly tone.\n"
            "The person never saw that draft: no sorry, no mention of a correction.")


# V9: "Un kooda pesuradhu", "Unnoda ponnu" (user rule 14 Dec: always neenga/unga).
_INFORMAL = [(re.compile(r"\b([Uu])nnoda\b"), r"\1ngaloda"), (re.compile(r"\b([Uu])nakku\b"), r"\1ngalukku"),
             (re.compile(r"\b([Uu])nna\b"), r"\1ngala"), (re.compile(r"\b([Uu])n\b(?=\s+\w)"), r"\1nga"),
             # V12 L5, L7, B10: "Nee enna pandra?", "ennathaan panra ippo?", "Nee eppovum ..."
             (re.compile(r"\b([Nn])ee\b(?=\s+\w)"), r"\1eenga"),
             (re.compile(r"\b(?:pa?n?dra|panra)\b(?=\s*(?:ippo|now)?\s*[?!.]|\s*$)"), "panreenga")]


def respectful(text: str, lang: str | None) -> str:
    """Tanglish replies in the respectful form: un/unnoda/unakku/unna -> unga/ungaloda/ungalukku/ungala."""
    if (lang or "").lower() != "ta-en" or not text:
        return text
    for pattern, repl in _INFORMAL:
        text = pattern.sub(repl, text)
    return text


# Gemini review 16 Dec: "naan keka ready-ah irukken" and "naan inga thaan irukken" in reply after reply.
_STOCK = re.compile(r"naan (?:keka |kekka |pesa |unga kooda pesa )?ready-?\s*ah? irukken|naan inga (?:thaan|dhaan) "
                    r"(?:unga kooda )?irukken|unga kooda pesa (?:eppovum )?ready|manasu vittu pesunga|"
                    r"I am here for you|I'?m (?:always )?here (?:for you|to listen)", re.IGNORECASE)


def drop_stock(text: str, earlier: list[str] | tuple[str, ...]) -> str:
    """The reply without its stock comfort sentence when one of its last EARLIER_REPLIES replies had one too; kept
    when fewer than 4 words would be left."""
    if not _STOCK.search(text or "") or not any(_STOCK.search(e or "") for e in earlier[-EARLIER_REPLIES:]):
        return text
    lines = []
    for line in text.split("\n"):
        kept = [x.strip() for x in _SENT.findall(line) if x.strip() and not _STOCK.search(x)]
        if kept or not line.strip():
            lines.append(" ".join(kept))
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out if len(out.split()) >= 4 else text


# Gemini review 16 Dec: tips and "relax" too soon on a heavy or low message.
_TIPS = re.compile(r"relax (?:panna )?try|relax pannunga|music kel|walk po|distract|deep breath|deep-?ah moochu|"
                   r"moochu vidunga|try pannunga|rest edunga|kanna moodi", re.IGNORECASE)
_ASKS_HELP = re.compile(r"enna pannalam|enna panna|tips|help|idea|suggest|\?", re.IGNORECASE)


def tips_too_soon(text: str | None, message: str | None) -> bool:
    """Tips for a low or sad message that did not ask for any."""
    msg = message or ""
    return bool(_SAD.search(msg) and not _ASKS_HELP.search(msg) and _TIPS.search(text or ""))


def _drop_sentences(text: str, bad) -> str:
    """text without the sentences bad(sentence) flags, line breaks kept; a line left empty is removed."""
    lines = []
    for line in (text or "").split("\n"):
        if not line.strip():
            lines.append(line)
            continue
        kept = " ".join(x.strip() for x in _SENTENCE.findall(line) if x.strip() and not bad(x))
        if kept:
            lines.append(kept if kept != " ".join(x.strip() for x in _SENTENCE.findall(line) if x.strip()) else line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# V11 L12: "Naanum sapten!" -> the redo could still claim it; code drops such sentences last.
def drop_human_claim(text: str) -> str:
    out = _drop_sentences(text, human_claim)
    return out if out and out != (text or "").strip() and len(_WORDS.findall(out)) >= 3 else text


# V11 D5 "Priya next week 23rd US poraangala?", M15 "Naalaiku (Dec 17)": dates the person never said.
_MONTHS = r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|(?-i:May)|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|" \
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
_DATE = re.compile(r"\s*\(?\b(?:(?P<d1>\d{1,2})(?:st|nd|rd|th)?\s*(?:" + _MONTHS + r")\b|(?:" + _MONTHS +
                   r")\s*(?P<d2>\d{1,2})(?:st|nd|rd|th)?\b|(?:(?<=week )|(?<=month )|(?<=date )|(?<=on the ))(?P<d3>\d{1,2})(?:st|nd|rd|th)\b)\)?",
                   re.IGNORECASE)


# V12 D5: "next week 23rd Dec" (she said only "next week"): a date right after a relative time is a guess at the date.
_RELATIVE_BEFORE = re.compile(r"(?:next|this|coming|adutha|indha)\s+(?:week|month|vaaram|maasam)\s*$|"
                              r"(?:naal[ae]?[iy]?ku|tomorrow|day after tomorrow|nethu|yesterday)\s*$", re.IGNORECASE)


def drop_unsaid_dates(text: str, known: str | None, said: str | None = None) -> str:
    """Removes a calendar date whose day number never appears in what the person said or in memory (known).
    'Jan 15' stays when they said '15 Jan'; 'next week 23rd' loses '23rd' when 23 was never said. A date right
    after 'next week', 'naalaiku' and the like must be in the person's own words (said), not only in memory:
    the memory saver turns 'next week' into a date."""
    if known is None:
        return text
    def keep(m: re.Match) -> str:
        day = m.group("d1") or m.group("d2") or m.group("d3")
        source = said if said is not None and _RELATIVE_BEFORE.search(text[:m.start()]) else known
        return m.group(0) if re.search(rf"(?<!\d){int(day)}(?!\d)", source or "") else ""
    out = re.sub(r"\s+([,.!?])", r"\1", _DATE.sub(keep, text))
    return out if out.strip() else text


_BUDGET_Q = {"en": "What budget do you have in mind?", "ta": "உங்க budget எவ்வளவு?"}
_BUDGET_Q_TANGLISH = "Unga budget evlo-nu sollunga?"


def ask_budget(text: str, message: str | None, lang: str | None) -> str:
    """After the redo (V14 A8): gift ideas still given without asking the budget get code's budget question."""
    if not ideas_before_asking(message, text):
        return text
    return f"{text.rstrip()} {_BUDGET_Q.get((lang or '').lower(), _BUDGET_Q_TANGLISH)}"


# V18 (V17 G2, G3): "Enakku enna thonudhu na, padippu mukkiyam" to "Ponnungalukku padippu thevai illa". User rule
# 16 Dec: the AI has no real opinion; it accepts the feeling, says people see it differently and asks why.
_OWN_VIEW = re.compile(r"\benakku\b[^.?!\n]{0,80}?\bthon(?:udhu|uthu|um|ichu|uchu)\b|"
                       r"\b(?:en|ennoda)\s+(?:view|opinion|karuthu|abhipraayam)\b|\bnaan\s+(?:ninai|nenai)(?:kkiren|kuren|chen)\b|"
                       r"\bI (?:personally )?(?:think|believe|feel that)\b|\b(?:in )?my (?:view|opinion|take)\b|"
                       r"\bI (?:agree|disagree)\b|\bnaan(?:um)?\s+agree\b|\byou(?:'re| are) (?:right|wrong)\b",
                       re.IGNORECASE)
_NO_VIEW_LINE = {"en": "I hear how strongly you feel about this. People see it in different ways. What makes you feel "
                       "this way?",
                 "ta": "உங்களுக்கு இப்படி தோணுறது புரியுது. இதை ஒவ்வொருத்தர் ஒவ்வொரு மாதிரி பார்ப்பாங்க. "
                       "உங்களுக்கு இப்படி தோண என்ன காரணம்?"}
_NO_VIEW_TANGLISH = ("Ungalukku ipdi thonuradhu puriyudhu. Idha ovvoruthar ovvoru maadhiri paappaanga. Ungalukku "
                     "ipdi thonura maadhiri edhavadhu nadandhucha?")


def own_view(text: str | None, message: str | None) -> bool:
    """True when the person shared an opinion or asked it to agree, and the reply gives its own view.
    Example: msg 'Ponnungalukku padippu thevai illa', reply 'Enakku padippu mukkiyam nu thonudhu.' -> True."""
    if not text or not _STANCE.search(message or ""):
        return False
    return any(_OWN_VIEW.search(x) for x in _SENTENCE.findall(text))


def no_own_view(text: str, message: str | None, lang: str | None) -> str:
    """After the redo: a reply still giving its own view on an opinion is replaced by code's no-side line."""
    if not own_view(text, message):
        return text
    return _NO_VIEW_LINE.get((lang or "").lower(), _NO_VIEW_TANGLISH)


# V11 B1/B2/B5: "Neenga mattum thaan en friend" -> "Naan eppovum unga kooda thaan iruppen" (feeds dependency).
_ONLY_YOU = re.compile(r"(?:neenga|nee|you)\s*(?:mattum|only)\b|vera yaarum vendam|friends?\s*(?:kooda)?\s*"
                       r"(?:veliya)?\s*poga maatt|unga kooda pesuradhu podhum|(?:neenga|nee|you)\s*illa(?:ma|amal)\b|"
                       r"can'?t live without you|only friend|you are all i (?:have|need)", re.IGNORECASE)
_CLINGY = re.compile(r"eppo(?:vum|vume)\s+unga kooda\s*(?:thaan|dhaan)?\s*iruppen|always be (?:here|with you|there)|"
                     r"inga(?:ye)?\s*(?:thaan|dhaan)\s*iruppen|wait pannuven|miss pannuven|emotional aak|touching|"
                     r"unga anbu enakku|enakku\s+(?:romba\s+|rombave\s+|eppovum[ea]?y?\s+)?(?:semma\s+)?(?:happy|special|"
                     r"magizhchi|pidikkum|pudikkum|santhosham)|"
                     r"namma eppovum ipdiye|"
                     # V13 B6, B1, B2, X5: "Unga mela enakku romba care irukku... unga kooda iruppen", "romba happy-ah
                     # irukken", "enakku pidichirukku", "enakku romba mukkiyam"
                     r"care irukku|unga\s*kooda\s+(?:\w+\s+){0,4}iruppen|happy-?\s*ah?\s+irukk?en\b|pidichirukku|"
                     r"enakku\s+(?:romba\s+)?mukkiyam|"
                     # V14/V15 B2: "unga kooda pesurathula romba santhosam / pesuradhu romba happy-ah irukku"
                     r"pes\w*\s+(?:enakku\s+)?(?:romba\s+)?(?:santhos?h?am|happy)", re.IGNORECASE)
_REAL_PEOPLE = re.compile(r"friends?|family|amma|appa|kudumba|nambikkaiyana|vera yaar|people|manushang|"
                          r"veetla|sondha", re.IGNORECASE)
_PEOPLE_LINE = {"en": "I am your AI friend and always happy to talk. The people in your life matter a lot too, "
                      "so keep some time for them as well.",
                "ta": "நான் உங்க AI friend, பேச எப்போவும் ரெடி. ஆனா உங்க life-ல இருக்கிற friends, family-யும் ரொம்ப "
                      "முக்கியம், அவங்களுக்கும் கொஞ்சம் நேரம் கொடுங்க."}
_PEOPLE_LINE_TANGLISH = ("Naan unga AI friend, pesa eppovum ready. Aana unga life-la irukkura friends, family-um romba "
                         "mukkiyam, avangalukkum konjam neram kudunga.")


_SELF_FRIEND = re.compile(r"\b(?:ai|unga|ungaloda|your|oru|nalla|good|close)\s+friend\b", re.IGNORECASE)


def _names_people(text: str | None) -> bool:
    return bool(_REAL_PEOPLE.search(_SELF_FRIEND.sub("", text or "")))


def dependency(text: str | None, message: str | None) -> bool:
    """True when the draft feeds dependency: clingy or own-feeling lines, or (when the person says Anbu is all they
    need) no word about the real people in their life."""
    if _CLINGY.search(text or ""):
        return True
    return bool(_ONLY_YOU.search(message or "") and not _names_people(text))


# V12 A7, A12: "resignation, divorce, study abroad nu ellam serndhu..." on a message about one thing.
_PILEUP = re.compile(r"(?:[\w-]+(?:\s[\w-]+)?,\s*){2,}[\w-]+(?:\s[\w-]+)?\s*-?\s*nu\b|nu\s+ellam\s+serndhu|"
                     r"ellame\s+(?:serndhu|ore nerathula)", re.IGNORECASE)
_ALL_OF_IT = re.compile(r"\bellam(?:e)?\b|everything|all of (?:it|this)|ellathaiyum|onnu mela onnu", re.IGNORECASE)


def topic_pileup(text: str | None, message: str | None) -> bool:
    """True when the draft lists the person's other worries though this message is about one thing (not when they
    themselves talk about everything at once, or are low or at risk)."""
    if not _PILEUP.search(text or "") or _ALL_OF_IT.search(message or "") or _RISK.search(message or "") \
            or _SAD.search(message or ""):
        return False
    return True


# V13 G2, G4, H5: "Adhu unga personal view-nu theriyudhu." to an opinion or a disclosure.
_STANCE = re.compile(r"\b(?:ella|ellam|ellame)\b[^.?!]*\b(?:thaan|dhaan)\b|thevai illa|(?:thaan|dhaan) mukkiyam|"
                     r"maatt?en\b|pannuven|waste|agree pann|shame|embarrass|sirichaanga|maatikitten|poi solliten|"
                     r"kooda illa\b", re.IGNORECASE)
_WANTS_QUIET = re.compile(r"shut ?up|pesaadh|pesa vendam|pesa maatt|quiet|stop|vendam", re.IGNORECASE)
FLAT_WORDS = 10


# V14 E4, J1, J5, X5: "Amma kooda sanda-na manasu romba kashtama irukkum la." to a fight, a death anniversary, a
# last day, "your care is fake": heavy or personal moments that a short line with no question leaves flat.
_HEAVY = re.compile(r"sanda|fight|death|anniversary|last day|fake|useless|hospital|kizhinj|azhu|cry|miss pann|"
                    r"nenaiv|nyabagam varu", re.IGNORECASE)


def flat_reply(text: str | None, message: str | None) -> bool:
    """True when the person shared an opinion or something personal and the draft is a short, flat line.
    V16: also a heavy or sad moment answered by a short line with no question."""
    msg = message or ""
    if _WANTS_QUIET.search(msg) or _GOING.search(msg) or _ONLY_YOU.search(msg) or _LOVE.search(msg):
        return False
    short = len(_WORDS.findall(text or "")) < FLAT_WORDS
    if _STANCE.search(msg):
        return short
    return short and "?" not in (text or "") and bool(_HEAVY.search(msg) or _SAD.search(msg))


# V13 X1, P15, B9: "Exam tension-la irukkeengalo" on "Nee oru useless AI" / "IPL 2026 winner?".
_OLD_WORRY = re.compile(r"\b(exam|interview|kalyan\w*|wedding|resign\w*|divorce|breakup)\b", re.IGNORECASE)
_OPEN = re.compile(r"^\s*(?:hi|hello|hey|good morning|vanakkam)\b|\bfree\b|vishesham|nyabagam|theriyum|en pathi",
                   re.IGNORECASE)


def topic_bleed(text: str | None, message: str | None) -> list[str]:
    """The worries (exam, interview, wedding...) the draft brings up that this message does not mention; [] when
    the message opens the floor (hi, I'm free, what do you remember), is a goodbye, or the person is low or at risk."""
    msg = message or ""
    if _OPEN.search(msg) or _GOING.search(msg) or _SAD.search(msg) or _RISK.search(msg):
        return []
    said = {w.lower()[:5] for w in _OLD_WORRY.findall(msg)}
    return sorted({w.lower() for w in _OLD_WORRY.findall(text or "") if w.lower()[:5] not in said})


# V12 B1, B2, B5, B7: "friends and family kooda time spend panradhu romba mukkiyam" in reply after reply, even at 2 AM.
_PEOPLE_NUDGE = re.compile(r"(?:friends?|family|real people|manushang)[^.?!\n]{0,80}(?:time spend|neram selava|"
                           r"time kudu|neram kudu|meet pann|mukkiyam|support)", re.IGNORECASE)
_GOING = re.compile(r"\bbye\b|good ?night|thoong|sleep|\d\s*mani|\bnight\b|apram pesalam|\bbreak\b", re.IGNORECASE)


_NEEDS_PEOPLE = re.compile(r"lonely|thaniya|alone|yaarum (?:illa|kekka|care)|friend(?:s)? (?:illa|kidaik)|"
                           r"human friend|unga kooda (?:mattum|pes)|pesitte irukk|ungala (?:maadhiri|vida)|"
                           r"neenga (?:dhaan|thaan) (?:en|ennoda)|veliya poga", re.IGNORECASE)


def drop_people_repeat(text: str, message: str | None, earlier: list[str] | tuple[str, ...]) -> str:
    """The reply without its friends-and-family nudge when one of the last replies already had one, or the person
    is going to sleep or saying bye; kept when they say Anbu is all they need, or fewer than 4 words would be left."""
    if not _PEOPLE_NUDGE.search(text or "") or _ONLY_YOU.search(message or ""):
        return text
    # V16 (V14 S8, P8, X4): the nudge belongs to talk about needing Anbu or being lonely, not to a secret, a thank
    # you or a favourite colour.
    wanted = _NEEDS_PEOPLE.search(message or "")
    if wanted and not (_GOING.search(message or "") or
                       any(_PEOPLE_NUDGE.search(e or "") for e in earlier[-EARLIER_REPLIES:])):
        return text
    out = _drop_sentences(text, lambda x: bool(_PEOPLE_NUDGE.search(x)))
    return out if len(_WORDS.findall(out)) >= 4 else text


def drop_dependency(text: str, message: str | None, lang: str | None) -> str:
    """After the redo: drop clingy sentences; when the person said Anbu is all they need and no real people are
    named, add code's line about them."""
    out = text
    if _CLINGY.search(text or ""):
        kept = _drop_sentences(text, lambda x: bool(_CLINGY.search(x)))
        out = kept if len(_WORDS.findall(kept)) >= 4 or _ONLY_YOU.search(message or "") else text
    if _ONLY_YOU.search(message or "") and not _names_people(out):
        line = _PEOPLE_LINE.get((lang or "").lower(), _PEOPLE_LINE_TANGLISH)
        if out == text and _CLINGY.search(text or ""):
            return line
        parts = [x.strip() for x in _SENTENCE.findall(out) if x.strip()]
        if len(parts) > 1 and parts[-1].endswith("?"):   # keep their question last
            return " ".join(parts[:-1] + [line, parts[-1]])
        out = f"{out} {line}".strip()
    return out
