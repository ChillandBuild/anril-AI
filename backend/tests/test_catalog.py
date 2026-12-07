import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import app
from app.dependencies.auth import get_current_user
from app.dependencies.tenant import get_tenant_id, get_tenant_and_role


class CatalogItemsTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: "tenant-1"
        app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": "tenant-1", "role": "owner"}

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.routes.catalog.get_supabase")
    def test_list_items_returns_data(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.order.return_value.execute.return_value.data = [
            {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "status": "ready"}
        ]
        mock_get_db.return_value = db

        res = self.client.get("/api/v1/catalog/items")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["data"][0]["name"], "Chocolate Cake")

    @patch("app.routes.catalog.get_supabase")
    def test_create_item_defaults_to_draft_status(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.insert.return_value.execute.return_value.data = [
            {"id": "item-1", "name": "New Item", "item_type": "product", "status": "draft"}
        ]
        mock_get_db.return_value = db

        res = self.client.post("/api/v1/catalog/items", json={"name": "New Item", "item_type": "product"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "draft")
        insert_call = db.table.return_value.insert.call_args[0][0]
        self.assertEqual(insert_call["tenant_id"], "tenant-1")
        self.assertEqual(insert_call["status"], "draft")

    @patch("app.routes.catalog.embed_and_store_catalog_item")
    @patch("app.routes.catalog.get_supabase")
    def test_create_item_accepts_attributes_and_variant_group_and_embeds(self, mock_get_db, mock_embed):
        db = MagicMock()
        db.table.return_value.insert.return_value.execute.return_value.data = [
            {"id": "item-1", "name": "2BHK Apartment", "item_type": "property", "status": "draft",
             "attributes": {"location": "Coimbatore"}, "variant_group_id": "vg-1"}
        ]
        mock_get_db.return_value = db
        mock_embed.return_value = None

        res = self.client.post(
            "/api/v1/catalog/items",
            json={
                "name": "2BHK Apartment", "item_type": "property",
                "attributes": {"location": "Coimbatore"}, "variant_group_id": "vg-1",
            },
        )

        self.assertEqual(res.status_code, 200)
        insert_call = db.table.return_value.insert.call_args[0][0]
        self.assertEqual(insert_call["attributes"], {"location": "Coimbatore"})
        self.assertEqual(insert_call["variant_group_id"], "vg-1")
        mock_embed.assert_called_once()

    @patch("app.routes.catalog.embed_and_store_catalog_item")
    @patch("app.routes.catalog.get_supabase")
    def test_create_item_embedding_failure_does_not_fail_the_request(self, mock_get_db, mock_embed):
        db = MagicMock()
        db.table.return_value.insert.return_value.execute.return_value.data = [
            {"id": "item-1", "name": "New Item", "item_type": "product", "status": "draft"}
        ]
        mock_get_db.return_value = db
        mock_embed.side_effect = Exception("jina down")

        res = self.client.post("/api/v1/catalog/items", json={"name": "New Item", "item_type": "product"})
        self.assertEqual(res.status_code, 200)

    @patch("app.routes.catalog.get_supabase")
    def test_update_item_rejects_invalid_status(self, mock_get_db):
        db = MagicMock()
        mock_get_db.return_value = db

        res = self.client.patch("/api/v1/catalog/items/11111111-1111-1111-1111-111111111111", json={"status": "archived"})
        self.assertEqual(res.status_code, 400)

    @patch("app.routes.catalog.get_supabase")
    def test_update_item_not_found_for_wrong_tenant_returns_404(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        mock_get_db.return_value = db

        res = self.client.patch("/api/v1/catalog/items/11111111-1111-1111-1111-111111111111", json={"name": "Renamed"})
        self.assertEqual(res.status_code, 404)

    @patch("app.routes.catalog.get_supabase")
    def test_delete_item_not_found_returns_404(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.delete.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        mock_get_db.return_value = db

        res = self.client.delete("/api/v1/catalog/items/11111111-1111-1111-1111-111111111111")
        self.assertEqual(res.status_code, 404)

    @patch("app.routes.catalog.get_supabase")
    def test_delete_item_success(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.delete.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"id": "item-1"}]
        mock_get_db.return_value = db

        res = self.client.delete("/api/v1/catalog/items/11111111-1111-1111-1111-111111111111")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["success"])


class CatalogMediaTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: "tenant-1"
        app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": "tenant-1", "role": "owner"}

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.routes.catalog.get_supabase")
    def test_upload_media_returns_404_when_item_not_found(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        mock_get_db.return_value = db

        res = self.client.post(
            "/api/v1/catalog/items/11111111-1111-1111-1111-111111111111/media",
            files={"file": ("photo.jpg", b"fake-bytes", "image/jpeg")},
        )
        self.assertEqual(res.status_code, 404)

    @patch("app.routes.catalog.get_supabase")
    def test_upload_media_success_returns_url(self, mock_get_db):
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"id": "item-1"}]
            elif name == "catalog_media":
                tbl.insert.return_value.execute.return_value.data = [
                    {"id": "media-1", "catalog_item_id": "item-1", "storage_path": "tenant-1/item-1/x_photo.jpg", "label": "photo.jpg"}
                ]
            return tbl

        db.table.side_effect = table
        db.storage.from_.return_value.get_public_url.return_value = "https://storage.example/photo.jpg"
        mock_get_db.return_value = db

        res = self.client.post(
            "/api/v1/catalog/items/11111111-1111-1111-1111-111111111111/media",
            files={"file": ("photo.jpg", b"fake-bytes", "image/jpeg")},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["url"], "https://storage.example/photo.jpg")
        db.storage.from_.return_value.upload.assert_called_once()

    @patch("app.routes.catalog.get_supabase")
    def test_upload_media_storage_key_is_ascii(self, mock_get_db):
        """Supabase Storage rejects some non-ASCII keys (the same bug as knowledge uploads, 2026-12-06):
        "புடவை – red.jpg" must be stored under an ASCII key inside the tenant and item folder."""
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"id": "item-1"}]
            elif name == "catalog_media":
                tbl.insert.return_value.execute.return_value.data = [{"id": "media-1", "catalog_item_id": "item-1", "storage_path": "x"}]
            return tbl

        db.table.side_effect = table
        mock_get_db.return_value = db
        item = "11111111-1111-1111-1111-111111111111"
        res = self.client.post(f"/api/v1/catalog/items/{item}/media",
                               files={"file": ("புடவை – red.jpg", b"fake-bytes", "image/jpeg")})
        self.assertEqual(res.status_code, 200)
        key = db.storage.from_.return_value.upload.call_args.args[0]
        self.assertTrue(key.isascii(), key)
        self.assertTrue(key.startswith(f"tenant-1/{item}/"), key)
        self.assertTrue(key.endswith("_red.jpg"), key)

    @patch("app.routes.catalog.get_supabase")
    def test_list_media_joins_item_names(self, mock_get_db):
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "catalog_media":
                tbl.select.return_value.eq.return_value.order.return_value.order.return_value.execute.return_value.data = [
                    {"id": "media-1", "catalog_item_id": "item-1", "storage_path": "path/a.jpg", "label": "a.jpg"}
                ]
            elif name == "catalog_items":
                tbl.select.return_value.in_.return_value.execute.return_value.data = [{"id": "item-1", "name": "Chocolate Cake"}]
            return tbl

        db.table.side_effect = table
        db.storage.from_.return_value.get_public_url.return_value = "https://storage.example/a.jpg"
        mock_get_db.return_value = db

        res = self.client.get("/api/v1/catalog/media")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["data"][0]["item_name"], "Chocolate Cake")


class CatalogAiRulesTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: "tenant-1"
        app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": "tenant-1", "role": "owner"}

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.routes.catalog.get_setting", side_effect=lambda key, fallback=None, tenant_id=None: fallback)
    @patch("app.routes.catalog.get_supabase")
    def test_get_ai_rules_returns_defaults_when_no_row_exists(self, mock_get_db, mock_get_setting):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        mock_get_db.return_value = db

        res = self.client.get("/api/v1/catalog/ai-rules")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {
            "can_recommend": True, "can_send_images": True, "max_images_per_reply": 3,
            "feature_enabled": True, "max_images_ceiling": 5,
        })

    @patch("app.routes.catalog.get_setting", side_effect=lambda key, fallback=None, tenant_id=None: fallback)
    @patch("app.routes.catalog.get_supabase")
    def test_patch_ai_rules_merges_partial_update(self, mock_get_db, mock_get_setting):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"can_recommend": True, "can_send_images": True, "max_images_per_reply": 3})}
        ]
        mock_get_db.return_value = db

        res = self.client.patch("/api/v1/catalog/ai-rules", json={"can_send_images": False})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {
            "can_recommend": True, "can_send_images": False, "max_images_per_reply": 3,
            "feature_enabled": True, "max_images_ceiling": 5,
        })

        upsert_call = db.table.return_value.upsert.call_args[0][0]
        self.assertEqual(json.loads(upsert_call["value"])["can_send_images"], False)

    @patch("app.routes.catalog.get_setting")
    @patch("app.routes.catalog.get_supabase")
    def test_patch_ai_rules_rejects_max_images_above_operator_ceiling(self, mock_get_db, mock_get_setting):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        mock_get_db.return_value = db
        mock_get_setting.side_effect = lambda key, fallback=None, tenant_id=None: {
            "ai_media_recommendations_enabled": "true", "catalog_ai_max_images_ceiling": "5",
        }.get(key, fallback)

        res = self.client.patch("/api/v1/catalog/ai-rules", json={"max_images_per_reply": 8})
        self.assertEqual(res.status_code, 400)
        self.assertIn("cannot exceed 5", res.json()["detail"])

    @patch("app.routes.catalog.get_setting")
    @patch("app.routes.catalog.get_supabase")
    def test_patch_ai_rules_allows_max_images_at_or_under_ceiling(self, mock_get_db, mock_get_setting):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        mock_get_db.return_value = db
        mock_get_setting.side_effect = lambda key, fallback=None, tenant_id=None: {
            "ai_media_recommendations_enabled": "true", "catalog_ai_max_images_ceiling": "5",
        }.get(key, fallback)

        res = self.client.patch("/api/v1/catalog/ai-rules", json={"max_images_per_reply": 5})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["max_images_per_reply"], 5)


class CatalogAiReplyIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """Tests for _build_catalog_context and _load_catalog_ai_rules in ai_reply.py."""

    async def test_build_catalog_context_returns_empty_when_can_recommend_is_false(self):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"can_recommend": False})}
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "hello")
        self.assertEqual(text, "")
        self.assertEqual(tools, [])
        self.assertEqual(items_by_id, {})
        self.assertEqual(max_images, 0)

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_confident_single_match_offers_the_tool_for_that_item_only(self, mock_match):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
        mock_match.return_value = [
            {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "description": "Rich cake",
             "attributes": {}, "variant_group_id": None, "similarity": 0.91},
            {"id": "item-2", "name": "Vanilla Cake", "item_type": "product", "description": "Light cake",
             "attributes": {}, "variant_group_id": None, "similarity": 0.55},
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "chocolate cake photos")

        self.assertIn("Chocolate Cake", text)
        self.assertNotIn("Vanilla Cake", text)
        self.assertEqual(list(items_by_id.keys()), ["item-1"])
        self.assertEqual(len(tools), 1)
        self.assertEqual(max_images, 3)

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_ambiguous_same_group_withholds_tool_and_asks_which_one(self, mock_match):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
        mock_match.return_value = [
            {"id": "a", "name": "2BHK Apartment", "item_type": "property", "description": None,
             "attributes": {"location": "Coimbatore"}, "variant_group_id": "vg-1", "similarity": 0.83},
            {"id": "b", "name": "2BHK Apartment", "item_type": "property", "description": None,
             "attributes": {"location": "Chennai"}, "variant_group_id": "vg-1", "similarity": 0.82},
            {"id": "c", "name": "2BHK Apartment", "item_type": "property", "description": None,
             "attributes": {"location": "Salem"}, "variant_group_id": "vg-1", "similarity": 0.81},
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "2bhk apartment photos")

        self.assertIn("DISAMBIGUATION NEEDED", text)
        self.assertIn("location: Chennai, Coimbatore, Salem", text)
        self.assertEqual(tools, [])
        self.assertEqual(items_by_id, {})

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_broad_browse_lists_distinct_items_and_withholds_tool(self, mock_match):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
        mock_match.return_value = [
            {"id": "a", "name": "Chocolate Cake", "item_type": "product", "description": None,
             "attributes": {}, "variant_group_id": "vg-choc", "similarity": 0.80},
            {"id": "b", "name": "Red Velvet Cake", "item_type": "product", "description": None,
             "attributes": {}, "variant_group_id": "vg-redvelvet", "similarity": 0.79},
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "show me your cakes")

        self.assertIn("Chocolate Cake", text)
        self.assertIn("Red Velvet Cake", text)
        self.assertIn("do NOT send any photos", text)
        self.assertEqual(tools, [])

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_ungrouped_legacy_multi_match_lists_full_contention_set_not_just_top(self, mock_match):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
        mock_match.return_value = [
            {"id": "a", "name": "Chocolate Cake", "item_type": "product", "description": None,
             "attributes": {}, "variant_group_id": None, "similarity": 0.83},
            {"id": "b", "name": "Vanilla Cake", "item_type": "product", "description": None,
             "attributes": {}, "variant_group_id": None, "similarity": 0.81},
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "show me your cakes")

        self.assertNotIn("DISAMBIGUATION NEEDED", text)
        self.assertIn("Chocolate Cake", text)
        self.assertIn("Vanilla Cake", text)
        self.assertEqual(len(tools), 1)
        self.assertEqual(set(items_by_id.keys()), {"a", "b"})

    @patch("app.services.ai_reply.match_catalog_items", side_effect=Exception("provider down"))
    async def test_retrieval_failure_falls_back_to_full_catalog_list(self, mock_match):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "app_settings":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
            elif name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
                tbl.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
                    {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "description": "Rich cake"}
                ]
            return tbl

        db.table.side_effect = table

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "cake photos")

        mock_match.assert_called_once()
        self.assertIn("Chocolate Cake", text)
        self.assertEqual(len(tools), 1)
        self.assertEqual(items_by_id["item-1"]["name"], "Chocolate Cake")

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_partial_embedding_coverage_falls_back_to_full_catalog(self, mock_match):
        """A tenant with even one un-embedded ready item must never have items silently
        hidden -- match_catalog_items only sees embedded items, so a confident single-item
        match here would otherwise hide 'Vanilla Cake' from the AI entirely."""
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "app_settings":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
            elif name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 2
                tbl.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
                    {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "description": "Rich cake"},
                    {"id": "item-2", "name": "Vanilla Cake", "item_type": "product", "description": "Light cake"},
                ]
            return tbl

        db.table.side_effect = table
        mock_match.return_value = [
            {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "description": "Rich cake",
             "attributes": {}, "variant_group_id": None, "similarity": 0.95},
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "chocolate cake photos")

        mock_match.assert_not_called()
        self.assertIn("Chocolate Cake", text)
        self.assertIn("Vanilla Cake", text)
        self.assertEqual(set(items_by_id.keys()), {"item-1", "item-2"})

    async def test_embedding_coverage_check_failure_fails_safe_to_full_catalog(self):
        """If the coverage-check query itself errors, treat it as partial coverage
        (never trust a smart match we couldn't verify is complete) rather than crashing
        or silently defaulting to the narrower smart-retrieval path."""
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "app_settings":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
            elif name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.side_effect = Exception("db down")
                tbl.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
                    {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "description": "Rich cake"}
                ]
            return tbl

        db.table.side_effect = table

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "cake photos")

        self.assertIn("Chocolate Cake", text)
        self.assertEqual(len(tools), 1)

    async def test_load_catalog_ai_rules_merges_with_defaults(self):
        from app.services.ai_reply import _load_catalog_ai_rules
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"can_recommend": False})}
        ]

        with patch("app.services.ai_reply.get_setting", return_value=None):
            rules = _load_catalog_ai_rules(db, "tenant-1")
        self.assertFalse(rules["can_recommend"])
        self.assertTrue(rules["can_send_images"])  # from defaults
        self.assertEqual(rules["max_images_per_reply"], 3)  # from defaults

    async def test_load_catalog_ai_rules_operator_switch_off_overrides_client_can_recommend(self):
        from app.services.ai_reply import _load_catalog_ai_rules
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"can_recommend": True})}
        ]

        def fake_get_setting(key, fallback=None, tenant_id=None):
            return {"ai_media_recommendations_enabled": "false"}.get(key, fallback)

        with patch("app.services.ai_reply.get_setting", side_effect=fake_get_setting):
            rules = _load_catalog_ai_rules(db, "tenant-1")
        self.assertFalse(rules["can_recommend"])

    async def test_load_catalog_ai_rules_clamps_max_images_to_operator_ceiling(self):
        from app.services.ai_reply import _load_catalog_ai_rules
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"max_images_per_reply": 9})}
        ]

        def fake_get_setting(key, fallback=None, tenant_id=None):
            return {"ai_media_recommendations_enabled": "true", "catalog_ai_max_images_ceiling": "4"}.get(key, fallback)

        with patch("app.services.ai_reply.get_setting", side_effect=fake_get_setting):
            rules = _load_catalog_ai_rules(db, "tenant-1")
        self.assertEqual(rules["max_images_per_reply"], 4)

    async def test_load_catalog_ai_rules_leaves_client_value_under_ceiling_untouched(self):
        from app.services.ai_reply import _load_catalog_ai_rules
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"max_images_per_reply": 2})}
        ]

        def fake_get_setting(key, fallback=None, tenant_id=None):
            return {"ai_media_recommendations_enabled": "true", "catalog_ai_max_images_ceiling": "5"}.get(key, fallback)

        with patch("app.services.ai_reply.get_setting", side_effect=fake_get_setting):
            rules = _load_catalog_ai_rules(db, "tenant-1")
        self.assertEqual(rules["max_images_per_reply"], 2)

    async def test_malformed_max_images_per_reply_falls_back_to_default(self):
        # match_catalog_items has no mocked embedding provider here, so it raises and
        # the function fails open to the catalog_items listing fallback. That fallback
        # must return at least one item, or _build_catalog_context short-circuits via
        # its "no items and no directive" early return before ever reaching the
        # max_images coercion this test targets.
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"max_images_per_reply": "not-a-number"})}
        ]
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
            {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "description": "Rich cake"}
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "hello")
        self.assertEqual(max_images, 3)

    async def test_negative_max_images_per_reply_clamps_to_zero(self):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"value": json.dumps({"max_images_per_reply": -5})}
        ]
        db.table.return_value.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
            {"id": "item-1", "name": "Chocolate Cake", "item_type": "product", "description": "Rich cake"}
        ]

        text, tools, items_by_id, max_images = await _build_catalog_context(db, "tenant-1", "hello")
        self.assertEqual(max_images, 0)

    def test_generate_reply_static_import_scopes(self):
        import inspect
        from app.services import ai_reply

        source = inspect.getsource(ai_reply.generate_reply)
        assert "_build_catalog_context" in source
        # The model call itself now goes through deal_turn.converse_once, which uses
        # _llm_chat_with_tools whenever tools are offered.
        assert "deal_turn.converse_once" in source
        assert "catalog_images_to_send" in source
        assert "catalog_max_images" in source

    def test_generate_reply_blocks_out_of_stock_recommendations(self):
        """Static check for the defense-in-depth branch: the prompt alone
        telling the model not to recommend an out-of-stock item isn't
        enough (a model can ignore instructions), so generate_reply's
        tool-call handler must itself refuse before sending images or
        recording a quote. The executor moved to deal_actions._recommend_item;
        its behaviour is covered by tests/test_deal_actions.py
        (TestRecommendItem.test_out_of_stock_is_refused). This static check
        keeps the guard from being deleted there."""
        import inspect
        from app.services import deal_actions

        source = inspect.getsource(deal_actions._recommend_item)
        assert 'item.get("stock_quantity") == 0' in source


class CatalogStockContextTests(unittest.IsolatedAsyncioTestCase):
    """Tests for stock_quantity flowing into _build_catalog_context's prompt
    text, on the fallback (non-embedded) path -- the vector-search path is
    covered by test_confident_single_match_offers_the_tool_for_that_item_only
    and friends, which don't need a stock-specific variant since the marking
    logic runs on the same items_by_id regardless of which path populated it."""

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_zero_stock_item_is_marked_out_of_stock_in_the_prompt(self, mock_match):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "app_settings":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
            elif name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
                tbl.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
                    {"id": "item-1", "name": "DSLR Bag", "item_type": "product", "description": "Padded bag",
                     "stock_quantity": 0},
                ]
            return tbl

        db.table.side_effect = table
        # Explicit, not relied-on-by-default: an unconfigured AsyncMock's
        # awaited return value is a truthy MagicMock, which would wrongly
        # send this into the disambiguation branch instead of the plain
        # fallback listing this test is actually about.
        mock_match.return_value = []

        text, _, _, _ = await _build_catalog_context(db, "tenant-1", "dslr bag")

        self.assertIn("— OUT OF STOCK:", text)
        self.assertIn("do NOT call recommend_catalog_item for this item", text)

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_untracked_stock_is_not_marked_out_of_stock(self, mock_match):
        """stock_quantity is NULL for anything not tracked (services,
        courses, or a product the owner never set a count for) -- must never
        be treated as zero."""
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "app_settings":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
            elif name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
                tbl.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
                    {"id": "item-1", "name": "Physio Session", "item_type": "service", "description": None,
                     "stock_quantity": None},
                ]
            return tbl

        db.table.side_effect = table
        mock_match.return_value = []

        text, _, _, _ = await _build_catalog_context(db, "tenant-1", "physio session")

        self.assertNotIn("— OUT OF STOCK:", text)

    @patch("app.services.ai_reply.match_catalog_items")
    async def test_positive_stock_is_not_marked_out_of_stock(self, mock_match):
        from app.services.ai_reply import _build_catalog_context
        db = MagicMock()

        def table(name):
            tbl = MagicMock()
            if name == "app_settings":
                tbl.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
            elif name == "catalog_items":
                tbl.select.return_value.eq.return_value.eq.return_value.is_.return_value.execute.return_value.count = 0
                tbl.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
                    {"id": "item-1", "name": "DSLR Bag", "item_type": "product", "description": None,
                     "stock_quantity": 12},
                ]
            return tbl

        db.table.side_effect = table
        mock_match.return_value = []

        text, _, _, _ = await _build_catalog_context(db, "tenant-1", "dslr bag")

        self.assertNotIn("— OUT OF STOCK:", text)


class CatalogPriceAndStockValidationTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: "tenant-1"
        app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": "tenant-1", "role": "owner"}

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.routes.catalog.embed_and_store_catalog_item", new_callable=AsyncMock)
    @patch("app.routes.catalog.get_supabase")
    def test_create_item_rejects_negative_stock_quantity(self, mock_get_db, mock_embed):
        res = self.client.post("/api/v1/catalog/items", json={"name": "Bag", "stock_quantity": -1})
        self.assertEqual(res.status_code, 400)
        mock_get_db.return_value.table.return_value.insert.assert_not_called()

    @patch("app.routes.catalog.get_supabase")
    def test_update_item_rejects_negative_stock_quantity(self, mock_get_db):
        res = self.client.patch("/api/v1/catalog/items/11111111-1111-1111-1111-111111111111", json={"stock_quantity": -5})
        self.assertEqual(res.status_code, 400)


class CatalogImageCapEnforcementTests(unittest.TestCase):
    def test_send_loop_slices_to_max_images_per_reply(self):
        """Static check: the WhatsApp catalog-image send loop must slice
        catalog_images_to_send by catalog_max_images, not iterate it unbounded --
        this is the hard cap that must hold even if the model over-recommends."""
        import inspect
        from app.services import ai_reply

        source = inspect.getsource(ai_reply.generate_reply)
        assert "catalog_images_to_send[:catalog_max_images]" in source


class CatalogReindexTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: "tenant-1"
        app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": "tenant-1", "role": "owner"}

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.routes.catalog.reindex_catalog_items")
    def test_reindex_returns_counts(self, mock_reindex):
        async def fake_reindex(tenant_id):
            return {"items_embedded": 2, "items_total": 3}

        mock_reindex.side_effect = fake_reindex

        res = self.client.post("/api/v1/catalog/reindex")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"success": True, "items_embedded": 2, "items_total": 3})


class CatalogVariantGroupsTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "user-1"}
        app.dependency_overrides[get_tenant_id] = lambda: "tenant-1"
        app.dependency_overrides[get_tenant_and_role] = lambda: {"tenant_id": "tenant-1", "role": "owner"}

    def tearDown(self):
        app.dependency_overrides.clear()

    @patch("app.routes.catalog.get_supabase")
    def test_create_variant_group_returns_new_group(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.insert.return_value.execute.return_value.data = [
            {"id": "vg-1", "tenant_id": "tenant-1", "name": "2BHK Apartment", "item_type": "property"}
        ]
        mock_get_db.return_value = db

        res = self.client.post("/api/v1/catalog/variant-groups", json={"name": "2BHK Apartment", "item_type": "property"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["name"], "2BHK Apartment")
        insert_call = db.table.return_value.insert.call_args[0][0]
        self.assertEqual(insert_call["tenant_id"], "tenant-1")

    @patch("app.routes.catalog.get_supabase")
    def test_list_variant_groups_returns_data(self, mock_get_db):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.order.return_value.execute.return_value.data = [
            {"id": "vg-1", "name": "2BHK Apartment"}
        ]
        mock_get_db.return_value = db

        res = self.client.get("/api/v1/catalog/variant-groups")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["data"][0]["name"], "2BHK Apartment")


if __name__ == "__main__":
    unittest.main()
