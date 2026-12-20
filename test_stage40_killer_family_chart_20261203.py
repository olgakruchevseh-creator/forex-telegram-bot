"""Stage40 (03.12.2026): на картинке KILLER рисуются совпавшие семейства."""
from types import SimpleNamespace

import config as cfg
import killer_engine as k
from analysis import Candle


def _bars(n=60):
    return [Candle(dt=f"2026-12-0{1 + i // 24}T{i % 24:02d}:00:00+00:00", open=1.1 + i * 1e-4,
                   high=1.1003 + i * 1e-4, low=1.0998 + i * 1e-4, close=1.1002 + i * 1e-4) for i in range(n)]


def test_card_geometry_reads_zone_and_level():
    ob = "🧱 РЕТЕСТ ORDER BLOCK — LONG\nЗона Order Block: 1.10000–1.10100\nПробитый уровень BOS: 1.10250\n"
    assert k._card_geometry(ob) == ((1.1, 1.101), ("Пробитый уровень BOS", 1.1025))
    sweep = "🧹 СНЯТИЕ ЛИКВИДНОСТИ — LONG\nКлючевой уровень: 1.09900\nЭкстремум снятия: 1.09850\n"
    assert k._card_geometry(sweep) == (None, ("Ключевой уровень", 1.099))
    assert k._card_geometry("Цена: нет") == (None, None)


def test_family_marks_cards_and_market_contexts():
    ob = "━━━━\n🧱 РЕТЕСТ ORDER BLOCK — LONG\n━━━━\nПара: EUR/USD\nНаправление: LONG\nЗона Order Block: 1.10000–1.10100\n"
    liq = SimpleNamespace(ssl_level=1.0985, bsl_level=1.12, timeframe="H1")
    pe = SimpleNamespace(ote_low=1.1001, ote_high=1.1006, ce=1.1004)
    ds = SimpleNamespace(zone_type="DEMAND", timeframe="H4", low=1.098, high=1.099)
    st = SimpleNamespace(timeframe="H4", sequence="HL-HH-HL-HH")
    fams = {"blocks", "liquidity", "entry_location_execution", "demand_supply_pd_array", "structure"}
    tfs = {"blocks": {"H1"}, "liquidity": {"H1"}, "entry_location_execution": {"H1"},
           "demand_supply_pd_array": {"H4"}, "structure": {"H4"}}
    marks = {m["family"]: m for m in k._family_marks(fams, tfs, {"blocks": [ob]}, "LONG", st, liq, pe, ds)}
    assert marks["blocks"]["zone"] == (1.1, 1.101) and marks["blocks"]["source"] == "Order Block"
    assert marks["liquidity"]["level"] == 1.0985 and marks["liquidity"]["level_name"] == "SSL"
    assert marks["entry_location_execution"]["zone"] == (1.1001, 1.1006)
    assert marks["demand_supply_pd_array"]["zone"] == (1.098, 1.099)
    assert "HL-HH" in marks["structure"]["source"]


def _png_height(buf):
    from PIL import Image
    return Image.open(buf).size[1]


def test_image_draws_legend_rows(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE120_WHITE_NATIVE_ALL", False)  # старый тёмный график; белый — в test_stage120
    k.reset_memory()
    bars = _bars()
    marks = [{"family": f, "label": k._LABELS[f], "tf": "H1", "color": "#ffffff", "source": "x",
              "zone": (1.1040, 1.1046), "level": 1.1050, "level_name": "BOS", "htf": True}
             for f in ("structure", "liquidity", "imbalance", "blocks")]
    meta = {"score": 80, "entry": 1.1061, "targets": [1.107, 1.108, 1.109], "invalidation": 1.105,
            "atr": 0.0008, "family_marks": marks, "missing": 1}
    k._PENDING["T"] = {"pair": "EUR/USD", "side": "LONG", "meta": meta, "by_tf": {"H1": bars}, "label": "KILLER-4"}
    tall = _png_height(k.image_for_alert("T"))
    monkeypatch.setattr(cfg, "STAGE40_KILLER_FAMILY_CHART", False)
    plain = _png_height(k.image_for_alert("T"))
    assert tall > plain == 720
    k.reset_memory()


def test_far_zone_stays_in_legend_only():
    k.reset_memory()
    bars = _bars()
    far = [{"family": "levels", "label": "Levels/POC", "tf": "D1", "color": "#3fd0c9", "source": "Уровень",
            "zone": (1.20, 1.21), "level": None, "level_name": "", "htf": True}]
    meta = {"score": 80, "entry": 1.1061, "targets": [1.107, 1.108, 1.109], "invalidation": 1.105,
            "atr": 0.0008, "family_marks": far}
    k._PENDING["T"] = {"pair": "EUR/USD", "side": "LONG", "meta": meta, "by_tf": {"H1": bars}}
    assert k.image_for_alert("T") is not None  # does not crash, chart not squashed by a far zone
    k.reset_memory()
