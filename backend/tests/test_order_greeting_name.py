"""Who order messages greet (orders._first_name, used by orders.compose and the purchase,
stock-ask and course messages). Names in Tamil Nadu often start with an initial ("R Karthik",
"P. Sudha", "S P Anand"), and some with a title ("Dr Anitha"): the greeting must use the name,
never "Vanakkam R"."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import orders


@pytest.mark.parametrize("name, greet", [
    ("Priya Sharma", "Priya"),
    ("Priya", "Priya"),
    ("  priya  ", "priya"),
    # an initial (or two) before the name
    ("R Karthik", "Karthik"),
    ("P. Sudha", "Sudha"),
    ("S P Anand", "Anand"),
    ("G.  Nithya", "Nithya"),
    ("G.K. Vasanth", "Vasanth"),
    ("GK Vasanth", "Vasanth"),
    # a tag in capitals before the name, as QA writes "TEST Priya"
    ("TEST Priya", "Priya"),
    # a title stays with the name
    ("Dr Anitha", "Dr Anitha"),
    ("Dr. Thomas Joseph", "Dr. Thomas"),
    ("Mrs Jaya", "Mrs Jaya"),
    # a name typed all in capitals is still a name
    ("PRIYA SHARMA", "PRIYA"),
    ("OM PRAKASH", "OM"),
    # letterless bits (zero-width marks, emoji) are skipped
    ("‌‌ ‌ Kalidas", "Kalidas"),
    ("🌸 Meena", "Meena"),
    # nothing usable
    ("", "there"),
    (None, "there"),
    ("!", "there"),
    ("R K", "there"),
])
def test_greeting_uses_the_name_not_an_initial(name, greet):
    assert orders._first_name(name) == greet


@pytest.mark.parametrize("module", ["booking_messages", "customer_feedback", "fee_plans", "comeback_offer"])
@pytest.mark.parametrize("name, greet", [
    ("R Karthik", "Karthik"),
    ("Dr Anitha", "Dr Anitha"),
    ("​ Priya\nRaman", "Priya"),
    ("​‮", "there"),
])
def test_every_customer_message_greets_the_same_way(module, name, greet):
    """Bookings, feedback asks, fee reminders and comeback offers use the order rule too."""
    import importlib
    helper = importlib.import_module(f"app.services.{module}")._first_name
    assert helper(name) == greet
    assert orders._first_name(name) == greet
