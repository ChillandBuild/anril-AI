"""A saved group must hold exactly the people the All people list showed when it was saved."""
import pytest

from app.routes.leads import LeadFilters, _filtered_leads_query
from app.services import group_rules
from tests.fake_supabase import FakeSupabase

CM = "00000000-0000-0000-0000-0000000000c1"
B1 = "00000000-0000-0000-0000-0000000000b1"
B2 = "00000000-0000-0000-0000-0000000000b2"
CHOICES = ["qr", "google_ads", "meta_ad", "instant_form", "inbound", "organic", "broadcast", "upload"]


def _db():
    db = FakeSupabase()
    db.add("ad_campaigns", id=CM, tenant_id="t1", campaign_name="M", platform="meta")
    db.add("ad_campaigns", id="c-goog", tenant_id="t1", campaign_name="G", platform="google")
    rows = [
        ("L-qr", dict(source="qr")),
        ("L-google", dict(source="website", ad_campaign_id="c-goog")),
        ("L-meta", dict(source="whatsapp", ad_campaign_id=CM)),
        ("L-form", dict(source="meta_form")),
        ("L-inbound", dict(source="whatsapp")),
        ("L-upload", dict(source="upload")),
        ("L-bc", dict(source="manual")),
    ]
    for lid, extra in rows:
        db.add("leads", id=lid, tenant_id="t1", **extra)
    db.add("broadcast_recipients", id="r1", tenant_id="t1", broadcast_id=B1, lead_id="L-bc")
    db.add("broadcast_recipients", id="r2", tenant_id="t1", broadcast_id=B2, lead_id="L-upload")
    return db


def _ids(db, f):
    return sorted(r["id"] for r in _filtered_leads_query(db, {"tenant_id": "t1"}, f).execute().data)


def _group_ids(db, rule):
    parsed = group_rules.GroupRule(**rule).as_dict()
    f = group_rules.apply_rule(LeadFilters(), parsed)
    return [] if f is None else _ids(db, f)


@pytest.mark.parametrize("choice", CHOICES)
def test_group_from_came_from_matches_the_list(choice):
    db = _db()
    listed = _ids(db, LeadFilters(came_from=choice))
    assert listed, choice
    assert _group_ids(db, {"came_from": choice}) == listed


def test_group_meta_ad_with_campaign_matches_the_list():
    db = _db()
    listed = _ids(db, LeadFilters(came_from="meta_ad", ad_campaign_id=CM))
    assert listed == ["L-meta"]
    assert _group_ids(db, {"came_from": "meta_ad", "ad_campaign_id": CM}) == listed


def test_group_broadcast_with_id_matches_the_list():
    db = _db()
    assert _group_ids(db, {"came_from": "broadcast", "broadcast_id": B1}) == ["L-bc"]


def test_old_source_filter_broadcast_without_id_is_anyone_sent_a_broadcast():
    db = _db()
    assert _group_ids(db, {"source_filter": "broadcast"}) == ["L-bc", "L-upload"]


def test_old_source_filter_groups_still_work():
    db = _db()
    assert _group_ids(db, {"source_filter": "meta_ads"}) == ["L-meta"]
