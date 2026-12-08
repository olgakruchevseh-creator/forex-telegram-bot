"""Stage75 · раунд 19: POC, классические Pivot, цикл сессии, MTF-сила валют.

Каждый тест на исправление падает на коде Stage74.
"""
from __future__ import annotations

import math
import random
from collections import Counter
from datetime import datetime, timedelta, timezone


import classic_pivot_points
import config as cfg
import market_direction_regime
import poc_profile
import session_cycle_context as sc
from analysis import Candle


def _dt(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S")


def _walk(n: int, seed: int, start=datetime(2026, 3, 2, 0, tzinfo=timezone.utc), quiet_asia=True):
    """Random-walk H1 on trading hours (Mon 00:00 .. Fri 21:00 UTC), seasonal volatility."""
    rnd = random.Random(seed)
    out, t, p = [], start, 1.10
    while len(out) < n:
        wd, h = t.weekday(), t.hour
        trading = not (wd == 5 or (wd == 4 and h >= 22) or (wd == 6 and h < 21))
        if trading:
            s = 0.0006 * (0.55 if (quiet_asia and (h < 7 or h >= 21)) else 1.2)
            o = p
            c = o + rnd.gauss(0, 1) * s
            hi = max(o, c) + abs(rnd.gauss(0, .4)) * s
            lo = min(o, c) - abs(rnd.gauss(0, .4)) * s
            out.append(Candle(_dt(t), o, hi, lo, c))
            p = c
        t += timedelta(hours=1)
    return out


def _mirror(bars, axis=2.2):
    return [Candle(c.dt, axis - c.open, axis - c.low, axis - c.high, axis - c.close) for c in bars]


# ── C75-3 · цикл сессии ────────────────────────────────────────────────────────

def _asia_phases(flag: bool, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_SESSION_RANGE_BY_AGE", flag, raising=False)
    h1 = _walk(1500, seed=7)
    by_n = {2: Counter(), 8: Counter()}
    for i in range(300, len(h1)):
        sl = h1[i - 250:i]
        last = datetime.strptime(sl[-1].dt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        now = (last + timedelta(hours=1, minutes=5)).astimezone(sc.TZ)
        if now.hour >= 9:
            continue
        x = [q for q in sl if (d := sc._local_dt(q.dt)) and d.date() == now.date() and sc._key(d.hour) == "ASIA"]
        if len(x) not in by_n:
            continue
        asia = next(p for p in sc.analyze_symbol("EUR/USD", {"H1": sl}, now) if p.session == "ASIA")
        by_n[len(x)][asia.phase] += 1
    share = {n: c["НАКОПЛЕНИЕ"] / max(1, sum(c.values())) for n, c in by_n.items()}
    return share


def test_c75_3_session_accumulation_no_longer_depends_on_session_age(monkeypatch):
    old = _asia_phases(False, monkeypatch)
    new = _asia_phases(True, monkeypatch)
    # Stage74: 2 закрытых H1 — «накопление» часто, 8 H1 — почти никогда.
    assert old[2] - old[8] > 0.25
    assert abs(new[2] - new[8]) < 0.15


def test_c75_3_reason_names_percentile_and_same_n(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_SESSION_RANGE_BY_AGE", True, raising=False)
    h1 = _walk(260, seed=3)
    last = datetime.strptime(h1[-1].dt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    now = (last + timedelta(hours=1, minutes=5)).astimezone(sc.TZ)
    observed = [p for p in sc.analyze_symbol("EUR/USD", {"H1": h1}, now) if p.status == "OBSERVED"]
    assert observed
    assert all("перцентиль для" in p.reason for p in observed)


def test_c75_3_range_history_excludes_current_session():
    h1 = _walk(200, seed=1)
    hist_all = sc._range_history(h1, 3, len(h1))
    hist_cut = sc._range_history(h1, 3, len(h1) - 5)
    assert len(hist_all) - len(hist_cut) == 5
    assert hist_all[:len(hist_cut)] == hist_cut


def test_c75_3_flag_off_keeps_fixed_atr_thresholds(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_SESSION_RANGE_BY_AGE", False, raising=False)
    h1 = _walk(260, seed=3)
    last = datetime.strptime(h1[-1].dt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    now = (last + timedelta(hours=1, minutes=5)).astimezone(sc.TZ)
    observed = [p for p in sc.analyze_symbol("EUR/USD", {"H1": h1}, now) if p.status == "OBSERVED"]
    assert observed and all("перцентиль" not in p.reason for p in observed)


# ── C75-1 · POC: профиль до бара реакции ───────────────────────────────────────

def test_c75_1_detect_profile_excludes_reaction_bar(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_POC_PRIOR_PROFILE", True, raising=False)
    seen = []
    real = poc_profile._profile

    def spy(bars, *a, **k):
        seen.append(bars[-1].dt)
        return None  # stop detect right after the main profile
    monkeypatch.setattr(poc_profile, "_profile", spy)
    h1 = _walk(120, seed=2)
    h4 = h1[::4][-30:]
    m15 = h1[-30:]
    poc_profile.detect("EUR/USD", {"H1": h1, "H4": h4, "M15": m15}, {})
    monkeypatch.setattr(poc_profile, "_profile", real)
    assert seen and seen[0] == h1[-2].dt


def test_c75_1_regime_auction_profile_excludes_judged_closes(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_POC_PRIOR_PROFILE", True, raising=False)
    seen = []
    real = poc_profile._profile

    def spy(bars, *a, **k):
        seen.append((len(bars), bars[-1].dt))
        return real(bars, *a, **k)
    monkeypatch.setattr(poc_profile, "_profile", spy)
    h1 = _walk(120, seed=4)
    res = market_direction_regime._auction_context({"H1": h1})
    assert res["available"]
    assert seen[0][1] == h1[-3].dt


def test_c75_1_acceptance_above_value_after_breakout():
    """Цена ушла и закрепилась выше: два закрытия выше VAH ПРЕДЫДУЩЕГО профиля."""
    h1 = _walk(100, seed=5)
    top = max(c.high for c in h1[-72:])
    t = datetime.strptime(h1[-1].dt, "%Y-%m-%d %H:%M:%S")
    for k in range(1, 3):
        o = top + 0.0002 * k
        h1.append(Candle(_dt(t + timedelta(hours=k)), o, o + 0.0004, o - 0.0001, o + 0.0003))
    res = market_direction_regime._auction_context({"H1": h1})
    assert res["state"] == "ACCEPTANCE_ABOVE_VALUE"


# ── C75-2 · POC: зеркальная симметрия при равных весах ─────────────────────────

_STEP = 1.0 / 1024          # dyadic prices: binning and mirroring are exact in floats
_AXIS = 2.0 + 48 * _STEP    # mirror maps [1, 1+48 step] onto itself


def _two_band_bars():
    """Equal-weight bands at bins 2..4 and 30..32 plus uniform full-range bars."""
    bars, t = [], datetime(2026, 3, 2, 0)

    def add(lo_bin, hi_bin):
        lo, hi = 1.0 + lo_bin * _STEP, 1.0 + hi_bin * _STEP
        bars.append(Candle(_dt(t + timedelta(hours=len(bars))), lo, hi, lo, hi))
    for _ in range(10):
        add(2.5, 4.5)
        add(30.5, 32.5)
        add(0.0, 48.0)
    return bars


def test_c75_2_poc_tie_is_mirror_symmetric(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_POC_SYMMETRIC_TIES", True, raising=False)
    bars = _two_band_bars()
    a = poc_profile._profile(bars)
    b = poc_profile._profile(_mirror(bars, _AXIS))
    assert math.isclose(_AXIS - b.poc, a.poc, abs_tol=a.step * 1e-3)
    assert math.isclose(_AXIS - b.vah, a.val, abs_tol=a.step * 1e-3)
    assert math.isclose(_AXIS - b.val, a.vah, abs_tol=a.step * 1e-3)


def test_c75_2_flag_off_keeps_lower_price_tie(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_POC_SYMMETRIC_TIES", False, raising=False)
    bars = _two_band_bars()
    a = poc_profile._profile(bars)
    b = poc_profile._profile(_mirror(bars, _AXIS))
    assert not math.isclose(_AXIS - b.poc, a.poc, abs_tol=a.step * 1e-3)


# ── C75-4 · Naked POC по завершённым дням ──────────────────────────────────────

def _days_market():
    """Day 1 trades around 1.1000, days 2–3 far above and never come back."""
    bars, t = [], datetime(2026, 3, 1, 22)   # Sunday 22:00 UTC = start of Monday FX day
    for h in range(24 * 3 + 5):
        day = h // 24
        base = 1.1000 if day == 0 else 1.1100 + 0.0001 * (h % 7)
        o = base + (0.0002 if h % 2 else -0.0002)
        bars.append(Candle(_dt(t + timedelta(hours=h)), o, o + .0004, o - .0004, base))
    return bars


def test_c75_4_naked_poc_found_from_completed_day(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_POC_NAKED_BY_DAY", True, raising=False)
    h1 = _days_market()
    res = poc_profile._naked_poc(h1, h1[-1].close, 0.0008)
    assert res is not None and res["state"] == "NAKED"
    assert abs(res["price"] - 1.1000) < 0.0006


def test_c75_4_old_chunks_never_produced_a_profile(monkeypatch):
    # Stage74: 24-H1 кусок < 30 баров, которые требует _profile -> Naked POC всегда «—».
    monkeypatch.setattr(cfg, "STAGE75_POC_NAKED_BY_DAY", False, raising=False)
    h1 = _days_market()
    assert poc_profile._naked_poc(h1, h1[-1].close, 0.0008) is None


def test_c75_4_day_profiles_do_not_slide_with_new_bar(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE75_POC_NAKED_BY_DAY", True, raising=False)
    h1 = _days_market()
    a = poc_profile._naked_poc(h1[:-1], h1[-2].close, 0.0008)
    b = poc_profile._naked_poc(h1, h1[-1].close, 0.0008)
    assert a == b


def test_c75_4_fx_day_rolls_at_22_utc():
    assert str(poc_profile._fx_day("2026-03-02 21:00:00")) == "2026-03-02"
    assert str(poc_profile._fx_day("2026-03-02 22:00:00")) == "2026-03-03"


# ── классические Pivot: формулы (проверка, без изменений) ──────────────────────

def test_classic_pivot_formulas_and_order():
    lv = classic_pivot_points._levels(1.2000, 1.1800, 1.1950)
    pp = (1.2 + 1.18 + 1.195) / 3
    assert math.isclose(lv["PP"], pp)
    assert math.isclose(lv["R1"], 2 * pp - 1.18) and math.isclose(lv["S1"], 2 * pp - 1.2)
    assert math.isclose(lv["R2"], pp + 0.02) and math.isclose(lv["S2"], pp - 0.02)
    assert lv["S3"] < lv["S2"] < lv["S1"] < lv["PP"] < lv["R1"] < lv["R2"] < lv["R3"]
    # зеркальность: S-уровни зеркального дня = зеркальные R-уровни
    m = classic_pivot_points._levels(2.2 - 1.18, 2.2 - 1.2, 2.2 - 1.195)
    for a, b in (("R1", "S1"), ("R2", "S2"), ("R3", "S3")):
        assert math.isclose(2.2 - m[b], lv[a], abs_tol=1e-12)
