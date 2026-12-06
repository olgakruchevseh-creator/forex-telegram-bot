"""Shared HH/HL/LH/LL structure context.

This is an internal context layer, not a Telegram detector.  It reuses the
confirmed ZigZag swing sequence and treats ZigZag + HH/HL + MSS/BOS as one
correlated STRUCTURE family.  A single lost HL/LH marks the structure as
threatened; it cannot flip direction until an opposite MSS plus OHLC movement
confirm the transition.
"""
from __future__ import annotations
from dataclasses import dataclass

import config as cfg
import mss
import cisd
import ohlc_movement
import zigzag_scanner
from analysis import closed_candles

_TF_MINUTES = {"D1": 1440, "H4": 240, "H1": 60, "M15": 15, "M5": 5}
_SHIFT_CACHE: dict = {}


@dataclass(frozen=True)
class StructureContext:
    side: int
    state: str
    timeframe: str
    sequence: str
    raw_side: int
    transition_side: int
    cisd_confirmed: bool
    mss_confirmed: bool
    ohlc_confirmed: bool
    cisd_timeframe: str = ""
    # Structural hierarchy is context inside the same STRUCTURE family.
    # swing = controlling HTF structure; substructure = confirmed internal move
    # against it; minor = confirmed internal move in the same direction.
    swing_side: int = 0
    swing_timeframe: str = ""
    substructure_side: int = 0
    substructure_timeframe: str = ""
    minor_side: int = 0
    minor_timeframe: str = ""
    hierarchy_state: str = "FORMING"
    family: str = "structure_delivery_shift"
    # Stage42: TF of the MSS that confirmed a SHIFT (CISD TF is cisd_timeframe).
    mss_timeframe: str = ""


_HIGH = ("HH", "LH", "EQH")
_LOW = ("HL", "LL", "EQL")


def _labels(sequence: str) -> list[str]:
    # EQH/EQL (stage 15) must stay in the list: dropping them let an OLDER
    # HH/LH or HL/LL decide, so ZigZag said 0 while this module said
    # CONFIRMED for the same sequence (e.g. "LH → LL → EQH → LL").
    return [x.strip() for x in (sequence or "").split("→") if x.strip() in _HIGH + _LOW]


def _pair_side(labels: list[str]) -> int:
    hi = next((x for x in reversed(labels) if x in _HIGH), "")
    lo = next((x for x in reversed(labels) if x in _LOW), "")
    if hi == "HH" and lo == "HL": return 1
    if hi == "LH" and lo == "LL": return -1
    return 0


def _previous_complete_side(labels: list[str]) -> int:
    # Remove newest structural observation and ask what the already-established
    # pair said. This is deliberately conservative: one lost HL/LH cannot flip.
    for cut in range(len(labels) - 1, 1, -1):
        side = _pair_side(labels[:cut])
        if side:
            return side
    return 0



def _tf_side(sequences: dict, tf: str, directions: dict | None = None) -> int:
    side = _pair_side(_labels(sequences.get(tf) or ""))
    # The base-scale HH/HL pair counts only when the ZigZag scanner's own
    # 2-of-3 scale ensemble agrees. Otherwise this layer said CONFIRMED LONG
    # while the scanner (and Master Direction) correctly held RANGE.
    if side and directions is not None and tf in directions and int(directions[tf] or 0) != side:
        return 0
    return side


def _hierarchy(sequences: dict, directions: dict | None = None) -> tuple[int, str, int, str, int, str, str]:
    """Classify Swing / Substructure / Minor without creating a new vote.

    Swing uses the highest readable structural TF (D1 -> H4 -> H1). An
    opposite lower-TF structure is SUBSTRUCTURE (correction), while a lower-TF
    structure aligned with the swing is MINOR (continuation).  Mixed/forming
    lower structure is deliberately neutral: one failed leg cannot invent a
    reversal.
    """
    sides = {tf: _tf_side(sequences, tf, directions) for tf in ("D1", "H4", "H1", "M15")}
    swing_tf = next((tf for tf in ("D1", "H4", "H1") if sides[tf]), "")
    swing = sides.get(swing_tf, 0) if swing_tf else 0
    if not swing:
        return 0, "", 0, "", 0, "", "FORMING"

    lower_order = {"D1": ("H4", "H1", "M15"), "H4": ("H1", "M15"), "H1": ("M15",)}
    readable = [(tf, sides[tf]) for tf in lower_order.get(swing_tf, ()) if sides[tf]]
    sub_tf = next((tf for tf, side in readable if side == -swing), "")
    minor_tf = next((tf for tf, side in readable if side == swing), "")
    sub = -swing if sub_tf else 0
    minor = swing if minor_tf else 0
    state = "SUBSTRUCTURE" if sub else "MINOR" if minor else "SWING_ONLY"
    return swing, swing_tf, sub, sub_tf, minor, minor_tf, state

def _htf_protected_break(zz: dict, labels: list[str], ref_tf: str, transition: int, by_tf: dict) -> bool | None:
    """Has price really left the protected swing of the structure being flipped?

    An M5/M15/H1 MSS breaks the protected swing of ITS OWN timeframe. Calling
    that a shift of the H4/D1 structure was geometrically wrong: the H4/D1
    protected low/high could still be intact (an internal pullback). The shift
    of ``ref_tf`` therefore also needs either an already confirmed opposite
    pivot on ``ref_tf`` (LL in a bullish / HH in a bearish structure) or the
    last CLOSED H1 beyond the ``ref_tf`` protected swing.  ``None`` = no data.
    """
    latest_hi = next((x for x in reversed(labels) if x in _HIGH), "")
    latest_lo = next((x for x in reversed(labels) if x in _LOW), "")
    if transition < 0 and latest_lo == "LL":
        return True
    if transition > 0 and latest_hi == "HH":
        return True
    ext = ((zz.get("last_extremes") or {}).get(ref_tf) or {})
    level = float(ext.get("low" if transition < 0 else "high") or 0.0)
    h1 = closed_candles((by_tf or {}).get("H1") or [], 60)
    if level <= 0 or not h1:
        return None
    close = float(h1[-1].close)
    return close < level if transition < 0 else close > level


def _recent_delivery_shift(symbol: str, by_tf: dict, transition: int) -> tuple[str, str] | None:
    """CISD -> MSS chain that happened recently and is still valid.

    CISD is by design EARLIER than MSS, but both detectors only look at the
    newest closed bar, so requiring them on the same scan missed ~28% of real
    CISD->MSS chains and kept SHIFT_CONFIRMED alive for one bar only (5 min on
    M5), after which the old side came back as THREATENED for days.  Here an
    MSS within the last few bars of its TF still counts while no later close
    has reclaimed its level, provided a CISD on the same TF closed on the MSS
    bar or up to CISD_LEAD bars before it.  Only closed bars, past-only cuts.
    """
    tfs = tuple(tf for tf in getattr(cfg, "MSS_TIMEFRAMES", ("H1", "M15", "M5")) if tf in _TF_MINUTES)
    key = (symbol, transition, tuple((tf, len((by_tf or {}).get(tf) or []),
                                      str(getattr(((by_tf or {}).get(tf) or [None])[-1], "dt", "")))
                                     for tf in tfs))
    if key in _SHIFT_CACHE:
        return _SHIFT_CACHE[key]
    memory = dict(getattr(cfg, "STRUCTURE_SHIFT_MEMORY_BARS", {"H1": 8, "M15": 16, "M5": 24}))
    lead = int(getattr(cfg, "STRUCTURE_SHIFT_CISD_LEAD_BARS", 6))
    found = None
    for tf in tfs:
        bars = closed_candles((by_tf or {}).get(tf) or [], _TF_MINUTES[tf])
        for k in range(0, int(memory.get(tf, 0)) + 1):
            cut = len(bars) - k
            if cut < 30:
                break
            m = mss._confirmed_mss({tf: bars[:cut]}, tf, transition)
            if not m or m.side != transition:
                continue
            after = bars[cut:]
            if any((c.close > m.level) if transition < 0 else (c.close < m.level) for c in after):
                continue
            if any((c := cisd._detect({tf: bars[:cut - j]}, tf, transition)) and c.side == transition
                   for j in range(0, lead + 1) if cut - j >= 24):
                found = (tf, tf)
                break
        if found:
            break
    if len(_SHIFT_CACHE) > 512:
        _SHIFT_CACHE.clear()
    _SHIFT_CACHE[key] = found
    return found


def analyze_symbol(symbol: str, by_tf: dict, candidate_side: int = 0) -> StructureContext:
    zz = zigzag_scanner.analyze_symbol(symbol, by_tf)
    sequences = zz.get("sequences") or {}
    directions = zz.get("zigzag_directions")
    directions = directions if isinstance(directions, dict) else None
    tf = next((x for x in ("H4", "D1", "H1", "M15") if sequences.get(x)), zz.get("tf") or "H4")
    sequence = sequences.get(tf) or zz.get("sequence") or ""
    labels = _labels(sequence)
    swing_side, swing_tf, sub_side, sub_tf, minor_side, minor_tf, hierarchy_state = _hierarchy(sequences, directions)
    raw_side = _pair_side(labels)
    ensemble_rejected = False
    if raw_side and directions is not None and tf in directions and int(directions[tf] or 0) != raw_side:
        raw_side = 0
        ensemble_rejected = True
    # Stage51: a complete newest HH/HL (LH/LL) pair that the 2-of-3 ensemble
    # does not confirm is RANGE.  Falling back to an OLDER pair here turned
    # "LH → LL → HH → HL" + ensemble RANGE into THREATENED SHORT (LONG -3,
    # SHORT +2) - the opposite of the newest structure.
    if ensemble_rejected and getattr(cfg, "STAGE51_ENSEMBLE_REJECT_IS_FORMING", True):
        previous = 0
    else:
        previous = _previous_complete_side(labels)

    if raw_side:
        side, state = raw_side, "CONFIRMED"
    elif previous:
        side, state = previous, "THREATENED"
    else:
        side, state = 0, "FORMING"
    ref_tf, ref_labels = tf, labels

    # If a higher confirmed swing and an opposite lower structure coexist, the
    # lower move is a SUBSTRUCTURE correction, not an automatic market flip.
    # Keep the controlling swing side until the existing CISD -> MSS/BOS ->
    # OHLC transition chain confirms an actual structural shift.
    # A counter-trend H1 leg while the main TF itself is CONFIRMED in the swing
    # direction (D1 up, H4 up, H1 down) is an ordinary pullback of the main
    # structure: it stays CONFIRMED and is shown as Substructure only.
    if hierarchy_state == "SUBSTRUCTURE" and swing_side and not (raw_side == swing_side and sub_tf != tf):
        side, state = swing_side, "THREATENED"
        ref_tf, ref_labels = swing_tf, _labels(sequences.get(swing_tf) or "")

    # A mixed latest HH/LL or LH/HL pair means the old structure is threatened,
    # not that the opposite trade direction is already confirmed.
    latest_hi = next((x for x in reversed(labels) if x in _HIGH), "")
    latest_lo = next((x for x in reversed(labels) if x in _LOW), "")
    mixed = (latest_hi, latest_lo) in (("HH", "LL"), ("LH", "HL"))
    if mixed and side:
        state = "THREATENED"

    transition_side = -side if side and state == "THREATENED" else 0
    cisd_ok = mss_ok = ohlc_ok = False
    cisd_tf = mss_tf = ""
    if transition_side:
        htf_break = _htf_protected_break(zz, ref_labels, ref_tf, transition_side, by_tf)
        if htf_break is None and getattr(cfg, "STAGE51_HTF_GATE_FAIL_CLOSED", True):
            # Stage51: no protected level / no closed H1 is NOT evidence that the
            # HTF swing broke.  Missing data used to open the gate silently.
            htf_break = False
        cisd_ctx = cisd.analyze_symbol(symbol, by_tf, transition_side)
        cisd_ok = bool(cisd_ctx and cisd_ctx.side == transition_side)
        cisd_tf = cisd_ctx.timeframe if cisd_ctx else ""
        mss_ctx = mss.analyze_symbol(symbol, by_tf, transition_side) if cisd_ok else None
        mss_ok = bool(mss_ctx and mss_ctx.alignment > 0 and mss_ctx.side == transition_side)
        mss_tf = str(getattr(mss_ctx, "timeframe", "") or "") if mss_ok else ""
        if not (cisd_ok and mss_ok) and htf_break is not False:
            recent = _recent_delivery_shift(symbol, by_tf, transition_side)
            if recent:
                cisd_ok = mss_ok = True
                cisd_tf, mss_tf = recent
        if cisd_ok and mss_ok and htf_break is False:
            # Lower-TF delivery shift inside an intact HTF protected swing:
            # internal pullback, the structure stays THREATENED.
            mss_ok = False
            mss_tf = ""
        if cisd_ok and mss_ok:
            guard = ohlc_movement.guard_event(by_tf, transition_side, 75)
            ohlc_ok = bool(guard.get("allow", True) and not guard.get("weak_reversal"))
        if cisd_ok and mss_ok and ohlc_ok:
            side, state = transition_side, "SHIFT_CONFIRMED"

    return StructureContext(
        side, state, tf, sequence, raw_side, transition_side, cisd_ok, mss_ok, ohlc_ok, cisd_tf,
        swing_side, swing_tf, sub_side, sub_tf, minor_side, minor_tf, hierarchy_state,
        mss_timeframe=mss_tf,
    )


def alignment(ctx: StructureContext | None, candidate_side: int) -> int:
    if not ctx or candidate_side not in (-1, 1) or not ctx.side:
        return 0
    return 1 if ctx.side == candidate_side else -1


def score_delta(ctx: StructureContext | None, candidate_side: int) -> int:
    """One bounded STRUCTURE-family adjustment; never an extra family/vote."""
    a = alignment(ctx, candidate_side)
    if not a: return 0
    if ctx.state == "SHIFT_CONFIRMED": return 7 if a > 0 else -7
    if ctx.state == "CONFIRMED": return 6 if a > 0 else -6
    # Active counter-trend substructure reduces confidence in the swing but
    # never becomes an independent opposite vote.
    if ctx.state == "THREATENED":
        if ctx.hierarchy_state == "SUBSTRUCTURE": return 1 if a > 0 else -3
        return 2 if a > 0 else -3
    return 0


def describe(ctx: StructureContext | None) -> str:
    if not ctx:
        return "Structure Context: нет данных"
    direction = "LONG" if ctx.side > 0 else "SHORT" if ctx.side < 0 else "RANGE"
    names = {"CONFIRMED":"подтверждена", "THREATENED":"под угрозой", "SHIFT_CONFIRMED":"смена подтверждена", "FORMING":"формируется"}
    seq = f" · {ctx.sequence}" if ctx.sequence else ""
    delivery = (f" · CISD {ctx.cisd_timeframe} → MSS/BOS" if ctx.cisd_confirmed and ctx.mss_confirmed else
                f" · CISD {ctx.cisd_timeframe}" if ctx.cisd_confirmed else "")
    hierarchy = ""
    if ctx.swing_side:
        swing_word = "LONG" if ctx.swing_side > 0 else "SHORT"
        if ctx.substructure_side:
            sub_word = "LONG" if ctx.substructure_side > 0 else "SHORT"
            hierarchy = f" · Swing {ctx.swing_timeframe} {swing_word} → Substructure {ctx.substructure_timeframe} {sub_word}"
        elif ctx.minor_side:
            minor_word = "LONG" if ctx.minor_side > 0 else "SHORT"
            hierarchy = f" · Swing {ctx.swing_timeframe} {swing_word} → Minor {ctx.minor_timeframe} {minor_word}"
        else:
            hierarchy = f" · Swing {ctx.swing_timeframe} {swing_word}"
    return f"Structure Context {ctx.timeframe}: {direction} · {names.get(ctx.state, ctx.state)}{hierarchy}{delivery}{seq}"
