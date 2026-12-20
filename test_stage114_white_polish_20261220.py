"""Stage114 · аудит Stage111–113: белые карточки и картинка сессии."""
import io

from PIL import Image, ImageDraw

import config as cfg
import white_card as wc
import session_chart_white as scw
import test_stage112_white_cards_20261220 as s112
import test_stage113_white_card_audit_20261220 as s113
import test_stage111_white_chart_echo_mtf_20261220 as s111


def test_killer_quality_duplicate_dropped():
    facts = wc.card_facts(wc.parse_card(s113.KILLER), 20)
    keys = [k for k, _ in facts]
    assert "Killer Score" in keys and "Качество" not in keys


def test_quality_kept_when_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE114_WHITE_POLISH", False)
    keys = [k for k, _ in wc.card_facts(wc.parse_card(s113.KILLER), 20)]
    assert "Качество" in keys


def test_silver_bullet_header_has_tf():
    from PIL import Image as I
    card = wc.compose(I.new("RGB", (1000, 600), "white"), s113.SB, "silver_bullet")
    assert card.width == 1080  # шапка «EUR/USD · M5» собирается без ошибок
    assert wc.TF_LABEL_POLISH["silver_bullet"] == "M5"


def test_grey_png_still_becomes_white_card():
    im = Image.new("L", (1080, 700), 20)  # тёмный PNG в режиме «L»
    out = io.BytesIO()
    im.save(out, "PNG")
    out.seek(0)
    res = wc.apply("disbalance", out, s112.CLASSIC)
    assert Image.open(res).getpixel((5, 5))[:3] == (0xf1, 0xf1, 0xef)


def test_light_l_mode_1080_does_not_crash():
    im = Image.new("L", (1080, 700), 240)
    out = io.BytesIO()
    im.save(out, "PNG")
    out.seek(0)
    res = wc.apply("disbalance", out, s112.CLASSIC)
    assert Image.open(res).width == 1080


def test_session_chart_renders_with_polish_and_without(monkeypatch):
    by_tf = s111._by_tf()
    img = Image.open(scw.render(s111._bundle(by_tf), by_tf))
    assert img.width == 1080
    monkeypatch.setattr(cfg, "STAGE114_WHITE_POLISH", False)
    assert Image.open(scw.render(s111._bundle(by_tf), by_tf)).width == 1080
