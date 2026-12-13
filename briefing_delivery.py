"""Presentation-only briefing packaging. No signal gates or market calculations.

A Telegram photo caption has a 1024-character ceiling. Send a *compact* complete
pair context with each image instead of a placeholder photo and a detached essay.
The original long analysis remains available through /briefing_full.
"""
from __future__ import annotations

import logging

log = logging.getLogger("fxbot.briefing_delivery")
_TF_PREFIXES = ("W1:", "D1:", "H4:", "H1:", "M15:", "M5:", "M5 (подтв.):")


def _stage32_cancel_enabled() -> bool:
    try:
        import config as cfg
        return bool(getattr(cfg, "STAGE32_BRIEF_INVALIDATION", True))
    except Exception:
        return True


def _stage30_caption_enabled() -> bool:
    try:
        import config as cfg
        return bool(getattr(cfg, "STAGE30A_CAPTION_VERDICT", True))
    except Exception:
        return True


# Stage56: rows that describe ONE value for the pair. The pair text and the
# chart caption are built from separate snapshots (the chart uses frozen final
# OHLC); when both carry e.g. «Текущая зона:» with different statuses, the
# caption showed one zone with two statuses. Keep the first row only.
_SINGLE_VALUE_PREFIXES = ("Текущая зона:", "Поддержка:", "Сопротивление:", "Отмена (H1):",
                          "Состояние:", "Сила:", "Текущее положение:")


def _single_value_dedupe(lines: list[str]) -> list[str]:
    try:
        import config as cfg
        if not getattr(cfg, "STAGE56_CAPTION_SINGLE_VALUE_ROWS", True):
            return lines
    except Exception:
        pass
    seen: dict[str, str] = {}
    out: list[str] = []
    for line in lines:
        key = next((p for p in _SINGLE_VALUE_PREFIXES if line.startswith(p)), None)
        if key is not None:
            if key in seen:
                if seen[key] != line:
                    log.warning("BRIEFING_CAPTION_VALUE_CONFLICT key=%s kept=%s dropped=%s",
                                key, seen[key][:60], line[:60])
                continue
            seen[key] = line
        out.append(line)
    return out


CAPTION_LIMIT = 1000  # UTF-16 units; leave margin below Telegram's 1024.


def _telegram_len(text: str) -> int:
    # Telegram entities and caption limits are measured in UTF-16 code units.
    return len(text.encode("utf-16-le")) // 2


def overview_leader_first(head: str, tail: str) -> str:
    """Put the already-calculated leader into the main overview, not at its end."""
    lines = (head or "").splitlines()
    # Preserve the existing briefing title and timestamp as an opening.
    stop = next((i + 1 for i, line in enumerate(lines) if "🕐 Время:" in line), min(3, len(lines)))
    prefix = "\n".join(lines[:stop]).strip()
    body = "\n".join(lines[stop:]).strip()
    leader = (tail or "").strip()
    # The decorative final rule should not appear *midway* through the overview.
    leader_lines = leader.splitlines()
    while leader_lines and not leader_lines[-1].strip(" ━"):
        leader_lines.pop()
    leader = "\n".join(leader_lines).strip()
    return "\n\n".join(part for part in (prefix, leader, body) if part)


def _relevant_lines(pair_text: str) -> list[str]:
    """All major independent dimensions, in importance order, without duplication."""
    raw = [line.strip() for line in (pair_text or "").splitlines() if line.strip()]
    selectors = (
        lambda x: "💱" in x and "━━" in x,
        lambda x: "НАПРАВЛЕНИЕ:" in x or "НАПРАВЛЕНИЕ СЕССИИ:" in x,
        lambda x: x.startswith("Отмена (H1):"),  # Stage32 B2
        lambda x: x.startswith("W1 "),
        lambda x: x.startswith("⚠️ РАСХОЖДЕНИЕ МЕТОДОВ:"),
        lambda x: x.startswith("🧱 Блок отказа D1:"),
        lambda x: x.startswith("⚠️ Блок отказа против направления"),
        lambda x: x.startswith("Текущая зона:"),
        lambda x: x.startswith("Поддержка:"),
        lambda x: x.startswith("Сопротивление:"),
        lambda x: x.startswith("По закрытым H1 цена ") or x.startswith("Цена между уровнями")
                  or x.startswith("Цена тестирует текущую зону") or x.startswith("H1 повышается")
                  or x.startswith("H1 снижается"),
        lambda x: x.startswith("Текущее положение:"),
        lambda x: x.startswith("Состояние:"),
        lambda x: x.startswith("Согласие D1/H4/H1:"),
        lambda x: x.startswith("Зигзаг:"),
        lambda x: x.startswith("AMD:"),
        lambda x: x.startswith("🧠 Основа рынка"),
        lambda x: x.startswith("📅 Недельный") or x.startswith("Недельное"),
        lambda x: x.startswith("📅 Ритм недели:"),
        lambda x: x.startswith("Сила:"),
        lambda x: x.startswith("Внутренний контекст:"),
        lambda x: x.startswith("Матрица среды:"),
        lambda x: x.startswith("Направление текущей сессии:"),
    )
    selected: list[str] = []
    for is_match in selectors:
        line = next((line for line in raw if is_match(line)), None)
        if line and line not in selected:
            selected.append(line)
    if not selected:
        return raw
    return selected


def compact_pair_caption(pair_text: str, visual: str = "", *, limit: int = CAPTION_LIMIT) -> str:
    """Photo-caption-safe summary, never truncating a line into misleading data."""
    limit = max(1, min(1024, int(limit)))
    selected = _relevant_lines(pair_text)
    chart_lines = [line.strip() for line in (visual or "").splitlines() if line.strip()]
    important_prefixes = ("Пара:", "Эхо:", "Next Pivot:", "Adaptive ZigZag:",
                          "По закрытым H1 цена ", "Цена между уровнями", "Цена тестирует текущую зону",
                          "H1 повышается", "H1 снижается", "Текущая зона:", "Поддержка:",
                          "Сопротивление:", "Пробой/проверка:")
    chart_selected: list[str] = []
    # Pattern rows have priority over generic chart metadata. Each TF remains
    # visible in the same compact per-pair caption, within Telegram's UTF-16 cap.
    for line in chart_lines:
        if (line.startswith("🧩 ") and "· ПАТТЕРНЫ ·" in line) or line.startswith((
                "W1:", "D1:", "H4:", "H1:", "M15:", "M5:", "M5 (подтв.):",
                "Главная фигура:", "Старшая обнаруженная фигура:", "Есть конфликт", "Подтверждённых фигур")):
            if line not in chart_selected:
                chart_selected.append(line)
    # Safety labels for observation-only imagery must survive caption
    # compression even when six TF pattern rows consume most of Telegram's
    # 1024 UTF-16 limit. An M5 picture is never an HTF trade confirmation.
    critical_notes = [line for line in chart_lines if line.startswith((
        "Наблюдение:", "Младший TF:"))]
    chart_selected = list(dict.fromkeys(critical_notes + chart_selected))
    for line in chart_lines:
        if line.startswith("Пара:"):
            continue
        if line.startswith(important_prefixes) and line not in chart_selected:
            chart_selected.append(line)
    if not chart_selected and chart_lines:
        # Fallback: preserve previous behaviour for other visual cards.
        chart_selected = [" · ".join(chart_lines[:2])]
    pieces: list[str] = []
    if selected:
        pieces.append(selected[0])
    # Preserve safety-critical direction conflicts BEFORE verbose pattern rows.
    for line in selected[1:]:
        if line.startswith('⚠️ РАСХОЖДЕНИЕ МЕТОДОВ:'):
            if _telegram_len('\n'.join(pieces + [line])) <= limit - 52:
                pieces.append(line)
            else:
                compact = line.split(' · разные модели', 1)[0]
                if _telegram_len('\n'.join(pieces + [compact])) <= limit - 52:
                    pieces.append(compact)
    if _stage32_cancel_enabled():
        # Stage32 B2: a session direction is printed together with the price
        # that cancels it; reserve room before the long pattern rows (the same
        # whitelist trap that dropped the 30A rows).
        head = [line for line in selected[1:3]
                if "НАПРАВЛЕНИЕ" in line or line.startswith("Отмена (H1):")]
        if any(line.startswith("Отмена (H1):") for line in head):
            for line in head:
                if line not in pieces and _telegram_len('\n'.join(pieces + [line])) <= limit - 52:
                    pieces.append(line)
    # Дневной блок отказа: план дня и предупреждение о противоречии не теряются
    # из-за длинных строк паттернов (как и расхождение методов).
    for line in selected[1:]:
        if line.startswith(("🧱 Блок отказа D1:", "⚠️ Блок отказа против направления")):
            if line not in pieces and _telegram_len('\n'.join(pieces + [line])) <= limit - 52:
                pieces.append(line)
    stage30 = _stage30_caption_enabled()
    if stage30:
        # Stage30A-fix A1: session leader / context / verdict rows are part of
        # the pattern block. Fit them by PRIORITY, then print in natural order.
        verdicts = [line for line in chart_lines if line.startswith("Вывод:")][:2]
        lead = [line for line in chart_lines if line.startswith("Ведущая фигура сессии:")][:1]
        context = [line for line in chart_lines if line.startswith("Контекст:")][:1]
        natural = list(dict.fromkeys(chart_selected + lead + context + verdicts))
        tf_rows = [line for line in natural if line.startswith(_TF_PREFIXES)]
        header = [line for line in natural if line.startswith("🧩 ")]
        notes = [line for line in natural if line.startswith(("Наблюдение:", "Младший TF:"))]
        senior = [line for line in natural if line.startswith("Старшая обнаруженная фигура:")]
        rest = [line for line in natural if line not in set(tf_rows + header + notes + senior + lead
                                                           + context + verdicts)]
        priority = (notes + header + lead + verdicts[:1] + tf_rows + rest + senior
                    + verdicts[1:] + context)
        accepted: set[str] = set()
        used = list(pieces)
        for line in priority:
            if line and line not in used and _telegram_len("\n".join(used + [line])) <= limit - 80:
                used.append(line)
                accepted.add(line)
        for line in lead + context + verdicts:
            if line not in accepted:
                log.warning("BRIEFING_CAPTION_STAGE30_DROPPED line=%s", line[:80])
        pieces.extend(line for line in natural if line in accepted)
    else:
        for line in chart_selected:
            if line and line not in pieces and _telegram_len("\n".join(pieces + [line])) <= limit - 80:
                pieces.append(line)
    count = 1 if selected else 0
    for line in selected[count:]:
        if line in pieces or line.startswith('⚠️ РАСХОЖДЕНИЕ МЕТОДОВ:'):
            continue
        if _telegram_len("\n".join(pieces + [line])) > limit - 56:
            continue
        pieces.append(line)
    pieces = _single_value_dedupe(pieces)
    note = "ℹ️ Полный анализ: /briefing_full"
    # Even when all selected highlights fit, the full analysis contains other
    # paragraphs; make that explicitly discoverable.
    if _telegram_len("\n".join(pieces + [note])) <= limit:
        pieces.append(note)
    result = "\n".join(pieces)
    fallback_chart = "\n".join(chart_selected).strip()
    if not result:
        result = fallback_chart if fallback_chart else "Данные по паре временно недоступны"
    if _telegram_len(result) > limit:
        # Only the pathological single-line case: clip on Unicode boundaries.
        result = ""
        for char in fallback_chart:
            if _telegram_len(result + char) > limit:
                break
            result += char
    return result
