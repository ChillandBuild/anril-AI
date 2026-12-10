"""Every Meta Graph API call goes through one version constant (app/services/meta_graph.py).

v21.0 stops working on 21 Jan 2027. Before this, most calls were on v21.0 and a few on v25.0,
each file with its own hardcoded URL, so one Meta account was called on two versions at once.
"""
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
_VERSIONED_URL = re.compile(r"graph\.facebook\.com/v\d+\.\d+")


def test_shared_graph_base_is_latest():
    from app.services.meta_graph import GRAPH_BASE, GRAPH_VERSION

    assert GRAPH_VERSION == "v27.0"
    assert GRAPH_BASE == "https://graph.facebook.com/v27.0"


def test_every_module_alias_is_the_shared_base():
    from app.services import (
        instagram_profile, meta_ads_insights_sync, meta_app_webhooks, meta_catalog, meta_cloud,
        meta_lead_forms, private_send, whatsapp_forms,
    )
    from app.services.meta_graph import GRAPH_BASE

    assert meta_cloud._GRAPH_BASE == GRAPH_BASE
    assert private_send.GRAPH_BASE == GRAPH_BASE
    assert meta_ads_insights_sync._GRAPH_BASE == GRAPH_BASE
    assert whatsapp_forms.GRAPH == GRAPH_BASE
    assert meta_app_webhooks.GRAPH == GRAPH_BASE
    assert instagram_profile.GRAPH_URL == GRAPH_BASE
    assert meta_catalog.GRAPH == GRAPH_BASE
    assert meta_lead_forms.GRAPH == GRAPH_BASE


def test_no_hardcoded_graph_version_outside_meta_graph():
    offenders = []
    for folder in ("app", "scripts"):
        for path in (BACKEND / folder).rglob("*.py"):
            if path.name == "meta_graph.py":
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _VERSIONED_URL.search(line):
                    offenders.append(f"{path.relative_to(BACKEND)}:{n}")
    for path in (BACKEND / "test.py",):
        if path.exists() and _VERSIONED_URL.search(path.read_text(encoding="utf-8")):
            offenders.append(path.name)
    assert offenders == [], "use app.services.meta_graph.GRAPH_BASE instead: " + ", ".join(offenders)
