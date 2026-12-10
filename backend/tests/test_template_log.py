"""template_log: what every template send saves on its chat row (migration 394).

Both ids (Anril's message_templates.id and Meta's), the name, and the exact words the customer got,
so the chat shows the real message and a message can be traced back to its template.
"""
from unittest.mock import MagicMock

from app.services.template_log import template_fields, template_fields_by_name, words_from_components

TPL = {"id": "tpl-uuid-1", "meta_template_id": "998877", "name": "order_ready",
       "body_text": "Vanakkam {{1}}! Unga order {{2}} ready."}


def test_fields_from_a_template_row():
    assert template_fields(TPL, words="Vanakkam Suresh! Unga order #4521 ready.") == {
        "template_id": "tpl-uuid-1", "meta_template_id": "998877", "template_name": "order_ready",
        "template_text": "Vanakkam Suresh! Unga order #4521 ready.",
    }


def test_fields_without_a_row_keep_the_name_and_words():
    assert template_fields(None, name="order_ready", words="hi") == {
        "template_id": None, "meta_template_id": None, "template_name": "order_ready", "template_text": "hi",
    }


def test_words_from_meta_components():
    components = [
        {"type": "header", "parameters": [{"type": "image", "image": {"link": "x"}}]},
        {"type": "body", "parameters": [{"type": "text", "text": "Suresh"}, {"type": "text", "text": "#4521"}]},
    ]
    assert words_from_components(TPL["body_text"], components) == "Vanakkam Suresh! Unga order #4521 ready."


def test_words_from_components_without_body_params_is_the_plain_body():
    assert words_from_components("Hello there", None) == "Hello there"


def _db_returning(rows):
    db = MagicMock()
    chain = db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value
    chain.execute.return_value.data = rows
    return db


def test_lookup_by_name_renders_values():
    db = _db_returning([TPL])
    out = template_fields_by_name(db, "t1", "order_ready", values=["Suresh", "#4521"])
    assert out["template_id"] == "tpl-uuid-1" and out["meta_template_id"] == "998877"
    assert out["template_text"] == "Vanakkam Suresh! Unga order #4521 ready."


def test_lookup_by_name_keeps_given_words():
    db = _db_returning([TPL])
    assert template_fields_by_name(db, "t1", "order_ready", words="exact")["template_text"] == "exact"


def test_unknown_template_still_saves_name_and_words():
    db = _db_returning([])
    assert template_fields_by_name(db, "t1", "gone", words="w") == {
        "template_id": None, "meta_template_id": None, "template_name": "gone", "template_text": "w",
    }


def test_lookup_failure_never_breaks_a_send():
    db = MagicMock()
    db.table.side_effect = RuntimeError("db down")
    assert template_fields_by_name(db, "t1", "order_ready", words="w")["template_text"] == "w"
