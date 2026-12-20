"""Stage115 · родной белый график «Паттернов».

До Stage115 график паттерна рисовался тёмным (#10131d) и перекрашивался в
светлый функцией white_card.lighten(): без шкалы времени и цен, мелкие
подписи «ПОДТВЕРЖДЁННАЯ СТРУКТУРА» / «шея» налезали на свечи и друг на
друга, линии отмены и целей не было — их приходилось искать в тексте.

Теперь — тот же стиль, что у «Дневного блока отказа», «4 моделей ICT» и
Stage112-графиков: белый фон, время по Амстердаму, цены справа, русские
подписи у своих линий, стрелка к свече подтверждения.

Геометрия НЕ пересчитывается заново: опоры, границы, шея, зона ретеста 1-2-3,
TR1/TR2 и предел PRZ берутся из тех же функций patterns.py, что и карточка
(_chart_geometry_anchors, _chart_boundaries, pattern_123_lifecycle,
harmonic_targets, harmonic_prz_limit, widened_stop, _measured_height).
Только отображение: ничего не пишет в журналы и не меняет сигналы.
"""
from __future__ import annotations

import io
import math

import config as cfg

W_CHART, H_CHART = 1000, 680


def _anchor_names(pattern) -> dict[str, str]:
    """Короткие ярлыки детектора → понятные подписи на картинке."""
    if pattern.name in ("Двойная вершина",):
        return {"1": "Вершина 1", "2": "Вершина 2", "шея": "шея"}
    if pattern.name in ("Двойное дно",):
        return {"1": "Дно 1", "2": "Дно 2", "шея": "шея"}
    if pattern.name in ("Голова и плечи", "Перевёрнутая голова и плечи"):
        return {"ЛП": "Л. плечо", "Ш1": "шея", "Г": "Голова", "Ш2": "шея", "ПП": "П. плечо"}
    if pattern.name == "Паттерн 1-2-3":
        return {"P1": "1", "P2": "2", "P3": "3"}
    return {}


def cw_hint(n: int) -> float:
    return (W_CHART - 128) / max(1, n) * .45


def _flag_geometry(pattern, bars: list, P):
    """Индексы флагштока и паузы флага/вымпела, если детектор видит ту же фигуру."""
    if pattern.name not in P._FLAG_NAMES or len(bars) < 20:
        return None
    length = 9
    gid = pattern.geometry_id or ""
    if gid.startswith("FLAG:"):
        try:
            length = int(gid.split(":")[1])
        except (IndexError, ValueError):
            return None
    av = P.atr(bars, 14) or P._range(bars[-1])
    found = P._flag_pennant_at(pattern.tf, bars, av, length)
    if not any(q.name == pattern.name and q.side == pattern.side for q in found):
        return None
    L = len(bars)
    cons = bars[L - (length + 1):L - 1]
    return (L - (length + 9), L - (length + 2), L - (length + 1), L - 2,
            max(float(x.high) for x in cons), min(float(x.low) for x in cons))


def _level_label(pattern, P) -> str:
    name = pattern.name
    if name.startswith("Гармонический"):
        return "Точка D"
    if name in P.CANDLE_PATTERN_NAMES:
        return "Экстремум свечи"
    if name in ("Двойная вершина", "Двойное дно", "Голова и плечи", "Перевёрнутая голова и плечи"):
        return "Шея"
    if name == "Паттерн 1-2-3":
        return "Пробой точки 2"
    if name.startswith("BOS"):
        return "Пробитый уровень"
    return "Уровень пробоя"


def trade_lines(symbol: str, pattern, by_tf: dict, bars_tf: list) -> dict:
    """Отмена и цели для графика — те же правила, что в тексте карточки (_fmt).

    bars_tf — закрытые свечи ТФ фигуры, обрезанные по свече подтверждения.
    """
    import patterns as P
    direction = 1 if pattern.side == "LONG" else -1
    out: dict = {"stop": None, "stop_label": "Отмена", "targets": []}
    stop = float(pattern.level)
    entry = P._trigger_close(pattern, by_tf)
    if pattern.name.startswith("Гармонический"):
        lim = P.harmonic_prz_limit(pattern, bars_tf)
        t = P.harmonic_targets(pattern, bars_tf)
        if lim:
            stop = float(lim["limit"])
            out["stop"] = stop
            out["stop_label"] = f"Отмена (PRZ: {lim['label']})"
        if t:
            out["targets"] = [("TR1 0.382 AD", float(t["tr1"])), ("TR2 0.618 AD", float(t["tr2"]))]
        h1 = P.closed_candles((by_tf or {}).get("H1") or [], P.TF_MINUTES["H1"])
        if h1 and pattern.tf != "H1":
            entry = float(h1[-1].close)
    elif pattern.name in P.CANDLE_PATTERN_NAMES:
        out["stop"] = stop
    else:
        height = P._measured_height(pattern, bars_tf)
        if height and math.isfinite(height) and height > 0:
            out["targets"] = [("Цель по высоте фигуры", float(pattern.level) + direction * float(height))]
    wide = P.widened_stop(symbol, pattern.side, entry, stop, by_tf)
    if wide is not None:
        out["stop"] = float(wide)
        out["stop_label"] = "Отмена (мин. стоп)"
    return out


def render(symbol: str, pattern, by_tf: dict) -> io.BytesIO:
    import patterns as P
    import white_card as wc
    from PIL import Image, ImageDraw

    all_bars = P.closed_candles(by_tf.get(pattern.tf) or [], P.TF_MINUTES[pattern.tf])
    confirmation_i = next((i for i in range(len(all_bars) - 1, -1, -1)
                           if str(all_bars[i].dt) == str(pattern.dt)), None)
    if confirmation_i is not None:
        all_bars = all_bars[:confirmation_i + 1]
    scan_length = max(30, int(cfg.PATTERN_LOOKBACK.get(pattern.tf, 160)))
    scan = all_bars[-scan_length:]
    shift = len(all_bars) - len(scan)
    anchors = [(i + shift, price, label) for i, price, label in P._chart_geometry_anchors(pattern, scan)]
    boundaries = [(i0 + shift, p0, i1 + shift, p1) for i0, p0, i1, p1 in P._chart_boundaries(pattern, scan)]
    default_window = max(30, int(getattr(cfg, "PATTERN_CHART_LOOKBACK", 55)))
    first_anchor = min([i for i, _, _ in anchors] + [b[0] for b in boundaries], default=None)
    needed = (len(all_bars) - first_anchor + 5) if first_anchor is not None else 0
    if first_anchor is not None and getattr(cfg, "STAGE115_PATTERN_CHART_ZOOM", True):
        # Фигура занимает большую часть ширины: маленькая 1-2-3 из 8 свечей
        # больше не прижимается к правому краю 55-свечного окна.
        window = max(30, needed + max(12, int(needed * .6)))
    elif first_anchor is None and getattr(cfg, "STAGE115_PATTERN_CHART_ZOOM", True):
        window = 40          # свечная фигура / BOS / флаг: контекст 40 свечей
    else:
        window = max(default_window, needed)
    bars = all_bars[-window:]
    vis = len(all_bars) - len(bars)
    n = len(bars)

    side_col = wc.side_color(pattern.side)
    direction = 1 if pattern.side == "LONG" else -1
    try:
        tl = trade_lines(symbol, pattern, by_tf, all_bars)
    except Exception:
        tl = {"stop": None, "stop_label": "Отмена", "targets": []}
    retest = None
    if pattern.name == "Паттерн 1-2-3" and anchors:
        life = P.pattern_123_lifecycle(pattern.tf, scan)
        if life.get("retest_low") is not None and life.get("retest_high") is not None:
            retest = (float(life["retest_low"]), float(life["retest_high"]))

    im = Image.new("RGB", (W_CHART, H_CHART), wc.WHITE)
    d = ImageDraw.Draw(im, "RGBA")
    left, right, top, bottom = 16, W_CHART - 112, 18, H_CHART - 60
    if not bars:
        d.text((left + 60, H_CHART // 2), "НЕТ ЗАКРЫТЫХ СВЕЧЕЙ ДЛЯ КАРТИНКИ", fill=wc.INK, font=wc._font(26, True))
        out = io.BytesIO(); out.name = "pattern.png"; im.save(out, "PNG"); out.seek(0)
        return out
    prices = [v for b in bars for v in (float(b.low), float(b.high))] + [float(pattern.level)]
    prices += [p for i, p, _ in anchors if i >= vis]
    if tl.get("stop") is not None:
        prices.append(float(tl["stop"]))
    # Цель рисуем, только если она не растягивает график больше чем в 1.6 раза.
    span0 = max(prices) - min(prices)
    targets = []
    for label, price in tl.get("targets") or []:
        if min(prices) - .6 * span0 <= price <= max(prices) + .6 * span0:
            targets.append((label, price))
            prices.append(price)
    if retest:
        prices += list(retest)
    lo, hi = min(prices), max(prices)
    pad = max((hi - lo) * .10, abs(hi) * 1e-5)
    lo, hi = lo - pad, hi + pad

    def X(i):
        return left + (i + .5) / n * (right - left)

    def Y(p):
        return bottom - (p - lo) / max(1e-12, hi - lo) * (bottom - top)

    small = wc._font(17)
    for k in range(7):
        yy = top + k * (bottom - top) / 6
        d.line((left, yy, right, yy), fill="#ececea", width=1)
        d.text((right + 10, yy - 10), wc._price(symbol, hi - k * (hi - lo) / 6), fill=wc.GREY, font=small)

    if retest:
        y1, y2 = Y(retest[1]), Y(retest[0])
        d.rectangle((left, min(y1, y2), right, max(y1, y2)), fill=wc.VIOLET + "1f", outline=wc.VIOLET + "88", width=2)

    # Свечи.
    cw = max(3, (right - left) / n * .62)
    candle_boxes: list = []  # Stage117: свечи — препятствия для подписей
    for i, b in enumerate(bars):
        o, h, l, c = float(b.open), float(b.high), float(b.low), float(b.close)
        col = wc.GREEN_T if c >= o else wc.RED_T
        x = X(i)
        d.line((x, Y(h), x, Y(l)), fill=col, width=2)
        a, z = sorted((Y(o), Y(c)))
        d.rectangle((x - cw / 2, a, x + cw / 2, max(z, a + 2)), fill=col)
        candle_boxes.append((x - max(cw / 2, 3), Y(h), x + max(cw / 2, 3), Y(l)))

    late: list = []          # подписи-плашки рисуются последними, поверх всего
    boxes: list = []         # занятые прямоугольники подписей
    avoid_candles = getattr(cfg, "STAGE117_PATTERN_LABELS_AVOID_CANDLES", True)

    def free_box(x0, y0, w, h, strict=False):
        if any(x0 < b[2] + 4 and x0 + w > b[0] - 4 and y0 < b[3] + 3 and y0 + h > b[1] - 3 for b in boxes):
            return False
        if strict:
            return not any(x0 < b[2] + 2 and x0 + w > b[0] - 2 and y0 < b[3] + 2 and y0 + h > b[1] - 2
                           for b in candle_boxes)
        return True

    def put_label(x, y, text, col, above, size=19, far_ok=False):
        """Плашка у точки: сначала над/под ней, потом дальше и вбок — без наложений."""
        f = wc._font(size, True)
        w = d.textlength(text, font=f) + 16
        h = size + 11
        base_x = x - w / 2
        cands = []
        for k in range(0, 7):
            for up in ((above, not above) if k else (above,)):
                y0 = (y - h - 12 - k * (h + 4)) if up else (y + 12 + k * (h + 4))
                for dx in (0, -w / 2 - 8, w / 2 + 8, -w - 8, w + 8):
                    cands.append((base_x + dx, y0))
        spot = None
        # Stage117: сначала место, где плашка не закрывает свечи (не дальше 3 шагов
        # от точки, иначе подпись «отрывается» от своей опоры), затем как раньше.
        passes = ((True, len(cands) if far_ok else 5 + 3 * 10), (False, len(cands))) if avoid_candles else ((False, len(cands)),)
        for strict, limit in passes:
            for x0, y0 in cands[:limit]:
                x0 = max(left + 2, min(right - w - 2, x0))
                if top <= y0 <= bottom - h + 8 and free_box(x0, y0, w, h, strict):
                    spot = (x0, y0)
                    break
            if spot:
                break
        if spot is None:
            x0 = max(left + 2, min(right - w - 2, base_x))
            spot = (x0, max(top, min(bottom - h, y - h - 12 if above else y + 12)))
        boxes.append((spot[0], spot[1], spot[0] + w, spot[1] + h))
        late.append((spot[0], spot[1], text, col, size))

    names = _anchor_names(pattern)
    on = [(X(i - vis), Y(p), lab, p) for i, p, lab in anchors if vis <= i < len(all_bars)]
    for x, y, _lab, _p in on:
        boxes.append((x - 9, y - 9, x + 9, y + 9))
    # Стрелка к свече подтверждения.
    i = n - 1
    b = bars[i]
    yp = Y(float(b.low) if direction > 0 else float(b.high))
    x = X(i)
    below = direction > 0
    tip = yp + (8 if below else -8)
    stick = tip + (58 if below else -58)
    stick = max(top + 4, min(bottom - 4, stick))
    d.line((x, stick, x, tip + (12 if below else -12)), fill=side_col, width=3)
    d.polygon([(x, tip), (x - 9, tip + (16 if below else -16)), (x + 9, tip + (16 if below else -16))], fill=side_col)
    word = P._chart_status_label(pattern)
    word = {"ПОДТВЕРЖДЁННАЯ СТРУКТУРА": "ПОДТВЕРЖДЕНИЕ", "ЗАКРЫТАЯ СВЕЧНАЯ ФИГУРА": "СВЕЧНАЯ ФИГУРА",
            "РЕАКЦИЯ У ТОЧКИ D": "РЕАКЦИЯ ОТ D"}.get(word, word)
    boxes.append((x - 10, min(stick, tip), x + 10, max(stick, tip)))
    arrow_label = (x, stick, word, side_col, not below)
    if not getattr(cfg, "STAGE117_PATTERN_LABELS_AVOID_CANDLES", True):
        put_label(x, stick, word, side_col, above=not below, size=19)
        arrow_label = None

    # Флаг / вымпел: флагшток и коробка паузы — те же свечи, что взял детектор.
    flag = _flag_geometry(pattern, all_bars, P)
    if flag:
        ps, pe, c0, c1, ch, cl = flag
        if ps >= vis:
            xs, xe = X(ps - vis), X(pe - vis)
            d.line((xs, Y(float(all_bars[ps].close)), xe, Y(float(all_bars[pe].close))), fill=wc.NAVY, width=5)
            put_label((xs + xe) / 2, (Y(float(all_bars[ps].close)) + Y(float(all_bars[pe].close))) / 2,
                      "флагшток", wc.NAVY, above=(direction > 0), size=17)
        if c0 >= vis:
            bx0, bx1 = X(c0 - vis) - cw_hint(n) , X(c1 - vis) + cw_hint(n)
            d.rectangle((bx0, Y(ch), bx1, Y(cl)), fill=wc.NAVY + "14", outline=wc.NAVY, width=2)
            put_label((bx0 + bx1) / 2, Y(ch) if direction < 0 else Y(cl),
                      "вымпел" if "вымпел" in pattern.name else "флаг", wc.NAVY, above=(direction < 0), size=17)
    # Границы треугольников / клиньев / прямоугольников.
    for (i0, p0, i1, p1), col, label in zip(boundaries, (wc.BLUE, wc.VIOLET), ("верхняя граница", "нижняя граница")):
        if i0 >= vis:
            x0, x1 = X(i0 - vis), X(min(n - 1, i1 - vis))
            d.line((x0, Y(p0), x1, Y(p1)), fill=col, width=4)
            put_label(x0 + 70, Y(p0), label, col, above=(label.startswith("верх")), size=17)

    # Фигура: реальные опоры детектора, соединённые по времени.
    if len(on) >= 2:
        if pattern.name.startswith("Гармонический") and len(on) == 5:
            xa, aa, ba, ca, da = on
            d.polygon([(xa[0], xa[1]), (aa[0], aa[1]), (ba[0], ba[1])], fill=wc.NAVY + "14")
            d.polygon([(ba[0], ba[1]), (ca[0], ca[1]), (da[0], da[1])], fill=wc.NAVY + "14")
        d.line([(x, y) for x, y, _, _ in on], fill=wc.NAVY, width=4)
    if pattern.name.startswith("Гармонический") and len(on) >= 4:
        # Пунктирные связи с коэффициентами, как в учебниках Карни.
        pts = {lab: (x, y, p) for x, y, lab, p in on}

        def ratio(a, b, c):
            ab = abs(pts[b][2] - pts[a][2])
            return abs(pts[c][2] - pts[b][2]) / ab if ab > 0 else None

        pairs = ([("X", "B", ("X", "A", "B")), ("A", "C", ("A", "B", "C")),
                  ("B", "D", ("B", "C", "D")), ("X", "D", ("X", "A", "D"))]
                 if "X" in pts else [("A", "C", ("A", "B", "C")), ("B", "D", ("B", "C", "D"))])
        for s, e, (a, b, c) in pairs:
            if s in pts and e in pts:
                x0, y0, _ = pts[s]
                x1, y1, _ = pts[e]
                steps = int(max(abs(x1 - x0), abs(y1 - y0)) / 14) or 1
                for k in range(0, steps, 2):
                    t0, t1 = k / steps, min(1, (k + 1) / steps)
                    d.line((x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0, x0 + (x1 - x0) * t1, y0 + (y1 - y0) * t1),
                           fill="#9a9a9a", width=2)
                r = ratio(a, b, c) if (a, b, c) != ("X", "A", "D") else (
                    abs(pts["D"][2] - pts["A"][2]) / abs(pts["A"][2] - pts["X"][2])
                    if abs(pts["A"][2] - pts["X"][2]) > 0 else None)
                if r is not None:
                    txt = f"{r:.3f}".rstrip("0").rstrip(".")
                    f = wc._font(16, True)
                    tw = d.textlength(txt, font=f) + 10
                    mx, my = (x0 + x1) / 2 - tw / 2, (y0 + y1) / 2 - 12
                    d.rounded_rectangle((mx, my, mx + tw, my + 24), radius=5, fill="#ffffffdd", outline="#bdbdbd")
                    d.text((mx + 5, my + 3), txt, fill=wc.GREY, font=f)
    # Наклонная шея Г&П: через Ш1 и Ш2 до свечи подтверждения.
    if len(on) == 5 and on[1][2] == "Ш1":
        d.line((on[1][0], on[1][1], X(n - 1), Y(float(pattern.level))), fill=wc.AMBER_T, width=3)
    for idx, (x, y, lab, p) in enumerate(on):
        d.ellipse((x - 8, y - 8, x + 8, y + 8), fill=wc.NAVY, outline=wc.WHITE, width=2)
        prev_p = on[idx - 1][3] if idx > 0 else None
        next_p = on[idx + 1][3] if idx + 1 < len(on) else None
        neigh = [q for q in (prev_p, next_p) if q is not None]
        is_high = bool(neigh) and all(p >= q for q in neigh)
        put_label(x, y, names.get(lab, lab), wc.NAVY, above=is_high)
    if arrow_label:
        # Stage117: опоры фигуры подписываются первыми, плашка стрелки — в оставшееся место.
        ax, ay, aword, acol, aabove = arrow_label
        put_label(ax, ay, aword, acol, above=aabove, size=19, far_ok=True)

    if not on and not boundaries and not (pattern.name in P.CANDLE_PATTERN_NAMES
                                          or pattern.name.startswith(tuple(P._FLAG_NAMES) + ("BOS",))):
        d.text((left + 8, top + 6), "опоры фигуры не восстановлены — показан только уровень",
               fill=wc.AMBER_T, font=wc._font(17, True))

    # Горизонтали: уровень подтверждения (сплошная), отмена (пунктир), цели (точки).
    def hline(price, col, style, label):
        yy = Y(price)
        if style == "solid":
            d.line((left, yy, right, yy), fill=col, width=3)
        else:
            wc._dash(d, left, yy, right, col, 3 if style == "dash" else 2,
                     14 if style == "dash" else 4, 8 if style == "dash" else 6)
        text = f"{label} {wc._price(symbol, price)}"
        f = wc._font(18, True)
        w = d.textlength(text, font=f) + 16
        want = yy - 15
        # Подпись у своей линии: слева, иначе справа, иначе чуть выше/ниже.
        spot = None
        if avoid_candles:
            # Stage117: на самой линии — слева или справа, где нет свечей.
            for x0 in (left + 6, right - 4 - w):
                if top <= want <= bottom - 30 and free_box(x0, want, w, 30, strict=True):
                    spot = (x0, want)
                    break
        for k in range(0 if spot is None else 8, 8):
            for dy in ((0,) if k == 0 else (-k * 32, k * 32)):
                for x0 in (left + 6, right - 4 - w):
                    y0 = want + dy
                    if top <= y0 <= bottom - 30 and free_box(x0, y0, w, 30):
                        spot = (x0, y0)
                        break
                if spot:
                    break
            if spot:
                break
        if spot is None:
            spot = (left + 6, max(top, min(bottom - 30, want)))
        boxes.append((spot[0], spot[1], spot[0] + w, spot[1] + 30))
        late.append((spot[0], spot[1], text, col, 18))

    hline(float(pattern.level), side_col, "solid", _level_label(pattern, P))
    if tl.get("stop") is not None and abs(float(tl["stop"]) - float(pattern.level)) > 1e-12:
        hline(float(tl["stop"]), wc.INK, "dash", tl.get("stop_label") or "Отмена")
    elif tl.get("stop") is not None:
        pass  # отмена совпадает с уровнем (свечная фигура): одна линия
    for label, price in targets:
        hline(price, wc.BLUE, "dot", label)

    for x0, y0, text, col, size in late:
        f = wc._font(size, True)
        w = d.textlength(text, font=f) + 16
        d.rounded_rectangle((x0, y0, x0 + w, y0 + size + 11), radius=7, fill=wc.WHITE, outline=col, width=2)
        d.text((x0 + 8, y0 + 4), text, fill=col, font=f)

    # Ось времени (Амстердам).
    tz = wc._local_tz()
    step = max(1, n // 7)
    prev_day, last_right = None, -1e9
    for k in range(0, n, step):
        t = wc._utc(bars[k].dt)
        if t is None:
            continue
        loc = t.astimezone(tz)
        if pattern.tf in ("D1", "W1"):
            lab = loc.strftime("%d.%m")
        elif loc.date() != prev_day:
            lab = loc.strftime("%d.%m %H:%M")
        else:
            lab = loc.strftime("%H:%M")
        tw = d.textlength(lab, font=small)
        tx = max(2, min(right - tw, X(k) - tw / 2))
        if tx < last_right + 10:
            continue
        prev_day, last_right = loc.date(), tx + tw
        d.line((X(k), bottom, X(k), bottom + 6), fill=wc.GREY, width=2)
        d.text((tx, bottom + 10), lab, fill=wc.GREY, font=small)
    d.text((left, bottom + 34), f"время Амстердам · закрытые свечи {pattern.tf} · фигура не гарантирует продолжения",
           fill="#9a9a9a", font=wc._font(16))
    out = io.BytesIO()
    out.name = f"pattern_{symbol.replace('/', '')}_{pattern.tf}_{str(pattern.dt).replace(':', '-')}.png"
    im.save(out, "PNG")
    out.seek(0)
    return out
