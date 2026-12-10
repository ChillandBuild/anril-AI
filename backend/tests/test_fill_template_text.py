"""Chats show a template message the way the customer got it (Prem, 2026-12-11).

Exact words when saved; real words already in content kept as they are; an old message saved only as a
"[Template: name]" label shows a best guess ({{1}} = the customer's name, other blanks "…"), marked
template_text_guess so the chat can say the values may differ.
"""
from app.routes.leads import _fill_template_text


class _Fake:
    def __init__(self, templates):
        self.templates = templates
        self.table_name = None

    def table(self, name):
        self.table_name = name
        return self

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        self.data = self.templates if self.table_name == "message_templates" else []
        return self


BODY = "Vanakkam {{1}}! Unga order {{2}} ready. {{3}} pay pannunga."
DB = _Fake([{"name": "order_ready", "body_text": BODY}])


def test_saved_words_are_kept():
    msgs = [{"content": "[Template: order_ready]", "template_text": "exact words"}]
    out = _fill_template_text(DB, "t1", "l1", msgs, lead_name="Suresh")
    assert out[0]["template_text"] == "exact words"
    assert not out[0].get("template_text_guess")
    assert out[0]["template_name"] == "order_ready"


def test_label_only_is_a_marked_best_guess():
    msgs = [{"content": "[Template Broadcast: order_ready]", "template_text": None}]
    out = _fill_template_text(DB, "t1", "l1", msgs, lead_name="Suresh")
    assert out[0]["template_text"] == "Vanakkam Suresh! Unga order … ready. … pay pannunga."
    assert out[0]["template_text_guess"] is True
    assert out[0]["template_name"] == "order_ready"


def test_auto_message_label_is_filled_too():
    msgs = [{"content": "[Auto-message: order_ready]"}]
    out = _fill_template_text(DB, "t1", "l1", msgs, lead_name="Suresh")
    assert out[0]["template_text_guess"] is True


def test_real_words_in_content_are_exact():
    msgs = [{"content": "Vanakkam Suresh! Unga order #4521 ready.", "template_name": "order_ready"}]
    out = _fill_template_text(DB, "t1", "l1", msgs, lead_name="Suresh")
    assert out[0]["template_text"] == "Vanakkam Suresh! Unga order #4521 ready."
    assert not out[0].get("template_text_guess")


def test_plain_chat_message_untouched():
    msgs = [{"content": "Hello", "template_text": None}]
    out = _fill_template_text(DB, "t1", "l1", msgs, lead_name="Suresh")
    assert out[0].get("template_text") is None and "template_name" not in out[0]
