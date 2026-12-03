from unittest.mock import patch

from app.services import ai_reply, choices

_ITEM = {"id": "item-1", "name": "Kurta"}


def _run(reply, item_ids, *, enabled=True, lead_id="lead-1", item=_ITEM):
    with patch("app.services.shop_settings.get_shop_settings", return_value={"enabled": enabled}), \
         patch("app.services.shop_links.issue_token", return_value="tok") as issue, \
         patch("app.services.shop_catalog.ready_item", return_value=item):
        out = ai_reply._with_product_link(reply, "t1", lead_id, item_ids, object())
    return out, issue


def test_link_added_for_single_product():
    out, _ = _run("Here is the kurta.", ["item-1"])
    assert out.startswith("Here is the kurta.\n\n")
    assert out.endswith("/shop/tok/p/item-1")


def test_same_item_twice_still_single():
    out, _ = _run("Here.", ["item-1", "item-1"])
    assert out.endswith("/shop/tok/p/item-1")


def test_no_link_for_two_products():
    out, issue = _run("Two.", ["item-1", "item-2"])
    assert out == "Two."
    issue.assert_not_called()


def test_no_link_when_shop_off():
    out, _ = _run("Hi.", ["item-1"], enabled=False)
    assert out == "Hi."


def test_no_link_when_reply_has_url():
    out, _ = _run("See https://example.com/x", ["item-1"])
    assert out == "See https://example.com/x"


def test_no_link_without_lead_or_ready_item_or_reply():
    assert _run("Hi.", ["item-1"], lead_id=None)[0] == "Hi."
    assert _run("Hi.", ["item-1"], item=None)[0] == "Hi."
    assert _run("", ["item-1"])[0] == ""


def test_never_raises():
    with patch("app.services.shop_settings.get_shop_settings", side_effect=RuntimeError("boom")):
        assert ai_reply._with_product_link("Hi.", "t1", "l1", ["item-1"], object()) == "Hi."


def test_split_link_labels_shop_url_view_product():
    link = choices.split_link("Here it is https://shop.example.com/shop/tok/p/item-1")
    assert link.label == "View product"
    assert link.body == "Here it is"
    tamil = choices.split_link("இதோ பாருங்கள் https://shop.example.com/shop/tok/p/item-1")
    assert tamil.label == "பொருளைப் பார்க்க"
    other = choices.split_link("안녕하세요 https://shop.example.com/shop/tok/p/item-1")
    assert other.label == "View product"


def test_split_link_payment_label_unchanged():
    assert choices.split_link("Pay https://rzp.io/i/abc").label == "Pay now"
    assert choices.split_link("Info https://example.com/page").label == "Open link"


# Pins source order: a script-mismatch rewrite must never be able to drop or alter the appended URL.
def test_call_site_runs_after_script_rewrite():
    import inspect
    src = inspect.getsource(ai_reply)
    assert src.count("_with_product_link(reply_text,") == 1
    assert src.index("regenerated = (await _llm_chat") < src.index("_with_product_link(reply_text,")
    assert src.index("deal_outcome.quote_text}\".strip()") < src.index("_with_product_link(reply_text,")


def test_call_site_is_whatsapp_only():
    import inspect
    src = inspect.getsource(ai_reply)
    i = src.index("_with_product_link(reply_text,")
    assert '(channel or "whatsapp") == "whatsapp"' in src[i - 200:i]
