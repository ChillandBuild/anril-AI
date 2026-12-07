"""Tests for rule_tagger: JSON parsing, fallback to ['always'], and non-raising LLM wrapper."""
import asyncio

from app.companion import rule_tagger
from app.services import ai_reply


def test_parse_tags_maps_in_order():
    rules = ["Be warm.", "Marriage timing rule.", "Health and money advice."]
    topics = ["health", "marriage", "money"]
    raw = 'Here you go:\n{"tags": [["always"], ["marriage"], ["health", "money"]]}'
    assert rule_tagger.parse_tags(raw, rules, topics) == [
        {"rule": rules[0], "tags": ["always"]},
        {"rule": rules[1], "tags": ["marriage"]},
        {"rule": rules[2], "tags": ["health", "money"]},
    ]


def test_parse_tags_bad_tag_becomes_always():
    rules = ["Rule 1", "Rule 2", "Rule 3"]
    topics = ["marriage", "job"]
    raw = '{"tags": [["unknown_topic"], ["marriage", "bogus"]]}'
    assert rule_tagger.parse_tags(raw, rules, topics) == [
        {"rule": "Rule 1", "tags": ["always"]},
        {"rule": "Rule 2", "tags": ["marriage"]},
        {"rule": "Rule 3", "tags": ["always"]},
    ]


def test_parse_tags_bad_json_all_always(monkeypatch):
    rules = ["Rule A", "Rule B"]
    topics = ["marriage"]
    assert rule_tagger.parse_tags("not json at all", rules, topics) == [
        {"rule": "Rule A", "tags": ["always"]},
        {"rule": "Rule B", "tags": ["always"]},
    ]

    async def boom(*a, **kw):
        raise RuntimeError("llm down")

    monkeypatch.setattr(ai_reply, "_llm_chat", boom)
    assert asyncio.run(rule_tagger.tag_rules("t1", rules, topics)) == [
        {"rule": "Rule A", "tags": ["always"]},
        {"rule": "Rule B", "tags": ["always"]},
    ]
