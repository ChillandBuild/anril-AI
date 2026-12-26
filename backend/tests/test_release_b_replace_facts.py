"""A newer fact takes the old one's place, and the memory writer is told not to turn address words into relations.

The writer here is scripted, so this proves the plumbing: what the writer is told, what its labels do, and what
stays. Whether a real writer labels real chats well is a paid check, not this file."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

os.environ["MEM0_TELEMETRY"] = "false"
os.environ.setdefault("MEM0_DIR", tempfile.mkdtemp(prefix="anril-mem0-test-"))
pytest.importorskip("mem0")

from app.companion.memory_v3 import memory_rules
from app.companion.release_b_engines.contract import Exchange, Owner, WriterSelection
from app.companion.release_b_engines.mem0_engine import Mem0ReleaseBEngine
from app.companion.release_b_engines.upkeep import UpkeepStore, retire_replaced
from tests.release_b_engine_fakes import FakeProviderCalls

OWNER = Owner("tenant-a", "agent-a", "user-a", "conv-1")
WRITER = WriterSelection(mode="single", single_model_id="vendor/selected-writer")
DAY = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)


@pytest.fixture(params=["local", "postgres"])
def store(request, tmp_path):
    if request.param == "local":
        engine, upkeep = Mem0ReleaseBEngine.open_local(tmp_path / "m"), UpkeepStore(tmp_path / "upkeep.db")
    else:
        target = request.getfixturevalue("pg_target")
        engine, upkeep = Mem0ReleaseBEngine.open_production(target), UpkeepStore(target)
    yield engine, upkeep
    engine.close()
    upkeep.close()


class Person:
    """One person's chat: every message comes with exactly what the writer answers."""

    def __init__(self, store, owner=OWNER):
        self.engine, self.upkeep = store
        self.owner, self.n, self.prompts, self.blocked = owner, 0, [], set()

    def says(self, *items, day=0, said_on="2026-03-01", retire=True, words=None, check=True):
        self.n += 1

        def answer(messages, model_id, role):
            self.prompts.append(messages[-1]["content"])
            made = [i(messages[-1]["content"]) if callable(i) else i for i in items]
            return json.dumps({"memory": made})

        out = self.engine.save_exchanges(
            self.owner, [Exchange(f"ex-{self.n}", words or f"message {self.n}", "Okay.", DAY + timedelta(days=day),
                                  "Asia/Kolkata", said_on)], writer=WRITER, calls=FakeProviderCalls(answer))
        assert not check or out.status == ("stored" if items else "nothing_to_store"), out
        return self.retire() if retire else 0

    def retire(self):
        return retire_replaced(self.engine, self.owner, self.upkeep, run_id="r", now=DAY.timestamp(),
                               is_blocked=lambda text, when: text in self.blocked)

    @property
    def live(self):
        return sorted(r.text for r in self.engine.list_records(self.owner))

    @property
    def kept_copies(self):
        return sorted(r["text"] for r in self.upkeep.archived(self.owner))


def fact(text, slot=None, **more):
    return {"text": text, "attributed_to": "user", **({"slot": slot} if slot else {}), **more}


def replacing(text, old, **more):
    """The writer names the shown memory by the number Mem0 gave it in the prompt, and says nothing in it still holds."""
    more = {"still_true": "", **more}
    def build(prompt):
        shown = json.loads(prompt.split("## Existing Memories\n")[1].split("\n\n## New Messages")[0])
        return fact(text, replaces=[next(m["id"] for m in shown if m["text"] == old)], **more)
    return build


@pytest.fixture
def person(store):
    return Person(store)


# --- what the writer is told --------------------------------------------------------------------------------

@pytest.mark.parametrize("said_on", ["2026-03-01", None])
def test_the_writer_is_told_to_keep_address_words_as_written(person, said_on):
    person.says(fact("Has a dog"), said_on=said_on)
    rules = person.prompts[0].split("## Custom Instructions\n")[1]
    assert "Name a relation" in rules and "only when the person stated it" in rules
    assert "thambi" not in rules.lower()   # the word the paid check looks at is never handed to the writer


def test_the_writer_is_told_to_say_who_a_nickname_means_only_when_it_is_clear(person):
    person.says(fact("Has a dog"))
    rules = person.prompts[0].split("## Custom Instructions\n")[1]
    assert "say who it is as well" in rules and "If it is not clear, keep only the word" in rules
    assert "the user's child" not in rules   # writers copy examples, and this one would invent a family tie
    assert "friend" not in rules             # one paid run turned "Machan" into "friend" with that word in the example


def test_the_writer_sees_the_earlier_messages_that_make_a_nickname_clear(person):
    person.says(fact("Has a small child"))
    person.says(fact("Likes tea"), day=1)
    earlier = person.prompts[1].split("## Last k Messages\n")[1].split("\n\n## ")[0]
    assert "message 1" in earlier and "Has a small child" in person.prompts[1].split("## Existing Memories\n")[1]


def test_the_writer_is_told_to_say_lives_in_and_not_home_city(person):
    """Luna copied the label's name: "home city is Chennai" can be read as the place someone comes from."""
    person.says(fact("Has a dog"))
    rules = person.prompts[0].split("## Custom Instructions\n")[1]
    assert "never put a label's name in the memory text" in rules
    assert 'Write "Lives in Pune", never "home city is Pune"' in rules


def test_a_hometown_the_person_names_keeps_their_word_and_is_not_where_they_live(person):
    person.says(fact("Has a dog"))
    rules = person.prompts[0].split("## Custom Instructions\n")[1]
    assert "A hometown or native place the user names keeps that word and gets no slot" in rules


def test_rules_already_passed_in_are_kept_beside_ours(person):
    import mem0.memory.main as mm
    from app.companion.memory_v3.mem0_native import anril_rules

    with anril_rules():
        prompt = mm.generate_additive_extraction_prompt(new_messages="hi", custom_instructions="Never save birth details.")
    assert "Never save birth details." in prompt and "Name a relation" in prompt


def test_mem0_used_outside_this_memory_system_is_told_nothing_new(person):
    """The older Mem0 host and the evaluation tools share the process. Their writer prompt stays as it was."""
    import mem0.memory.main as mm

    person.says(fact("Has a dog"))
    assert "Custom Instructions" not in mm.generate_additive_extraction_prompt(new_messages="hi")


# --- one current value ---------------------------------------------------------------------------------------

def test_a_child_never_replaces_another_child(person):
    person.says(fact("Has a son", "children"))
    person.says(fact("Has a daughter", "children"), day=1)
    assert person.live == ["Has a daughter", "Has a son"] and person.kept_copies == []


@pytest.mark.parametrize("slot", ["name", "birth_date", "birth_time", "birth_place", "home_city", "job", "studies",
                                  "marital_status"])
def test_a_new_value_replaces_the_old_one_and_a_copy_is_kept(person, slot):
    person.says(fact("Old value", slot), fact("Likes tea"))
    person.says(fact("New value", slot), day=1)
    assert person.live == ["Likes tea", "New value"]
    assert [(r["text"], r["reason"]) for r in person.upkeep.archived(OWNER)] == [("Old value", "superseded")]


def test_a_visit_without_a_label_replaces_nothing(person):
    person.says(fact("Lives in Chennai", "home_city"))
    person.says(fact("Visited Bengaluru"), day=1)
    assert person.live == ["Lives in Chennai", "Visited Bengaluru"]


def test_a_message_that_arrives_late_never_wins(person):
    person.says(fact("Lives in Coimbatore", "home_city"), day=5)
    person.says(fact("Lives in Chennai", "home_city"), day=1)
    assert person.live == ["Lives in Coimbatore"]


def test_two_values_from_one_message_both_stay(person):
    person.says(fact("Lives in Chennai", "home_city"), fact("Lives in Pune", "home_city"))
    assert person.live == ["Lives in Chennai", "Lives in Pune"]


def test_going_back_to_an_old_value_works(person):
    for day, city in enumerate(("Chennai", "Pune", "Chennai")):
        person.says(fact(f"Lives in {city}", "home_city"), day=day)
    assert person.live == ["Lives in Chennai"]


@pytest.mark.parametrize("label", ["planet", 7, None, ["home_city"], {"a": 1}])
def test_a_nonsense_label_still_saves_the_memory(person, label):
    person.says(fact("Lives in Chennai", "home_city"))
    person.says({"text": "Likes jazz", "attributed_to": "user", "slot": label, "replaces": label}, day=1)
    assert person.live == ["Likes jazz", "Lives in Chennai"]


def test_what_the_assistant_said_replaces_nothing(person):
    person.says(fact("Lives in Chennai", "home_city"))
    person.says({"text": "Lives in Pune", "attributed_to": "assistant", "slot": "home_city", "replaces": ["0"]}, day=1)
    assert person.live == ["Lives in Chennai", "Lives in Pune"]


# --- a memory the writer names ------------------------------------------------------------------------------

def test_a_changed_preference_replaces_the_one_the_writer_names(person):
    person.says(fact("Wants to be called Kavi"), fact("Likes tea"))
    person.says(replacing("Wants to be called Kavya", "Wants to be called Kavi"), day=1)
    assert person.live == ["Likes tea", "Wants to be called Kavya"]
    assert person.kept_copies == ["Wants to be called Kavi"]


def test_a_late_message_loses_to_the_newer_memory_it_names(person):
    person.says(fact("Wants to be called Kavya"), day=5)
    person.says(replacing("Wants to be called Kavi", "Wants to be called Kavya"), day=1)
    assert person.live == ["Wants to be called Kavya"]


def test_only_a_memory_the_writer_was_shown_can_be_named(person):
    person.says(fact("Likes tea"))
    person.says(fact("Likes jazz", replaces=["99", "Likes tea", -1]), day=1)
    assert person.live == ["Likes jazz", "Likes tea"]


# --- a memory that is only half out of date -----------------------------------------------------------------

BOTH = "User is currently in Coimbatore, and their hometown is Karaikudi."
HOME = "Hometown is Karaikudi"


def test_the_part_that_is_still_true_is_saved_again_and_the_old_memory_goes(person):
    person.says(fact(BOTH), fact("Likes tea"))
    person.says(replacing("Lives in Trichy", BOTH, slot="home_city", still_true=HOME), day=1)
    assert person.live == [HOME, "Likes tea", "Lives in Trichy"] and person.kept_copies == [BOTH]
    assert person.retire() == 0


@pytest.mark.parametrize("answer", [None, 7, ["x"], "Lives in Trichy", "Hometown is Madurai", "Owns two cats"])
def test_the_old_memory_stays_when_the_writer_does_not_say_what_is_still_true(person, answer):
    """No answer, nonsense, the new fact itself, or something the old memory never said."""
    person.says(fact(BOTH))
    person.says(replacing("Lives in Trichy", BOTH, still_true=answer), day=1)
    assert person.live == ["Lives in Trichy", BOTH] and person.kept_copies == []


MOVED = "User is currently in Madurai and is originally from Thanjavur."


def test_a_still_true_part_that_only_repeats_the_word_user_is_accepted(person):
    """What Luna answered in the paid test: the old memory's own subject, then an unbroken piece of it."""
    person.says(fact(MOVED))
    person.says(replacing("Lives in Salem", MOVED, still_true="User is originally from Thanjavur."), day=1)
    assert person.live == ["Lives in Salem", "User is originally from Thanjavur."] and person.kept_copies == [MOVED]


@pytest.mark.parametrize("old, answer", [
    (MOVED, "User is originally from Thanjavur"),
    (MOVED, "The user is originally from Thanjavur"),
    (MOVED, "is originally from Thanjavur"),
    (BOTH, HOME),
    ("User works at a bank and has a brother in Canada.", "has a brother in Canada"),
    ("User's brother is a doctor and lives in Canada.", "User's brother is a doctor"),
    ("User's brother is ill and the user lives in Pune", "the user lives in Pune"),        # says who it is about
    ("User's brother is a doctor and their mother is from Erode", "mother is from Erode"),
    ("User's city is Coimbatore and hometown is Karaikudi", "hometown is Karaikudi"),
    ("The user follows a vegetarian diet and goes to the gym.", "User goes to the gym"),
    ("User works at a bank, but lives in Erode", "User lives in Erode"),
    ("User is a doctor and lives in Canada.", "User lives in Canada"),                     # their own work, no one else
    ("User is a doctor and lives in Canada.", "lives in Canada"),
    ("User moved with their family and is now in Salem.", "User is now in Salem"),
    ("User lived in Madurai and now works at a bank.", "User now works at a bank"),
    ("User works in Chennai and has a daughter.", "User has a daughter"),
    ("User lives in Erode and has a brother who is a doctor.", "User has a brother who is a doctor"),
    ("User has two children and works at a school.", "User works at a school"),
    ("User lives in Pune and likes it there, but works in Agra.", "User lives in Pune and likes it there"),
    ("User has had diabetes since 2019 and does not eat sugar.", "User does not eat sugar"),
    ("User is worried about Thambi and wants to meet a doctor.", "User wants to meet a doctor"),
    ("User lives in Madurai, Tamil Nadu, and will travel in May.", "User will travel in May"),
    ("User speaks Tamil and English and works at a bank.", "User works at a bank"),
    ("User is called Thambi at home and lives in Erode.", "User lives in Erode"),
    ("User asked about a tour and needs a room for two.", "User needs a room for two"),
    ("User wants a remedy and was born at 6:15 am.", "User was born at 6:15 am"),
    ("User lives in Erode and might join the gym.", "User might join the gym"),
    ("User is worried and wants to meet a doctor.", "User wants to meet a doctor"),
    ("User is happy at work and lives in Erode.", "User lives in Erode"),
    ("User fell ill last May and takes a tablet daily.", "User takes a tablet daily"),
    ("User finished a diploma in 2019 but never found a job.", "User never found a job"),
    ("User visited Ravi in hospital and brought fruit.", "User brought fruit"),
    ("User asked about the loan and lives in Canada.", "User lives in Canada"),
    ("User works in Pune and lives with their parents.", "User lives with their parents"),
    ("User lives in Erode and started yoga this month.", "User started yoga this month"),
    ("User keeps Pongal in Madurai but did not travel this January.", "User did not travel this January"),
    ("User's wife runs a bakery, but User works at night.", "User works at night"),
    ("User got married in Salem and lives in a rented house.", "User lives in a rented house"),
    ("User likes Tamil songs and learns the veena.", "User learns the veena"),
    ("User paid the school fees on Monday and has no dues now.", "User has no dues now"),
])
def test_the_users_own_later_half_is_what_is_left(old, answer):
    assert memory_rules._left_over([answer], old) == answer


@pytest.mark.parametrize("old, answer", [
    ("User lives with their mother, who is from Thanjavur.", "User is from Thanjavur"),
    ("User lives in Salem and their mother is from Thanjavur.", "User is from Thanjavur"),
    ("User has a brother who is a doctor and lives in Canada.", "User lives in Canada"),
    ("User has a cousin, a doctor, and lives in Canada.", "User lives in Canada"),
    ("User's brother is a doctor and lives in Canada.", "lives in Canada"),                # the same without "User"
    ("User has a brother who is a doctor and lives in Canada.", "lives in Canada"),
    ("User lives in Salem and their mother is from Thanjavur.", "is from Thanjavur"),
    ("User's brother is a doctor and moved to Canada.", "moved to Canada"),
    ("User has a brother who went to Canada.", "went to Canada"),
    ("User's brother is a doctor and currently lives in Canada.", "currently lives in Canada"),
    ("User works at a bank that is in Pune.", "is in Pune"),
    ("User's brother is a doctor and lives in Canada.", "User lives in Canada"),
    ("User’s brother is a doctor and lives in Canada.", "User lives in Canada"),
    ("User says Ravi is a doctor and lives in Canada.", "User lives in Canada"),
    ("User calls Thambi daily and is in Salem.", "User is in Salem"),
    ("User is in Madurai. Ravi is ill and lives in Salem.", "User lives in Salem"),       # another sentence
    ("User is in Madurai; Ravi is ill and lives in Salem", "User lives in Salem"),
    ("User plans to sell the car and move to Canada", "User move to Canada"),              # only a plan
    ("User wishes the house was bigger", "User was bigger"),
    ("User hopes the shop opens soon and makes money", "User makes money"),                # the shop does
    ("User is sad because the shop failed and is closed", "User is closed"),
    ("User is worried the shop is empty and has no staff", "User has no staff"),
    ("User works at a bank and Ravi runs a shop and lives in Canada", "User lives in Canada"),
    ("User works at a bank, Ravi runs a shop and lives in Canada", "User lives in Canada"),
    ("User works at a bank and their brother runs a shop and lives in Canada", "User lives in Canada"),
    ("User will move if the office agrees and pays the rent", "User pays the rent"),
    ("User wants the house cleaned and painted blue", "User painted blue"),
    ("User plans to sell the car and now move to Canada", "User now move to Canada"),
    ("User wonders whether the medicine works and is safe", "User is safe"),
    ("User asked about Ravi, who is ill and lives in Erode", "User lives in Erode"),
    ("User asked if the shop opens early and sells milk", "User sells milk"),
    ("User is worried Ravi lost the job and lives in Canada", "User lives in Canada"),       # Ravi may live there
    ("User is glad their shop opened and makes money", "User makes money"),
    ("User was upset Ravi left and moved to Canada", "User moved to Canada"),
    ("User keeps cash aside in case the factory shuts and stops wages", "User stops wages"),
    ("User will join a gym and will run a race, according to Uma", "User will run a race, according to Uma"),
    ("User supposes the clinic lost the file and is closed", "User is closed"),              # a second one acts
    ("User guesses Ravi opened a shop and sells milk", "User sells milk"),
    ("User guesses the factory shuts early and pays less", "User pays less"),
    ("User guesses the factory shuts and pays less", "User pays less"),
    ("User pretends the factory shuts early and pays less", "User pays less"),
    ("User pretends Ravi opened a shop and sells milk", "User sells milk"),
    ("User pretends business is good and has no staff", "User has no staff"),
    ("User is sad business stopped and makes no money", "User makes no money"),
    ("User has rested since rain stopped and is closed", "User is closed"),
    ("User sells milk; shop opens early and makes money", "User makes money"),
    ("User works at a bank and their brother swam home and lives in Canada", "User lives in Canada"),
    ("User's shop opens early and sells milk", "User sells milk"),
    ("User lives in Pune. Ravi runs a shop and lives in Canada", "User lives in Canada"),
    ("User has a brother, Ravi, and lives in Canada", "User lives in Canada"),
    ("User has rested since the shop closed and sells milk", "User sells milk"),
    ("User works at a bank and their brother flew home and lives in Canada", "User lives in Canada"),
    ("User is from Agra and works at a bank; Ravi is ill", "User works at a bank; Ravi is ill"),
    ("User's brother is a doctor and his wife is from Erode", "wife is from Erode"),
    ("User lives in Pune and moved there in 2024.", "User moved there in 2024"),             # where is "there"?
    ("User lives in Pune and moved there in 2024.", "moved there in 2024"),
    ("User visited Ravi in hospital and brought him fruit.", "User brought him fruit"),
    ("User adopted a puppy and wakes at six to walk it.", "User wakes at six to walk it"),
    ("User met Ravi and likes his shop.", "User likes his shop"),
    ("User bought a flat and rents this to a friend.", "User rents this to a friend"),
    ("User has two daughters in school and worries about their college fees.", "User worries about their college fees"),
    ("User asked about the loan Ravi took and lives in Canada", "User lives in Canada"),
    ("User asked for the shop Ravi opened and lives in Canada", "User lives in Canada"),
    (MOVED, "User is in Thanjavur"),                                                       # words picked out
    (MOVED, "User is currently in Thanjavur"),
    (MOVED, "Mother is originally from Thanjavur"),
    (MOVED, "User " + MOVED),
    ("User likes tea", "User User likes tea"),
    ("User likes tea", "User likes tea and likes tea"),
    ("User", "User User User"),
])
def test_a_part_that_may_be_about_someone_else_or_was_pieced_together_is_refused(old, answer):
    assert memory_rules._left_over([answer], old) is None


def test_the_same_part_with_and_without_the_word_user_is_no_disagreement():
    both = ["is originally from Thanjavur", "User is originally from Thanjavur"]
    assert memory_rules._left_over(both, MOVED) in both


def test_a_naming_without_the_field_at_all_keeps_the_old_memory(person):
    person.says(fact(BOTH))
    person.says(fact("Lives in Trichy", replaces=["0"]), day=1)
    assert person.live == ["Lives in Trichy", BOTH]


def test_a_still_true_part_the_writer_also_saved_is_not_stored_twice(person):
    person.says(fact(BOTH))
    person.says(replacing("Lives in Trichy", BOTH, still_true=HOME), fact(HOME + "."), day=1)
    assert person.live == [HOME + ".", "Lives in Trichy"] and person.kept_copies == [BOTH]


def test_a_still_true_part_already_held_by_another_memory_is_enough(person):
    person.says(fact(BOTH), fact(HOME))
    person.says(replacing("Lives in Trichy", BOTH, still_true=HOME), day=1)
    assert person.live == [HOME, "Lives in Trichy"] and person.kept_copies == [BOTH]


def test_two_memories_that_disagree_about_what_is_left_keep_the_old_one(person):
    person.says(fact(BOTH))
    person.says(replacing("Lives in Trichy", BOTH, still_true=HOME),
                replacing("Moved to Trichy", BOTH, still_true="User is currently in Coimbatore"), day=1)
    assert BOTH in person.live


def test_one_memory_saying_nothing_is_left_does_not_beat_one_that_names_a_part(person):
    person.says(fact(BOTH))
    person.says(replacing("Moved to Trichy", BOTH), replacing("Lives in Trichy", BOTH, still_true=HOME), day=1)
    assert person.live == [HOME, "Lives in Trichy", "Moved to Trichy"]


def test_the_old_memory_stays_if_the_still_true_part_was_not_stored(person, monkeypatch):
    person.says(fact(BOTH))
    store = person.engine._runtime.engine._memory.vector_store
    insert = store.insert

    def losing(vectors, payloads=None, ids=None):
        if any(p["data"] == HOME for p in payloads):
            raise RuntimeError("not stored")
        return insert(vectors=vectors, payloads=payloads, ids=ids)

    monkeypatch.setattr(store, "insert", losing)
    person.says(replacing("Lives in Trichy", BOTH, still_true=HOME), day=1, check=False)
    assert person.live == ["Lives in Trichy", BOTH] and person.kept_copies == []


def test_a_late_message_with_a_still_true_part_still_loses_to_the_newer_memory(person):
    person.says(fact(BOTH), day=5)
    person.says(replacing("Lives in Trichy", BOTH, still_true=HOME), day=1)
    assert person.live == [BOTH]


def test_the_writer_is_told_to_say_what_is_still_true(person):
    person.says(fact("Likes tea"))
    rules = person.prompts[0].split("## Custom Instructions")[1]
    assert '"still_true"' in rules and "fully or in part" in rules


# --- an address word the writer dropped ---------------------------------------------------------------------

def lost(person):
    return {r.text: r.lost_words for r in person.engine.list_records(person.owner)}


@pytest.mark.parametrize("said, saved, dropped", [
    ("Bro sollittaan indha varusham veedu vaanga vendaam nu", "User's brother told them not to buy a house", ["Bro"]),
    ("Sis sollittaal veedu vaanga vendaam nu", "User's sister told them not to buy a house", ["Sis"]),
    ("Bro sollittaan veedu vaanga vendaam nu", "User brought up buying a house", ["Bro"]),
    ("Bro sollittaan veedu vaanga vendaam nu", "Bro told the user not to buy a house", []),
    ("Thambi ku fever", "Thambi's fever worries the user", []),
    ("Thambiku fever", "Thambikku fever", []),
    ("Annavoda kalyanam", "The wedding is Anna's", []),
    ("Annavoda kalyanam", "The wedding of the user's brother", ["Annavoda"]),
    ("தம்பிக்கு காய்ச்சல்", "தம்பியின் காய்ச்சல் பற்றி கவலை", []),
    ("avana Thambi nu dhaan koopiduvom", "User has a son everyone calls “Thambi.”", []),      # curly quotes
    ("Thambi ku fever", "Thambi’s fever worries the user", []),
])
def test_a_word_that_only_starts_like_the_nickname_does_not_count_as_keeping_it(said, saved, dropped):
    assert memory_rules.lost_words(said, [saved]) == dropped


@pytest.mark.parametrize("words, text, dropped", [
    ("Machan sollittaan indha varusham veedu vaanga vendaam nu", "Their friend advised against a house", ("Machan",)),
    ("Kutty ku school poga aarambichadhula irundhu sali", "Their daughter catches colds since school began", ("Kutty",)),
    ("thambikku fever, bayama irukku", "Their younger brother has a fever", ("thambikku",)),
    ("குட்டிக்கு காய்ச்சல்", "Their child has a fever", ("குட்டிக்கு",)),
    ("Bhai ne bola job chhod do", "Their brother told them to quit", ("Bhai",)),
])
def test_a_dropped_address_word_is_flagged_and_the_memory_is_saved_as_it_is(person, words, text, dropped):
    person.says(fact(text), words=words)
    assert lost(person) == {text: dropped}


@pytest.mark.parametrize("words, text", [
    ("Thambi ku udanpirappu yogam iruka", "User asks whether Thambi will have a sibling"),   # kept
    ("thambikku fever", "Thambi has a fever"),                                               # kept, without its ending
    ("Anna, enakku job kidaikkuma?", "User is looking for a job"),                           # calling the assistant
    ("Anna enakku job kidaikkuma", "User is looking for a job"),
    ("Hi bro I got a job in Pune", "User got a job in Pune"),
    ("I got a job in Pune bro", "User got a job in Pune"),
    ("En anna ku kalyanam", "User's elder brother is getting married"),                      # they said whose
    ("My annual leave is in May", "User has annual leave in May"),                           # not the word at all
])
def test_a_kept_word_a_call_and_a_stated_relation_are_not_flagged(person, words, text):
    person.says(fact(text), words=words)
    assert lost(person) == {text: ()}


@pytest.mark.parametrize("said, dropped", [
    ("Thambi rendu naala saapidave maatengraan", ["Thambi"]),              # what he did comes later in the sentence
    ("Bayama irukku, Kutty innum hospital la irukkaan", ["Kutty"]),
    ("Akka neethu call panni sonnaanga", ["Akka"]),
    ("Machan romba naala velaiku poraan. Naan veetla dhaan", ["Machan"]),
    ("avana Thambi nu dhaan koopiduvom", ["Thambi"]),                      # what someone is called
    ("Anna, avan romba naala saapidave maatengraan", []),                  # calling the assistant
    ("Anna en paiyan rendu naala saapidave maatengraan", []),
    ("Anna avan rendu naala saapidave maatengraan", []),
    ("Bhai mera beta school nahi jaa raha", []),
    ("Bhai kal se meri dukaan band hai, pareshaan hoon", []),              # Hindi words that only look like verbs
    ("Anna indha maasam velai enakku dhaan kidaikkuma", []),
    ("Anna veedu vaanga naandhaan panam kudukkanum", []),
    ("Anna ennoda velai enna aagum. Boss kova pattaan", []),               # the next sentence is not about them
    ("Vaanga thambi nu solli koduthen", []),
])
def test_a_word_is_about_the_person_when_the_sentence_says_what_they_did(said, dropped):
    assert memory_rules.lost_words(said, ["User is worried"]) == dropped
    assert memory_rules.lost_words(said, ["User is worried about " + " ".join(dropped)]) == []


@pytest.mark.parametrize("text, odd", [
    ("User is now in Salem, replacing their previously stated current location in Madurai.", True),
    ("User eats fish; the existing memory's morning gym routine remains unchanged.", True),
    ("This updates the earlier memories about the job", True),
    ("Memory id 3 is no longer true", True),
    ("User has not stated a decision about the house", False),
    ("User has a poor memory and forgets names", False),
    ("User keeps a memory box of old photos", False),
    ("User previously lived in Chennai", False),
])
def test_a_memory_that_talks_about_our_records_is_seen(text, odd):
    assert memory_rules.talks_about_records(text) is odd


def test_only_the_persons_own_new_message_is_checked(person):
    person.says(fact("Likes tea"), words="Machan sollittaan tea nalladhu nu")
    person.says(fact("Likes jazz"), words="I like jazz")
    assert lost(person)["Likes jazz"] == ()


# --- forgetting, other people, a crash ----------------------------------------------------------------------

def test_a_forget_during_the_save_also_clears_the_kept_copy(person):
    person.says(fact("Lives in Chennai", "home_city"))
    person.blocked.add("Lives in Chennai")
    person.says(fact("Lives in Pune", "home_city"), day=1)
    assert person.live == ["Lives in Pune"] and person.kept_copies == []


def test_a_replacement_missed_by_a_crash_is_made_at_the_next_look(person):
    person.says(fact("Lives in Chennai", "home_city"))
    person.says(fact("Lives in Pune", "home_city"), day=1, retire=False)
    assert len(person.live) == 2
    assert person.retire() == 1 and person.live == ["Lives in Pune"]
    assert person.retire() == 0


def test_another_person_or_agent_is_never_touched(store):
    others = [Person(store, Owner("tenant-a", "agent-a", "user-b", "c")),
              Person(store, Owner("tenant-a", "agent-b", "user-a", "c"))]
    for other in others:
        other.says(fact("Lives in Chennai", "home_city"))
    Person(store).says(fact("Lives in Pune", "home_city"), day=1)
    assert [o.live for o in others] == [["Lives in Chennai"]] * 2
