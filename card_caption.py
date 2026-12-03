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
