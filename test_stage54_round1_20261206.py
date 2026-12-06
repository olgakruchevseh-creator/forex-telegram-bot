"""Stage54 (round 1 of the per-module audit)."""
import json
from unittest.mock import patch

import config as cfg
import hmm_adaptive_context
import hmm_calibration as hc
import hmm_regime
import numerical_parameter_registry as npr
import swing_profile
from analysis import Candle, Swing


def _bars(n=40):
    out = []
    for i in range(n):
        p = 1.10 + 0.001 * (i % 10)
        out.append(Candle(f"2026-12-0{1 + i // 24} {i % 24:02d}:00:00", p, p + .0008, p - .0008, p + .0003))
    return out


def test_swing_profile_uses_last_final_leg():
    bars = _bars()
    swings = [Swing(2, bars[2].low, "low"), Swing(15, bars[15].high, "high"),
              Swing(30, bars[30].low, "low", final=False)]
    p = swing_profile.completed_swing_profile("H1", bars, swings)
    assert (p.start_index, p.end_index) == (2, 15)
    with patch.object(cfg, "STAGE54_SWING_PROFILE_FINAL_LEG", False):
        old = swing_profile.completed_swing_profile("H1", bars, swings)
    assert (old.start_index, old.end_index) == (15, 30)
    # only one final swing before a forming one: no completed leg yet
    assert swing_profile.completed_swing_profile("H1", bars, swings[1:]) is None


def _row(stamp, state):
    p = {q: (.8 if q == state else .1) for q in hc.STATES}
    return {"symbol": "EUR/USD", "closed_h1": stamp, "hmm": {"state": state, "probabilities": p}}


def test_hmm_pairs_skip_gaps_and_duplicates():
    rows = [_row("2026-12-01T10:00:00", "QUIET"), _row("2026-12-01T11:00:00", "QUIET"),
            _row("2026-12-01T11:00:00", "TURBULENT"),            # duplicate H1
            _row("2026-12-01T15:00:00", "DIRECTIONAL"),          # 4h gap
            _row("2026-12-04T21:00:00", "QUIET"),                # Fri 21:00
            _row("2026-12-06T21:00:00", "QUIET")]                # Sun 21:00 = next trading H1
    pairs = hc._pairs(rows)
    stamps = [(a["closed_h1"], b["closed_h1"]) for _, a, b in pairs]
    assert ("2026-12-01T10:00:00", "2026-12-01T11:00:00") in stamps
    assert ("2026-12-04T21:00:00", "2026-12-06T21:00:00") in stamps
    assert len(pairs) == 2
    with patch.object(cfg, "STAGE54_HMM_STRICT_NEXT_H1", False):
        assert len(hc._pairs(rows)) == 5


def test_hmm_adaptive_zero_ece_is_perfect_not_missing():
    hmm = {"status": "OK", "probabilities": {"QUIET": .8, "DIRECTIONAL": .1, "TURBULENT": .1},
           "transition_matrix": {s: {q: (.9 if s == q else .05) for q in hmm_adaptive_context.STATES}
                                 for s in hmm_adaptive_context.STATES}, "converged": True}
    base = {"status": "OK", "transitions": 240, "temperature": 1.0, "brier": .2, "calibrated_brier": .2}
    perfect = hmm_adaptive_context.build(hmm, calibration={**base, "calibrated_ece": 0.0, "ece": 0.0})
    worst = hmm_adaptive_context.build(hmm, calibration={**base, "calibrated_ece": 1.0, "ece": 1.0})
    assert perfect.reliability > worst.reliability


def test_hmm_regime_reads_config():
    bars = _bars(120)
    with patch.object(cfg, "HMM_REGIME_MIN_SAMPLES", 500):
        assert hmm_regime.analyze_symbol("EUR/USD", {"H1": bars}).status == "INSUFFICIENT_DATA"


def test_parameter_snapshot_written_once(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    npr._WRITTEN_IDS.clear()
    a, b = npr.snapshot_ref(), npr.snapshot_ref()
    assert a["id"] == b["id"] and a["keys"] > 500
    lines = (tmp_path / "parameter_snapshots.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert npr.load_snapshot(a["id"])["MASTER_MIN_QUALITY"] == cfg.MASTER_MIN_QUALITY
    assert len(json.dumps(a)) < 200
