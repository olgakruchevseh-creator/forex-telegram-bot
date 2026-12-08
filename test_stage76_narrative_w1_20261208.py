"""Stage76 · C72-2: Multi-TF Narrative без двойного счёта.

Master и Killer сами считают согласие D1/H4/H1 (senior) и H1/M15/M5 (junior).
Narrative в балл даёт только то, чего у них нет: W1.
"""
import inspect

import config as cfg
import killer_engine
import master_direction
import multi_tf_narrative as m


def _ctx(monkeypatch, views, side=1):
    monkeypatch.setattr(m, '_view', lambda by_tf, tf, mins: views[tf])
    monkeypatch.setattr(m.pullback_regime, 'classify',
                        lambda *a, **k: type('P', (), {'mode': 'LOCAL'})())
    return m.analyze_symbol('EUR/USD', {}, side)


ALL_WITH = {'W1': 1, 'D1': 1, 'H4': 1, 'H1': 1, 'M15': 1, 'M5': 0}
CASCADE_W1_WITH = {'W1': 1, 'D1': 0, 'H4': -1, 'H1': -1, 'M15': -1, 'M5': 0}
CONFLICT_W1_AGAINST = {'W1': -1, 'D1': -1, 'H4': -1, 'H1': 0, 'M15': 0, 'M5': 0}


def test_coherent_no_longer_pays_d1_h4_h1_m15_again(monkeypatch):
    ctx = _ctx(monkeypatch, ALL_WITH)
    assert ctx.state == 'COHERENT'
    assert m.score_delta(ctx, 1) == 1            # только W1 по ходу
    monkeypatch.setattr(cfg, 'STAGE76_NARRATIVE_W1_ONLY', False)
    assert m.score_delta(ctx, 1) == 3            # старый двойной счёт


def test_cascade_penalty_is_not_repeated(monkeypatch):
    ctx = _ctx(monkeypatch, CASCADE_W1_WITH)
    assert ctx.state == 'CASCADE_CONFLICT'
    assert m.score_delta(ctx, 1) == 1            # H4/H1/M15 против — это штраф Master/Killer
    monkeypatch.setattr(cfg, 'STAGE76_NARRATIVE_W1_ONLY', False)
    assert m.score_delta(ctx, 1) == -5


def test_w1_against_is_penalised(monkeypatch):
    ctx = _ctx(monkeypatch, CONFLICT_W1_AGAINST)
    assert m.score_delta(ctx, 1) == -2
    assert m.score_delta(_ctx(monkeypatch, {**CONFLICT_W1_AGAINST, 'W1': 0}), 1) == 0


def test_lower_tfs_do_not_change_score(monkeypatch):
    base = dict(ALL_WITH)
    ref = m.score_delta(_ctx(monkeypatch, base), 1)
    for tf in ('D1', 'H4', 'H1', 'M15', 'M5'):
        for v in (-1, 0, 1):
            assert m.score_delta(_ctx(monkeypatch, {**base, tf: v}), 1) == ref


def test_mirror_symmetry(monkeypatch):
    for views in (ALL_WITH, CASCADE_W1_WITH, CONFLICT_W1_AGAINST):
        mirror = {k: -v for k, v in views.items()}
        a = _ctx(monkeypatch, views, 1)
        b = _ctx(monkeypatch, mirror, -1)
        assert a.state == b.state
        assert m.score_delta(a, 1) == m.score_delta(b, -1)


def test_text_keeps_state_and_shows_scored_part(monkeypatch):
    text = m.describe(_ctx(monkeypatch, ALL_WITH))
    assert 'СОГЛАСОВАН' in text and 'W1/D1/H4/H1 4/4' in text
    assert 'в балл только W1: +1' in text


def test_master_and_killer_do_not_count_w1_themselves():
    """Предпосылка правки: W1 нет ни в senior, ни в junior Master/Killer."""
    src_m = inspect.getsource(master_direction.analyze_symbol)
    src_k = inspect.getsource(killer_engine.evaluate)
    assert '("D1", "H4", "H1")' in src_m and '("H1", "M15", "M5")' in src_m
    assert '("D1","H4","H1")' in src_k and '("H1","M15","M5")' in src_k


def test_flags_present():
    assert cfg.STAGE76_NARRATIVE_W1_ONLY is True
    assert cfg.NARRATIVE_W1_WITH_DELTA == 1 and cfg.NARRATIVE_W1_AGAINST_DELTA == -2
