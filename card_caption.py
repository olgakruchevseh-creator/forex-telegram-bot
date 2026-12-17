"""Stage44: compact photo caption for long trade / info cards (presentation only).

Telegram limits a photo caption to 1024 UTF-16 units. A pattern card after
signal_context.stamp(), the CPI note, the currency-strength line and the
«⚡ РЕШЕНИЕ» header is usually 1050–1300 units, so the old code sent the photo
with a one-line stub and the whole card as a separate, unlinked message.

Now the photo carries the decision-critical lines (header, pair, pattern, TF,
side, close, key level, geometry, senior role, invalidation, TR1, high news
risk) and the full original card follows as a REPLY to that photo. Nothing is
removed from the full text; no trading value is computed here.
"""
from __future__ import annotations

import briefing_delivery

CAPTION_LIMIT = 1000
TAIL = "⤵️ Полный разбор — ответом на это фото"

# Order inside the caption follows the original card order; this tuple only
# decides WHICH lines are important enough to be repeated under the photo.
_PRIORITY = (
    "Пара:", "💱 Пара:", "Паттерн:", "Таймфрейм:", "TF:", "Направление",
    "Killer Score:", "🕐 Время закрытия:", "Цена закрытия:", "Цена подтверждения:",
    "Ключевой уровень:", "Опоры фигуры:", "Старшая фигура:", "Роль:",
    "Предел отката:", "Отмена:", "TR1:", "Новости: ВЫСОКИЙ", "⚠️ Конфликт",
)


def _is_priority(line: str) -> bool:
    stripped = line.strip()
    return any(stripped.startswith(prefix) for prefix in _PRIORITY)


def compact_caption(text: str, limit: int = CAPTION_LIMIT) -> str | None:
    """Caption ≤ limit UTF-16 units, or None when the card has no known structure."""
    if not text:
        return None
    size = briefing_delivery._telegram_len
    lines = text.splitlines()
    header: list[str] = []
    body = lines
    if "ДЕТАЛИ" in lines:
        cut = lines.index("ДЕТАЛИ")
        header = [line for line in lines[:cut] if line.strip()]
        body = lines[cut + 1:]
    picked = [line.strip() for line in body if _is_priority(line)]
    if len(picked) < 2 and not header:
        return None
    out: list[str] = []
    seen: set[str] = set()
    for line in header + [""] + picked:
        if line and line in seen:
            continue
        candidate = "\n".join(out + [line, "", TAIL])
        if size(candidate) > limit:
            # Lines are whole facts: skip a line instead of truncating it.
            continue
        out.append(line)
        if line:
            seen.add(line)
    while out and not out[-1].strip():
        out.pop()
    if not out:
        return None
    caption = "\n".join(out + ["", TAIL])
    return caption if size(caption) <= limit else None


# ───────────── Stage46: one signal = one Telegram thread ─────────────
#
# Before: photo (compact caption) → reply with the WHOLE card, repeating every
# caption line → a separate, unlinked Navigator message. Three pieces, half of
# the facts printed twice, the Navigator floating on its own.
# Now: photo with a short decision caption (incl. Navigator quality, status and
# targets) and ONE reply with what the caption does not already say: the
# detector facts, neighbour context and the Navigator escort. Presentation only:
# the original texts (journal, Navigator lifecycle, hashes) are not changed.

THREAD_TAIL = "⤵️ Разбор и сопровождение — ответом на это фото"

_BUNDLE_PRIORITY = (
    "Killer Score:", "🕐 Время закрытия:", "Время закрытия:", "Цена закрытия:",
    "Цена подтверждения:", "Вход:", "Вход CE", "Ключевой уровень:", "Опоры фигуры:",
    "Старшая фигура:", "Роль:", "Предел отката:", "Отмена", "TR1:", "TR2:", "TR3:",
    "RR до TR1", "Новости:", "⚠️ Конфликт",
)
# Already said by the «⚡ РЕШЕНИЕ» header.
_HEADER_FACTS = ("Пара:", "💱 Пара:", "Направление", "Паттерн:", "Таймфрейм:", "TF:")
_NAV_TO_CAPTION = ("💪 Качество:", "📈 Уверенность модели:", "Статус Навигатора:")
_NAV_DROP = ("💱 Пара:", "Направление:") + _NAV_TO_CAPTION
_NAV_DISCLAIMERS = ("Цели Навигатора рассчитаны отдельно", "Процент показывает долю пути")
_NAV_NOTE = "ℹ️ Цели Навигатора считаются отдельно от целей модуля; это ориентир, не гарантия движения."


def _is_sep(line: str) -> bool:
    s = line.strip()
    return bool(s) and set(s) <= {"━", "─", "-"}


def _squeeze(lines: list[str]) -> list[str]:
    """No leading/trailing blanks, never two blanks in a row."""
    out: list[str] = []
    for line in lines:
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(line.rstrip())
    while out and out[-1] == "":
        out.pop()
    return out


def _split_header(text: str) -> tuple[list[str], list[str]]:
    lines = (text or "").splitlines()
    if "ДЕТАЛИ" in lines:
        cut = lines.index("ДЕТАЛИ")
        return [l.strip() for l in lines[:cut] if l.strip() and not _is_sep(l)], lines[cut + 1:]
    return [], lines


def _value(line: str) -> str:
    return line.split(":", 1)[1].strip() if ":" in line else ""


def _nav_targets(nav_lines: list[str]) -> list[str]:
    import re
    out = []
    for line in nav_lines:
        s = line.strip().lstrip("• ").strip()
        if re.match(r"TR\d", s):
            out.append("🎯 " + re.sub(r"\s*·\s*на \d+% общего маршрута", "", s))
    return out


def _nav_section(nav: str, caption: set[str]) -> list[str]:
    import re
    raw = [l for l in (nav or "").splitlines()]
    body = [l for l in raw if not _is_sep(l)]
    title = next((l.strip() for l in body if l.strip()), "")
    out: list[str] = [title] if title else []
    values = {}
    for line in body:
        s = line.strip()
        m = re.match(r"(Общий маршрут до TR1 пройден|Путь от старта до TR1 пройден|Начало маршрута H1|Текущая цена):\s*(.+)", s)
        if m:
            values[m.group(1)] = m.group(2).strip()
    targets = _nav_targets(body)
    single_target = len(targets) <= 1
    seen_title = False
    for line in body:
        s = line.strip()
        if not seen_title and s == title:
            seen_title = True
            continue
        if s.startswith(_NAV_DROP) or s.startswith(_NAV_DISCLAIMERS) or s in caption:
            continue
        # The targets are in the caption; keep the ladder only when it has stages.
        if single_target and (s == "🎯 Цели маршрута:" or re.match(r"•\s*TR\d", s)):
            continue
        if s.startswith("Путь от старта до TR1 пройден") and \
                values.get("Путь от старта до TR1 пройден") == values.get("Общий маршрут до TR1 пройден"):
            continue
        if s.startswith("Текущая цена:") and values.get("Текущая цена") == values.get("Начало маршрута H1"):
            continue
        if s.startswith("Начало маршрута H1:") and values.get("Текущая цена") == values.get("Начало маршрута H1"):
            line = f"{s} (это и текущая цена)"
        out.append(line)
    if any(s.strip().startswith(_NAV_DISCLAIMERS) for s in body):
        out.extend(["", _NAV_NOTE])
    return _squeeze(out)


# Stage47: cards WITHOUT the «⚡ РЕШЕНИЕ» header (INFO «📖 АНАЛИТИКА», ZigZag,
# Imbalance FVG, CRT context, Weekly rhythm, KILLER-3/4 observation …).
# Before: the caption kept only «Пара / Направление / Время», the module banner
# went to the reply and the FIRST banner («📖 АНАЛИТИКА · НЕ ТОРГОВЫЙ СИГНАЛ»)
# was silently dropped — the photo looked like a bare «ШОРТ» trade signal.
OBS_TAIL = "⤵️ Полный разбор — ответом на это фото"
_OBS_PRIORITY = _BUNDLE_PRIORITY + (
    "Основное направление:", "Сторона сценария:", "Таймфрейм:", "Таймфреймы:",
    "📊 Рабочий диапазон:", "Старшие ТФ:", "Сошлись семейства", "Фаза:", "Роль:",
    "Зона FVG:", "📦 CRT Range:", "Ориентир TR1:", "Уровень отмены", "Последний максимум:",
    "Последний минимум:", "Вероятное окно", "Качество:", "Факт:", "⚠️",
)
_SAFETY_WORDS = ("НЕ ТОРГОВЫЙ СИГНАЛ", "НЕ ВХОД", "НАБЛЮДЕНИЕ", "АНАЛИТИКА", "КОНТЕКСТ")


def _banner_lines(body: list[str]) -> list[str]:
    """Leading title lines of a card (no «ключ: значение»), separators skipped."""
    out: list[str] = []
    for line in body:
        s = line.strip()
        if not s or _is_sep(s):
            continue
        head = s.split(":", 1)[0]
        if ":" in s and len(head) <= 45:
            break
        out.append(s)
        if len(out) >= 3:
            break
    return out


def _fit(lines: list[str], tail: str, limit: int, must: int = 0) -> list[str]:
    """Whole lines only. The first ``must`` lines are kept unconditionally."""
    size = briefing_delivery._telegram_len
    out: list[str] = []
    for i, line in enumerate(lines):
        candidate = "\n".join(out + [line, "", tail])
        if i >= must and size(candidate) > limit:
            continue
        out.append(line)
    return _squeeze(out)


def fit_lines(text: str, limit: int = CAPTION_LIMIT, keep_first: int = 1) -> str:
    """Stage47: generic caption fitter for any photo caption (UTF-16, whole
    lines, never a line cut in the middle). Keeps the first ``keep_first``
    lines and every safety disclaimer; drops optional middle lines first."""
    size = briefing_delivery._telegram_len
    text = text or ""
    if size(text) <= limit:
        return text
    lines = text.splitlines()
    must = set(range(min(keep_first, len(lines))))
    must |= {i for i, l in enumerate(lines) if any(w in l.upper() for w in ("НЕ ТОРГОВЫЙ СИГНАЛ", "НЕ ВХОД"))}
    kept = sorted(must)
    for i, line in enumerate(lines):
        if i in must:
            continue
        trial = sorted(kept + [i])
        if size("\n".join(lines[j] for j in trial)) <= limit:
            kept = trial
    out = "\n".join(lines[i] for i in kept)
    if size(out) > limit:  # pathological: one huge mandatory line
        acc = ""
        for ch in out:
            if size(acc + ch) > limit - 1:
                break
            acc += ch
        out = acc.rstrip() + "…"
    return out


def _build_observation(body: list[str], nav_text: str | None,
                       limit: int) -> tuple[str, str] | None:
    banner = _banner_lines(body)
    picked: list[str] = []
    for line in body:
        s = line.strip()
        if not s or _is_sep(s) or s in banner or s in picked:
            continue
        if s.startswith(_HEADER_FACTS[:3]) or s.startswith(_OBS_PRIORITY):
            picked.append(s)
    if not banner and len(picked) < 2:
        return None
    tail = THREAD_TAIL if nav_text else OBS_TAIL
    out = _fit(banner + [""] + picked, tail, limit, must=len(banner))
    if not out:
        return None
    caption = "\n".join(out + ["", tail])
    if briefing_delivery._telegram_len(caption) > limit:
        return None
    in_caption = {l.strip() for l in out if l.strip()}
    details = [l for l in body if not _is_sep(l) and l.strip() not in in_caption]
    pair = next((_value(l.strip()) for l in body if l.strip().startswith(("Пара:", "💱 Пара:"))), "")
    reply = ["📋 РАЗБОР" + (f" · {pair}" if pair else "")]
    reply += _squeeze(details) or ["(все факты карточки — в подписи к фото)"]
    if nav_text:
        reply += ["", "━━━━━━━━━━━━━━━━━━"] + _nav_section(nav_text, in_caption)
    return caption, "\n".join(_squeeze(reply))


def build_thread(display_text: str, nav_text: str | None = None,
                 limit: int = CAPTION_LIMIT) -> tuple[str, str] | None:
    """(photo caption ≤ limit, reply text) for one signal, or None when the
    card has no recognisable structure (the caller then uses the old path)."""
    if not display_text:
        return None
    size = briefing_delivery._telegram_len
    header, body = _split_header(display_text)
    if not header:
        return _build_observation(body, nav_text, limit)
    nav_lines = (nav_text or "").splitlines()
    header_blob = "\n".join(header)

    picked: list[str] = []
    if not header:
        # No decision header: pair and side must still be on the photo.
        picked += [l.strip() for l in body if l.strip().startswith(_HEADER_FACTS[:3])][:2]
    for line in body:
        s = line.strip()
        if not s or _is_sep(s):
            continue
        if s.startswith(_BUNDLE_PRIORITY) and s not in picked:
            picked.append(s)
    if not header and len(picked) < 2:
        return None

    quality = [l.strip() for l in nav_lines if l.strip().startswith(_NAV_TO_CAPTION)]
    qline = ""
    q = next((_value(l) for l in quality if l.startswith("💪 Качество:")), "")
    c = next((_value(l) for l in quality if l.startswith("📈 Уверенность модели:")), "")
    if q or c:
        qline = "💪 " + " · ".join(x for x in (f"Качество {q}" if q else "", f"уверенность модели {c}" if c else "") if x)
    status = next((l for l in quality if l.startswith("Статус Навигатора:")), "")
    targets = [] if any(p.startswith("TR1:") for p in picked) else _nav_targets(nav_lines)
    # Stage46b: risk/reward line of the Navigator belongs on the photo.
    targets += [l.strip() for l in nav_lines if l.strip().startswith("⚖️")][:1]

    blocks = [header, [qline, status], picked + targets]
    out: list[str] = []
    for block in blocks:
        block = [l for l in block if l]
        if not block:
            continue
        if out:
            out.append("")
        for line in block:
            candidate = "\n".join(out + [line, "", THREAD_TAIL])
            if size(candidate) > limit:
                continue  # whole facts only, never a cut line
            out.append(line)
    out = _squeeze(out)
    if not out:
        return None
    caption = "\n".join(out + ["", THREAD_TAIL])
    if size(caption) > limit:
        return None
    in_caption = {l.strip() for l in out if l.strip()}

    # Reply: the card body minus what the caption already says, then Navigator.
    # The module banner («🧩 ПАТТЕРН ПОДТВЕРЖДЁН», «🧱 РЕТЕСТ ORDER BLOCK» …) is
    # already the «Основание» of the header: skip its first occurrence.
    banner = next((l.strip() for l in body if l.strip() and not _is_sep(l)), "")
    if ":" in banner:
        banner = ""
    details: list[str] = []
    banner_skipped = False
    for line in body:
        s = line.strip()
        if _is_sep(s):
            continue
        if banner and not banner_skipped and s == banner:
            banner_skipped = True
            continue
        if s in in_caption:
            continue
        if s.startswith(_HEADER_FACTS) and (s.startswith(("Пара:", "💱 Пара:", "Направление"))
                                            or (_value(s) and _value(s) in header_blob)):
            continue
        details.append(line)
    side_pair = header[0].split(":", 1)[1].strip() if header and ":" in header[0] else ""
    reply = ["📋 РАЗБОР" + (f" · {side_pair}" if side_pair else "")]
    reply += _squeeze(details) or ["(все факты карточки — в подписи к фото)"]
    if nav_text:
        reply += ["", "━━━━━━━━━━━━━━━━━━"] + _nav_section(nav_text, in_caption)
    return caption, "\n".join(_squeeze(reply))


# ───────────── Stage110: ZigZag observation = ONE Telegram message ─────────────
#
# The ZigZag analytics card is 1300–1900 UTF-16 units, Telegram allows 1024 under
# a photo, so the card always went out as photo + separate reply. Here the same
# facts are written without repeated words and fit under the photo. Numbers,
# names and statuses are copied from the card, nothing is calculated.

SINGLE_LIMIT = 1020


def _zigzag_rows(body: list[str]) -> list[tuple[int, str]]:
    """(keep-rank, line) in display order; rank 0 is never dropped."""
    import re
    lines = _squeeze([l for l in body if not _is_sep(l)])
    lines = [l.strip() for l in lines if l.strip()]
    used: set[int] = set()

    def take(pattern: str):
        for i, line in enumerate(lines):
            m = None if i in used else re.fullmatch(pattern, line)
            if m:
                used.add(i)
                return m
        return None

    banner = _banner_lines(lines)
    for i, line in enumerate(lines[:len(banner)]):
        used.add(i)
    top: list[tuple[int, str]] = [(0, l) for l in banner] + [(0, "")]
    detail: list[tuple[int, str]] = []

    m = take(r"(?:💱 )?Пара: (.+)")
    if m:
        top.append((0, f"Пара: {m[1]}"))
    m, main = take(r"Направление: (.+)"), take(r"Основное направление: (.+)")
    if m and main:
        top.append((0, f"Направление: {m[1]} · основное: {main[1]}"))
    elif m or main:
        top.append((0, (m or main)[0]))
    m = take(r"Таймфреймы: (.+)")
    if m:
        top.append((0, m[1]))
    hi, lo = take(r"Последний максимум: (\S+)"), take(r"Последний минимум: (\S+)")
    if hi and lo:
        top.append((0, f"Максимум: {hi[1]} · минимум: {lo[1]}"))
    elif hi or lo:
        top.append((0, (hi or lo)[0]))
    m, base = take(r"Вероятное окно движения: ещё (\d+)–(\d+) закрытых H1 \(.+\)"), \
        take(r"Основа оценки: (\d+) завершённых исторических ZigZag-волн")
    if m:
        span = f"около {m[1]}" if m[1] == m[2] else f"{m[1]}–{m[2]}"
        top.append((0, f"Вероятное окно: ещё {span} закр. H1" + (f" (по {base[1]} прошлым волнам)" if base else "")))
    elif base:
        top.append((3, base[0]))
    m = take(r"Факт: .+")
    if m:
        top.append((0, m[0]))

    m = take(r"Структура (\S+): (.+)")
    phase = take(r"Фаза (\S+) по EMA/ADX: (.+)")
    if m and phase and m[1] == phase[1]:
        detail.append((1, f"{m[1]}: {m[2]} · {phase[2]}"))
        m = phase = None
    if m:
        detail.append((1, m[0]))
    if phase:
        detail.append((1, f"Фаза {phase[1]}: {phase[2]}"))
    m = take(r"Фильтр ZigZag: (\d/3) масштаба согласны · (.+)")
    if m:
        detail.append((4, f"Фильтр ZigZag: {m[1]} масштаба · {m[2]}"))
    m = take(r"Профиль свинга (\S+): (.+)")
    if m:
        detail.append((4, f"Профиль {m[1]}: {m[2]}"))
    m = take(r"Давление свечей: (\S+) · .+")
    if m:
        detail.append((5, f"Давление свечей: {m[1]} (не биржевой объём)"))
    m = take(r"H1 swing-структура: (.+)")
    if m:
        detail.append((2, f"Свинги H1: {m[1]}"))

    abc = take(r"A-B-C H1: (.+ · B/A .+)")
    asym = take(r"A-B-C H1: выраженная асимметрия времени A и C")
    unproven = take(r"A-B-C H1: только свинги; связь с импульсом 1–5 не доказана")
    wave_abc = take(r"A–B–C (\S+) после предполагаемого 1–5: (.+?) · (B/A \S+ · C/A \S+)")
    wave_asym = take(r"A–B–C: выраженная асимметрия длительности A и C")
    wave_note = take(r"A–B–C: экстремумы подтверждены ZigZag; внутренняя волновая форма не доказана")
    if abc:
        detail.append((2, f"A-B-C H1: {abc[1]}"))
        notes = (["A и C сильно разные по времени"] if asym else []) + \
                (["связь с 1–5 не доказана"] if unproven else [])
        if notes:
            detail.append((5, "A-B-C: " + " · ".join(notes)))
    m = take(r"Эллиотт (\S+) · наблюдение: (.+) · текущая волна (.+); импульс (\S+) \(предварительная разметка\)")
    if m:
        detail.append((2, f"Эллиотт {m[1]}: {m[2]} · волна {m[3]} · импульс {m[4]}"))
    if wave_abc:
        # The same three swings with the same ratios are one fact, not two.
        same = bool(abc) and wave_abc[1] == "H1" and wave_abc[3] in abc[1] and wave_abc[2] in abc[1]
        if not same:
            detail.append((3, f"A–B–C {wave_abc[1]} после 1–5: {wave_abc[2]} · {wave_abc[3]}"
                              + (" · A и C сильно разные по времени" if wave_asym else "")))
        elif wave_asym and not asym:
            detail.append((5, "A–B–C: A и C сильно разные по времени"))
    if wave_note:
        detail.append((6, "A–B–C: внутренняя форма волн не доказана"))
    m = take(r"Граница отмены волновой гипотезы: (\S+) · НЕ торговый стоп")
    if m:
        detail.append((1, f"Отмена волновой гипотезы: {m[1]} (не торговый стоп)"))
    m = take(r"Волна 3 короче волны 1: волна 5 не может уйти дальше (\S+) .+")
    if m:
        detail.append((3, f"Волна 5 не дальше {m[1]} (волна 3 короче волны 1)"))
    if take(r"Волна 5: возможное укорочение, требуется альтернативный счёт"):
        detail.append((3, "Волна 5: возможно укорочение, нужен другой счёт"))
    m = take(r"Волновые масштабы отдельно: (.+) \(не подтверждают друг друга автоматически\)")
    if m:
        detail.append((4, "Старшие волны (предположительно): " + m[1].replace("предполагаемая ", "")))
    if take(r"Эллиотт: не торговый сигнал; возможна альтернативная разметка"):
        detail.append((0, "Эллиотт: гипотеза, не сигнал; возможна другая разметка"))
    stamp = take(r"🕐 Время закрытия: .+")
    # Anything this function does not know is printed as it is.
    detail += [(1, line) for i, line in enumerate(lines) if i not in used]
    rows = top + [(0, ""), (0, "📋 РАЗБОР")] + detail
    if stamp:
        rows += [(0, ""), (0, stamp[0])]
    return rows


def build_zigzag_single(display_text: str, limit: int = SINGLE_LIMIT) -> tuple[str, list[str]] | None:
    """(whole ZigZag observation card as one photo caption, dropped lines).

    None when this is not a ZigZag observation card or it cannot fit: the
    caller then keeps the photo + reply path, so nothing is lost."""
    header, body = _split_header(display_text)
    if header or not any(l.strip().startswith("↕️ ZIGZAG —") for l in body):
        return None
    size = briefing_delivery._telegram_len
    rows = _zigzag_rows(body)
    dropped: list[str] = []

    def text() -> str:
        return "\n".join(_squeeze([line for _, line in rows]))

    while size(text()) > limit:
        rank = max(r for r, _ in rows)
        if rank <= 1:
            return None
        i = max(i for i, (r, _) in enumerate(rows) if r == rank)
        dropped.append(rows.pop(i)[1])
    return text(), dropped
