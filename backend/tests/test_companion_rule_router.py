"""Tests for rule_router: selecting business rules by detected topic and small-talk flag."""
from app.companion.rule_router import ALWAYS, select_rules, tags_for

RULES = [
    "Always reply warmly.",
    "For marriage questions, ask about family preferences.",
    "Never give medical certainty.",
    "For health questions, advise seeing a doctor.",
]

RULE_TAGS = [
    {"rule": RULES[0], "tags": [ALWAYS]},
    {"rule": RULES[1], "tags": ["marriage"]},
    {"rule": RULES[2], "tags": [ALWAYS]},
    {"rule": RULES[3], "tags": ["health"]},
]


def test_marriage_message_gets_always_plus_marriage():
    selected = select_rules(RULES, RULE_TAGS, {"marriage"}, small_talk=False)
    assert selected == [RULES[0], RULES[1], RULES[2]]


def test_no_topic_gets_all_rules():
    assert select_rules(RULES, RULE_TAGS, set(), small_talk=False) == RULES


def test_small_talk_gets_only_always():
    assert select_rules(RULES, RULE_TAGS, {"marriage"}, small_talk=True) == [RULES[0], RULES[2]]
    assert select_rules(RULES, RULE_TAGS, set(), small_talk=True) == [RULES[0], RULES[2]]


def test_untagged_or_edited_rule_counts_as_always():
    edited = [RULES[0], "Edited marriage rule.", RULES[3]]
    assert tags_for("Edited marriage rule.", RULE_TAGS) == [ALWAYS]
    assert tags_for(RULES[0], []) == [ALWAYS]
    assert select_rules(edited, RULE_TAGS, {"health"}, small_talk=True) == [RULES[0], "Edited marriage rule."]


def test_order_kept():
    rules = ["r1", "r2", "r3", "r4"]
    tags = [
        {"rule": "r1", "tags": ["health"]},
        {"rule": "r2", "tags": ["marriage"]},
        {"rule": "r3", "tags": [ALWAYS]},
        {"rule": "r4", "tags": ["health", "money"]},
    ]
    assert select_rules(rules, tags, {"health", "marriage"}, small_talk=False) == ["r1", "r2", "r3", "r4"]
    assert select_rules(rules, tags, {"money"}, small_talk=False) == ["r3", "r4"]
