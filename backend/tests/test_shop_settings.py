import json
from unittest.mock import MagicMock, patch

import pytest

from app.services.shop_settings import DEFAULTS, ShopError, get_shop_settings, save_shop_settings


def test_defaults_when_unset():
    with patch("app.config_dynamic.get_setting", return_value=None):
        assert get_shop_settings("t1") == DEFAULTS


def test_bad_json_gives_defaults():
    with patch("app.config_dynamic.get_setting", return_value="{nope"):
        assert get_shop_settings("t1") == DEFAULTS


def test_save_rejects_negative_charge():
    with pytest.raises(ShopError):
        save_shop_settings(MagicMock(), "t1", {"delivery_charge_paise": -1})


def test_save_rejects_min_days_over_max():
    with pytest.raises(ShopError):
        save_shop_settings(MagicMock(), "t1", {"arrives_min_days": 6, "arrives_max_days": 4})


def test_save_rejects_non_https_banner():
    with pytest.raises(ShopError):
        save_shop_settings(MagicMock(), "t1", {"banner_url": "http://x.com/a.png"})


def test_save_trims_return_policy_to_300():
    db = MagicMock()
    with patch("app.config_dynamic.invalidate_cache") as inv:
        out = save_shop_settings(db, "t1", {"return_policy": "x" * 500})
    assert len(out["return_policy"]) == 300
    row = db.table.return_value.upsert.call_args[0][0]
    assert row["key"] == "online_shop" and len(json.loads(row["value"])["return_policy"]) == 300
    inv.assert_called_once_with("online_shop")


def test_save_allows_free_above_over_10000():
    out = save_shop_settings(MagicMock(), "t1", {"free_above_paise": 5_000_000, "cod_max_paise": 5_000_000})
    assert out["free_above_paise"] == 5_000_000 and out["cod_max_paise"] == 5_000_000


def test_save_rejects_negative_free_above():
    with pytest.raises(ShopError, match="amount"):
        save_shop_settings(MagicMock(), "t1", {"free_above_paise": -5})
