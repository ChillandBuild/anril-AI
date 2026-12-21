"""The addresses of our public pages, sent on WhatsApp: <Anril's website>/attendance/<page>/<token>.
  c  check-in / check-out     l  leave form     s  surprise check     me  the staff member's own dashboard
  screen  the office QR screen"""
from app.services.qr_links import frontend_base

BASE: str | None = None  # tests set it


def base() -> str:
    return BASE or frontend_base()


def url(page: str, token: str) -> str:
    return f"{base()}/attendance/{page}/{token}"


def panel(page: str = "") -> str:
    """The client's own pages, behind Anril's sign-in: panel(), panel("/staff"), panel("?from=2026-11-23")."""
    return f"{base()}/dashboard/staff-attendance{page}"
