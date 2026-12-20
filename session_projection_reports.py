"""Сессионные карточки Эхо и Next Pivot по всем отслеживаемым парам.

Карточки информационные: они не участвуют в лимите торговых сигналов и не
проходят через Навигатор. Новости меняют только статус риска и техническую
уверенность; до публикации бот не угадывает фактическое значение.
"""
from __future__ import annotations

import io
import logging
from datetime import datetime, timezone

import config as cfg
import briefing
import echo_projection
import news as newsmod
import next_pivot_projection
import classic_pivot_points
import zigzag_scanner
import levels
import session_pullback_consensus
import pair_character_matrix
from analysis import closed_candles, currency_strength

log = logging.getLogger("fxbot.session_projections")


def _session_context() -> tuple[str, str, int]:
    now = briefing.now_local()
    current = briefing.current_session(now)
    following, following_start = briefing.next_session(now)
    hours = max(1, int(round((following_start - now).total_seconds() / 3600)))
    return current["name"], following["name"], hours


def _pair_events(symbol: str, events: list[newsmod.NewsEvent]) -> list[newsmod.NewsEvent]:
    base, quote = symbol.split("/")
    return [event for event in events
            if event.currency in (base, quote)
            and (event.impact in ("HIGH", "MEDIUM") or newsmod.is_briefing_low_watch(event))]


def _news_context(symbol: str, events: list[newsmod.NewsEvent], confidence: int | None,
                  hours: int | None = None, confidence_floor: int = 50) -> dict:
    relevant = _pair_events(symbol, events)
    if hours is not None:
        from datetime import timedelta
        now_utc = datetime.now(timezone.utc)
        end_utc = now_utc + timedelta(hours=max(1, hours))
        relevant = [e for e in relevant if now_utc <= e.dt_utc <= end_utc]
    if not relevant:
        if newsmod.calendar_status() == "unavailable" and not events:
            return {
                "confidence": confidence,
                "headline": "📰 Календарь временно недоступен — новости по паре не подтверждены.",
                "lines": [],
                "status": "Технический сценарий без проверки новостного окна.",
                "risk": "UNKNOWN", "events": [],
            }
        return {
            "confidence": confidence,
            "headline": "📰 До следующей сессии значимых новостей по паре нет.",
            "lines": [],
            "status": "Технический сценарий не зависит от запланированной новости.",
            "risk": "NONE", "events": [],
        }
    penalty = 0
    lines = []
    has_high = False
    uncertain = False
    seen_lines = set()
    for event in relevant:
        icon = "🔴" if event.impact == "HIGH" else ("🟠" if event.impact == "MEDIUM" else "🟡")
        importance = "высокая" if event.impact == "HIGH" else ("средняя" if event.impact == "MEDIUM" else "наблюдение")
        line = f"{icon} {event.local_hm} · {event.currency} · {newsmod.translate_title(event.title)} · {importance}"
        if line not in seen_lines:
            lines.append(line)
            seen_lines.add(line)
        if event.impact == "HIGH":
            has_high = True
            penalty = max(penalty, 12 if event.economic_effect == "context_dependent" else 8)
        elif event.impact == "MEDIUM":
            penalty = max(penalty, 5)
        uncertain = uncertain or event.economic_effect == "context_dependent"
    adjusted = None if confidence is None else max(int(confidence_floor), int(confidence) - penalty)
    if has_high:
        status = ("⚠️ Сценарий действует только до важной новости; после публикации нужна новая закрытая M15/H1."
                  if not uncertain else
                  "⚠️ Направление новости заранее неопределимо; после публикации нужна подтверждённая реакция M15/H1.")
    else:
        status = "⚠️ Новость может увеличить волатильность; направление подтверждаем реакцией закрытой свечи."
    return {
        "confidence": adjusted,
        "headline": "📰 Новости, способные повлиять на пару:",
        "lines": lines,
        "status": status,
        "risk": "HIGH" if has_high else "MEDIUM",
        "events": relevant,
    }


def _neutral_image(symbol: str, module: str, by_tf: dict, reason: str) -> io.BytesIO:
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1200, 720
    image = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)
        normal = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
    except OSError:
        title = ImageFont.load_default(size=28)
        normal = ImageFont.load_default(size=22)
    draw.text((70, 55), f"{symbol} · {module}", fill="#f1f5fb", font=title)
    bars = closed_candles(by_tf.get("H1") or [], 60)[-36:]
    if bars:
        left, right, top, bottom = 70, 1130, 130, 560
        lo, hi = min(x.low for x in bars), max(x.high for x in bars)
        span = max(hi-lo, 1e-9)
        xstep = (right-left)/max(1, len(bars)-1)
        points = [(left+i*xstep, bottom-(bar.close-lo)/span*(bottom-top)) for i, bar in enumerate(bars)]
        draw.line(points, fill="#8d98aa", width=4)
        draw.line((left, (top+bottom)/2, right, (top+bottom)/2), fill="#ffd44d80", width=2)
    draw.rounded_rectangle((235, 275, 965, 425), radius=18, fill="#202636ee", outline="#ffd44d", width=3)
    draw.text((315, 310), "НЕЙТРАЛЬНО · НАДЁЖНОГО СЦЕНАРИЯ НЕТ", fill="#ffd44d", font=normal)
    draw.text((70, 635), reason, fill="#aeb7c6", font=normal)
    out = io.BytesIO()
    out.name = f"session_{module.lower().replace(' ', '_')}_{symbol.replace('/', '')}.png"
    image.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out



def _minimal_echo_ray(symbol: str, by_tf: dict, side: str) -> io.BytesIO:
    """Last-resort image; rendering failure must not block a session card."""
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("RGB", (1200, 720), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 25)
    except OSError:
        font = ImageFont.load_default(size=25)
    bars = closed_candles(by_tf.get("H1") or [], 60)[-30:]
    # Резервируем справа место под будущую полную ценовую шкалу/подписи.
    left, right, top, bottom = 80, 1045, 100, 590
    if bars:
        lo, hi = min(b.low for b in bars), max(b.high for b in bars); span=max(hi-lo,1e-9)
        step=(right-left)*.72/max(1,len(bars)-1)
        pts=[(left+i*step,bottom-(b.close-lo)/span*(bottom-top)) for i,b in enumerate(bars)]
        if len(pts)>1: draw.line(pts, fill="#8d98aa", width=3)
        sx,sy=pts[-1]
    else: sx,sy=820,350
    ex=min(right,sx+230); ey=max(top,min(bottom,sy+(-90 if side=="LONG" else 90)))
    color="#42e889" if side=="LONG" else "#ff6575"
    draw.line((sx,sy,ex,ey),fill=color,width=7); draw.ellipse((ex-7,ey-7,ex+7,ey+7),fill=color)
    draw.text((80,35),f"{symbol} · ЭХО {side} · резервный луч",fill="#f1f5fb",font=font)
    out=io.BytesIO(); out.name=f"echo_minimal_{symbol.replace('/', '')}.png"
    image.save(out,format="PNG"); out.seek(0); return out


def briefing_delivery_len(text: str) -> int:
    return len((text or "").encode("utf-16-le")) // 2


def compact_photo_caption(report: dict, kind: str, limit: int = 1000) -> str:
    """Keep Echo/Next Pivot attached to its chart even when the full report is long.

    Telegram photo captions are shorter than ordinary messages.  The session
    projection is informational, so prefer one self-contained photo card over a
    detached second text message.  Full text remains in ``report["text"]`` for
    logs/tests; delivery uses this compact caption.
    """
    text = str((report or {}).get("text") or "")
    if briefing_delivery_len(text) <= limit:
        return text
    lines = [line.strip() for line in text.splitlines() if line.strip() and line.strip("━")]
    wanted = (
        "💱 Пара:", "Период:", "Режим расчёта:", "Направление к границе",
        "Вероятность направления:", "Достаточность данных", "Форма ожидаемого пути:",
        "Первичное движение к Pivot:", "Ожидаемая зона", "Окно Pivot", "Статус Pivot:",
        "Вероятность первичного", "Ожидаемая реакция", "Связка Echo → Pivot:",
        "📰", "⚠️ Это вероятностный",
    )
    title = "🔭 ЭХО — ПРОГНОЗ ДО СЛЕДУЮЩЕЙ СЕССИИ" if kind == "echo" else "🎯 NEXT PIVOT — ПРОГНОЗ ДО СЛЕДУЮЩЕЙ СЕССИИ"
    picked = [title]
    for line in lines:
        if line == title:
            continue
        if any(line.startswith(prefix) for prefix in wanted):
            picked.append(line)
    caption = "\n".join(dict.fromkeys(picked))
    import card_caption
    if briefing_delivery_len(caption) <= limit:
        return caption
    # Stage47: the old trim cut the LAST LINE IN THE MIDDLE (torn number/text).
    # Drop whole optional lines instead; the disclaimer always stays.
    suffix = "⚠️ Информационный сценарий, не торговый сигнал."
    return card_caption.fit_lines(caption + "\n" + suffix, limit)


def _echo_report(symbol: str, by_tf: dict, events: list[newsmod.NewsEvent], hours: int,
                 current_name: str, next_name: str, strength: dict | None = None,
                 dxy_bias: int = 0, session_side: str | None = None) -> dict:
    checkpoints = sorted(set((
        max(1, int(round(hours * 0.25))),
        max(1, int(round(hours * 0.50))),
        max(1, int(round(hours * 0.75))),
        hours,
    )))
    result = echo_projection.analyze(
        symbol, by_tf, checkpoints, strength=strength or {}, dxy_bias=int(dxy_bias or 0))
    echo_probability = result.get("direction_probability") if result else None
    news = _news_context(symbol, events, echo_probability, hours)
    if result and result.get("side"):
        weak = bool(result.get("weak") or result.get("estimated"))
        side = result["side"]
        icon = "🟡" if weak else ("🟢" if side == "LONG" else "🔴")
        direction_probability = news["confidence"]
        data_quality = int(result.get("data_quality", 0))
        trajectory_available = bool(result.get("trajectory_available")) and not weak
        high_news = [e for e in news.get("events", []) if e.impact == "HIGH"]
        if high_news:
            news_split = (f"до {high_news[0].local_hm} — технический сценарий; "
                          "после новости — участок повышенного риска")
        elif news.get("risk") == "MEDIUM":
            news_split = "средние новости учтены снижением вероятности направления"
        else:
            news_split = "значимого новостного разрыва нет"

        analog_pct = int(result.get("raw_confidence") or direction_probability)
        context_support = int(result.get("context_support") or 0)
        mode = ("КОНТЕКСТНАЯ ОЦЕНКА · СЛАБАЯ" if result.get("estimated")
                else ("ИСТОРИЧЕСКАЯ ПРОЕКЦИЯ · СЛАБАЯ" if weak else "ИСТОРИЧЕСКАЯ ПРОЕКЦИЯ"))
        scenario = [
            f"Режим расчёта: {mode}",
            f"Направление к границе следующей сессии: {side} {icon}",
            f"Доля похожих исторических путей: {analog_pct}%",
            f"Контекстная поправка: {context_support:+d} · не вероятность сделки",
            f"Достаточность данных для траектории: {data_quality}%",
            f"Новостной слой: {news_split}",
        ]
        if trajectory_available:
            values = result.get("horizons") or {}
            route = " · ".join(f"+{h}ч: {values.get(str(h), 0)}%" for h in checkpoints)
            path = result.get("expected_by_horizon") or {}
            signed = [float(path.get(str(h), 0.0)) for h in checkpoints]
            turns = sum(1 for a, b in zip(signed, signed[1:])
                        if (b-a) * (1 if side == "LONG" else -1) < 0)
            scenario.extend([
                f"Форма ожидаемого пути: {'волна с вероятным откатом' if turns else 'направленное движение'}",
                f"Траектория по историческим аналогам: {route}",
                f"Исторических аналогов: {result['sample']}",
            ])
        else:
            scenario.extend([
                "Статус траектории: 🟡 НЕДОСТАТОЧНО ДАННЫХ ДЛЯ ТОЧЕК +N Ч",
                "Внутрисессионный путь не интерполируется: показано только контекстное направление.",
                "Исторических аналогов недостаточно для формы пути.",
            ])
        if session_side and side and session_side != side:
            scenario.append(
                f"Сверка с брифингом: тезис сессии {session_side}; Эхо смотрит {side}. "
                "Это оценка к границе следующей сессии, не смена рабочего тезиса."
            )
        elif session_side and side == session_side:
            scenario.append(f"Сверка с брифингом: совпадает с тезисом сессии {session_side}.")
        chart_result = dict(result)
        chart_result["confidence"] = direction_probability
        chart_result["weak"] = not trajectory_available
        chart_result["news_risk"] = news.get("risk", "NONE")
        chart_result["news_markers"] = [
            {"time": e.local_hm, "impact": e.impact, "currency": e.currency,
             "title": newsmod.translate_title(e.title)} for e in news.get("events", [])
        ]
        try:
            image = (echo_projection.render_chart(chart_result, by_tf) if trajectory_available
                     else _minimal_echo_ray(symbol, by_tf, side))
        except Exception:
            log.exception("ECHO_CHART_FAILED symbol=%s; using minimal ray", symbol)
            image = _minimal_echo_ray(symbol, by_tf, side)
    else:
        scenario = ["Направление: НЕЙТРАЛЬНО 🟡",
                    "Недостаточно аналогов: направление не выбрано",
                    "Процент направления не рассчитывается из контекстного fallback"]
        if session_side:
            scenario.append(
                f"Сверка с брифингом: тезис сессии {session_side} сохраняется; "
                "нейтральное Эхо не спорит с ним и не даёт второго голоса."
            )
        image = _neutral_image(symbol, "ЭХО", by_tf, "Недостаточно данных для надёжного сценария")
    text = "\n".join([
        "━━━━━━━━━━━━━━━━━━", "🔭 ЭХО — ПРОГНОЗ ДО СЛЕДУЮЩЕЙ СЕССИИ", "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {symbol}", f"Период: {current_name} → {next_name} · около {hours} ч",
        *scenario, "", news["headline"], *news["lines"], news["status"], "",
        "⚠️ Это вероятностный технический сценарий, а не торговый сигнал.", "━━━━━━━━━━━━━━━━━━",
    ])
    return {"text": text, "image": image, "result": result}

def _pivot_report(symbol: str, by_tf: dict, events: list[newsmod.NewsEvent], hours: int,
                  current_name: str, next_name: str, strength: dict | None = None,
                  dxy_bias: int = 0, session_side: str | None = None) -> dict:
    result = next_pivot_projection.analyze_session_symbol(symbol, by_tf, hours, strength=strength or {})
    pivot_probability = result.get("probability") if result else None
    news = _news_context(symbol, events, pivot_probability, hours, confidence_floor=30)
    if result:
        side = result["side"]
        estimated = bool(result.get("estimated"))
        probability = None if estimated else int(news["confidence"] if news["confidence"] is not None else result["probability"])
        estimate_score = int(result.get("estimate_score") or 0)
        weak = bool(estimated or (probability is not None and probability < 50) or result.get("outside_session"))
        icon = "🟡" if weak else ("🟢" if side == "LONG" else "🔴")
        reaction = "SHORT" if side == "LONG" else "LONG"
        reaction_icon = "🔴" if reaction == "SHORT" else "🟢"
        kind = "ВЕРШИНЫ" if result["kind"] == "high" else "ОСНОВАНИЯ"
        decimals = 3 if "JPY" in symbol else 5
        mode = ("ОЦЕНОЧНАЯ СЕССИОННАЯ ПРОЕКЦИЯ" if result.get("estimated")
                else "СТАТИСТИЧЕСКАЯ PIVOT-ПРОЕКЦИЯ")
        conflict = " · ⚠️ есть структурное противоречие" if result.get("zigzag_conflict") else ""
        if result.get("pivot_active"):
            window_line = "Статус Pivot: зона уже активна · оценивается реакция от неё"
        elif result.get("outside_session"):
            window_line = (f"Статус Pivot: за пределами текущей сессии · статистическое окно "
                           f"{result['bars_low']}–{result['bars_high']} H1")
        else:
            hi = min(int(hours), int(result["bars_high"]))
            window_line = f"Окно Pivot в этой сессии: через {result['bars_low']}–{hi} закрытых H1"
        confirms = ", ".join(result.get("smc_confirmations") or []) or "нет свежего подтверждения"
        cautions = ", ".join(result.get("smc_cautions") or []) or "нет"
        zq = result.get("zone_quality") or {}
        if zq.get("confirmed"):
            zone_quality_line = (f"Качество Pivot-зоны: {int(zq.get('score', 50))}% · "
                                 f"исторических касаний {int(zq.get('touches', 0))} · "
                                 f"пробоев {int(zq.get('violations', 0))}")
        else:
            zone_quality_line = "Качество Pivot-зоны: новая/неподтверждённая область · без штрафа направления"

        # Echo + Pivot — последовательный сценарий, а не два конкурирующих сигнала.
        echo = echo_projection.analyze(
            symbol, by_tf, sorted(set((max(1, hours//2), hours))),
            strength=strength or {}, dxy_bias=int(dxy_bias or 0))
        echo_side = echo.get("side") if echo else None
        thesis = session_side or echo_side
        against_thesis = bool(thesis and side and thesis != side)
        muted = bool(weak or result.get("zigzag_conflict") or (not echo_side and against_thesis))
        if muted:
            icon = "🟡"
        if not echo_side and muted:
            link = (f"Эхо нейтрально; слабый Pivot {side} не читается как направление сессии"
                    + (f" и не спорит с тезисом {thesis}" if thesis else "")
                    + f". Зона — только магнит, затем возможна реакция {reaction}.")
        elif against_thesis:
            link = (f"Тезис сессии / Эхо {thesis}. Pivot описывает локальный крюк {side} к зоне, "
                    f"затем возможна реакция {reaction}. Это не второй торговый голос и не смена тезиса.")
        elif echo_side == side:
            link = f"Echo {echo_side} → первичное движение к Pivot {side} → после зоны возможна реакция {reaction}"
        elif echo_side:
            link = (f"Echo {echo_side} задаёт общий сессионный фон; Pivot ожидает первичное движение {side} "
                    f"к зоне, затем возможна реакция {reaction}. Это разные этапы сценария.")
        else:
            link = f"Первичное движение {side} к Pivot → после зоны возможна реакция {reaction}"

        primary = f"Первичное движение к Pivot: {side} {icon}"
        if muted and against_thesis:
            primary += f" · локальный крюк к зоне, не смена тезиса сессии ({thesis})"

        scenario = [
            f"Режим расчёта: {mode}",
            primary,
            *((["Статус: 🟡 СЛАБАЯ PIVOT-ГИПОТЕЗА · не отображается как полноценный LONG/SHORT-сигнал"] if (weak or muted) else [])),
            f"Ожидаемая зона {kind}: {result['zone_low']:.{decimals}f}–{result['zone_high']:.{decimals}f}",
            classic_pivot_points.compact_ru(symbol, result.get("classic_pivots")),
            window_line,
            f"Сверка с ZigZag D1/H4/H1: {result.get('zigzag_check', 'нет данных')}{conflict}",
            zone_quality_line,
            f"SMC-подтверждения: {confirms}",
            f"SMC-предупреждения: {cautions}",
            (f"Оценка пути к Pivot: {estimate_score}/100 · оценка, не вероятность" if estimated
             else f"Частота исторической проекции к Pivot: {probability}%"),
            (f"Ожидаемая реакция после зоны: {reaction} {reaction_icon} · без вероятностного процента · только после M15/H1"
             if estimated else
             f"Ожидаемая реакция после зоны: {reaction} {reaction_icon} · историческая оценка {result.get('reaction_score', 0)}% · только после M15/H1"),
            f"Связка Echo → Pivot: {link}",
        ]
        chart_result = dict(result)
        chart_result["display_probability"] = estimate_score if estimated else probability
        chart_result["weak_projection"] = weak
        chart_result["news_risk"] = news.get("risk", "NONE")
        chart_result["news_markers"] = [
            {"time": e.local_hm, "impact": e.impact, "currency": e.currency,
             "title": newsmod.translate_title(e.title)} for e in news.get("events", [])
        ]
        image = next_pivot_projection.render_chart(chart_result, by_tf)
    else:
        scenario = ["Состояние: НЕЙТРАЛЬНО 🟡", "Надёжная следующая Pivot-зона пока не рассчитана"]
        image = _neutral_image(symbol, "СЛЕДУЮЩИЙ PIVOT", by_tf, "Недостаточно подтверждённых исторических Pivot")
    text = "\n".join([
        "━━━━━━━━━━━━━━━━━━", "🔭 СЛЕДУЮЩИЙ PIVOT — СЕССИОННАЯ ПРОЕКЦИЯ", "━━━━━━━━━━━━━━━━━━", "",
        f"💱 Пара: {symbol}", f"Период: {current_name} → {next_name} · около {hours} ч",
        *scenario, "", news["headline"], *news["lines"], news["status"], "",
        "⚠️ Pivot — зона вероятной реакции. Первичное движение к зоне и реакция после неё — разные этапы сценария.", "━━━━━━━━━━━━━━━━━━",
    ])
    return {"text": text, "image": image, "result": result}

def pending_reports(market: dict, events: list[newsmod.NewsEvent], state: dict) -> list[dict]:
    """Вернуть ещё не доставленные карточки текущей сессии в стабильном порядке."""
    session_id = briefing.briefing_id()
    delivered = state.setdefault("session_projection_delivered", {})
    current_name, next_name, hours = _session_context()
    try:
        h1_market = {symbol: (market.get(symbol) or {}).get("H1") or [] for symbol in cfg.PAIRS}
        strength = currency_strength(h1_market, 8)
    except Exception:
        log.exception("ECHO_STRENGTH_CONTEXT_FAILED; continuing without strength")
        strength = {}
    dxy_bias = 0
    try:
        cached = getattr(briefing, "_DXY_CACHE", {}) or {}
        dxy_bias = int(briefing.effective_dxy_bias(cached.get("view")) or 0)
    except Exception:
        usd = float((strength or {}).get("USD") or 0)
        gap = float(getattr(cfg, "ECHO_STRENGTH_MIN_GAP", 0.04))
        dxy_bias = 1 if usd >= gap else (-1 if usd <= -gap else 0)
    session_sides: dict[str, str] = {}
    session_levels: dict[str, dict] = {}  # was undefined: NameError after the 1st pair
    try:
        briefs = briefing.build_pair_briefs(market, strength or {}, events, datetime.now(timezone.utc))
        for brief in briefs:
            side = brief.side or briefing.technical_pair_side(brief)
            if side:
                session_sides[brief.symbol] = side
            session_levels[brief.symbol] = brief.levels_brief or {}
    except Exception:
        log.exception("SESSION_THESIS_CONTEXT_FAILED; Echo/Pivot без сверки с брифингом")
    reports = []
    modules = []
    if getattr(cfg, "ECHO_ENABLED", True):
        modules.append("echo")
    if getattr(cfg, "NEXT_PIVOT_ENABLED", True):
        modules.append("pivot")
    for module in modules:
        for symbol in cfg.PAIRS:
            key = f"{session_id}|{module}|{symbol}"
            if delivered.get(key):
                continue
            by_tf = market.get(symbol) or {}
            thesis = session_sides.get(symbol)
            try:
                report = (_echo_report(symbol, by_tf, events, hours, current_name, next_name, strength, dxy_bias, thesis)
                          if module == "echo" else
                          _pivot_report(symbol, by_tf, events, hours, current_name, next_name, strength, dxy_bias, thesis))
                report["key"] = key
                reports.append(report)
            except Exception:
                # Одна повреждённая серия или картинка не отменяет отчёты по
                # остальным парам. Эта карточка останется недоставленной и
                # будет заново рассчитана при следующем сканировании.
                log.exception("SESSION_REPORT_BUILD_FAILED module=%s symbol=%s session=%s",
                              module, symbol, session_id)
    return reports



def _side_badge(side: str | None) -> str:
    """Consistent visual direction badge for the combined Echo + Next Pivot card."""
    side = str(side or "").upper()
    if side == "LONG":
        return "🟢 ЛОНГ"
    if side == "SHORT":
        return "🔴 ШОРТ"
    return "🟡 НЕЙТРАЛЬНО"


def _fmt_level_price(symbol: str, price: float) -> str:
    return f"{float(price):.{3 if 'JPY' in symbol else 5}f}"


def _levels_lines(symbol: str, info: dict | None) -> list[str]:
    info = info or {}
    supports = list(info.get("supports") or [])[:2]
    resistances = list(info.get("resistances") or [])[:2]
    current = list(info.get("current_zones") or [])[:1]
    warnings = list(info.get("observations") or [])
    if not getattr(cfg, "STAGE27C_LEVELS_FILTER_BEFORE_SLICE", True):
        warnings = warnings[:1]
    if getattr(cfg, "BRIEFING_LEVELS_NO_OVERLAP", True) and warnings:
        # Display coherence ONLY: never mutate the underlying level snapshot,
        # lifecycle or scanner state. A role-change observation that overlaps
        # a published S/R zone is attached to that zone, not a contradictory
        # separate line with the same price range.
        supports = [dict(x) for x in supports]
        resistances = [dict(x) for x in resistances]
        current = [dict(x) for x in current]
        remaining = []
        for observation in warnings:
            overlapping = False
            try:
                o_low, o_high = float(observation["low"]), float(observation["high"])
                for z in supports + resistances + current:
                    if (min(o_high, float(z["high"])) >=
                            max(o_low, float(z["low"]))):
                        status = str(z.get("status") or "НЕ ПРОВЕРЕНА")
                        # Stage30A-fix B2: two overlapping observations must
                        # not print the same suffix twice.
                        if "роль под вопросом" not in status:
                            status += " · роль под вопросом"
                        z["status"] = status
                        overlapping = True
            except (TypeError, ValueError, KeyError):
                pass
            if not overlapping:
                remaining.append(observation)
        warnings = remaining
    if getattr(cfg, "STAGE27C_LEVELS_FILTER_BEFORE_SLICE", True):
        warnings = warnings[:1]
    if info.get("current_price") is None and not (supports or resistances or current):
        return ["Уровни S/R: нет закрытой H1 для расчёта"]
    # Stage90: with an unsynced journal every zone printed «СТАТУС НЕ ПРОВЕРЕН»
    # and then the closing line said the same once more. Say it once.
    hide_unverified = (getattr(cfg, "STAGE90_BRIEFING_CLEAN", True)
                       and not info.get("lifecycle_synced"))
    def _status_text(row: dict) -> str:
        status = str(row.get("status") or "НЕ ПРОВЕРЕНА")
        if not hide_unverified:
            return status
        for prefix in ("СТАТУС НЕ ПРОВЕРЕН", "НЕ ПРОВЕРЕНА"):
            if status.startswith(prefix):
                return status[len(prefix):].lstrip(" ·")
        return status
    def fmt(row: dict) -> str:
        low = _fmt_level_price(symbol, float(row.get("low", row.get("price", 0.0))))
        high = _fmt_level_price(symbol, float(row.get("high", row.get("price", 0.0))))
        status = _status_text(row)
        distance = float(row.get("distance_pips") or 0)
        dist = f" · до зоны {distance:.0f} п." if distance > 0 else ""
        if distance > 0 and round(distance) == 0 and getattr(cfg, "STAGE111_BRIEFING_FIXES", True):
            dist = " · у зоны"  # «до зоны 0 п.» читалось как ошибка
        tail = f" · {status}" if status else ""
        return f"{row.get('label', '?')} {low}–{high}{dist} · {row.get('tfs_text', '—')}{tail}"
    lines = ["Уровни поддержки / сопротивления:"]
    movement = str(info.get("movement") or "").strip()
    if movement:
        lines.append(movement)
    if current:
        lines.append("Текущая зона: " + fmt(current[0]))
    lines.append("Поддержка: " + ("; ".join(fmt(z) for z in supports) if supports else "рядом не определена"))
    lines.append("Сопротивление: " + ("; ".join(fmt(z) for z in resistances) if resistances else "рядом не определено"))
    if getattr(cfg, "STAGE28E_ADJACENT_ZONES_DISPLAY_ONLY", True):
        # One *presentation* band; original supports/resistances/current and
        # their verified lifecycle/monitoring stay separate and visible above.
        for group in list(info.get("visual_zone_groups") or [])[:2]:
            try:
                low = _fmt_level_price(symbol, float(group["low"]))
                high = _fmt_level_price(symbol, float(group["high"]))
                label = str(group["label"])
                members = list(group["members"])
                if len(members) < 2 or not group.get("display_only"):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            lines.append(f"Смежная область {label}: {low}–{high} · только визуально, исходные зоны независимы")
    if warnings:
        row = warnings[0]
        lines.append(f"Пробой/проверка: {_fmt_level_price(symbol, row['low'])}–{_fmt_level_price(symbol, row['high'])} · {row['status']}")
    if not info.get("lifecycle_synced"):
        lines.append("Статус зон не проверен: журнал Levels не сверен с этой H1"
                     if hide_unverified else
                     "Журнал Levels не синхронизирован с этой H1: статус реакции не подтверждён")
    elif info.get("upgraded_after_sync") and getattr(cfg, "STAGE32_LEVEL_MAP_PREFER_SYNCED", True):
        lines.append("Статус уровней уточнён после синхронизации журнала Levels (доска могла показать «не проверен»)")
    return lines




# ── Stage90 · extra layers of the unified session chart (display only) ──

def atr_day_levels(symbol: str, by_tf: dict) -> dict:
    """Daily ATR exhaustion levels of the CURRENT vendor day.

    Vendor day = 20:00–20:00 UTC (Stage79). ATR = ATR(14) of CLOSED D1 bars.
    Upper level = day low + ATR, lower level = day high − ATR: the price at
    which today's range would equal one average day. Only closed H1 of today
    are used, so the levels never repaint inside a closed hour.
    """
    from datetime import timedelta
    from analysis import atr as _atr
    if not getattr(cfg, "STAGE90_CHART_ATR_LEVELS", True):
        return {}
    d1 = closed_candles((by_tf or {}).get("D1") or [], 1440)
    h1 = closed_candles((by_tf or {}).get("H1") or [], 60)
    if len(d1) < 15 or not h1:
        return {}
    av = float(_atr(d1[-60:], 14) or 0.0)
    if av <= 0:
        return {}

    def _naive_utc(raw):
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo is not None else dt

    try:
        last_open = _naive_utc(h1[-1].dt)
    except (TypeError, ValueError):
        return {}
    day_start = last_open.replace(hour=20, minute=0, second=0, microsecond=0)
    if day_start > last_open:
        day_start -= timedelta(days=1)
    today = []
    for bar in h1[-30:]:
        try:
            if _naive_utc(bar.dt) >= day_start:
                today.append(bar)
        except (TypeError, ValueError):
            continue
    if not today:
        return {}
    hod = max(b.high for b in today)
    lod = min(b.low for b in today)
    used = (hod - lod) / av
    pip = 0.01 if "JPY" in symbol else 0.0001
    return {"atr": av, "atr_pips": av / pip, "hod": hod, "lod": lod,
            "upper": lod + av, "lower": hod - av, "used_pct": used * 100.0,
            "exhausted": used >= 1.0, "day_start_utc": day_start.strftime("%Y-%m-%d %H:%M"),
            "bars": len(today)}


def active_quasimodo(symbol: str, by_tf: dict) -> dict:
    """Newest still-valid QM setup on closed H1 (read-only copy of the engine search).

    Uses quasimodo_engine._newest_setup (sweep → MSS with displacement →
    head never exceeded before the break → not closed beyond the head since).
    Hidden after more than QUASIMODO_MAX_RETESTS zone entries, exactly like
    the engine. Never stores, delivers or alerts anything.
    """
    if not getattr(cfg, "STAGE90_CHART_QUASIMODO", True):
        return {}
    try:
        import quasimodo_engine as qm
        bars = closed_candles((by_tf or {}).get("H1") or [], 60)
        bars = bars[-int(getattr(cfg, "QUASIMODO_LOOKBACK", 100)):]
        z = qm._newest_setup(symbol, "H1", bars)
        if z is None:
            return {}
        post = [c for c in bars if c.dt > z.break_dt]
        if qm._zone_touch_episodes(post, z) > int(getattr(cfg, "QUASIMODO_MAX_RETESTS", 2)):
            return {}
        return {"side": "LONG" if z.side > 0 else "SHORT", "zone_low": float(z.zone_low),
                "zone_high": float(z.zone_high), "qml": float(z.qml), "extreme": float(z.extreme),
                "mss": float(z.mss_level), "break_dt": str(z.break_dt), "created_dt": str(z.created_dt)}
    except Exception:
        log.exception("STAGE90_QM_LAYER_FAILED symbol=%s", symbol)
        return {}


def _trend_snapshot(brief) -> dict:
    if brief is None:
        return {}
    return {"state": str(getattr(brief, "state", "") or ""),
            "d1": str(getattr(brief, "d1", "") or ""), "h4": str(getattr(brief, "h4", "") or ""),
            "h1": str(getattr(brief, "h1", "") or "")}


def session_history(state: dict, symbol: str, session_id: str, trend: dict, killer: dict) -> dict:
    """Keep the CURRENT and PREVIOUS session snapshot of trend + KILLER per pair.

    A revision card inside the same session updates «current» only; the first
    card of a new session moves «current» to «previous». Display memory only.
    """
    book = state.setdefault("stage90_session_history", {})
    row = dict(book.get(symbol) or {})
    cur = row.get("current") or {}
    snap = {"session": session_id, "trend": trend or {},
            "killer": {"LONG": int((killer or {}).get("long_n", 0)),
                       "SHORT": int((killer or {}).get("short_n", 0))}}
    if cur and cur.get("session") != session_id:
        row["previous"] = cur
    row["current"] = snap
    book[symbol] = row
    if len(book) > 20:
        state["stage90_session_history"] = {k: book[k] for k in list(book)[-20:]}
    return row.get("previous") or {}


def _ru_side(side) -> str:
    return {"LONG": "ЛОНГ", "SHORT": "ШОРТ"}.get(str(side or "").upper(), "НЕЙТРАЛЬНО")


def _tf_arrow(value: str) -> str:
    return {"LONG": "↑", "SHORT": "↓", "RANGE": "↔"}.get(str(value or "").upper(), "·")


def _trend_word(state: str) -> str:
    """«ТРЕНД ЛОНГ» → «ЛОНГ» so the line never reads «Тренд: ТРЕНД ЛОНГ»."""
    text = briefing._ru_display(state or "НЕТ ДАННЫХ")
    return text[len("ТРЕНД "):] if text.startswith("ТРЕНД ") else text


def trend_line_text(trend: dict, previous: dict) -> str:
    if not trend:
        return ""
    state = _trend_word(trend.get("state"))
    tfs = f"D1 {_tf_arrow(trend.get('d1'))} H4 {_tf_arrow(trend.get('h4'))} H1 {_tf_arrow(trend.get('h1'))}"
    text = f"Тренд: {state} · {tfs}"
    prev = (previous or {}).get("trend") or {}
    if prev.get("state"):
        prev_state = _trend_word(prev["state"])
        prev_tfs = (f"D1 {_tf_arrow(prev.get('d1'))} H4 {_tf_arrow(prev.get('h4'))} "
                    f"H1 {_tf_arrow(prev.get('h1'))}")
        text += (" · без изменений с прошлой сессии" if (prev_state, prev_tfs) == (state, tfs)
                 else f" · прошлая сессия: {prev_state} ({prev_tfs})")
    return text


def killer_line_text(killer: dict, previous: dict) -> str:
    if not killer:
        return ""
    ln, sn = int(killer.get("long_n", 0)), int(killer.get("short_n", 0))
    if not ln and not sn:
        text = "KILLER: свежих семейств нет"
    else:
        lead = killer.get("lead")
        verdict = f"перевес {_ru_side(lead)}" if lead else "поровну"
        text = f"KILLER: ЛОНГ {ln} · ШОРТ {sn} сем. → {verdict}"
        names = [killer.get("labels", {}).get(f, f) for f in (killer.get(lead) or [])] if lead else []
        if names:
            text += f" ({', '.join(names[:3])}{'…' if len(names) > 3 else ''})"
    prev = (previous or {}).get("killer")
    if isinstance(prev, dict):
        text += f" · прошлая сессия: ЛОНГ {int(prev.get('LONG', 0))} / ШОРТ {int(prev.get('SHORT', 0))}"
    return text


def atr_line_text(symbol: str, info: dict, short: bool = False) -> str:
    if not info:
        return ""
    tail = " · дневной ATR исчерпан" if info.get("exhausted") else ""
    if short:  # caption: the levels themselves are on the picture
        return f"ATR D1 {info['atr_pips']:.0f} п. · пройдено {float(info.get('used_pct') or 0):.0f}%{tail}"
    return (f"ATR D1 {info['atr_pips']:.0f} п. · пройдено {float(info.get('used_pct') or 0):.0f}% · "
            f"верх {_fmt_level_price(symbol, info['upper'])} · низ {_fmt_level_price(symbol, info['lower'])}{tail}")


def qm_line_text(symbol: str, info: dict, short: bool = False) -> str:
    if not info:
        return ""
    if short:
        return (f"QM H1 {_ru_side(info['side'])}: {_fmt_level_price(symbol, info['zone_low'])}–"
                f"{_fmt_level_price(symbol, info['zone_high'])}")
    return (f"Quasimodo H1 {_ru_side(info['side'])}: зона {_fmt_level_price(symbol, info['zone_low'])}–"
            f"{_fmt_level_price(symbol, info['zone_high'])} · отмена за {_fmt_level_price(symbol, info['extreme'])}")


def _trend_side(trend: dict | None) -> str:
    """Сторона тренда карточки: H4 и ещё хотя бы один из D1/H1 смотрят туда же."""
    def _num(value) -> int:
        # Stage111: живой брифинг кладёт сюда строки LONG/SHORT/RANGE (PairBrief.d1),
        # а не числа; int("LONG") падал, и правило Stage109 «откат, не вход» не срабатывало.
        text = str(value or "").strip().upper()
        if text in ("LONG", "ЛОНГ"):
            return 1
        if text in ("SHORT", "ШОРТ"):
            return -1
        try:
            return int(float(text))
        except (ValueError, OverflowError):
            return 0
    if getattr(cfg, "STAGE111_TREND_SIDE_STRINGS", True):
        d1, h4, h1 = (_num((trend or {}).get(k)) for k in ("d1", "h4", "h1"))
    else:
        try:
            d1, h4, h1 = (int((trend or {}).get(k) or 0) for k in ("d1", "h4", "h1"))
        except (TypeError, ValueError):
            return ""
    if h4 > 0 and (d1 > 0 or h1 > 0):
        return "LONG"
    return "SHORT" if h4 < 0 and (d1 < 0 or h1 < 0) else ""


def combined_pair_caption(bundle: dict, limit: int = 1000) -> str:
    """Compact vertical stack first; plain-text explanation below it."""
    symbol = str(bundle.get("symbol") or "")
    echo = bundle.get("echo") or {}
    pivot = bundle.get("pivot") or {}
    zz = bundle.get("zigzag") or {}
    er = echo.get("result") or {}
    pr = pivot.get("result") or {}
    eside = er.get("side")
    pside = pr.get("side")

    # Telegram scan block: exactly one item per line.  Direction circles are
    # intentionally restricted to these three engine rows.
    lines = [f"Пара: {symbol}"]
    share = er.get('raw_confidence', er.get('direction_probability', '—'))
    weak_echo = False
    if eside and getattr(cfg, "STAGE30A_ECHO_BADGE_THRESHOLD", True):
        # Stage30A-fix B6: 50–61 % of similar paths is not a direction.
        try:
            weak_echo = float(share) < 100.0 * float(getattr(cfg, "ECHO_MIN_CONFIDENCE", 0.62))
        except (TypeError, ValueError):
            weak_echo = False
    if eside and weak_echo:
        lines.append(f"Эхо: {_side_badge(None)} · нет перевеса · доля похожих путей {share}%")
    elif eside:
        lines.append(f"Эхо: {_side_badge(eside)} · доля похожих путей {share}%")
    else:
        lines.append(f"Эхо: {_side_badge(None)}")
    if weak_echo:
        eside = None  # a weak Echo does not form a «Связка» with Pivot
    if getattr(cfg, "STAGE111_ECHO_MTF", True):
        import session_chart_white
        mtf_line = session_chart_white.echo_caption_line(bundle)
        if mtf_line:
            lines.append(mtf_line)

    pivot_in_zone = against = False
    pivot_cancel = ""
    if pr and pside and getattr(cfg, "STAGE30C_PIVOT_IN_ZONE", True):
        # Stage30C C3: last closed H1 is already INSIDE the target zone, so the
        # move to it is done; an arrow would read as «ещё идём туда».
        try:
            cur = float(pr.get("current") or 0)
            lo, hi = sorted((float(pr.get("zone_low") or 0), float(pr.get("zone_high") or 0)))
            pivot_in_zone = cur > 0 and lo > 0 and lo <= cur <= hi
        except (TypeError, ValueError):
            pivot_in_zone = False
    if pr and pside and pivot_in_zone:
        decimals = 3 if "JPY" in symbol else 5
        kind = "ВЕРШИН" if pr.get("kind") == "high" else "ОСНОВАНИЙ"
        lines.append(f"Next Pivot: {_side_badge(None)} · цена уже в зоне {kind} "
                     f"{pr.get('zone_low', 0):.{decimals}f}–{pr.get('zone_high', 0):.{decimals}f}"
                     " · ждём реакцию M15/H1, без направления")
        pside = None
    elif pr and pside:
        decimals = 3 if "JPY" in symbol else 5
        kind = "ВЕРШИНЫ" if pr.get("kind") == "high" else "ОСНОВАНИЯ"
        zone = f"{pr.get('zone_low', 0):.{decimals}f}–{pr.get('zone_high', 0):.{decimals}f}"
        tside = _trend_side(bundle.get("trend"))
        against = bool(tside and tside != pside and getattr(cfg, "STAGE109_PIVOT_PULLBACK_TEXT", True))
        if against:
            # Stage109: «ЛОНГ · ВЕРШИНЫ» при тренде вниз читалось как сигнал на покупку.
            lines.append(f"Next Pivot: 🟡 откат {'вверх' if pside == 'LONG' else 'вниз'} к зоне "
                         f"{'вершин' if pr.get('kind') == 'high' else 'оснований'} {zone} · против тренда, не вход")
        else:
            lines.append(f"Next Pivot: {_side_badge(pside)} · {kind} {zone}")
        if getattr(cfg, "STAGE32_BRIEF_INVALIDATION", True):
            # Stage32 B2: same rule as NEXT_PIVOT_ZONE_PASSED in next_pivot_projection.
            far = pr.get("zone_high", 0) if pside == "LONG" else pr.get("zone_low", 0)
            word = "выше" if pside == "LONG" else "ниже"
            pivot_cancel = f"Зона Next Pivot отменяется: закрытие H1 {word} {far:.{decimals}f} (зона пройдена без реакции)"
    elif pr and pr.get("zone_passed"):
        lines.append(f"Next Pivot: {_side_badge(None)} · расчётная зона уже пройдена ценой · без направления")
    else:
        lines.append(f"Next Pivot: {_side_badge(None)} · надёжная следующая зона пока не рассчитана")

    zdir = int((zz.get("zigzag_directions") or {}).get("H1", 0) or 0)
    zside = "LONG" if zdir > 0 else ("SHORT" if zdir < 0 else None)
    zlow, zhigh = int(zz.get("duration_low") or 0), int(zz.get("duration_high") or 0)
    if zlow and zhigh:
        zwindow = str(zlow) if zlow == zhigh else f"{zlow}–{zhigh}"
        if getattr(cfg, "STAGE90_BRIEFING_CLEAN", True):
            lines.append(f"Adaptive ZigZag: {_side_badge(zside)} · ≈ {zwindow} H1 до вероятного угла")
        else:
            lines.append(f"Adaptive ZigZag: {_side_badge(zside)} · ≈ {zwindow} закрытых H1-свечей до вероятного угла")
    else:
        lines.append(f"Adaptive ZigZag: {_side_badge(zside)} · окно до следующего угла пока без достаточной статистики")

    # Stage90: trend and KILLER directly under the engine stack (most read).
    lines.extend(x for x in (bundle.get("trend_text"), bundle.get("killer_text")) if x)

    # Preserve the established four-line engine stack and blank separator.
    lines.append("")
    period = str(bundle.get("period") or "")
    if period:
        lines.append(f"Период: {period}")
    # Temporal provenance follows the normal period row; it is still ahead
    # of Levels in the compact caption and is never a trading confirmation.
    anchor = str(bundle.get("h1_closed_at") or "").strip()
    if anchor and getattr(cfg, "STAGE90_BRIEFING_CLEAN", True):
        lines.append(f"Срез: закрытие H1 {anchor}")
    elif anchor:
        lines.append(f"Срез: закрытие H1 {anchor} · M15/M5 ≤ H1 · сила Echo/Pivot 8H, брифинг 1/4/12/24H")
    else:
        lines.append("Срез H1: НЕ СИНХРОНИЗИРОВАН · модель силы Echo/Pivot 8H, брифинг 1/4/12/24H")
    level_lines = _levels_lines(symbol, bundle.get("levels_brief"))
    if getattr(cfg, "STAGE90_BRIEFING_CLEAN", True):
        # In a photo caption the rows are self-labelled («Поддержка:» …).
        level_lines = [x for x in level_lines if x != "Уровни поддержки / сопротивления:"]
    lines.extend(level_lines)
    for extra in (atr_line_text(symbol, bundle.get("atr_levels") or {}, short=True),
                  qm_line_text(symbol, bundle.get("quasimodo") or {}, short=True)):
        if extra:
            lines.append(extra)
    character = bundle.get("pair_character") or {}
    if character:
        lines.append(pair_character_matrix.compact_text(character))
        mx=(character.get('interaction_matrix') or {})
        if mx.get('ready'):
            lines.append(f"Матрица среды: {mx.get('score', 50):.0f}/100 · {mx.get('band', 'СМЕШАННО')}")
    pullback = bundle.get("pullback_consensus") or {}
    if pullback.get("text"):
        lines.append(str(pullback["text"]))
    if pr:
        reaction = "SHORT" if pside == "LONG" else ("LONG" if pside == "SHORT" else None)
        reaction_text = {"LONG": "ЛОНГ", "SHORT": "ШОРТ"}.get(reaction, "НЕЙТРАЛЬНО")
        echo_text = {"LONG": "ЛОНГ", "SHORT": "ШОРТ"}.get(str(eside or "").upper(), "НЕЙТРАЛЬНО")
        pivot_text = {"LONG": "ЛОНГ", "SHORT": "ШОРТ"}.get(str(pside or "").upper(), "НЕЙТРАЛЬНО")
        if against:
            pivot_text = "(откат вверх)" if pside == "LONG" else "(откат вниз)"
        if eside and pside and eside != pside:
            lines.append(f"Связка: Echo {echo_text} — общий фон; Pivot {pivot_text} — локальный крюк к зоне, не смена тезиса.")
        elif eside and pside:
            lines.append(f"Связка: Echo {echo_text} → движение к Pivot {pivot_text} → после зоны возможна реакция {reaction_text}.")
        elif not pside and getattr(cfg, "STAGE30C_PIVOT_IN_ZONE", True):
            lines.append("Связка: Pivot без направления — реакцию учитываем только после подтверждения M15/H1.")
        else:
            lines.append(f"Связка: Pivot — локальная зона; реакция {reaction_text} учитывается только после подтверждения M15/H1.")
    if pivot_cancel:
        lines.append(pivot_cancel)  # Stage32 B2: below the 4-line engine stack
    if not getattr(cfg, "STAGE90_BRIEFING_CLEAN", True):
        lines.append("Единый график: Adaptive ZigZag + Echo + Next Pivot + зоны Levels")
    lines.append("Информационный вероятностный сценарий, не торговый сигнал.")
    text = "\n".join(lines)
    # Stage47: Telegram counts UTF-16 units (🟢/🔴/⚪ = 2), not len().
    import card_caption
    return card_caption.fit_lines(text, limit)



def render_unified_scenario_chart(bundle: dict, by_tf: dict) -> io.BytesIO:
    """One H1 canvas: confirmed Adaptive ZigZag + Echo path + Next Pivot zone/reaction.

    The layers keep their roles separate: ZigZag is confirmed structure, Echo is a
    probabilistic session path, and Pivot is a target/reaction zone.  No layer is
    allowed to manufacture a trading signal for another one.
    """
    from PIL import Image, ImageDraw, ImageFont
    from analysis import closed_candles, zigzag, atr

    symbol = str(bundle.get("symbol") or "")
    by_tf = by_tf or {}
    bars = closed_candles(by_tf.get("H1") or [], 60)[-40:]
    if len(bars) < 8:
        raise ValueError("Unified Echo/Pivot/ZigZag chart requires closed H1 candles")
    echo = ((bundle.get("echo") or {}).get("result") or {})
    pivot = ((bundle.get("pivot") or {}).get("result") or {})
    zz = bundle.get("zigzag") or zigzag_scanner.analyze_symbol(symbol, by_tf)
    levels_brief = bundle.get("levels_brief") or {}

    atr_info = bundle.get("atr_levels") or {}
    qm_info = bundle.get("quasimodo") or {}
    trend_info = bundle.get("trend") or {}
    stage90 = any(getattr(cfg, f, True) for f in ("STAGE90_CHART_ATR_LEVELS", "STAGE90_CHART_QUASIMODO",
                                                   "STAGE90_CHART_TREND", "STAGE90_CHART_KILLER"))
    footer_lines = [x for x in (bundle.get("trend_text"), bundle.get("killer_text"),
                                atr_line_text(symbol, atr_info), qm_line_text(symbol, qm_info)) if x] if stage90 else []
    width, height = 1200, 790 + 30 * len(footer_lines)
    image = Image.new("RGB", (width, height), "#10131d")
    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17)
    except OSError:
        font = ImageFont.load_default(size=22); small = ImageFont.load_default(size=17)

    left, right, top, bottom = 75, 1045, 82, 620
    # Give the structural projection enough room for its first estimated turn.
    # The session horizon still controls Echo; ZigZag may extend a few H1 bars
    # farther when its own historical wave-duration model requires it.
    session_future = max(8, min(14, int(echo.get("session_hours") or 8)))
    zz_low = int(zz.get("duration_low") or 0)
    zz_high = int(zz.get("duration_high") or 0)
    zz_mid = max(1, int(round((zz_low + zz_high) / 2))) if zz_high else 0
    future = max(session_future, min(18, zz_high + 4 if zz_high else session_future))
    total = len(bars) + future
    current = float(bars[-1].close)
    av = float(echo.get("atr") or atr(bars, 14) or max(current*.0005, 1e-8))
    expected = echo.get("expected_by_horizon") or {}
    echo_points = [(0, current)]
    for h in sorted(int(k) for k in expected if str(k).isdigit()):
        if h <= session_future:
            echo_points.append((h, current + av*float(expected.get(str(h), 0))))
    if len(echo_points) == 1 and echo.get("side"):
        sign = 1 if echo.get("side") == "LONG" else -1
        echo_points.append((session_future, current + sign*av*.8))

    # Adaptive ZigZag forward geometry.  This is deliberately separate from
    # Echo/Pivot: it estimates the next structural corner from the pair's own
    # completed H1 swing lengths/amplitudes, then shows a possible opposite leg.
    # Both legs are projections only and never become confirmed swing points.
    full_h1 = closed_candles(by_tf.get("H1") or [], 60)
    offset = max(0, len(full_h1) - len(bars))
    exported = zz.get("h1_confirmed_swings") or []
    if exported:
        raw_swings = exported
    else:
        raw_swings = [{"index": point.index, "price": point.price, "kind": point.kind}
                      for point in zigzag(full_h1, float(cfg.ZIGZAG_PCT.get("H1", .18)), cfg.ZIGZAG_MIN_BARS)]
    class _Swing:
        def __init__(self, index, price, kind):
            self.index, self.price, self.kind = index, price, kind
    zz_swings = [_Swing(int(point["index"]) - offset, float(point["price"]), point["kind"])
                 for point in raw_swings if int(point["index"]) >= offset]
    zz_projection = []
    projection_swings = raw_swings or []
    if projection_swings and zz_mid:
        amplitudes = [abs(float(b["price"])-float(a["price"])) for a,b in zip(projection_swings, projection_swings[1:]) if int(b["index"]) > int(a["index"])]
        if amplitudes:
            from statistics import median
            typical_amp = float(median(amplitudes[-10:]))
            last = _Swing(int(projection_swings[-1]["index"]), float(projection_swings[-1]["price"]), projection_swings[-1]["kind"])
            next_sign = 1 if last.kind == "low" else -1
            corner_price = float(last.price) + next_sign * typical_amp
            # A projected corner must remain beyond the current close in the
            # expected direction; otherwise the already-travelled part of the
            # unfinished leg would create a visually backwards forecast.
            corner_price = max(corner_price, current + av*.35) if next_sign > 0 else min(corner_price, current-av*.35)
            corner_h = min(future-3, max(1, zz_mid))
            reverse_h = min(future, corner_h + max(3, min(6, int(round(corner_h*.55)))))
            reverse_price = corner_price - next_sign * max(typical_amp*.62, av*.55)
            zz_projection = [(0, current), (corner_h, corner_price), (reverse_h, reverse_price)]

    prices = [v for b in bars for v in (b.low,b.high)] + [v for _,v in echo_points] + [v for _,v in zz_projection]
    displayed_levels = (list(levels_brief.get("supports") or [])[:2]
                        + list(levels_brief.get("resistances") or [])[:2]
                        + list(levels_brief.get("current_zones") or [])[:1])
    for row in displayed_levels:
        try:
            prices.extend((float(row["low"]), float(row["high"])))
        except (ValueError, KeyError, TypeError):
            pass
    pivot_directed = pivot.get("side") in ("LONG", "SHORT")
    pivot_passed_only = bool(pivot and not pivot_directed and pivot.get("zone_passed"))
    if pivot and not pivot_directed and getattr(cfg, "STAGE67_UNIFIED_PIVOT_SIDE", True):
        # Stage67: side None = tie («зона не рассчитана» in the caption) or a
        # passed zone («уже пройдена · без направления»). The chart used to
        # draw a red SHORT route to a «PIVOT ОСНОВАНИЕ» for both (15% of
        # session cards). A passed zone is drawn grey without route/reaction.
        pivot = dict(pivot) if pivot_passed_only else {}
    if pivot and pivot_directed:
        prices += [float(pivot.get("zone_low", current)), float(pivot.get("zone_high", current))]
        sign = 1 if pivot.get("side") == "LONG" else -1
        prices.append((float(pivot.get("zone_low", current))+float(pivot.get("zone_high", current)))/2 - sign*av*.9)
    elif pivot:
        prices += [float(pivot.get("zone_low", current)), float(pivot.get("zone_high", current))]
        if not getattr(cfg, "STAGE67_UNIFIED_PIVOT_SIDE", True):
            prices.append((float(pivot.get("zone_low", current))+float(pivot.get("zone_high", current)))/2 + av*.9)
    if qm_info:
        prices += [float(qm_info["zone_low"]), float(qm_info["zone_high"])]
    atr_rows = []
    if atr_info:
        span = max(prices) - min(prices)
        for key, tag in (("upper", "ATR↑"), ("lower", "ATR↓")):
            value = float(atr_info[key])
            near = (min(prices) - span * .35) <= value <= (max(prices) + span * .35)
            atr_rows.append((tag, value, near))
            if near:
                prices.append(value)
    lo, hi = min(prices), max(prices); pad=max((hi-lo)*.09,av*.25); lo-=pad; hi+=pad
    def x_at(i): return left + i/max(1,total-1)*(right-left)
    def y_at(v): return bottom-(v-lo)/max(1e-12,hi-lo)*(bottom-top)

    decimals = 3 if "JPY" in symbol else 5
    for row in range(6):
        y=top+row*(bottom-top)/5; draw.line((left,y,right,y),fill="#293143",width=1)
        draw.text((right+12,y-10),f"{hi-row*(hi-lo)/5:.{decimals}f}",fill="#9aa4b5",font=small)
    cw=max(4,int((right-left)/total*.55))
    for i,b in enumerate(bars):
        x=x_at(i); c="#37d67a" if b.close>=b.open else "#ff5c6c"
        draw.line((x,y_at(b.high),x,y_at(b.low)),fill=c,width=2)
        y1,y2=y_at(b.open),y_at(b.close); draw.rectangle((x-cw/2,min(y1,y2),x+cw/2,max(y1,y2)+1),fill=c)

    # Adaptive ZigZag: confirmed structure is solid white; its forward route is
    # white dotted geometry so it cannot be confused with red/green Echo.
    zpts=[(x_at(p.index),y_at(p.price),p) for p in zz_swings]
    if len(zpts)>=2: draw.line([(x,y) for x,y,_ in zpts],fill="#f1f5fb",width=4)
    ph=pl=None
    for x,y,p in zpts:
        if p.kind=="high": label=zigzag_scanner.swing_label("high",p.price,ph); ph=p.price
        else: label=zigzag_scanner.swing_label("low",p.price,pl); pl=p.price
        draw.ellipse((x-5,y-5,x+5,y+5),fill="#f1f5fb")
        draw.text((x-11,y-25 if p.kind=="high" else y+8),label,fill="#f1f5fb",font=small)

    def dotted(a, b, color, width=4, steps=18):
        for n in range(0, steps, 2):
            t1=n/steps; t2=min(1,(n+1)/steps)
            draw.line((a[0]+(b[0]-a[0])*t1,a[1]+(b[1]-a[1])*t1,
                       a[0]+(b[0]-a[0])*t2,a[1]+(b[1]-a[1])*t2),fill=color,width=width)

    if zpts:
        # First connect the last confirmed extremum to NOW; this segment is
        # unfinished history and therefore grey, not a new confirmed pivot.
        a=zpts[-1][:2]; b=(x_at(len(bars)-1),y_at(current))
        dotted(a,b,"#8f99aa",3,12)
    if len(zz_projection) >= 3:
        zp=[(x_at(len(bars)-1+h),y_at(v)) for h,v in zz_projection]
        dotted(zp[0],zp[1],"#f1f5fb",4)
        dotted(zp[1],zp[2],"#f1f5fb",4)
        cx,cy=zp[1]
        draw.ellipse((cx-6,cy-6,cx+6,cy+6),outline="#f1f5fb",width=2)
        if zz_low and zz_high:
            zwin = str(zz_low) if (zz_low == zz_high and getattr(cfg, "STAGE90_BRIEFING_CLEAN", True)) else f"{zz_low}–{zz_high}"
            draw.text((max(left,cx-95),max(top,cy-31)),f"≈ {zwin} H1 до угла",fill="#f1f5fb",font=small)
        draw.text((min(right-250,zp[2][0]-110),max(top,zp[2][1]+8)),"схема: возможное продолжение",fill="#cbd3df",font=small)

    boundary=x_at(len(bars)-1); draw.line((boundary,top,boundary,bottom),fill="#707b8d",width=2)
    draw.text((max(left,boundary-72),bottom-25),"СЕЙЧАС",fill="#b9c3d3",font=small)

    # Echo: dotted probabilistic route.
    if len(echo_points)>=2:
        ecol="#42e889" if echo.get("side")=="LONG" else "#ff6575"
        pts=[(x_at(len(bars)-1+h),y_at(v)) for h,v in echo_points]
        for a,b in zip(pts,pts[1:]):
            for n in range(0,14,2):
                t1=n/14;t2=min(1,(n+1)/14);draw.line((a[0]+(b[0]-a[0])*t1,a[1]+(b[1]-a[1])*t1,a[0]+(b[0]-a[0])*t2,a[1]+(b[1]-a[1])*t2),fill=ecol,width=5)
        echo_pct = echo.get("raw_confidence", echo.get("direction_probability", echo.get("confidence", "—")))
        draw.text((boundary+12,top+8),f"ЭХО {echo.get('side','—')} · доля путей {echo_pct}%",fill=ecol,font=small)

    # Pivot: zone + route into it + projected reaction after touch.
    if pivot and not pivot_directed and getattr(cfg, "STAGE67_UNIFIED_PIVOT_SIDE", True):
        zl,zh=float(pivot["zone_low"]),float(pivot["zone_high"])
        zx1=x_at(len(bars)-1+1); zx2=x_at(len(bars)-1+min(future,4))
        draw.rectangle((zx1,y_at(zh),zx2,y_at(zl)),fill="#9aa4b522",outline="#9aa4b5",width=2)
        draw.text((max(left,zx1-15),max(top+32,y_at(zh)-26)),"PIVOT-ЗОНА ПРОЙДЕНА",fill="#9aa4b5",font=small)
    elif pivot:
        zl,zh=float(pivot["zone_low"]),float(pivot["zone_high"]); mid=(zl+zh)/2
        low_b=max(1,int(pivot.get("bars_low") or 1)); high_b=max(low_b,int(pivot.get("bars_high") or low_b+2)); high_b=min(future,high_b)
        zx1=x_at(len(bars)-1+min(future,low_b)); zx2=x_at(len(bars)-1+max(min(future,high_b),min(future,low_b)+1))
        draw.rectangle((zx1,y_at(zh),zx2,y_at(zl)),fill="#5ca8ff2b",outline="#8cc8ff",width=2)
        pc="#42e889" if pivot.get("side")=="LONG" else "#ff6575"
        target=((zx1+zx2)/2,y_at(mid)); start=(boundary,y_at(current))
        draw.line((start[0],start[1],target[0],target[1]),fill=pc,width=4)
        sign=1 if pivot.get("side")=="LONG" else -1; reaction=mid-sign*av*.9
        end=(x_at(min(total-1,len(bars)-1+high_b+3)),y_at(reaction)); draw.line((target[0],target[1],end[0],end[1]),fill="#d889ff",width=4)
        kind="ВЕРШИНА" if pivot.get("kind")=="high" else "ОСНОВАНИЕ"
        draw.text((max(left,zx1-15),max(top+32,y_at(zh)-26)),f"PIVOT {kind}",fill="#8cc8ff",font=small)

    # Adjacent-level presentation (28E) never rewrites the source snapshot.
    # Text retains each S/R/Z lifecycle; the picture combines adjacent bands.
    level_specs = ([(r, "#42e889") for r in (levels_brief.get("supports") or [])[:2]]
                   + [(r, "#ff6575") for r in (levels_brief.get("resistances") or [])[:2]]
                   + [(r, "#ffd35d") for r in (levels_brief.get("current_zones") or [])[:1]])
    if getattr(cfg, "STAGE28E_ADJACENT_ZONES_DISPLAY_ONLY", True):
        groups = [g for g in (levels_brief.get("visual_zone_groups") or [])
                  if isinstance(g, dict) and g.get("display_only") and len(g.get("members") or []) >= 2]
        if groups:
            combined_members = {member for g in groups for member in g["members"]}
            level_specs = [(r, c) for r, c in level_specs
                           if r.get("label") not in combined_members]
            for g in groups:
                c = ("#ffd35d" if g.get("kind") == "current" else
                     "#42e889" if g.get("kind") == "support" else "#ff6575")
                # Existing drawing logic handles this as one bounded zone.
                level_specs.append((g, c))
    occupied_tags: list[float] = []
    for row, color in level_specs:
        try:
            low, high = float(row["low"]), float(row["high"])
            if not (0 < low <= high):
                continue
        except (KeyError, ValueError, TypeError):
            continue
        y1, y2 = y_at(high), y_at(low)
        # Narrow transparent band; show boundaries as guides, avoiding solid
        # horizontal lines that falsely imply precision to one tick.
        draw.rectangle((left, y1, right, y2), fill=color + "18")
        draw.line((left, y1, right, y1), fill=color + "99", width=2)
        draw.line((left, y2, right, y2), fill=color + "99", width=2)
        price = float(row.get("price", (low + high) / 2))
        label = f"{row.get('label', 'Z')} {price:.{decimals}f}"
        if row.get("status") == "ОСЛАБЛЕНА":
            label += " !"
        tag_width = 173
        tx = right - tag_width - 8
        ytag = max(top + 4, min(bottom - 31, y_at(price) - 13))
        for prior_y in occupied_tags:
            if abs(ytag - prior_y) < 31:
                ytag = min(bottom - 31, max(top + 4, prior_y + 32))
        occupied_tags.append(ytag)
        draw.rounded_rectangle((tx, ytag, tx + tag_width, ytag + 27),
                               radius=7, fill="#161b27e8", outline=color, width=2)
        draw.text((tx + 7, ytag + 3), label, fill=color, font=small)
    # ── Stage90 layers ──
    def hdash(y, color, width_px=2, dash=14, gap=9):
        x = left
        while x < right:
            draw.line((x, y, min(right, x + dash), y), fill=color, width=width_px)
            x += dash + gap

    if qm_info:
        # QM zone from its left shoulder (or the chart edge) to the right edge.
        qcol = "#c58bff"
        start_i = 0
        for i, b in enumerate(bars):
            if str(b.dt) >= str(qm_info.get("created_dt") or ""):
                start_i = i
                break
        qx1 = x_at(start_i)
        qy1, qy2 = y_at(float(qm_info["zone_high"])), y_at(float(qm_info["zone_low"]))
        draw.rectangle((qx1, qy1, right, qy2), fill=qcol + "26", outline=qcol, width=2)
        hdash(y_at(float(qm_info["qml"])), qcol + "cc", 1, 6, 6)
        qlabel = f"QM {_ru_side(qm_info['side'])} {_fmt_level_price(symbol, float(qm_info['qml']))}"
        qw = int(draw.textlength(qlabel, font=small)) + 14
        qy = max(top + 2, qy1 - 28)
        draw.rounded_rectangle((qx1 + 4, qy, qx1 + 4 + qw, qy + 25), radius=6, fill="#161b27e8", outline=qcol, width=1)
        draw.text((qx1 + 11, qy + 2), qlabel, fill=qcol, font=small)

    for tag, value, near in atr_rows:
        acol = "#ffa94d"
        if near:
            y = y_at(value)
            hdash(y, acol + "dd", 2)
            draw.rounded_rectangle((left + 4, y - 13, left + 168, y + 13), radius=6, fill="#161b27e8", outline=acol, width=1)
            draw.text((left + 10, y - 11), f"{tag} {_fmt_level_price(symbol, value)}", fill=acol, font=small)
        else:
            # Off the visible scale: an edge note instead of squashing the candles.
            y = top + 4 if tag == "ATR↑" else bottom - 26
            draw.text((left + 8, y), f"{tag} {_fmt_level_price(symbol, value)} · за пределами графика", fill=acol, font=small)

    if getattr(cfg, "STAGE90_CHART_TREND", True):
        # H1 trend line through the two latest CONFIRMED same-kind swings that
        # agree with the H1 ZigZag direction (higher lows up / lower highs down).
        zdir_h1 = int((zz.get("zigzag_directions") or {}).get("H1", 0) or 0)
        kind = "low" if zdir_h1 > 0 else ("high" if zdir_h1 < 0 else "")
        # Full confirmed history (not only the 40 visible bars): the earlier
        # swing may sit left of the window; the line is then clipped at the edge.
        same = ([_Swing(int(p["index"]) - offset, float(p["price"]), p["kind"])
                 for p in (raw_swings or []) if p["kind"] == kind] if kind else [])
        if len(same) >= 2:
            a, b = same[-2], same[-1]
            rising = b.price > a.price
            if b.index > a.index and ((zdir_h1 > 0 and rising) or (zdir_h1 < 0 and not rising)):
                slope = (b.price - a.price) / (b.index - a.index)
                end_i = min(total - 1, len(bars) + 2)  # do not run through the forecast area
                # Own colour: green/red already mean the Echo / Pivot routes.
                tcol = "#56d6e8"
                start_i = max(0, a.index)
                p1 = (x_at(start_i), y_at(a.price + slope * (start_i - a.index)))
                p2 = (x_at(end_i), y_at(a.price + slope * (end_i - a.index)))
                draw.line((p1[0], p1[1], p2[0], p2[1]), fill=tcol + "aa", width=2)
                # Label near the start of the line (left half: no forecast drawings there).
                lx = p1[0] + 0.25 * (p2[0] - p1[0])
                ly = p1[1] + 0.25 * (p2[1] - p1[1])
                draw.text((max(left, min(right - 170, lx)),
                           max(top + 30, min(bottom - 22, ly + (12 if zdir_h1 > 0 else -32)))),
                          "линия тренда H1 " + ("↑" if zdir_h1 > 0 else "↓"), fill=tcol, font=small)

    def badge(x, text, color):
        w = int(draw.textlength(text, font=small)) + 18
        draw.rounded_rectangle((x - w, 16, x, 44), radius=8, fill="#161b27f0", outline=color, width=2)
        draw.text((x - w + 9, 19), text, fill=color, font=small)
        return x - w - 10

    def side_color(text):
        up = str(text).upper()
        if "ЛОНГ" in up or "LONG" in up or "ВВЕРХ" in up:
            return "#42e889"
        if "ШОРТ" in up or "SHORT" in up or "ВНИЗ" in up:
            return "#ff6575"
        return "#ffd35d"

    killer_info = bundle.get("killer") or {}
    bx = width - 12
    if killer_info and getattr(cfg, "STAGE90_CHART_KILLER", True):
        kl, ks = int(killer_info.get("long_n", 0)), int(killer_info.get("short_n", 0))
        bx = badge(bx, f"KILLER Л{kl} / Ш{ks}", side_color(_ru_side(killer_info.get("lead")) if killer_info.get("lead") else ""))
    if trend_info and getattr(cfg, "STAGE90_CHART_TREND", True):
        tstate = _trend_word(trend_info.get("state") or "").split(" · ")[0][:24]
        badge(bx, f"ТРЕНД {tstate}", side_color(tstate))

    base_y = 716
    if footer_lines:
        for n, text in enumerate(footer_lines):
            color = "#cbd3df"
            if text.startswith("Тренд"):
                color = side_color(text.split("·")[0])
            elif text.startswith("KILLER"):
                lead = (killer_info or {}).get("lead")
                color = side_color(_ru_side(lead)) if lead else "#cbd3df"
            elif text.startswith("ATR"):
                color = "#ffa94d"
            elif text.startswith("Quasimodo"):
                color = "#c58bff"
            draw.text((left, base_y + 30 * n), text[:112], fill=color, font=small)
        base_y += 30 * len(footer_lines)

    if not levels_brief.get("lifecycle_synced"):
        draw.text((left, base_y), "Levels: журнал состояний не сверён с последней H1", fill="#ffd35d", font=small)

    zdir=(zz.get("zigzag_directions") or {}).get("H1",0); zword="LONG" if zdir>0 else "SHORT" if zdir<0 else "RANGE"
    title = (f"{symbol} · H1" if stage90 else f"{symbol} · H1 · ЭХО + NEXT PIVOT + ADAPTIVE ZIGZAG")
    draw.text((left,24),title,fill="#f1f5fb",font=font)
    window = (str(zz_low) if zz_low == zz_high else f"{zz_low}–{zz_high}") if stage90 else f"{zz_low}–{zz_high}"
    eta = f" · до вероятного угла ≈ {window} H1" if zz_low and zz_high else ""
    subtitle = (f"Эхо + Next Pivot + ZigZag H1 {zword}{eta}" if stage90 else
                f"ZigZag H1: {zword} · белый: структура + прогноз двумя ветвями{eta}")
    draw.text((left,51),subtitle,fill="#b9c3d3",font=small)
    h1_open = str(levels_brief.get("as_of_h1") or bars[-1].dt)
    draw.text((left, 646), f"Закрытие H1: {levels.candle_close_time(h1_open, 'H1')}", fill="#aeb8c9", font=small)
    movement = str(levels_brief.get("movement") or "Цена между уровнями · направление H1 не подтверждено")
    # Dedicated footer space: don't overprint support/resistance labels or candles.
    draw.text((left, 677), movement[:104], fill="#f6d77a", font=small)
    draw.text((left,height-32),"Зоны S/R из закрытых свечей · без гарантии отскока или пробоя · не сигнал",fill="#9aa4b5",font=small)
    out=io.BytesIO(); out.name=f"echo_pivot_zigzag_{symbol.replace('/','')}.png"; image.save(out,format="PNG",optimize=True); out.seek(0); return out

def _one_level_map(symbol: str, fresh: dict | None) -> dict:
    """Stage30A-fix B1: reuse the board's level map for the same closed H1.

    The board snapshot and this block used to be recomputed at different
    moments (scanner lifecycle may change in between), so one message could
    show two different S1/R1/Z1 sets for the same pair. Display only.
    """
    fresh = fresh or {}
    if not getattr(cfg, "STAGE30A_ONE_LEVEL_MAP", True):
        return fresh
    board = (getattr(briefing, "_LEVELS_BRIEF_CACHE", {}) or {}).get(symbol) or {}
    if board and fresh and str(board.get("as_of_h1")) == str(fresh.get("as_of_h1")):
        return board
    if board and fresh:
        log.info("SESSION_LEVELS_RECOMPUTED pair=%s board_h1=%s fresh_h1=%s",
                 symbol, board.get("as_of_h1"), fresh.get("as_of_h1"))
    return fresh


def pending_report_bundles(
    market: dict, events: list[newsmod.NewsEvent], state: dict,
    *, force_symbols: set[str] | None = None, revision_id: str = "",
) -> list[dict]:
    """Seven session cards, or newly timestamped revision cards for changed pairs.

    Revisions use unique H1 keys and never erase the original session delivery.
    """
    session_id = briefing.briefing_id()
    delivered = state.setdefault("session_projection_delivered", {})
    current_name, next_name, hours = _session_context()
    try:
        # Match the main briefing's verified seven-pair UTC H1 cutoff.
        # This informational copy never alters the caller's trading market.
        check = briefing.briefing_strength_verified.calculate(market)
        if check.ok and check.last_closed_at is not None:
            import live_briefing
            market = live_briefing.anchored_market(market, check.last_closed_at)
            h1_closed_label = check.last_closed_at.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
        else:
            h1_closed_label = ""
            log.warning("SESSION_PROJECTION_H1_NOT_VERIFIED reason=%s", getattr(check, "reason", "unknown"))
    except Exception:
        h1_closed_label = ""
        log.exception("SESSION_PROJECTION_H1_ANCHOR_FAILED")
    try:
        h1_market = {symbol: (market.get(symbol) or {}).get("H1") or [] for symbol in cfg.PAIRS}
        strength = currency_strength(h1_market, 8)
    except Exception:
        log.exception("ECHO_STRENGTH_CONTEXT_FAILED; continuing without strength")
        strength = {}
    try:
        cached = getattr(briefing, "_DXY_CACHE", {}) or {}
        dxy_bias = int(briefing.effective_dxy_bias(cached.get("view")) or 0)
    except Exception:
        usd = float((strength or {}).get("USD") or 0)
        gap = float(getattr(cfg, "ECHO_STRENGTH_MIN_GAP", 0.04))
        dxy_bias = 1 if usd >= gap else (-1 if usd <= -gap else 0)
    session_sides = {}
    session_levels: dict[str, dict] = {}
    session_briefs: dict[str, object] = {}
    try:
        briefs = briefing.build_pair_briefs(market, strength or {}, events, datetime.now(timezone.utc))
        for brief in briefs:
            session_briefs[brief.symbol] = brief
            side = brief.side or briefing.technical_pair_side(brief)
            if side:
                session_sides[brief.symbol] = side
            if getattr(cfg, "STAGE30A_ONE_LEVEL_MAP", True):
                session_levels[brief.symbol] = brief.levels_brief or {}
    except Exception:
        log.exception("SESSION_THESIS_CONTEXT_FAILED; Echo/Pivot без сверки с брифингом")

    bundles = []
    for symbol in cfg.PAIRS:
        if force_symbols is not None and symbol not in force_symbols:
            continue
        key = (f"{session_id}|revision:{revision_id}|echo_pivot|{symbol}"
               if revision_id else f"{session_id}|echo_pivot|{symbol}")
        legacy_echo = f"{session_id}|echo|{symbol}"
        legacy_pivot = f"{session_id}|pivot|{symbol}"
        if delivered.get(key) or (not revision_id and delivered.get(legacy_echo) and delivered.get(legacy_pivot)):
            continue
        by_tf = market.get(symbol) or {}
        thesis = session_sides.get(symbol)
        try:
            echo = (_echo_report(symbol, by_tf, events, hours, current_name, next_name, strength, dxy_bias, thesis)
                    if getattr(cfg, "ECHO_ENABLED", True) else None)
            pivot = (_pivot_report(symbol, by_tf, events, hours, current_name, next_name, strength, dxy_bias, thesis)
                     if getattr(cfg, "NEXT_PIVOT_ENABLED", True) else None)
            if not echo and not pivot:
                continue
            zz = zigzag_scanner.analyze_symbol(symbol, by_tf)
            character = pair_character_matrix.attach_interaction(pair_character_matrix.analyze(symbol, by_tf, strength), by_tf=by_tf)
            try:
                levels_brief = _one_level_map(symbol, session_levels.get(symbol) or
                                              levels.briefing_levels_snapshot(symbol, by_tf, max_each=2))
            except Exception:
                log.exception("SESSION_LEVELS_BRIEF_FAILED symbol=%s", symbol)
                levels_brief = {}
            bundle = {"key": key, "symbol": symbol, "echo": echo, "pivot": pivot, "zigzag": zz,
                      "pair_character": character, "levels_brief": levels_brief,
                      "h1_closed_at": h1_closed_label,
                      "period": f"{current_name} → {next_name} · около {hours} ч"}
            pb_states = state.setdefault("session_pullback_consensus", {})
            previous_pb = pb_states.get(symbol) or {}
            pullback = session_pullback_consensus.analyze(symbol, bundle, by_tf, previous_pb)
            bundle["pullback_consensus"] = pullback
            pb_states[symbol] = {"stage": pullback.get("stage"), "continuation": pullback.get("continuation")}
            if len(pb_states) > 20:
                state["session_pullback_consensus"] = {k: pb_states[k] for k in list(pb_states)[-20:]}
            _attach_stage90_layers(bundle, state, symbol, by_tf, session_id, session_briefs.get(symbol))
            bundle["echo_mtf"] = echo_mtf_rows(symbol, by_tf)
            bundle["caption"] = combined_pair_caption(bundle)
            bundle["image"] = render_session_image(bundle, by_tf)
            bundles.append(bundle)
        except Exception:
            log.exception("SESSION_BUNDLE_BUILD_FAILED symbol=%s session=%s", symbol, session_id)
    return bundles


def echo_mtf_rows(symbol: str, by_tf: dict) -> dict:
    """Stage111: Эхо на D1 и H4 для картинки и одной строки подписи (без влияния на сигналы)."""
    if not getattr(cfg, "STAGE111_ECHO_MTF", True):
        return {}
    import echo_projection
    rows = {}
    for tf in ("D1", "H4"):
        try:
            row = echo_projection.analyze_tf(symbol, by_tf, tf)
        except Exception:
            log.exception("STAGE111_ECHO_TF_FAILED symbol=%s tf=%s", symbol, tf)
            row = None
        if row:
            rows[tf] = row
    return rows


def render_session_image(bundle: dict, by_tf: dict) -> io.BytesIO:
    """Stage111: белая крупная картинка; при любой ошибке — прежняя тёмная."""
    if getattr(cfg, "STAGE111_WHITE_SESSION_CHART", True):
        try:
            import session_chart_white
            return session_chart_white.render(bundle, by_tf)
        except Exception:
            log.exception("STAGE111_WHITE_CHART_FAILED symbol=%s; fallback to dark chart", bundle.get("symbol"))
    return render_unified_scenario_chart(bundle, by_tf)


def _attach_stage90_layers(bundle: dict, state: dict, symbol: str, by_tf: dict,
                           session_id: str, brief) -> None:
    """ATR / QM / trend / KILLER for one card. A failure only drops that layer."""
    try:
        bundle["atr_levels"] = atr_day_levels(symbol, by_tf)
    except Exception:
        log.exception("STAGE90_ATR_LAYER_FAILED symbol=%s", symbol)
        bundle["atr_levels"] = {}
    bundle["quasimodo"] = active_quasimodo(symbol, by_tf)
    trend = _trend_snapshot(brief) if getattr(cfg, "STAGE90_CHART_TREND", True) else {}
    killer = {}
    if getattr(cfg, "STAGE90_CHART_KILLER", True):
        try:
            import killer_engine
            killer = killer_engine.family_tally(symbol)
        except Exception:
            log.exception("STAGE90_KILLER_LAYER_FAILED symbol=%s", symbol)
    previous = {}
    if trend or killer:
        try:
            previous = session_history(state, symbol, session_id, trend, killer)
        except Exception:
            log.exception("STAGE90_SESSION_HISTORY_FAILED symbol=%s", symbol)
    bundle["trend"] = trend
    bundle["killer"] = killer
    bundle["previous_session"] = previous
    bundle["trend_text"] = trend_line_text(trend, previous)
    bundle["killer_text"] = killer_line_text(killer, previous)


def mark_delivered(state: dict, key: str) -> None:
    delivered = state.setdefault("session_projection_delivered", {})
    delivered[key] = datetime.now(timezone.utc).timestamp()
    if len(delivered) > 100:
        state["session_projection_delivered"] = dict(list(delivered.items())[-70:])
