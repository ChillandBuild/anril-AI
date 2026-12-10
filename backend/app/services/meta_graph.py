"""The one Meta Graph API version every call uses (WhatsApp, Messenger/Instagram, Ads, lead forms, catalog).

To move versions, change GRAPH_VERSION here only, after reading Meta's changelog for every version in
between (developers.facebook.com/docs/graph-api/changelog). v27.0 was the latest on 2026-12-10;
v21.0 stops working on 21 Jan 2027. tests/test_graph_api_version.py fails on any URL that names a
version anywhere else.
"""

GRAPH_VERSION = "v27.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"
