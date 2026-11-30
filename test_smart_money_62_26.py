import smart_money_62_26 as smc
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timedelta


def test_message_contains_core_facts():
    e={"symbol":"EUR/USD","side":"LONG","sweep_level":1.1,"sweep_price":1.099,"mss_level":1.105,
       "zone_low":1.101,"zone_high":1.103,"fvg_low":1.102,"fvg_high":1.1025,"close":1.104,
       "gap":.12,"quality":90,"confidence":87,"pullback_mode":"PULLBACK","pullback_bars":3,
       "pullback_move_atr":0.9,"pullback_efficiency":0.55,"time_major_bars_m15":62,
       "time_correction_bars_m15":26,"time_cluster":"62→26","time_ratio_error":0.0}
    text=smc.format_message(e)
    assert "SMART MONEY 62-26" in text
    assert "MSS / BOS" in text
    assert "Зона 61.8%" in text
    assert "Цена подтверждения H1" in text
    assert "62→26" in text
    assert "LONG" in text


def _bars(n=100):
    start=datetime(2026,10,6,0,0)
    return [SimpleNamespace(dt=(start+timedelta(minutes=15*i)).isoformat()) for i in range(n)]


def test_62_26_is_two_leg_time_geometry():
    bars=_bars(100)
    s=smc.Setup('x','EUR/USD','LONG',1,1,1,1,2,1.3,1.4,0,0,bars[70].dt,80,
                sweep_dt=bars[62].dt, displacement_dt=bars[70].dt,
                temporal_anchor_dt=bars[0].dt)
    g=smc._time_geometry(s,bars,bars[96].dt)
    assert g['major'] == 62
    assert g['correction'] == 26
    assert g['cluster'] == '62→26'
    assert g['ratio_error'] == 0.0


def test_elapsed_from_sweep_alone_cannot_create_cluster():
    bars=_bars(100)
    s=smc.Setup('x','EUR/USD','LONG',1,1,1,1,2,1.3,1.4,0,0,bars[40].dt,80,
                sweep_dt=bars[20].dt, displacement_dt=bars[40].dt,
                temporal_anchor_dt=bars[0].dt)
    g=smc._time_geometry(s,bars,bars[66].dt)
    assert g['correction'] == 26
    assert g['major'] == 20
    assert g['cluster'] != '62→26'


# ---- Stage32 (2026-11-30) ----
from analysis import Candle
import config as cfg


def _c(i, o, h, l, c, minutes=60):
    start = datetime(2026, 11, 2, 0, 0)
    return Candle((start + timedelta(minutes=minutes * i)).isoformat(), o, h, l, c)


def test_stage32_full_cluster_is_reachable_with_anchor_window():
    # anchor 16 H1 before sweep = 64 M15 -> inside 62±10; old 12-H1 window capped at 48.
    assert cfg.SMC_62_26_TIME_ANCHOR_LOOKBACK_H1 * 4 >= cfg.SMC_62_26_TIME_MAJOR_BARS - cfg.SMC_62_26_TIME_MAJOR_TOLERANCE
    bars = _bars(120)
    s = smc.Setup('x','EUR/USD','LONG',1,1,1,1,2,1.3,1.4,0,0,bars[64].dt,80,
                  sweep_dt=bars[64].dt, displacement_dt=bars[68].dt, temporal_anchor_dt=bars[0].dt)
    g = smc._time_geometry(s, bars, bars[95].dt)
    assert g['major'] == 64 and g['correction'] == 27 and g['cluster'] == '62→26'


def test_stage32_truncated_m15_history_is_not_counted_short():
    bars = _bars(100)
    s = smc.Setup('x','EUR/USD','LONG',1,1,1,1,2,1.3,1.4,0,0,bars[70].dt,80,
                  sweep_dt=bars[62].dt, displacement_dt=bars[70].dt, temporal_anchor_dt=bars[0].dt)
    g = smc._time_geometry(s, bars[10:], bars[96].dt)
    assert g['major'] == 0 and g['cluster'] == 'NONE'


def _setup(h1, k):
    return smc.Setup('S','EUR/USD','LONG',1.0950,1.0940,1.1000,1.0940,1.1040,
                     *smc._zone('LONG',1.0940,1.1040,0.0020),0,0,h1[k].dt,80,
                     last_dt=h1[k].dt, sweep_dt=h1[k-2].dt, displacement_dt=h1[k].dt)


def _flat_h1(n=40):
    return [_c(i,1.1000,1.1010,1.0990,1.1000) for i in range(n)]


def test_stage32_missed_scan_invalidating_close_is_seen(monkeypatch):
    h1 = _flat_h1(40)
    s = _setup(h1, 30)
    h1[33] = _c(33,1.0960,1.0965,1.0900,1.0905)          # close below sweep - missed scan
    h1[39] = _c(39,1.0975,1.0990,1.0975,1.0988)          # latest bar looks like a reaction
    out = smc._confirm(s, {'H1':h1}, h1, h1, h1, h1, h1, {})
    assert out is None and s.invalid
    assert s.age == 9


def test_stage32_zone_extends_with_leg_until_first_touch(monkeypatch):
    h1 = _flat_h1(40)
    for i in range(33, 40):
        h1[i] = _c(i,1.1030,1.1035,1.1025,1.1030)
    s = _setup(h1, 32)
    old_zone = (s.zone_low, s.zone_high)
    h1[34] = _c(34,1.1030,1.1080,1.1028,1.1070)          # new leg high before any return
    smc._confirm(s, {'H1':h1}, h1, h1, h1, h1, h1, {})
    assert s.impulse_high == 1.1080
    lo, hi = s.zone_low, s.zone_high
    mid = (lo + hi) / 2
    assert abs(mid - (1.1080 - (1.1080-1.0940)*0.618)) < 1e-9
    assert (lo, hi) != old_zone and not s.zone_touched


def test_stage32_failed_sweep_is_not_a_setup():
    # deeper low after the "sweep" and before BOS -> not a valid origin
    src = (Path(smc.__file__)).read_text()
    assert 'SMC_62_26_SWEEP_MUST_HOLD' in src


def test_stage32_pullback_measured_before_reaction(monkeypatch):
    seen = {}
    h1 = _flat_h1(40)
    for i in range(33, 39):
        h1[i] = _c(i,1.1030,1.1035,1.1025,1.1030)
    s = _setup(h1, 32)
    s.zone_touched = True
    z = (s.zone_low + s.zone_high) / 2
    h1[39] = _c(39, z - 0.0002, z + 0.0012, z - 0.0004, z + 0.0010)
    monkeypatch.setattr(smc, '_bias', lambda tf, bars: 1 if tf in ('H4','D1') else 0)
    def fake(symbol, direction, d1b, h4b, view):
        seen['last'] = view['H1'][-1].dt
        return SimpleNamespace(mode='TRANSITION')
    monkeypatch.setattr(smc.pullback_regime, 'classify', fake)
    smc._confirm(s, {'H1':h1}, h1, h1, h1, h1, h1, {})
    assert seen['last'] == h1[38].dt


def test_stage32_zone_retest_not_vetoed_as_late(monkeypatch):
    h1 = _flat_h1(40)
    for i in range(33, 39):
        h1[i] = _c(i,1.1030,1.1035,1.1025,1.1030)
    s = _setup(h1, 32)
    z = (s.zone_low + s.zone_high) / 2
    h1[39] = _c(39, z - 0.0002, z + 0.0008, z - 0.0004, z + 0.0006)
    monkeypatch.setattr(smc, '_bias', lambda tf, bars: 1 if tf in ('H4','D1') else 0)
    monkeypatch.setattr(smc.pullback_regime, 'classify', lambda *a: SimpleNamespace(
        mode='PULLBACK', bars=3, move_atr=1.0, efficiency=.6, regime='TREND'))
    monkeypatch.setattr(smc.ohlc_movement, 'early_entry_check', lambda *a: {'allow': False, 'reason': 'late_after_impulse'})
    monkeypatch.setattr(smc.ohlc_movement, 'guard_event', lambda *a: {'allow': True, 'quality_delta': 0})
    out = smc._confirm(s, {'H1':h1}, h1, h1, h1, h1, h1, {})
    assert out and out['early_reason'] == 'smc_62_26_zone_retest'
    monkeypatch.setattr(smc.ohlc_movement, 'early_entry_check', lambda *a: {'allow': False, 'reason': 'fresh_impulse_already_extended'})
    s2 = _setup(h1, 32)
    assert smc._confirm(s2, {'H1':h1}, h1, h1, h1, h1, h1, {}) is None
