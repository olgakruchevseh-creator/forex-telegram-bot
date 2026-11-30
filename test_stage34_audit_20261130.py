"""Stage34 (2026-11-30): SMC 62-26 time leg / rediscovery / card invalidation; ATS confidence floor."""
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import config as cfg
import smart_money_62_26 as smc
import ats_reversal_point as ats
from analysis import Candle


# ---------- helpers ----------
def _m15(n=200):
    start = datetime(2026, 11, 30, 0, 0)
    return [SimpleNamespace(dt=(start + timedelta(minutes=15 * i)).isoformat()) for i in range(n)]


def _h(hours):
    return (datetime(2026, 11, 30, 0, 0) + timedelta(hours=hours)).isoformat()


def _c(i, o, h, l, c):
    return Candle((datetime(2026, 11, 2, 0, 0) + timedelta(hours=i)).isoformat(), o, h, l, c)


def _flat_h1(n=40):
    return [_c(i, 1.1000, 1.1010, 1.0990, 1.1000) for i in range(n)]


def _setup(h1, k):
    return smc.Setup('S', 'EUR/USD', 'LONG', 1.0950, 1.0940, 1.1000, 1.0940, 1.1040,
                     *smc._zone('LONG', 1.0940, 1.1040, 0.0020), 0, 0, h1[k].dt, 80,
                     last_dt=h1[k].dt, sweep_dt=h1[k - 2].dt, displacement_dt=h1[k].dt)


def _time_setup(leg_extreme_dt=""):
    # anchor 0h, sweep 15h (60 M15), displacement 20h, reaction 27h
    return smc.Setup('x', 'EUR/USD', 'LONG', 1, 1, 1, 1, 2, 1.3, 1.4, 0, 0, _h(20), 80,
                     sweep_dt=_h(15), displacement_dt=_h(20), temporal_anchor_dt=_h(0),
                     leg_extreme_dt=leg_extreme_dt)


# ---------- 1. correction leg starts at the leg extreme ----------
def test_extended_leg_does_not_earn_false_62_26_cluster():
    m15 = _m15()
    # leg extended to 23h; real correction 23h->27h = 16 M15, not 28
    g = smc._time_geometry(_time_setup(_h(23)), m15, _h(27))
    assert g['correction'] == 16 and g['cluster'] != '62→26'


def test_time_leg_flag_off_restores_old_count(monkeypatch):
    monkeypatch.setattr(cfg, 'SMC_62_26_TIME_FROM_LEG_EXTREME', False)
    g = smc._time_geometry(_time_setup(_h(23)), _m15(), _h(27))
    assert g['correction'] == 28 and g['cluster'] == '62→26'


def test_leg_extreme_before_displacement_never_lengthens_correction():
    g = smc._time_geometry(_time_setup(_h(18)), _m15(), _h(27))
    assert g['correction'] == 28        # start = max(displacement, leg extreme)


def test_extension_records_leg_extreme_dt():
    h1 = _flat_h1(40)
    for i in range(33, 40):
        h1[i] = _c(i, 1.1030, 1.1035, 1.1025, 1.1030)
    s = _setup(h1, 32)
    h1[34] = _c(34, 1.1030, 1.1080, 1.1028, 1.1070)
    smc._confirm(s, {'H1': h1}, h1, h1, h1, h1, h1, {})
    assert s.leg_extreme_dt == h1[34].dt


# ---------- 2. age counted from the leg extreme ----------
def _extended_leg_h1():
    h1 = _flat_h1(40)
    for i in range(31, 40):
        h1[i] = _c(i, 1.1030, 1.1035, 1.1025, 1.1030)   # above the zone, no touch
    h1[34] = _c(34, 1.1030, 1.1080, 1.1028, 1.1070)      # leg extends 4 H1 after BOS
    return h1


def test_extended_leg_not_expired_before_correction():
    h1 = _extended_leg_h1()
    s = _setup(h1, 30)                                   # 9 H1 after displacement
    assert smc._confirm(s, {'H1': h1}, h1, h1, h1, h1, h1, {}) is None
    assert not s.invalid and s.age == 5                  # 5 H1 after the leg extreme


def test_age_flag_off_restores_old_expiry(monkeypatch):
    monkeypatch.setattr(cfg, 'SMC_62_26_AGE_FROM_LEG_EXTREME', False)
    h1 = _extended_leg_h1()
    s = _setup(h1, 30)
    assert smc._confirm(s, {'H1': h1}, h1, h1, h1, h1, h1, {}) is None
    assert s.invalid and s.age == 9


def test_invalidating_close_still_wins_with_new_age():
    h1 = _flat_h1(40)
    s = _setup(h1, 30)
    h1[33] = _c(33, 1.0960, 1.0965, 1.0900, 1.0905)      # close below sweep
    assert smc._confirm(s, {'H1': h1}, h1, h1, h1, h1, h1, {}) is None and s.invalid


# ---------- 3. no rediscovery of a dead setup ----------
SID = 'EUR/USD|LONG|A|B|1.0'


def _sim_setup():
    return smc.Setup(SID, 'EUR/USD', 'LONG', 1, 1, 1, 1, 2, 1.3, 1.4, 0, 0, '2026-11-30 05:00:00', 80)


def _prepare(monkeypatch, tmp_path):
    monkeypatch.setattr(smc, '_path', lambda: tmp_path / 'smc.json')
    monkeypatch.setattr(cfg, 'PAIRS', ['EUR/USD'])
    monkeypatch.setattr(smc, '_find_setup', lambda *a, **k: _sim_setup())
    monkeypatch.setattr(smc, '_confirm', lambda *a, **k: None)
    smc._save({'bootstrapped': True, 'pending': {}, 'setups': {SID: smc.asdict(_sim_setup())}})


def _expire_once(monkeypatch):
    monkeypatch.setattr(smc.stage27a, 'prune',
                        lambda pending, market, mod, expired: expired.append({'setup_id': SID}))
    smc.process_market({}, {})
    monkeypatch.setattr(smc.stage27a, 'prune', lambda *a, **k: 0)


def test_expired_setup_is_not_rediscovered(monkeypatch, tmp_path, caplog):
    _prepare(monkeypatch, tmp_path)
    _expire_once(monkeypatch)
    assert SID in smc._load()['dead']
    caplog.set_level('INFO')
    smc.process_market({}, {})
    assert SID not in smc._load()['setups']
    assert 'SMC_62_26_REDISCOVERY_BLOCKED' in caplog.text


def test_tombstone_flag_off_restores_old_behaviour(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, 'SMC_62_26_TOMBSTONE', False)
    _prepare(monkeypatch, tmp_path)
    _expire_once(monkeypatch)
    smc.process_market({}, {})
    assert SID in smc._load()['setups']                  # old: the same setup came back


def test_old_tombstones_are_pruned(monkeypatch, tmp_path):
    _prepare(monkeypatch, tmp_path)
    st = smc._load()
    st['dead'] = {'old|id': time.time() - 100 * 3600, 'new|id': time.time()}
    smc._save(st)
    smc.process_market({}, {})
    dead = smc._load()['dead']
    assert 'old|id' not in dead and 'new|id' in dead


def test_old_state_without_new_field_loads():
    rec = smc.asdict(_sim_setup()); rec.pop('leg_extreme_dt')
    assert smc.Setup(**rec).leg_extreme_dt == ''


# ---------- 4. invalidation line on the SMC card ----------
def _event(side='LONG', **extra):
    e = {"symbol": "EUR/USD", "side": side, "sweep_level": 1.1, "sweep_price": 1.099, "mss_level": 1.105,
         "zone_low": 1.101, "zone_high": 1.103, "fvg_low": 0, "fvg_high": 0, "close": 1.104,
         "gap": .12, "quality": 90, "confidence": 87}
    e.update(extra)
    return e


def test_card_shows_invalidation_long_and_short():
    assert "Отмена: закрытие H1 ниже 1.09876 · до отмены 1.30 ATR" in smc.format_message(
        _event(invalidation=1.09876, risk_atr=1.3))
    assert "Отмена: закрытие H1 выше 1.10124" in smc.format_message(
        _event('SHORT', invalidation=1.10124, risk_atr=1.1))


def test_card_without_invalidation_or_flag_off(monkeypatch):
    assert "Отмена:" not in smc.format_message(_event())
    monkeypatch.setattr(cfg, 'STAGE34_SMC_CARD_INVALIDATION', False)
    assert "Отмена:" not in smc.format_message(_event(invalidation=1.09876, risk_atr=1.3))


def test_confirm_returns_invalidation_beyond_sweep(monkeypatch):
    h1 = _flat_h1(40)
    for i in range(33, 39):
        h1[i] = _c(i, 1.1030, 1.1035, 1.1025, 1.1030)
    s = _setup(h1, 32)
    z = (s.zone_low + s.zone_high) / 2
    h1[39] = _c(39, z - 0.0002, z + 0.0008, z - 0.0004, z + 0.0006)
    monkeypatch.setattr(smc, '_bias', lambda tf, bars: 1 if tf in ('H4', 'D1') else 0)
    monkeypatch.setattr(smc.pullback_regime, 'classify', lambda *a: SimpleNamespace(
        mode='PULLBACK', bars=3, move_atr=1.0, efficiency=.6, regime='TREND'))
    monkeypatch.setattr(smc.ohlc_movement, 'early_entry_check', lambda *a: {'allow': True})
    monkeypatch.setattr(smc.ohlc_movement, 'guard_event', lambda *a: {'allow': True, 'quality_delta': 0})
    out = smc._confirm(s, {'H1': h1}, h1, h1, h1, h1, h1, {})
    assert out and out['invalidation'] < s.sweep_price and out['risk_atr'] > 0
    assert "Отмена: закрытие H1 ниже" in smc.format_message(out)


# ---------- 5. ATS: no confidence floor ----------
def _ats_against(monkeypatch):
    start = datetime(2026, 11, 2, 0, 0)
    h1 = [Candle((start + timedelta(hours=i)).isoformat(), 1.1000, 1.1010, 1.0990, 1.1000) for i in range(40)]
    s = ats.Setup('S', 'EUR/USD', 'SHORT', 1.1030, 1.0985, h1[-2].dt, last_dt=h1[-2].dt)
    h1[-1] = Candle(h1[-1].dt, 1.1005, 1.1008, 1.0960, 1.0962)
    monkeypatch.setattr(ats, '_bias', lambda tf, bars: 1)          # H1 and H4 against the SHORT
    monkeypatch.setattr(ats.ohlc_movement, 'early_entry_check', lambda *a, **k: {'allow': True})
    return ats._confirm(s, h1[-30:], h1, [], [], {}, {'H1': h1})


def test_ats_weak_reversal_confidence_not_lifted_to_70(monkeypatch):
    e = _ats_against(monkeypatch)
    assert e['quality'] == 70 and e['confidence'] == 66


def test_ats_conf_floor_flag_off(monkeypatch):
    monkeypatch.setattr(cfg, 'STAGE34_ATS_NO_CONF_FLOOR', False)
    assert _ats_against(monkeypatch)['confidence'] == 70
