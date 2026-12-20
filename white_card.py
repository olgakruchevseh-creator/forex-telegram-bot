"""Stage112 · белые картинки для всех сигнальных модулей.

Стиль как у «Дневного блока отказа» / «4 моделей ICT» / картинки сессии:
светлый фон 1080 px, крупный заголовок, главные цифры карточки прямо на
картинке, график в белой панели и блок «КАК ЧИТАТЬ».

Три части:
  * lighten()       — тёмный график модуля → светлый. Яркость инвертируется,
                      тон и насыщенность сохраняются, поэтому зелёная зона
                      остаётся зелёной, синяя линия — синей, жёлтая — жёлтой.
  * candle_chart()  — белый свечной график для модулей, которые раньше
                      рисовали через matplotlib (ось «номер свечи», мелкий
                      английский текст). Время по Амстердаму, русские подписи.
  * apply()         — собирает карточку: шапка + цифры + график + советы.

Только отображение: ничего не пишет в журналы и не меняет сигналы.
Любая ошибка → уходит прежняя картинка модуля (лог STAGE112_WHITE_CARD_FAILED).
"""
from __future__ import annotations

import io
import logging
import re
from datetime import datetime, timedelta, timezone

import config as cfg

log = logging.getLogger(__name__)

BG, INK, GREY, LGREY, RED, WHITE = "#f1f1ef", "#121212", "#6b6b6b", "#dedede", "#e8401c", "#ffffff"
GREEN_T, RED_T, AMBER_T, BLUE, VIOLET, NAVY = "#1aa055", "#d9431e", "#c98a00", "#2f6fdb", "#7b3fb5", "#1f3b73"
W = 1080

_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d\u2B00-\u2BFF\u2190-\u21FF\u2300-\u23FF\u25B6\u25C0]")
_KEEP_ARROWS = {"↑", "↓", "→", "←", "↗", "↘", "↩"}
_PAIR_RE = re.compile(r"\b(EUR|GBP|AUD|NZD|USD)\s?/?\s?(USD|JPY|CHF|CAD)\b")
_TF_RE = re.compile(r"\b(M5|M15|M30|H1|H4|D1|W1)\b")

# Модули, которые уже рисуют белую карточку сами — их не трогаем.
NATIVE_WHITE = {"rejection_block_d1", "ict_entry_models", "session_chart_white"}

MODULES: dict[str, tuple[str, list[str]]] = {
    "patterns": ("Паттерн", [
        "Тёмно-синие точки и линии — опоры фигуры, найденные детектором по закрытым свечам. "
        "Сплошная линия цвета сделки — уровень подтверждения (шея, пробой, точка D). "
        "Чёрный пунктир — отмена, синие точки — цели (высота фигуры или TR1/TR2 по Карни). "
        "Стрелка — свеча подтверждения. Фигура не гарантирует продолжения."]),
    "disbalance": ("Дисбаланс", [
        "Рамка — импульсная свеча. Цветная зона — зона импульса: при возврате к ней ждём реакцию. "
        "Синий пунктир — пробитый уровень BOS."]),
    "bpr": ("BPR · Balanced Price Range", [
        "BPR — место, где перекрылись две встречные FVG. Цена вернулась в эту зону и отреагировала — "
        "зона работает как поддержка/сопротивление."]),
    "quasimodo": ("Квазимодо · QM", [
        "Квазимодо — ложное обновление экстремума и слом структуры. Зона QM — откуда ждём вход, "
        "отмена — за последним экстремумом."]),
    "killer": ("KILLER", [
        "KILLER — совпали независимые семейства сигналов. Линии ENTRY / CANCEL / TR — вход, отмена "
        "и цели. Прямоугольники — зоны семейств, список под графиком — какие семейства совпали."]),
    "imbalance": ("Imbalance · FVG", [
        "FVG — разрыв между тенями 1-й и 3-й свечи импульса. Зона показывает, куда цена может "
        "вернуться; сама зона — не вход, вход только после реакции."]),
    "zigzag": ("ZigZag", [
        "Ломаная соединяет подтверждённые вершины и основания. Оценка внизу — сколько закрытых H1 "
        "обычно проходит до следующего угла."]),
    "amd": ("AMD · Power of Three", [
        "AMD: накопление → манипуляция (ложный вынос против сделки) → распределение в сторону сделки."]),
    "weekly_rhythm": ("Ритм недели", [
        "Ритм недели — где неделя обычно ставит экстремум по истории пары. Это фон, не вход."]),
    "crt": ("CRT · Candle Range Theory", [
        "Синяя зона — диапазон опорной свечи, жёлтая линия — её середина 50%. Снятие края и "
        "возврат внутрь дают направление к противоположному краю."]),
    "fibonacci": ("Сетка Фибоначчи", [
        "Синим — импульс, жёлтым — коррекция 50–61,8%. Сигнал — реакция от зоны на закрытой свече."]),
    "ats": ("ATS Reversal Point", [
        "Пунктир — экстремум разворота, точки — уровень-триггер. Разворот подтверждён закрытой H1."]),
    "fib_smc": ("Fib + SMC", [
        "Серая зона — откат по Фибоначчи, жёлтая — FVG в зоне OTE, голубая — Order Block. "
        "Пунктир — пробитый уровень BOS. Вход подтверждён закрытой H1."]),
    "poc": ("POC · профиль объёма", [
        "POC — цена с наибольшим объёмом. Полоса VAL–VAH — зона стоимости (≈70% объёма). "
        "VWAP — средняя цена с учётом объёма."]),
    "order_block": ("Ретест Order Block", [
        "Order Block — последняя встречная свеча перед импульсом, который пробил структуру (BOS). "
        "Цена вернулась в зону и отреагировала — это ретест."]),
    "breaker": ("Breaker Block", [
        "Breaker — пробитый Order Block, сменивший роль (бывшая поддержка стала сопротивлением "
        "или наоборот). Пунктир — уровень BOS, точечная — середина зоны."]),
    "silver_bullet": ("ICT Silver Bullet", [
        "FVG в окне Silver Bullet после снятия ликвидности. CE — середина FVG (вход), SL — стоп, "
        "TR1–TR3 — цели."]),
    "smart_money_62_26": ("Smart Money 62-26", [
        "Снятие ликвидности → слом структуры (MSS/BOS) → откат в зону 62%. Жёлтая полоса — FVG, "
        "если она есть внутри зоны."]),
    "liquidity_sweep": ("Снятие ликвидности", [
        "Пунктир — уровень ликвидности (стопы за экстремумом). Цена вынесла его тенью и закрылась "
        "обратно — это снятие, ждём движение в другую сторону."]),
    "retest": ("Ретест", [
        "Пунктир — пробитый уровень. Цена вернулась к нему и удержалась на закрытии — это ретест."]),
    "chain_entries": ("Chain Entry", [
        "Цепочка: структура старшего ТФ → пробой BOS → вход на закрытой M15."]),
    "daily_high_low": ("PDH / PDL", [
        "PDH/PDL — максимум и минимум вчерашнего дня. Закрытие за уровнем — пробой; вынос тенью "
        "и возврат — снятие и разворот."]),
    "consolidation": ("Выход из консолидации", [
        "Прямоугольник — зона консолидации. Закрытие свечи за её краем показывает направление выхода."]),
    "accumulation_distribution": ("Фаза и выход", [
        "Фаза накопления/распределения на D1/H4/H1 и выход из неё, подтверждённый закрытой H1."]),
    "levels": ("Уровни", [
        "Цветные полосы — уровни поддержки/сопротивления. Пробой, удержание и отбой считаются "
        "только по закрытию свечи."]),
    "h4_open_sweep": ("H4 Open Sweep", [
        "Жёлтый пунктир — открытие H4, синяя линия — уровень разворота. Цена сняла экстремум за "
        "линией открытия и развернулась на M15 — вход, стоп за снятием."]),
    "h4_open_drive": ("H4 Open Drive", [
        "Жёлтый пунктир — открытие H4. Рывок от открытия, который удержался на закрытых M15, — "
        "продолжение в его сторону."]),
}

# Stage115: откат белого графика паттернов → прежняя подсказка (без линий отмены/целей).
PATTERNS_TIP_OLD = ["Фигура построена только по закрытым свечам. Линии — её границы и уровень подтверждения, "
                    "точка — свеча, на которой фигура подтвердилась. Фигура не гарантирует продолжения."]

# Строки карточки, которые не несут смысла на картинке.
_SKIP_KEYS = ("Structural shift", "Оценка сценария", "Метка свечи", "Пара")
_EXPLAIN_KEYS = ("Факт", "Смысл", "Вывод", "Что это", "Почему", "Идея", "Что означает")
_SIDE_KEYS = ("направление", "сторона сценария", "сторона")

# Stage113 (F113-2): на картинку сначала цифры сделки, потом структура, потом остальное.
# Раньше брались первые 9 строк: у KILLER это были Score/OHLC/контексты, а вход,
# TR1–TR3 и отмена на картинку не попадали; у Silver Bullet — «ДЕТАЛИ» и время UTC
# вместо SL/TR.
_P0 = re.compile(r"^(вход|entry|цена подтверждения|цена закрытия|отмена|уровень отмены|стоп|sl\b|"
                 r"tr\s?\d|tp\s?\d|ориентир tr|цел[ьи]|риск)", re.I)
_P1 = re.compile(r"(зон|уровень|bos|fvg|mss|ликвидн|линия|снят|sweep|ключев|паттерн|pivot|poc|"
                 r"\bval\b|\bvah\b|семейств|\bce\b|50%|order block|breaker|экстремум|триггер|окно)", re.I)


def _rank(key: str, val: str) -> int:
    head = key or val
    if _P0.search(head):
        return 0
    if _P1.search(head):
        return 1
    return 2


def _is_header(text: str) -> bool:
    """«ДЕТАЛИ», «КОНТЕКСТ» — заголовок раздела, не факт."""
    t = text.strip()
    return bool(t) and len(t) <= 24 and t.upper() == t and not re.search(r"\d", t) and ":" not in t


# ── шрифты ───────────────────────────────────────────────────────────────────

def _font(size: int, bold: bool = False):
    import rejection_block_d1 as rb
    return rb._font(size, bold)


def _wrap(draw, text: str, font, width: int) -> list[str]:
    import rejection_block_d1 as rb
    return rb._wrap(draw, text, font, width)


def _local_tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo(getattr(cfg, "LOCAL_TZ_NAME", "Europe/Amsterdam"))


def _price(symbol: str, value: float) -> str:
    return f"{float(value):.{3 if 'JPY' in str(symbol) else 5}f}"


# ── разбор текста карточки ───────────────────────────────────────────────────

# Stage113 (F113-5): галочки внутри строки несут смысл («H4 ✅ · H1 ✅ · D1 ➖») —
# раньше они вырезались вместе с эмодзи и оставалось «H4 · H1 · D1».
_MARKS = {"✅": "✓", "✔": "✓", "☑": "✓", "❌": "✗", "✖": "✗", "➖": "–"}


def _strip(line: str) -> str:
    body = line.lstrip()
    if getattr(cfg, "STAGE113_WHITE_CARD_FIXES", True):
        while body and (body[0] in _MARKS or _EMOJI_RE.match(body[0])) and body[0] not in _KEEP_ARROWS:
            body = body[1:].lstrip()       # ведущий значок строки («✅ Факт:») просто убрать
        body = "".join(_MARKS.get(ch, ch) for ch in body)
    out = "".join(ch for ch in body if ch in _KEEP_ARROWS or ch in "✓✗" or not _EMOJI_RE.match(ch))
    out = re.sub(r"\s{2,}", " ", out).strip(" ·|-—")
    return out.lstrip("".join(_KEEP_ARROWS) + " ").strip()


def _side_of(text: str) -> str:
    up = text.upper()
    hits = []
    for word, side in (("LONG", "LONG"), ("ЛОНГ", "LONG"), ("ПОКУПК", "LONG"), ("BUY", "LONG"),
                       ("SHORT", "SHORT"), ("ШОРТ", "SHORT"), ("ПРОДАЖ", "SHORT"), ("SELL", "SHORT")):
        # Stage113 (F113-7): «BUY-SIDE / SELL-SIDE ликвидность» — не сторона сделки.
        m = re.search(r"(?<![A-ZА-ЯЁ])" + word + r"(?![A-Z]|-SIDE|\s+SIDE)", up)
        if m:
            hits.append((m.start(), side))
    return min(hits)[1] if hits else ""


def _split_kv(line: str) -> tuple[str, str, str]:
    """«Ключ: значение». Двоеточие времени (09:00) ключом не считается."""
    m = re.match(r"^([^:]{1,40}?):(?:\s+|$)(.*)$", line)
    if not m:
        return line, "", ""
    return m.group(1).strip(), ":", m.group(2).strip()


def parse_card(text: str) -> dict:
    """Заголовок, пара, ТФ, сторона, строки «ключ: значение» и пояснение."""
    lines = [l for l in str(text or "").splitlines()]
    clean = []
    for raw in lines:
        if not raw.strip() or set(raw.strip()) <= set("━─—-=_ "):
            continue
        clean.append((raw, _strip(raw)))
    title = next((c for _, c in clean if c), "")
    symbol = ""
    m = _PAIR_RE.search(str(text or ""))
    if m:
        symbol = f"{m.group(1)}/{m.group(2)}"
    side = ""
    for _, c in clean:
        if c.lower().startswith("направление"):
            side = _side_of(c)
            break
    side = side or _side_of(title) or _side_of(str(text or ""))
    tf = ""
    for _, c in clean:
        if re.match(r"(таймфрейм|тф)\b", c.lower()):
            mt = _TF_RE.search(c)
            tf = mt.group(1) if mt else ""
            break
    if not tf:
        mt = _TF_RE.search(title)
        tf = mt.group(1) if mt else ""
    fix = getattr(cfg, "STAGE113_WHITE_CARD_FIXES", True)
    facts: list[tuple[str, str]] = []
    explain: list[str] = []
    when = ""
    for i, (raw, c) in enumerate(clean):
        if not c or (i == 0 and c == title):
            continue
        if "🕐" in raw or re.match(r"^\d\d\.\d\d(\.\d{4})? \d\d:\d\d", c):
            when = c
            continue
        if "🧪" in raw or "не торговый сигнал" in c.lower():
            continue
        key, sep, val = _split_kv(c)
        if sep and key.startswith(_EXPLAIN_KEYS):
            explain.append(val.strip())
            continue
        if sep and key.startswith(_SKIP_KEYS):
            continue
        if symbol and c.startswith(symbol):
            c = c[len(symbol):].strip(" ·")
            if not c:
                continue
            key, sep, val = _split_kv(c)
        if sep and key.lower().startswith(_SIDE_KEYS if fix else ("направление",)):
            continue  # сторона уже в шапке
        if fix and not sep and _is_header(c):
            continue
        if sep and key.lower().startswith("таймфрейм") and val.strip() == tf:
            continue
        if (sep and tf and key.lower().startswith("таймфрейм") and getattr(cfg, "STAGE115_CARD_TF_DEDUP", True)
                and re.match(re.escape(tf) + r"\s*(\(|$)", val.strip())):
            continue  # Stage115: «Таймфрейм: H1 (час)» = шапка «EUR/USD · H1»
        if sep and not val.strip(" —-·"):
            continue  # «Подтверждение зоны: —»
        if sep and 0 < len(key) <= 34:
            facts.append((key, val.strip()))
        else:
            facts.append(("", c))
    status = "trade"
    if fix:
        if "ЖДЁМ" in title.upper():
            status = "wait"
        elif "НАБЛЮДЕНИЕ" in title.upper() or "НЕ ВХОД" in title.upper():
            status = "observe"
    return {"title": title, "symbol": symbol, "side": side, "tf": tf,
            "facts": facts, "explain": explain, "when": when, "status": status}


def card_facts(info: dict, limit: int) -> list[tuple[str, str]]:
    """Stage113: какие строки карточки выносить на картинку и в каком порядке."""
    facts = list(info["facts"])
    if not getattr(cfg, "STAGE113_WHITE_CARD_FIXES", True):
        return facts[:limit]
    if getattr(cfg, "STAGE114_WHITE_POLISH", True):
        # Stage114 (F114-2): у KILLER «Качество: 88» — повтор «Killer Score: 88/100»
        # (Stage113 это заявлял, но строка оставалась и занимала место).
        score = next((re.match(r"\s*(\d+)", v) for k, v in facts if "score" in k.lower()), None)
        if score:
            facts = [(k, v) for k, v in facts
                     if not (k.lower() == "качество" and v.strip().split("/")[0].strip() == score.group(1))]
    order = sorted(range(len(facts)), key=lambda i: (_rank(*facts[i]), i))
    return [facts[i] for i in order[:limit]]


# ── светлая перекраска тёмного графика ───────────────────────────────────────

def is_dark(img) -> bool:
    import numpy as np
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    border = np.concatenate([a[:6].reshape(-1, 3), a[-6:].reshape(-1, 3),
                             a[:, :6].reshape(-1, 3), a[:, -6:].reshape(-1, 3)])
    return float(np.median(border.mean(1))) < 90.0


def lighten(img):
    """Тёмный фон → белый. Яркость L → 1−L, тон и насыщенность сохраняются
    (rgb + 1 − max − min). Яркие насыщенные цвета затем чуть притемняются,
    чтобы зелёный/жёлтый читались на белом."""
    import numpy as np
    from PIL import Image
    a = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    mx, mn = a.max(2, keepdims=True), a.min(2, keepdims=True)
    a = a + 1.0 - mx - mn
    border = np.concatenate([a[:4].reshape(-1, 3), a[-4:].reshape(-1, 3)])
    bg = np.median(border, 0)
    a = np.clip(a / np.maximum(bg, .5), 0.0, 1.0)
    mx, mn = a.max(2, keepdims=True), a.min(2, keepdims=True)
    chroma = mx - mn
    light = (mx + mn) / 2.0
    weight = np.clip((chroma - .18) / .22, 0.0, 1.0)
    cap = float(getattr(cfg, "STAGE112_LIGHTEN_COLOR_CAP", 0.40))
    a = np.clip(a + np.minimum(0.0, cap - light) * weight, 0.0, 1.0)
    return Image.fromarray((a * 255.0 + .5).astype(np.uint8))


# ── белый свечной график (замена matplotlib) ─────────────────────────────────

def _utc(raw) -> datetime | None:
    try:
        dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _val(row, key):
    return float(row[key]) if isinstance(row, dict) else float(getattr(row, key))


def _dash(draw, x0, y, x1, color, width=2, dash=12, gap=8):
    x = x0
    while x < x1:
        draw.line((x, y, min(x + dash, x1), y), fill=color, width=width)
        x += dash + gap


def _pill(draw, x, y, text, color, size=19, right=False):
    f = _font(size, True)
    w = draw.textlength(text, font=f) + 16
    if right:
        x -= w
    draw.rounded_rectangle((x, y, x + w, y + size + 11), radius=7, fill=WHITE, outline=color, width=2)
    draw.text((x + 8, y + 4), text, fill=color, font=f)
    return w


def _place(occupied, y, h, lo, hi):
    """Ближайшее к y свободное место по вертикали.

    Stage113 (F113-3): прежний цикл «вниз, а если не влезает — вверх» на трёх-четырёх
    близких линиях качался между двумя занятыми местами и через 40 шагов ставил
    подпись прямо на соседнюю (у Silver Bullet TR2 пряталась под TR1)."""
    y = max(lo, min(hi - h, y))

    def free(v):
        return not any(v < b + 3 and v + h > a - 3 for a, b in occupied)

    if getattr(cfg, "STAGE113_WHITE_CARD_FIXES", True):
        if not free(y):
            cands = {lo, hi - h}
            for a, b in occupied:
                cands.update((b + 4, a - h - 4))
            cands = [v for v in cands if lo <= v <= hi - h and free(v)]
            if cands:
                y = min(cands, key=lambda v: (abs(v - y), v))
        occupied.append((y, y + h))
        return y
    for _ in range(40):
        clash = next(((a, b) for a, b in occupied if y < b + 3 and y + h > a - 3), None)
        if not clash:
            break
        y = clash[1] + 4 if clash[1] + 4 + h <= hi else clash[0] - h - 4
        y = max(lo, min(hi - h, y))
    occupied.append((y, y + h))
    return y


def candle_chart(symbol: str, bars, tf: str, *, zones=(), lines=(), marks=(), name: str = "chart.png"):
    """Белый график закрытых свечей.

    zones: dict(low, high, color, label[, start]) — полоса (start — индекс свечи начала);
    lines: dict(price, color, style='dash'|'dot'|'solid', label);
    marks: dict(index, price, text, color, below=False) — стрелка к свече.
    """
    from PIL import Image, ImageDraw
    rows = list(bars or [])
    if not rows:
        return None
    CW, CH = 1000, 660
    im = Image.new("RGB", (CW, CH), WHITE)
    d = ImageDraw.Draw(im, "RGBA")
    left, right, top, bottom = 16, CW - 112, 16, CH - 58
    prices = [v for r in rows for v in (_val(r, "low"), _val(r, "high"))]
    for z in zones:
        prices += [float(z["low"]), float(z["high"])]
    for ln in lines:
        prices.append(float(ln["price"]))
    lo, hi = min(prices), max(prices)
    pad = max((hi - lo) * .07, 1e-9)
    lo, hi = lo - pad, hi + pad
    n = len(rows)

    def X(i):
        return left + (i + .5) / n * (right - left)

    def Y(p):
        return bottom - (p - lo) / max(1e-12, hi - lo) * (bottom - top)

    small = _font(17)
    for k in range(7):
        yy = top + k * (bottom - top) / 6
        d.line((left, yy, right, yy), fill="#ececea", width=1)
        d.text((right + 10, yy - 10), _price(symbol, hi - k * (hi - lo) / 6), fill=GREY, font=small)
    tags: list = []
    rtags: list = []   # правая колонка (рядом со стрелкой сигнала)
    late = []
    for z in zones:
        col = z.get("color", BLUE)
        x0 = X(max(0, min(n - 1, int(z.get("start", 0))))) - (right - left) / n / 2 if z.get("start") else left
        y1, y2 = Y(float(z["high"])), Y(float(z["low"]))
        d.rectangle((x0, y1, right, y2), fill=col + "26", outline=col + "aa", width=2)
        if z.get("label"):
            ty = _place(tags, y1 - 31 if y1 - 31 > top else y1 + 3, 30, top, bottom)
            late.append((x0 + 6, ty, z["label"], col, False))
    cw = max(3, (right - left) / n * .62)
    for i, r in enumerate(rows):
        o, h, l, c = (_val(r, k) for k in ("open", "high", "low", "close"))
        col = GREEN_T if c >= o else RED_T
        x = X(i)
        d.line((x, Y(h), x, Y(l)), fill=col, width=2)
        a, b = sorted((Y(o), Y(c)))
        d.rectangle((x - cw / 2, a, x + cw / 2, max(b, a + 2)), fill=col)
    fix = getattr(cfg, "STAGE113_WHITE_CARD_FIXES", True)
    mboxes: list = []
    for mk in marks:
        i = max(0, min(n - 1, int(mk["index"])))
        x, yp = X(i), Y(float(mk["price"]))
        col = mk.get("color", INK)
        below = bool(mk.get("below"))
        ya = yp + (60 if below else -60)
        ya = max(top + 34, min(bottom - 8, ya))
        f = _font(19, True)
        tw = d.textlength(mk["text"], font=f) + 16
        my = ya + (2 if below else -32)
        lx = max(left + 2, min(right - tw - 2, x - tw / 2))
        stick = ya
        if fix:
            # Stage113 (F113-4): метки соседних свечей (BOS / удержание / ретест /
            # подтверждение) ложились одна на другую. Сдвигаем подпись дальше от свечи.
            for _ in range(8):
                hit = any(lx < bx1 + 4 and lx + tw > bx0 - 4 and my < by1 + 3 and my + 30 > by0 - 3
                          for bx0, by0, bx1, by1 in mboxes)
                nxt = my + (34 if below else -34)
                if not hit or not (top <= nxt <= bottom - 30):
                    break
                my = nxt
            mboxes.append((lx, my, lx + tw, my + 30))
            stick = my if below else my + 30
        d.line((x, stick, x, yp + (8 if below else -8)), fill=col, width=3)
        tip = yp + (6 if below else -6)
        d.polygon([(x, tip), (x - 8, tip + (14 if below else -14)), (x + 8, tip + (14 if below else -14))], fill=col)
        rtags.append((my, my + 30))
        late.append((lx, my, mk["text"], col, False))
    for ln in lines:
        col, yy = ln.get("color", INK), Y(float(ln["price"]))
        style = ln.get("style", "dash")
        if style == "solid":
            d.line((left, yy, right, yy), fill=col, width=3)
        else:
            _dash(d, left, yy, right, col, 3 if style == "dash" else 2, 14 if style == "dash" else 4, 8 if style == "dash" else 6)
        if ln.get("label"):
            # Подпись у своей линии: сначала левая колонка, если там занято — правая.
            label = f"{ln['label']} {_price(symbol, float(ln['price']))}"
            want = yy - 15
            trial = list(tags)
            ty = _place(trial, want, 30, top, bottom)
            if abs(ty - want) <= 18:
                tags.append((ty, ty + 30))
                late.append((left + 6, ty, label, col, False))
            else:
                ty = _place(rtags, want, 30, top + 34, bottom)
                late.append((right - 4, ty, label, col, True))
    for x, y, text, col, rgt in late:
        _pill(d, x, y, text, col, 18, right=rgt)
    tz = _local_tz()
    step = max(1, n // 7)
    prev_day = None
    last_right = -1e9
    for i in range(0, n, step):
        t = _utc(getattr(rows[i], "dt", None) if not isinstance(rows[i], dict) else rows[i].get("dt"))
        if t is None:
            continue
        loc = t.astimezone(tz)
        if tf == "D1":
            lab = loc.strftime("%d.%m")
        elif loc.date() != prev_day:
            lab = loc.strftime("%d.%m %H:%M")
        else:
            lab = loc.strftime("%H:%M")
        tw = d.textlength(lab, font=small)
        tx = max(2, min(right - tw, X(i) - tw / 2))
        if fix and tx < last_right + 10:
            continue  # Stage113: «13.12 14:00» и «14.12 00:00» налезали друг на друга
        prev_day = loc.date()
        last_right = tx + tw
        d.line((X(i), bottom, X(i), bottom + 6), fill=GREY, width=2)
        d.text((tx, bottom + 10), lab, fill=GREY, font=small)
    d.text((left, bottom + 34), f"время Амстердам · закрытые свечи {tf}", fill="#9a9a9a", font=_font(16))
    out = io.BytesIO()
    out.name = name
    im.save(out, "PNG")
    out.seek(0)
    return out


def side_color(side) -> str:
    return GREEN_T if str(side or "").upper() in ("LONG", "BUY") else RED_T if str(side or "").upper() in ("SHORT", "SELL") else INK


def ru_side(side) -> str:
    return {"LONG": "ЛОНГ", "BUY": "ЛОНГ", "SHORT": "ШОРТ", "SELL": "ШОРТ"}.get(str(side or "").upper(), "")


def arrow_mark(bars, side, text, index=None) -> dict:
    """Стрелка к свече: ЛОНГ — снизу к минимуму, ШОРТ — сверху к максимуму."""
    rows = list(bars or [])
    i = len(rows) - 1 if index is None else int(index)
    long_ = str(side or "").upper() in ("LONG", "BUY")
    price = _val(rows[i], "low") if long_ else _val(rows[i], "high")
    return {"index": i, "price": price, "text": text, "color": side_color(side), "below": long_}


def native_on() -> bool:
    return bool(getattr(cfg, "STAGE112_WHITE_NATIVE_CHARTS", True))


TF_LABEL = {"h4_open_sweep": "H4 → M15", "h4_open_drive": "H4 → M15"}
# Stage114 (F114-3): в карточке Silver Bullet нет строки ТФ — шапка была просто «EUR/USD».
TF_LABEL_POLISH = {"silver_bullet": "M5"}


# ── сборка карточки ──────────────────────────────────────────────────────────

# Stage113 (F113-1): карточки «⏳ ЖДЁМ», KILLER-3/4 «НАБЛЮДЕНИЕ · НЕ ВХОД» и аналитика
# (поток INFO) получали ту же плашку «ПОКУПКА ↑ / ПРОДАЖА ↓», что и вход. Теперь
# плашка говорит, что это за карточка.
WAIT_TIPS = {
    "h4_open_sweep": ["Жёлтый пунктир — открытие H4. Цена сняла экстремум за линией открытия, "
                      "разворота ещё нет. Вход — только если M15 закроется за уровнем разворота "
                      "до конца окна; нет закрытия — нет сделки."],
    "h4_open_drive": ["Жёлтый пунктир — открытие H4. Рывок от открытия держится, но входа ещё нет: "
                      "ждём откат, который не дойдёт до линии, и закрытие M15 дальше прошлой. "
                      "Возврат к линии — отмена."],
}
_STATUS_WORD = {"wait": "ЖДЁМ", "observe": "НАБЛЮДЕНИЕ", "info": "АНАЛИТИКА"}
_STATUS_NOTE = {"wait": "входа ещё нет", "observe": "наблюдение, не вход", "info": "не торговый сигнал"}


def _side_word(side: str, status: str = "trade") -> tuple[str, str]:
    if status in _STATUS_WORD:
        arrow = {"LONG": " ↑", "SHORT": " ↓"}.get(side, "")
        return _STATUS_WORD[status] + arrow, (AMBER_T if status == "wait" else GREY)
    return {"LONG": ("ПОКУПКА ↑", GREEN_T), "SHORT": ("ПРОДАЖА ↓", RED_T)}.get(side, ("", GREY))


def compose(chart, text: str, module: str, *, info_card: bool = False):
    """chart — PIL.Image (уже светлый). Возвращает PIL.Image карточки."""
    from PIL import Image, ImageDraw
    fix = getattr(cfg, "STAGE113_WHITE_CARD_FIXES", True)
    info = parse_card(text)
    if fix and info_card and info["status"] == "trade":
        info["status"] = "info"
    name, tips = MODULES.get(module, (info["title"] or "Сигнал", []))
    if module == "patterns" and not getattr(cfg, "STAGE115_PATTERN_WHITE_CHART", True):
        tips = PATTERNS_TIP_OLD
    if fix and info["status"] == "wait" and module in WAIT_TIPS:
        tips = WAIT_TIPS[module]
    if fix and module == "patterns":
        # Stage113: имя фигуры — в подзаголовок, а не строкой среди цифр.
        figure = next((v for k, v in info["facts"] if k == "Паттерн" and v), "")
        if figure:
            info["title"] = figure
            info["facts"] = [(k, v) for k, v in info["facts"] if k != "Паттерн"]
    if fix and info["title"].upper().startswith("РЕШЕНИЕ"):
        info["title"] = ""  # Silver Bullet: «РЕШЕНИЕ: SHORT · EUR/USD» дублирует шапку
    im = Image.new("RGB", (W, 4200), BG)
    d = ImageDraw.Draw(im, "RGBA")
    y = 40
    tf_head = TF_LABEL.get(module, info["tf"])
    if not tf_head and getattr(cfg, "STAGE114_WHITE_POLISH", True):
        tf_head = TF_LABEL_POLISH.get(module, "")
    head = " · ".join(x for x in (info["symbol"], tf_head) if x) or name
    side_word, side_col = _side_word(info["side"], info["status"])
    f_head = _font(56, True)
    if side_word:
        pill_w = d.textlength(side_word, font=_font(30, True)) + 32
        while f_head.size > 36 and d.textlength(head, font=f_head) > W - 160 - pill_w:
            f_head = _font(f_head.size - 4, True)  # длинная шапка не наезжает на плашку
    d.text((60, y), head, fill=INK, font=f_head)
    if side_word:
        f = _font(30, True)
        w = d.textlength(side_word, font=f) + 32
        d.rounded_rectangle((W - 60 - w, y + 6, W - 60, y + 58), radius=10, fill=side_col)
        d.text((W - 60 - w + 16, y + 13), side_word, fill=WHITE, font=f)
    y += 72
    sub = info["title"] or name
    if name and name.lower() not in sub.lower() and module in MODULES:
        sub = f"{name} · {sub}"
    sub_col = INK if info["status"] in ("observe", "info") else (side_col if info["side"] and side_word else RED)
    for line in _wrap(d, sub, _font(34, True), W - 120):
        d.text((60, y), line, fill=sub_col, font=_font(34, True)); y += 44
    y += 14
    # Цифры карточки.
    limit = int(getattr(cfg, "STAGE112_CARD_MAX_FACTS", 9))
    facts = card_facts(info, limit)
    f_k, f_v = _font(26), _font(26, True)
    polish = getattr(cfg, "STAGE114_WHITE_POLISH", True)
    # Stage114 (F114-1): колонка значений считалась отдельно для каждой строки —
    # «Линия открытия H4: 1.10000» начиналась левее «Вход: 1.10030», столбец цифр
    # прыгал. Теперь одна колонка на всю карточку (по самому длинному ключу ≤ 400 px;
    # ключ длиннее 410 px по-прежнему переносит значение на следующую строку).
    col_x = (min(400, max([250] + [d.textlength(k + ": ", font=f_k) for k, _ in facts if k]))
             if polish else None)
    for key, val in facts:
        if key:
            d.text((60, y), key + ":", fill=GREY, font=f_k)
            kx = 60 + (max(col_x, d.textlength(key + ": ", font=f_k)) if polish
                       else min(420, max(250, d.textlength(key + ": ", font=f_k))))
            if kx > 60 + 410:
                y += 34
                kx = 90
            for line in _wrap(d, val, f_v, W - kx - 60):
                d.text((kx, y), line, fill=INK, font=f_v); y += 35
        else:
            for line in _wrap(d, val, f_v, W - 120):
                d.text((60, y), line, fill=INK, font=f_v); y += 35
        y += 5
    if len(info["facts"]) > limit:
        d.text((60, y), "… остальное — в тексте под фото", fill="#9a9a9a", font=_font(20)); y += 30
    y += 14
    # График.
    cw = W - 80
    ch = int(chart.height * cw / chart.width)
    chart = chart.convert("RGB").resize((cw, ch), Image.LANCZOS)
    pad = 14
    d.rounded_rectangle((40 - 0, y, W - 40, y + ch + 2 * pad), radius=18, fill=WHITE, outline=LGREY, width=2)
    im.paste(chart, (40, y + pad))
    y += ch + 2 * pad + 24
    # КАК ЧИТАТЬ.
    extra = [t[:1].upper() + t[1:] for t in info["explain"] if t][:1]
    all_tips = list(tips) + extra
    if all_tips:
        f = _font(25)
        wrapped = [_wrap(d, t, f, W - 180) for t in all_tips]
        height = 80 + sum(34 * len(wl) + 10 for wl in wrapped) + 14
        d.rounded_rectangle((40, y, W - 40, y + height), radius=18, fill=WHITE, outline=LGREY, width=2)
        d.rectangle((40, y + 18, 48, y + 62), fill=RED)
        d.text((70, y + 20), "КАК ЧИТАТЬ", fill=INK, font=_font(30, True))
        yy = y + 76
        for wl in wrapped:
            d.ellipse((74, yy + 11, 86, yy + 23), fill=RED)
            for line in wl:
                d.text((104, yy), line, fill="#222222", font=f); yy += 34
            yy += 10
        y += height
    tail = _STATUS_NOTE.get(info["status"])
    note = ((info["when"] + " · " if info["when"] else "") + "только закрытые свечи · "
            + (tail + " · " if tail else "") + "подробности — в тексте под фото")
    for line in _wrap(d, note, _font(18), W - 120):
        y += 26
        d.text((60, y), line, fill="#9a9a9a", font=_font(18))
    return im.crop((0, 0, W, min(im.height, y + 44)))


def apply(module: str, image, text: str, *, info: bool = False):
    """Белая карточка вместо картинки модуля. Ошибка → прежняя картинка.
    info=True — карточка идёт в поток «📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ» (Stage113)."""
    if image is None or not getattr(cfg, "STAGE112_WHITE_MODULE_CARDS", True) or module in NATIVE_WHITE:
        return image
    try:
        from PIL import Image
        raw = image.getvalue() if hasattr(image, "getvalue") else image.read()
        if hasattr(image, "seek"):
            image.seek(0)
        src = Image.open(io.BytesIO(raw))
        src.load()
        # Stage114 (F114-4): у PNG в режиме «L»/«P» getpixel даёт число, [:3] падал → вместо
        # белой карточки уходила прежняя картинка. Проверяем по RGB-копии.
        probe = src.convert("RGB") if getattr(cfg, "STAGE114_WHITE_POLISH", True) else src
        if src.width == W and not is_dark(src) and probe.getpixel((5, 5))[:3] == (0xf1, 0xf1, 0xef):
            return image  # уже белая карточка (защита от двойной обёртки)
        chart = lighten(src) if is_dark(src) else src.convert("RGB")
        card = compose(chart, text, module, info_card=info)
        out = io.BytesIO()
        out.name = getattr(image, "name", None) or f"{module}.png"
        if not str(out.name).lower().endswith(".png"):
            out.name = f"{module}.png"
        card.save(out, "PNG")
        out.seek(0)
        return out
    except Exception:
        log.exception("STAGE112_WHITE_CARD_FAILED module=%s; прежняя картинка", module)
        try:
            image.seek(0)
        except Exception:
            pass
        return image


def lighten_only(image):
    """Stage112: брифинг — та же картинка, только светлая (без шапки: текст брифинга идёт подписью)."""
    if image is None or not getattr(cfg, "STAGE112_WHITE_BRIEFING_IMAGES", True):
        return image
    try:
        from PIL import Image
        raw = image.getvalue() if hasattr(image, "getvalue") else image.read()
        src = Image.open(io.BytesIO(raw))
        src.load()
        if not is_dark(src):
            if hasattr(image, "seek"):
                image.seek(0)
            return image
        out = io.BytesIO()
        out.name = getattr(image, "name", None) or "chart.png"
        lighten(src).save(out, "PNG")
        out.seek(0)
        return out
    except Exception:
        log.exception("STAGE112_LIGHTEN_FAILED; прежняя картинка")
        try:
            image.seek(0)
        except Exception:
            pass
        return image
