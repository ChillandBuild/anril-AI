"""Property units and course batches."""
import asyncio

from app.owner_wa.actions.base import Action, Done, Owner, Refused, Step, find, number_param, paise, rupees, text_param, whole


def _property(o: Owner, args: dict) -> dict:
    from app.services import properties
    return find(properties.list_properties(o.db, o.tenant_id, show_money=True), args.get("property"), what="property",
                param="property", name=lambda r: f"{r.get('name') or ''}",
                detail=lambda r: " · ".join(str(x) for x in (r.get("project"), r.get("bhk"), r.get("size_text")) if x))


def prepare_units(o: Owner, args: dict) -> Step:
    row, to = _property(o, args), whole(args, "units", "the units left")
    if row.get("units_total") is not None and to > int(row["units_total"]):
        raise Refused(f"{row['name']} has only {row['units_total']} units in all.")
    return _change(row, {"units_left": to}, f"{row['name']}: {_n(row.get('units_left'))} → {to} units left", "units left")


def prepare_property_price(o: Owner, args: dict) -> Step:
    row = _property(o, args)
    low = paise(args, "rupees_from", "the price")
    high = paise(args, "rupees_to", "the highest price") if args.get("rupees_to") is not None else low
    if high < low:
        low, high = high, low
    return _change(row, {"price_min_paise": low, "price_max_paise": high},
                   f"{row['name']}: {_range(row.get('price_min_paise'), row.get('price_max_paise'))} → {_range(low, high)}", "price")


def _n(value) -> str:
    return "not set" if value is None else str(value)


def _range(low, high) -> str:
    if low is None and high is None:
        return "no price"
    return rupees(low if low is not None else high) if low == high or None in (low, high) else f"{rupees(low)} to {rupees(high)}"


def _change(row: dict, to: dict, line: str, what: str) -> Step:
    was = {k: row.get(k) for k in to}
    if was == to:
        raise Refused(f"The {what} of {row['name']} is already that.")
    return Step({"id": row["id"], "name": row["name"], "was": was, "to": to, "what": what}, line)


async def run_property(o: Owner, p: dict) -> Done:
    from app.services import properties

    def save() -> Done:
        now = properties.get_property(o.db, o.tenant_id, p["id"], show_money=True)
        if {k: now.get(k) for k in p["was"]} != p["was"]:
            raise Refused(f"The {p['what']} of {p['name']} was changed in the meantime. Please send it again.")
        properties.update_property(o.db, o.tenant_id, p["id"], p["to"], show_money=True)
        return Done(f"{p['name']}: {p['what']} updated.", [{"name": "property_units", "params": {**p, "was": p["to"], "to": p["was"]}}])
    return await asyncio.to_thread(save)


def _batch(o: Owner, args: dict) -> dict:
    from app.services import courses
    rows = [{**b, "name": f"{c['name']} - {b['name']}"} for c in courses.list_courses(o.db, o.tenant_id, show_money=False)
            for b in c["batches"]]
    return find(rows, args.get("batch"), what="batch", param="batch", name=lambda r: r["name"],
                detail=lambda r: f"{r['seats_left']} seats left · {r['status']}")


def prepare_batch(o: Owner, args: dict) -> Step:
    row = _batch(o, args)
    status = args.get("status")
    if status in ("open", "full", "closed"):
        return _change({**row, "status": row["stored_status"]}, {"status": status},
                       f"{row['name']}: {row['stored_status']} → {status}", "status")
    to = whole(args, "seats", "the total seats", low=1)
    return _change(row, {"seats_total": to}, f"{row['name']}: {row['seats_total']} → {to} seats in all", "number of seats")


async def run_batch(o: Owner, p: dict) -> Done:
    from app.services import courses

    def save() -> Done:
        now = courses.get_batch(o.db, o.tenant_id, p["id"])
        if {k: now.get(k) for k in p["was"]} != p["was"]:
            raise Refused(f"{p['name']} was changed in the meantime. Please send it again.")
        courses.update_batch(o.db, o.tenant_id, p["id"], p["to"], allow_fee=False)
        return Done(f"{p['name']}: {p['what']} updated.", [{"name": "course_batch", "params": {**p, "was": p["to"], "to": p["was"]}}])
    return await asyncio.to_thread(save)


THE_PROPERTY = text_param("The property's name")

ACTIONS = [
    Action("property_units", "Change how many units of a property are left.", run_property, prepare_units,
           {"property": THE_PROPERTY, "units": number_param("Units left now")}, ("property", "units"), "property"),
    Action("property_price", "Change a property's price.", run_property, prepare_property_price,
           {"property": THE_PROPERTY, "rupees_from": number_param("Price in rupees (1 lakh = 100000, 1 crore = 10000000)"),
            "rupees_to": number_param("The highest price, only if the owner gave a range")}, ("property", "rupees_from"), "property"),
    Action("course_batch", "Mark a course batch open, full or closed, or change its total seats.", run_batch, prepare_batch,
           {"batch": text_param("The course and batch name"), "status": {"type": "string", "enum": ["open", "full", "closed"]},
            "seats": number_param("Total seats, only if the owner said a number")}, ("batch",), "courses"),
]
