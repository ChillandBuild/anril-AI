"""Is a phone's GPS reading inside the office? Uses the GPS accuracy the phone reports instead of a fixed line:
  inside   distance + accuracy <= circle radius   (surely inside)
  outside  distance - accuracy >  circle radius   (surely outside: a check-in is refused)
  unsure   anything in between                    (marked, but flagged for the manager)
An office can have several circles (big sites, two gates). The best circle counts."""
from app.staff_attendance import clock, db, netaddr

FARTHEST_M = 20_000_000  # half way around the earth: no GPS is less exact than that


def office_for(company: dict, staff: dict) -> dict | None:
    """The office a person belongs to: their branch, or the first office when none is set."""
    if staff["branch_id"]:
        return db.branch(company["id"], staff["branch_id"])
    return next(iter(db.branches(company["id"])), None)


def circles_for(cid: int, branch: dict) -> list[dict]:
    """The office's own map point plus any extra circles saved for it."""
    return [{k: branch[k] for k in ("name", "lat", "lng", "radius_m")}, *db.circles(cid, branch["id"])]


def sent(body: dict) -> tuple[float | None, float | None, int]:
    """(lat, lng, accuracy in metres) as a phone sent them; lat and lng None = no usable location. The pages are open to the
    internet, so a value can be anything: text, true, a list, 1e999."""
    accuracy = min(FARTHEST_M, max(0, clock.half_up(clock.number(body.get("accuracy")))))
    try:
        lat, lng = float(body.get("lat")), float(body.get("lng"))
    except (TypeError, ValueError, OverflowError):
        return None, None, accuracy
    return (lat, lng, accuracy) if abs(lat) <= 90 and abs(lng) <= 180 else (None, None, accuracy)


def place(cid: int, branch: dict, lat: float, lng: float, accuracy) -> dict:
    acc = max(0, clock.half_up(clock.number(accuracy)))
    distances = [(clock.distance_m(lat, lng, c["lat"], c["lng"]), c) for c in circles_for(cid, branch)]
    distance, circle = min(distances, key=lambda found: found[0] - found[1]["radius_m"])
    radius = circle["radius_m"]
    verdict = "inside" if distance + acc <= radius else "outside" if distance - acc > radius else "unsure"
    return {"verdict": verdict, "distance": distance, "accuracy": acc, "radius": radius, "circle": circle}


def office_match(company: dict, branch: dict, ip: str | None, *, touch: bool = True, t: int | None = None) -> bool:
    """Is this visitor on the office internet? The ONE matcher (check-in, its page, surprise answers): the owner's list
    (branches.office_ips) plus the networks learned for this office (officenet.py). A learned match keeps that network
    fresh (removed after 30 days unseen); touch=False for the page's display-only line."""
    if netaddr.matches(branch["office_ips"], ip):
        return True
    found = next((n for n in db.office_nets(company["id"], branch["id"]) if netaddr.matches([n["net"]], ip)), None)
    if found and touch:
        db.touch_office_net(company["id"], found["id"], clock.now() if t is None else t)
    return found is not None
