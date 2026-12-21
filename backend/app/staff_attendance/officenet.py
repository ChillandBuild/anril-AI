"""Learning a changed office internet address. The office WiFi check matches the public address the check-in page is sent
from (location.office_match). A modem restart, a 4G backup router or a new prefix from the provider changes that address,
and then every check-in would be flagged "not on office WiFi" and alerted until the owner corrects the list. So the new
address is learned:
  3 different staff of one office, on one day, whose ONLY problem was the WiFi (GPS surely inside the circle, no same-GPS
  point, QR fine, location not weak) came from one new network (IPv4 address / IPv6 /64)
  → the network is saved for that office (office_nets), today's earlier marks from it are cleared, the owner is told once.
Never learned:
  - a private / loopback / carrier-NAT address (netaddr.is_public);
  - a network seen this week on an outside / refused / rejected mark of this company, or on ANY mark of another company: a
    wrong proxy setting makes every visitor show the proxy's address, from far away and for every company;
  - when someone of that office matched its list earlier today: a real change makes the old address go quiet; 3 people at
    home with a fake GPS app while colleagues match the real office must not teach their home WiFi.
Surprise answers do not teach, but they match learned networks. The owner's own list (branches.office_ips) is never changed
here."""
import functools
import logging

from app.staff_attendance import audit, clock, db, location, netaddr, notify

logger = logging.getLogger(__name__)

WIFI_FLAG = "Not on office WiFi"  # = the check-in flag; "only problem" = a mark whose flags are exactly this
STAFF_NEEDED, MAX_NETS, NOT_OFFICE_DAYS, UNSEEN_DAYS = 3, 8, 7, 30


def maybe_learn(company: dict, branch: dict | None, ip: str | None, mark_id: int, t: int) -> bool:
    """After a check-in / out mark from `ip` whose only flag is the WiFi. → True when the network was learned (that mark is
    then cleared too). Deciding and saving is one step per company, so two sends at once cannot learn twice."""
    if not branch or not netaddr.is_public(ip):
        return False
    with db.tx(f"net:{company['id']}"):
        news = _learn(company, branch, ip, mark_id, t)
    if news:
        try:
            notify.alert(company, news)
        except Exception:  # already learned and logged: a failed send must not stop the staff member's reply
            logger.exception("attendance: office address alert of company %s not sent", company["id"])
    return news is not None


def _learn(company: dict, branch: dict, ip: str, mark_id: int, t: int) -> str | None:
    """→ None (not learned), what to tell the owner (learned now), "" (a colleague's check-in taught it a moment ago)."""
    cid, net = company["id"], netaddr.net_of(ip)
    learned = db.office_nets(cid, branch["id"])
    if any(n["net"] == net for n in learned):
        _clear(cid, db.mark(cid, mark_id), net)
        return ""
    person = functools.cache(lambda staff_id: db.staff_by_id(cid, staff_id))

    @functools.cache
    def of_office(staff_id: int) -> bool:
        s = person(staff_id)
        return bool(s) and not s["field_staff"] and (location.office_for(company, s) or {}).get("id") == branch["id"]

    since = clock.unix_at(clock.ist(t)["day"], "00:00")
    if any(of_office(sid) for sid in db.wifi_hit_staff(cid, since)):
        return None  # the office's list still works today
    group = [m for m in db.wifi_only_misses(cid, since) if of_office(m["staff_id"]) and netaddr.net_of(m["ip"]) == net]
    staff_ids = list(dict.fromkeys(m["staff_id"] for m in group))
    if len(staff_ids) < STAFF_NEEDED:
        return None
    if any(netaddr.net_of(x) == net for x in db.not_office_ips(cid, t - NOT_OFFICE_DAYS * 86400)):
        return None

    if len(learned) >= MAX_NETS:  # full: the one least recently seen makes room
        old = min(learned, key=lambda n: n["last_seen_at"])
        db.delete_office_net(cid, old["id"])
        audit.log(cid, f"System ({MAX_NETS} learned, least recently seen replaced)", "Learned office WiFi address removed",
                  branch["name"], old["net"], "")
    n = len(staff_ids)
    db.add_office_net(cid, branch["id"], net, t, n)
    audit.log(cid, f"System (learned from {n} staff)", "Office WiFi address learned", branch["name"], "", net)
    for m in group:
        _clear(cid, m, net)
    earlier = sum(m["id"] != mark_id for m in group)
    names = ", ".join(person(sid)["name"] for sid in staff_ids)
    s, were = ("", "was") if earlier == 1 else ("s", "were")
    return (f"{branch['name']}: office internet address changed. Learned {net} from {n} staff checking in inside the office circle "
            f'({names}). The {earlier} earlier "not on office WiFi" mark{s} today from this address {were} the new address, not the '
            "staff: cleared. Wrong? Remove it on the Offices page.")


def _clear(cid: int, m: dict, net: str) -> None:
    db.update_mark(cid, m["id"], {"wifi_ok": 1, "flags": "", "review": "ok"})
    kind = "check-out" if m["kind"] == "out" else "check-in"
    audit.log(cid, "System (office WiFi address learned)", "Mark cleared: office WiFi address learned",
              f"{db.staff_by_id(cid, m['staff_id'])['name']} · {m['shift_day']} {kind}", WIFI_FLAG, net)


def prune(t: int) -> int:
    """Once a day: learned networks not seen for 30 days are removed (each logged). → how many"""
    stale = db.stale_office_nets(t - UNSEEN_DAYS * 86400)
    for n in stale:
        db.delete_office_net(n["company_id"], n["id"])
        audit.log(n["company_id"], f"System (not seen for {UNSEEN_DAYS} days)", "Learned office WiFi address removed",
                  n["branch_name"] or "", n["net"], "")
    return len(stale)
