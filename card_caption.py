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
