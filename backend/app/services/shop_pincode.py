"""Pincode -> city/state for the address form. Best effort: any failure is just None."""
import re

import httpx

_cache: dict[str, dict] = {}


def lookup(pin: str) -> dict | None:
    pin = (pin or "").strip()
    if not re.fullmatch(r"[1-9][0-9]{5}", pin):
        return None
    if pin in _cache:
        return _cache[pin]
    try:
        resp = httpx.get(f"https://api.postalpincode.in/pincode/{pin}", timeout=2.0)
        resp.raise_for_status()
        office = ((resp.json() or [{}])[0].get("PostOffice") or [None])[0]
        city, state = (office or {}).get("District"), (office or {}).get("State")
        if not city or not state:
            return None
    except Exception:
        return None
    _cache[pin] = {"city": city, "state": state}
    return _cache[pin]
