import json
from unittest.mock import MagicMock, patch


def _build_db(due_jobs, claimable_jobs, leads, callers, updates, enabled=True):
    # Memoize one mock per table name: the real supabase client returns fresh
    # builder objects per .table() call but a stable session/path per table, so
    # the two separate db.table("follow_up_jobs") selects must share one
    # side_effect list (due first, then claimable).
    cache: dict = {}

    def make_table(name):
        t = MagicMock()
        if name == "app_settings":
            t.select.return_value.eq.return_value.execute.return_value.data = [
                {"tenant_id": "t-1", "value": json.dumps({"enabled": enabled})}
            ]
        elif name == "follow_up_jobs":
            chain = t.select.return_value.eq.return_value.eq.return_value.eq.return_value.is_.return_value.lte.return_value.is_.return_value.limit.return_value
            chain.execute.side_effect = [MagicMock(data=due_jobs), MagicMock(data=claimable_jobs)]

            def _update(payload):
                upd = MagicMock()
                def _eq1(*a, **k):
                    inner = MagicMock()
                    def _eq2(*a2, **k2):
                        updates.append(payload)
                        res = MagicMock(); res.execute.return_value.data = [{"id": "x"}]; return res
                    inner.eq.side_effect = _eq2
                    return inner
                upd.eq.side_effect = _eq1
                return upd
            t.update.side_effect = _update
        elif name == "leads":
            def _eq(col, val):
                inner = MagicMock()
                inner.eq.return_value.maybe_single.return_value.execute.return_value.data = leads.get(val)
                return inner
            t.select.return_value.eq.side_effect = _eq
        elif name == "callers":
            def _eq(col, val):
                inner = MagicMock()
                inner.maybe_single.return_value.execute.return_value.data = callers.get(val)
                return inner
            t.select.return_value.eq.side_effect = _eq
        return t

    def table_selector(name):
        if name not in cache:
            cache[name] = make_table(name)
        return cache[name]

    db = MagicMock(); db.table.side_effect = table_selector
    return db


def _cfg(**over):
    base = {"claimable_threshold_minutes": 15, "claimable_audience": "telecallers_and_admin"}
    base.update(over)
    return base


def test_due_pass_pushes_to_assigned_and_sets_guard():
    from app.services import callback_notifications as cn
    updates, sent = [], []
    db = _build_db(
        [{"id": "j1", "lead_id": "l1"}], [],
        {"l1": {"id": "l1", "name": "Asha", "assigned_to": "c1"}},
        {"c1": {"user_id": "u1"}}, updates,
    )
    with patch.object(cn, "get_supabase", return_value=db), \
         patch.object(cn, "get_notification_config", return_value=_cfg()), \
         patch.object(cn, "notify_user", side_effect=lambda t, u, ty, *a, **k: sent.append((u, ty))), \
         patch.object(cn, "notify_callback_claimable") as claim:
        res = cn.process_callback_notifications()
    assert res["due"] == 1
    assert sent == [("u1", "callback_due")]
    assert any("due_notified_at" in u for u in updates)
    claim.assert_not_called()


def test_an_unowned_callback_is_offered_to_the_team_the_moment_it_is_due():
    # Ravi pressed 1 on a Bulk Calls campaign, nobody was assigned: there is no owner to push "due" to,
    # and no owner to wait 15 minutes for, so the "open to claim" push goes out now, once.
    from app.services import callback_notifications as cn
    updates = []
    db = _build_db(
        [{"id": "j3", "lead_id": "l3"}], [],
        {"l3": {"id": "l3", "name": "Ravi", "assigned_to": None}},
        {}, updates,
    )
    with patch.object(cn, "get_supabase", return_value=db), \
         patch.object(cn, "get_notification_config", return_value=_cfg()), \
         patch.object(cn, "notify_user") as nu, \
         patch.object(cn, "notify_callback_claimable") as claim:
        cn.process_callback_notifications()
    nu.assert_not_called()
    claim.assert_called_once()
    assert claim.call_args.kwargs["exclude_user_ids"] == []
    assert any("due_notified_at" in u and "claimable_notified_at" in u for u in updates)


def test_a_callback_whose_lead_is_gone_is_not_offered_to_the_team():
    from app.services import callback_notifications as cn
    updates = []
    db = _build_db([{"id": "j4", "lead_id": "gone"}], [], {}, {}, updates)
    with patch.object(cn, "get_supabase", return_value=db), \
         patch.object(cn, "get_notification_config", return_value=_cfg()), \
         patch.object(cn, "notify_user"), \
         patch.object(cn, "notify_callback_claimable") as claim:
        cn.process_callback_notifications()
    claim.assert_not_called()
    assert updates == [{"due_notified_at": updates[0]["due_notified_at"]}]


def test_claimable_pass_broadcasts_regardless_of_shift():
    from app.services import callback_notifications as cn
    updates = []
    db = _build_db(
        [], [{"id": "j2", "lead_id": "l2"}],
        {"l2": {"id": "l2", "name": "Ravi", "assigned_to": "c2"}},
        {"c2": {"user_id": "u2"}}, updates,
    )
    with patch.object(cn, "get_supabase", return_value=db), \
         patch.object(cn, "get_notification_config", return_value=_cfg(claimable_audience="admin_only")), \
         patch.object(cn, "notify_user"), \
         patch.object(cn, "notify_callback_claimable") as claim:
        res = cn.process_callback_notifications()
    assert res["claimable"] == 1
    claim.assert_called_once()
    assert claim.call_args.kwargs["audience"] == "admin_only"
    assert claim.call_args.kwargs["exclude_user_ids"] == ["u2"]
    assert any("claimable_notified_at" in u for u in updates)


def test_disabled_tenant_skipped():
    from app.services import callback_notifications as cn
    updates = []
    db = _build_db([{"id": "j", "lead_id": "l"}], [], {}, {}, updates, enabled=False)
    with patch.object(cn, "get_supabase", return_value=db), \
         patch.object(cn, "get_notification_config", return_value=_cfg()), \
         patch.object(cn, "notify_user") as nu, \
         patch.object(cn, "notify_callback_claimable") as claim:
        res = cn.process_callback_notifications()
    assert res == {"due": 0, "claimable": 0}
    nu.assert_not_called(); claim.assert_not_called()


def test_tenant_configs_come_from_one_app_settings_read():
    # Regression (2026-10-31): a get_telecalling_config call per tenant every minute was
    # ~13k app_settings requests a day. The tenant scan already returns every config.
    from app.services import callback_notifications as cn
    db = MagicMock()
    settings = db.table.return_value
    settings.select.return_value.eq.return_value.execute.return_value.data = [
        {"tenant_id": "t-1", "value": json.dumps({"enabled": False})},
        {"tenant_id": "t-2", "value": json.dumps({"enabled": False})},
        {"tenant_id": "t-3", "value": "{}"},
    ]
    with patch.object(cn, "get_supabase", return_value=db), \
         patch.object(cn, "get_notification_config") as ncfg:
        res = cn.process_callback_notifications()
    assert res == {"due": 0, "claimable": 0}
    settings.select.assert_called_once_with("tenant_id,value")
    ncfg.assert_not_called()


def test_tagged_rows_are_skipped():
    # A Bulk Calls "pressed 1" row (voice_campaign_id set) has its own alerts (interested_alerts.py):
    # the ordinary call-back passes must not touch it, however overdue it is.
    from datetime import datetime, timedelta, timezone
    from app.services import callback_notifications as cn
    from tests.fake_supabase import FakeSupabase

    db = FakeSupabase()
    db.add("app_settings", tenant_id="t-1", key="telecalling_config", value=json.dumps({"enabled": True}))
    db.add("leads", id="l-ravi", tenant_id="t-1", name="Ravi", assigned_to=None, deleted_at=None)
    overdue = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db.add("follow_up_jobs", id="j-tagged", tenant_id="t-1", lead_id="l-ravi", cadence="callback", status="pending",
           scheduled_for=overdue, voice_campaign_id="camp-1", due_notified_at=None, claimable_notified_at=None,
           reminder_notified_at=None, late_alerted_at=None)
    with patch.object(cn, "get_supabase", return_value=db), \
         patch.object(cn, "get_notification_config", return_value=_cfg()), \
         patch.object(cn, "notify_user") as nu, \
         patch.object(cn, "notify_callback_claimable") as claim:
        res = cn.process_callback_notifications()
    assert res == {"due": 0, "claimable": 0}
    nu.assert_not_called(); claim.assert_not_called()
    job = db.rows("follow_up_jobs")[0]
    assert job["due_notified_at"] is None and job["claimable_notified_at"] is None and job["late_alerted_at"] is None
