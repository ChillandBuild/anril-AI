"""The lead note a website form leaves: the extra answers (website, city...) must reach the lead,
not only the send log."""
from app.services import auto_messages as svc


def test_website_note_lists_extra_fields_in_order():
    note = svc._note_text("Interested", "website", {
        "form": "Free AI website audit", "website": "example.com", "business_type": "Education", "city": "Madurai",
    })
    assert note == (
        "Interested (via website form)\nForm: Free AI website audit\nWebsite: example.com\n"
        "Business type: Education\nCity: Madurai"
    )


def test_website_note_without_extra_is_unchanged():
    assert svc._note_text("Interested", "website", {}) == "Interested (via website form)"


def test_api_note_ignores_extra():
    assert svc._note_text("Purchased", "api", {"amount": "999"}) == "Purchased (via API)"


def test_note_keeps_each_answer_on_its_own_line():
    # A visitor's line break must not fake another answer.
    assert svc._note_text("Interested", "website", {"city": "Salem\nWebsite: fake.com"}).splitlines() == [
        "Interested (via website form)", "City: Salem Website: fake.com",
    ]


def test_note_is_capped():
    extra = {f"field_{i}": "x" * 200 for i in range(20)}
    assert len(svc._note_text("Interested", "website", extra)) <= svc.MAX_NOTE_CHARS
