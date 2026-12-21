"""Internet addresses of the office WiFi check. The recorded calls of the old app (golden.py) cover the rest."""
import pytest

from app.staff_attendance import netaddr


@pytest.mark.parametrize("text", ["192.0.2.44", " 203.0.113.0/24 ", "2001:db8::7", "2401:4900:1c2a:5f00::/64", "::ffff:1.2.3.4"])
def test_an_address_or_a_range_can_be_saved(text):
    assert netaddr.parse(text)


@pytest.mark.parametrize("text", ["", None, "my wifi", "1.2.3", "1.2.3.256", "1.2.3.4/", "1.2.3.4/33", "1.2.3.4/24/1", "1.2.3.4/x",
                                  "12345::1", "1::2::3", "2401:4900:1c2a:5f00::/129"])
def test_anything_else_is_refused(text):
    assert netaddr.parse(text) is None


def test_ipv4_is_exact_or_a_range_and_ipv6_is_the_first_64_bits():
    assert netaddr.matches("198.51.100.7, 203.0.113.0/24", "203.0.113.77")
    assert not netaddr.matches("203.0.113.10", "203.0.113.11")
    assert netaddr.matches(["2401:4900:1c2a:5f00::9"], "2401:4900:1c2a:5f00:ffff::2")
    assert not netaddr.matches("::/0", "203.0.113.10")
    assert not netaddr.matches("", "203.0.113.10") and not netaddr.matches("203.0.113.10", None)
