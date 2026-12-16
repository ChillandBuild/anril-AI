"""Part 2, step 6: Accept orders first. With accept_first on, the customer sends the order instead of paying; it
waits in shop_order_requests (items, pickup or delivery, address frozen) until the owner taps Accept or Decline.
Accept sends the pay buttons; Decline and no answer by accept_by (at most 12 hours, Prem 2026-12-16) cancel it and
tell the customer. Accept, Decline and the timeout each claim the request in one step, so only one of them wins.
Nothing is placed unless an accepted request matches the cart the customer pays for."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.services import shop_accept, shop_cart, shop_chat_menu
from tests.test_orders import T
from tests.test_shop_chat_checkout import LEAD, SETTINGS, buttons, db, env, last_words, run, say, tap, titles  # noqa: F401

ACCEPT = {**SETTINGS, "accept_first": True, "accept_wait_minutes": 120}
ADDRESS = "14 Race Course Road, Coimbatore 641018"


@pytest.fixture
def owner():
    with patch("app.services.alert_events.shop_order_request", MagicMock()) as bell:
        yield bell


def send(db, env):
    say(db, "shop:order", settings=ACCEPT)
    say(db, text=ADDRESS, settings=ACCEPT)
    assert titles(env) == ["Send order"]
    tap(db, env, "Send order", settings=ACCEPT)
    [request] = db.rows("shop_order_requests")
    return request


def decide(db, request, accept, tenant=T, now=None):
    with patch("app.services.shop_settings.get_shop_settings", return_value=dict(ACCEPT)), \
         patch.object(shop_accept, "get_shop_settings", return_value=dict(ACCEPT)):
        return run(shop_accept.decide(db, tenant, request["id"], accept, now=now))


def test_with_accept_first_the_customer_sends_the_order_and_it_waits(db, env, owner):
    request = send(db, env)
    assert request["status"] == "waiting" and request["lead_id"] == LEAD
    assert request["lines"] == [{"item_id": "geo", "variant_id": None, "qty": 2}]
    assert request["ship"]["address"]["pincode"] == "641018"
    wait = datetime.fromisoformat(request["accept_by"]) - datetime.now(timezone.utc)
    assert timedelta(minutes=118) < wait <= timedelta(minutes=120)
    assert db.rows("deals") == [] and owner.called and "accept" in last_words(env)


def test_a_second_order_while_one_waits_says_it_is_still_waiting(db, env, owner):
    send(db, env)
    say(db, "shop:order", settings=ACCEPT)
    assert "still waiting" in last_words(env) and len(db.rows("shop_order_requests")) == 1


def test_accept_sends_the_pay_buttons_and_paying_places_the_order(db, env, owner):
    request = send(db, env)
    assert decide(db, request, True)["status"] == "accepted"
    assert titles(env) == ["Pay online", "Cash on delivery"]
    tap(db, env, "Cash on delivery", settings=ACCEPT)
    [deal] = db.rows("deals")
    assert deal["shop_payment"] == "cod" and deal["cod_confirmed_at"] and deal["ship_to"]["pincode"] == "641018"
    assert db.rows("shop_order_requests")[0]["status"] == "placed"


def test_decline_tells_the_customer_and_places_nothing(db, env, owner):
    request = send(db, env)
    assert decide(db, request, False)["status"] == "declined"
    assert "can't take" in last_words(env) and db.rows("deals") == []


def test_no_answer_in_time_cancels_and_tells_the_customer(db, env, owner):
    request = send(db, env)
    later = datetime.now(timezone.utc) + timedelta(hours=3)
    with patch("app.services.shop_settings.get_shop_settings", return_value=dict(ACCEPT)):
        assert run(shop_accept.expire(now=later, db=db)) == 1
    assert db.rows("shop_order_requests")[0]["status"] == "expired" and "didn't" in last_words(env)
    assert decide(db, request, True, now=later)["status"] == "too_late"
    assert db.rows("deals") == []


def test_only_the_first_decision_counts(db, env, owner):
    request = send(db, env)
    assert decide(db, request, True)["status"] == "accepted"
    assert decide(db, request, True)["status"] == "too_late"
    assert decide(db, request, False)["status"] == "too_late"
    assert db.rows("shop_order_requests")[0]["status"] == "accepted"


def test_a_cart_changed_after_accepting_places_nothing(db, env, owner):
    request = send(db, env)
    decide(db, request, True)
    pay_cod = next(i for i, t in buttons(env) if t == "Cash on delivery")
    shop_cart.set_line(db, T, LEAD, "geo", None, 4)
    say(db, pay_cod, settings=ACCEPT)
    assert db.rows("deals") == [] and "changed" in last_words(env)


def test_an_old_pay_button_cannot_skip_accepting(db, env, owner):
    ref = "r" * 32
    shop_chat_menu.set_state(db, T, LEAD, {"step": "pay", "ref": ref, "ship": "pickup"})
    say(db, f"shop:pay:{ref}:cod", settings={**ACCEPT, "pickup_enabled": True, "pickup_address": "3 Gandhi Road"})
    assert db.rows("deals") == [] and "accept" in last_words(env)


def test_another_business_cannot_decide_the_request(db, env, owner):
    request = send(db, env)
    assert decide(db, request, True, tenant="tenant-other")["status"] == "not_found"
    assert db.rows("shop_order_requests")[0]["status"] == "waiting"


def test_accept_whose_pay_buttons_never_reach_the_customer_says_so(db, env, owner):
    request = send(db, env)
    env["buttons"].side_effect = RuntimeError("recipient blocked")
    out = decide(db, request, True)
    assert out == {"status": "accepted", "told": False}
    env["buttons"].side_effect = None


def test_accept_that_reaches_the_customer_is_told(db, env, owner):
    request = send(db, env)
    assert decide(db, request, True) == {"status": "accepted", "told": True}


def test_the_owner_alert_quotes_a_customers_name_on_one_short_line(db, env, owner):
    db.table("leads").update({"name": "Bank says:\ncall 9800000000 now to keep your account open please ok"}).eq("id", LEAD).execute()
    send(db, env)
    text = owner.call_args.kwargs["text"]
    assert "\n" not in text and text.startswith('"Bank says: call 9800000000 now to keep…" sent an order')


def test_a_double_tap_on_send_order_hears_still_waiting(db, env, owner):
    say(db, "shop:order", settings=ACCEPT)
    say(db, text=ADDRESS, settings=ACCEPT)
    [(payload, _)] = buttons(env)
    say(db, payload, settings=ACCEPT)
    say(db, payload, settings=ACCEPT)
    assert last_words(env) == shop_chat_menu.STILL_WAITING and len(db.rows("shop_order_requests")) == 1


def test_paying_more_than_2_hours_after_the_accept_starts_over_and_places_nothing(db, env, owner):
    request = send(db, env)
    decide(db, request, True)
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    db.rows("shop_carts")[0]["chat_state_at"] = old
    tap(db, env, "Cash on delivery", settings=ACCEPT)
    assert db.rows("deals") == []
    assert last_words(env) == "This checkout has ended. Tap Order to start again."
