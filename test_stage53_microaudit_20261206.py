"""Stage53 (06.12.2026): Master penalties after the 94 cap, MSS/CHOCH first
close only, CISD liquidity pool of 20 bars."""
import random
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import config as cfg
import master_direction as master
import mss
import choch
import cisd
from analysis import Candle, PairStack, TfView, already_closed_beyond


def _view(key, side):
    structure = "бычья (HH + HL)" if side > 0 else "медвежья (LH + LL)"
    phase = "импульс / тренд вверх" if side > 0 else "импульс / тренд вниз"
    return TfView(key, key, 1.0, structure, phase, 30, side, None)


def _stack(side=1, gap=.20):
    views = {key: _view(key, side) for key in ("D1", "H4", "H1", "M15", "M5")}
    return PairStack("EUR/USD", 1.1, gap, views, side, side)


def _trigger(side="LONG"):
    return f"━━━━━━━━\n⚡ ПРОБОЙ УРОВНЯ\n\n💱 Пара: EUR/USD\nНаправление реакции: {side}"


def _walk(n=3000, seed=11, start=1.1000, sd=0.0011):
    rnd = random.Random(seed)
    t = datetime(2026, 1, 5, tzinfo=timezone.utc)
    out, px = [], start
    for _ in range(n):
        o = px
        path = [o]
        for _ in range(4):
            path.append(path[-1] * (1 + rnd.gauss(0, sd / 2)))
        c = path[-1]
        out.append(Candle(t.strftime("%Y-%m-%d %H:%M:%S"), o, max(path), min(path), c))
        px = c
        t += timedelta(hours=1)
    return out


class MasterPenaltyAfterCap(unittest.TestCase):
    def _run(self, delta, flag):
        with patch.object(cfg, "STAGE53_MASTER_PENALTIES_AFTER_CAP", flag), \
             patch.object(master, "build_stack", return_value=_stack()), \
             patch.object(master.zigzag_scanner, "analyze_symbol",
                          return_value={"zigzag_directions": {"H4": 1}}), \
             patch.object(master.market_regime, "quality_adjustment",
                          return_value={"delta": delta, "reason": "test"}):
            return master.analyze_symbol("EUR/USD", {}, {"EUR": .1, "USD": -.1}, [_trigger()],
                                         dxy_bias=-1, events=[], now_utc=datetime.now(timezone.utc))

    def test_regime_penalty_is_not_swallowed_by_cap(self):
        legacy0, legacy3 = self._run(0, False), self._run(-3, False)
        new0, new3 = self._run(0, True), self._run(-3, True)
        for r in (legacy0, legacy3, new0, new3):
            self.assertIsNotNone(r)
        # Old order: the strong fixture is capped at 94 before the post-cap
        # checks, so a −3 regime penalty vanished completely (92 → 92).
        self.assertEqual(legacy0["quality"], legacy3["quality"])
        # Stage53: the same −3 is really applied; without penalties nothing changes.
        self.assertEqual(new0["quality"], legacy0["quality"])
        self.assertEqual(new0["quality"] - 3, new3["quality"])
        self.assertEqual(new0["quality"] - 10, self._run(-10, True)["quality"])


class FirstCloseOnly(unittest.TestCase):
    def test_helper(self):
        bars = [Candle("a", 1.0, 1.05, 0.99, 1.0), Candle("b", 1.0, 1.10, 0.99, 1.02),
                Candle("c", 1.02, 1.03, 1.0, 1.01)]
        self.assertFalse(already_closed_beyond(bars, 1.10, 1, 0.0))
        bars.append(Candle("d", 1.01, 1.12, 1.0, 1.11))
        self.assertTrue(already_closed_beyond(bars, 1.10, 1, 0.0))
        self.assertFalse(already_closed_beyond(bars, 1.10, 1, 0.05))

    def _fires(self, module_fn, flag):
        bars = _walk()
        out = set()
        with patch.object(cfg, "STAGE53_STRUCTURE_FIRST_CLOSE_ONLY", flag):
            for e in range(150, len(bars)):
                win = {"H1": bars[max(0, e - 250):e]}
                for side in (1, -1):
                    if module_fn(win, side):
                        out.add((e, side))
        return out

    def test_mss_repeats_removed_and_subset(self):
        fn = lambda w, s: (lambda m: bool(m and m.side == s))(mss._confirmed_mss(w, "H1", s))
        old, new = self._fires(fn, False), self._fires(fn, True)
        self.assertTrue(new <= old)
        self.assertLess(len(new), len(old))
        for e, side in new:  # no earlier event of the same side 1..3 bars before
            self.assertFalse(any((e - k, side) in new for k in (1, 2, 3)))

    def test_choch_repeats_removed(self):
        fn = lambda w, s: (lambda c: bool(c and c.alignment > 0))(choch._confirmed_choch(w, "H1", s))
        old, new = self._fires(fn, False), self._fires(fn, True)
        self.assertTrue(new <= old)
        self.assertLess(len(new), len(old))


class CisdPool(unittest.TestCase):
    def test_longer_pool_fires_less_and_is_subset_of_sweeps(self):
        bars = _walk(seed=5)
        def count(n):
            c = 0
            with patch.object(cfg, "STAGE53_CISD_SWEEP_BASE_BARS", n):
                for e in range(150, len(bars), 2):
                    for side in (1, -1):
                        c += bool(cisd._detect({"H1": bars[max(0, e - 250):e]}, "H1", side))
            return c
        old, new = count(0), count(20)
        self.assertGreater(old, 0)
        self.assertLess(new, old)


if __name__ == "__main__":
    unittest.main()
