"""
Пороги и настройки. Если логика будет врать — крутим ТОЛЬКО здесь.
Тариф: Twelve Data, 337 кредитов/мин.
"""
import os

PAIRS = [
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "USD/CHF",
    "AUD/USD",
    "NZD/USD",
    "USD/CAD",
]

CURRENCIES = ["USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD"]

# Старший → младший. Сигнал идёт сверху вниз.
TIMEFRAMES = [
    {"key": "W1", "api": "1week", "label": "Неделя", "candles": 100, "ttl_min": 30},
    {"key": "D1", "api": "1day", "label": "День", "candles": 200, "ttl_min": 15},
    {"key": "H4", "api": "4h", "label": "4 часа", "candles": 250, "ttl_min": 5},
    {"key": "H1", "api": "1h", "label": "Час", "candles": 250, "ttl_min": 1},
    {"key": "M15", "api": "15min", "label": "15 минут", "candles": 250, "ttl_min": 1},
    {"key": "M5", "api": "5min", "label": "5 минут", "candles": 250, "ttl_min": 1},
]

# Currency strength is independent context, not a standalone entry veto.
# Restore the original legacy strength gates with False for controlled A/B replay.
# This does NOT relax structural/H1-close/anti-late/news safety checks.
CURRENCY_STRENGTH_ADVISORY_ONLY = True
# Сила = движение за STRENGTH_LOOKBACK закрытых H1 (не по одному шумному бару).
STRENGTH_LOOKBACK = 4
# Формула силы валют для торговых модулей. "usd_star": разница баллов двух
# валют = доходность их пары (точное решение для 7 USD-мажоров).
# "legacy": прежняя формула (USD = среднее 7 пар) — для отката одной строкой.
STRENGTH_METHOD = "usd_star"
STRENGTH_RANK_JUMP = 2
# Автосообщение — только когда закрылась новая H1, не чаще раза за эту свечу.
# Navigator: H1 basket-strength dynamics are contextual, never a standalone veto.
NAVIGATOR_STRENGTH_DYNAMICS_SAMPLES = 4
NAVIGATOR_STRENGTH_DYNAMICS_NOISE = 0.015
NAVIGATOR_STRENGTH_CROSS_CONFIRM = 0.025
# Порог силы пары для decide_signal / старого маршрута /now.
# Финальный вход Master Direction использует MASTER_STRENGTH_MIN_GAP (ниже).
PAIR_STRENGTH_MIN = 0.20
# Лидер брифинга не выбирается при практически равной силе валют.
BRIEFING_LEADER_MIN_STRENGTH_GAP = 0.05

SCAN_EVERY_MINUTES = 1
# One source-level gate before Master and before any Telegram trade.
# A fresh CLOSED H1 is required for every new entry; LTF events are queued
# until the next H1 (not sent on their M5/M15 candle).
UNIFIED_H1_RELEASE_WINDOW_MINUTES = 16
UNIFIED_OUTBOX_TTL_SECONDS = 900
UNIFIED_SIGNAL_JOURNAL_ENABLED = True
# Latency policy: scan every minute so a freshly CLOSED M5/M15 candle is processed
# promptly; this is still well below the configured paid-plan request budget.
# Полный скан торгует только при синхронной корзине 7 мажоров на рабочих ТФ.
MARKET_REQUIRE_COMPLETE = True
MARKET_REQUIRED_TFS = ("H1", "M15", "M5", "H4")
MARKET_MIN_CLOSED_H1 = 26
# One shared closed-bar integrity rule for the scanner and session updates.
# A TF can lag by its normal duration; all seven pairs still need the same
# closed timestamp. Never apply a D1/W1 freshness gate to intraday sessions.
MARKET_DATA_COHERENCE_ENABLED = True
MARKET_MAX_CLOSED_TF_AGE_MINUTES = {
    "M5": 20, "M15": 45, "H1": 90, "H4": 300,
}
# Operational recovery only: when Twelve Data returns a partial multi-symbol
# payload, retry only the missing symbols instead of accepting an incomplete
# basket and silencing the whole scan.
MARKET_RETRY_MISSING_SYMBOLS = True
# Live view drops O=H=L=C bars opening Friday 21:00 – Sunday 22:00 UTC.
# They have no price information but shrink ATR(14) on Monday morning several
# times. Raw vendor rows are still kept in the cache and the OHLC archive.
# False = previous behaviour (every vendor bar enters the indicators).
LIVE_DROP_FLAT_WEEKEND_BARS = True
# Stage 17 (by real /ohlc_timebase data 24.11.2026): Twelve Data quotes Forex
# through the weekend WITH price movement (80/249 H1, 58/200 D1 Sat/Sun).
# Live view drops intraday bars ENTIRELY inside Fri 22:00 - Sun 21:00 UTC and
# D1 labelled Saturday/Sunday; W1 unchanged; raw rows stay in cache/archive.
# Closed-market minutes no longer age the last Friday bar (no weekend
# "stale data" alerts). False = previous behaviour.
LIVE_DROP_WEEKEND_BARS = True
# Upper bound on how long a *previously fetched* series may be reused after an
# API failure. Values are minutes since fetch, NOT the timestamp of its last bar.
# Strictness is highest on H1/M15/M5, which control intraday entries.
MARKET_CACHE_FALLBACK_MAX_AGE_MINUTES = {
    "M5": 20, "M15": 45, "H1": 90,
    "H4": 300, "D1": 2880, "W1": 14400,
}
# A persistent market-data outage must never look like a dead Telegram bot.
# Send one compact technical notice on transition and then at most once per
# this many minutes while the outage remains unresolved.
SYSTEM_HEALTH_ALERTS_ENABLED = True
SYSTEM_HEALTH_ALERT_REPEAT_MINUTES = 180
# Если доля сканеров с исключением выше порога — торговые карточки в этот тик не шлём.
SCAN_FAIL_ABORT_RATIO = 0.35
# Автоматические сканы и уведомления: только понедельник–пятница.
# Номера дней Python: понедельник=0, воскресенье=6.
AUTOMATIC_WEEKDAYS_ONLY = True
AUTOMATIC_ACTIVE_WEEKDAYS = (0, 1, 2, 3, 4)
# 337 кредитов/мин. Полный скан = 6 batch ≈ 42 кредита. Запас большой.
REQUEST_PAUSE_SEC = 0.08

ZIGZAG_PCT = {
    "W1": 1.20,
    "D1": 0.70,
    "H4": 0.35,
    "H1": 0.18,
    "M15": 0.12,
    "M5": 0.08,
}
ZIGZAG_MIN_BARS = 3
# Legacy 0.65 quiet-market fallback repainted history when the 1.0 chain
# reached 4 swings (stage 23). Off: a quiet window keeps fewer swings.
ZIGZAG_QUIET_FALLBACK_ENABLED = False
# Ансамбль ZigZag: быстрый / базовый / медленный масштабы. Итоговое
# направление разрешается только при согласии минимум 2 из 3.
ZIGZAG_ENSEMBLE_FACTORS = (0.72, 1.00, 1.45)
# Адаптивный ZigZag: процентный порог дополняется текущей волатильностью ATR.
ZIGZAG_ADAPTIVE_PCT_FACTOR = 0.55
ZIGZAG_MIN_MOVE_ATR = 0.55
ZIGZAG_EARLY_M15_BARS = 3
ZIGZAG_EARLY_M5_CONFIRM_BARS = 3
ZIGZAG_EARLY_MIN_BODY_ATR = 0.45
ZIGZAG_EARLY_MIN_STRENGTH_GAP = 0.05
# M15/M5 are confirmation-only under the closed-H1 policy.  Keep the old
# early-LTF engine available for research, but never let it emit a standalone
# ZigZag event in production unless explicitly re-enabled.
ZIGZAG_EARLY_LTF_EVENTS_ENABLED = False
# Confirmed opposite H4 structure is a protective veto on NEW entries.
# Unconfirmed / mixed H4 (0) remains neutral.
SIGNAL_BLOCK_OPPOSITE_H4_ZIGZAG = True
DXY_IMPULSE_MIN_CHANGE_PCT = 0.05
DXY_IMPULSE_MIN_ADX = 25

ADX_PERIOD = 14
ADX_TREND = 22
EMA_FAST = 21
EMA_SLOW = 50

FVG_NEAR_ATR = 1.2
ATR_PERIOD = 14
# Flat phase: |EMA21-EMA50| < k*ATR14 of the same TF (scale-invariant across
# W1..M5). 0 = legacy fixed 0.08 % of price.
PHASE_FLAT_ATR_MULT = 0.8

# HTF IRL (Internal Range Liquidity): внутренний контекст Master Direction.
# Не создаёт отдельные сигналы и не дублирует Imbalance/FVG.
HTF_IRL_ENABLED = True
HTF_IRL_TIMEFRAMES = ("H4", "D1")
HTF_IRL_FVG_LOOKBACK = 80
HTF_IRL_MIN_RANGE_ATR = 1.5
HTF_IRL_NEAR_ATR = 1.25

# IMD (Intermarket Divergence): внутренний межрыночный контроль.
# Сравнивает закрытые H1/H4 семи USD-major; самостоятельных уведомлений нет.
IMD_ENABLED = True
IMD_H1_LOOKBACK = 3
IMD_H4_LOOKBACK = 2
IMD_MIN_PEERS = 2
IMD_MAJORITY_MARGIN = 1
IMD_MIN_MOVE_PCT = 0.025
IMD_MIN_MOVE_ATR = 0.20
IMD_ALIGN_BONUS = 4
IMD_CONFLICT_PENALTY = 4

# IDM (Inducement): один внутренний SMC-фильтр качества входа.
# Рабочий детектор — idm.py (H1/H4 swing). inducement.py только алиас.
IDM_ENABLED = True
IDM_NEAR_ATR = 1.25
IDM_SWEEP_BONUS = 4
IDM_UNSWEPT_PENALTY = 3

HTF_KEYS = ["W1", "D1", "H4"]
HTF_MIN_AGREE = 2

LTF_KEYS = ["H1", "M15", "M5"]
LTF_MIN_AGREE = 2

# Independent setups must not be suppressed for six hours just because pair/side match.
# Delivery cooldown is scoped by source family; durable event IDs still block exact duplicates.
SIGNAL_SETUP_COOLDOWN_HOURS = 1.5
# Единый бюджет для всех торговых модулей после одной закрытой H1.
# Часовой брифинг и новостные сообщения в этот лимит не входят.
# Верхний предел НОВЫХ торговых карточек модулей за одну закрытую H1
# (не обещание «будет ровно N»). 0 = без лимита (опасно: флуд).
# Обязательные AMD / пробой уровня в этот бюджет не входят.
# После склейки одной идеи на пару общий числовой потолок отключён: каждый уникальный прошедший сигнал может быть доставлен.
MAX_MODULE_ALERTS_PER_H1 = 0
SIGNAL_JOURNAL_ENABLED = True
# Journal keeps its own final daily/weekly summaries in addition to the
# OBSERVE_ONLY Daily Calibration report. The two reports answer different
# questions: outcome journal vs decision/replay calibration.
SIGNAL_JOURNAL_REPORTS_ENABLED = True
# Passive calibration dataset; never sends Telegram messages or changes scanner decisions.
DECISION_JOURNAL_ENABLED = True
# Passive replay/calibration: observe outcomes only; never changes live verdicts.
REPLAY_CALIBRATION_ENABLED = True
REPLAY_JOURNAL_SCAN_LIMIT = 4000
# Passive robustness audit over Decision Replay. OBSERVE_ONLY: no veto/rerank/threshold changes.
ROBUSTNESS_AUDIT_ENABLED = True
ROBUSTNESS_REPLAY_LIMIT = 12000
ROBUSTNESS_MONTE_CARLO_ITERATIONS = 1000
# One compact end-of-trading-day calibration report; reporting only.
DAILY_CALIBRATION_REPORT_ENABLED = True
DAILY_CALIBRATION_REPORT_HM = (22, 35)
JOURNAL_TARGET_ATR = 1.0
JOURNAL_INVALIDATION_ATR = 0.75
# Время Europe/Amsterdam; скан отправит отчёт в ближайший 5-минутный запуск.
# Один окончательный отчёт утром за предыдущий торговый день (Europe/Amsterdam).
JOURNAL_DAILY_REPORT_HM = (9, 10)
JOURNAL_WEEKLY_REPORT_HM = (22, 30)
MASTER_DIRECTION_ENABLED = True
MASTER_STRENGTH_MIN_GAP = 0.05
MASTER_MIN_QUALITY = 78
MASTER_REQUIRE_MODULE_TRIGGER = True
MASTER_MAX_SIGNALS_PER_H1 = 0
# Направленная торговая карточка в чат только после прохождения Master.
MASTER_REQUIRE_FOR_DELIVERY = True
# Локальная реакция (PDH/PDL sweep, Chain Entry, одиночный свечной паттерн)
# остаётся наблюдаемым фактом, но не становится торговым LONG/SHORT, пока H1
# не совпал с событием и хотя бы один родительский слой H4/D1/H4-ZigZag не
# поддерживает его. Это live-gate именно для публикации, а не для детекторов.
MASTER_LOCAL_REACTION_HTF_GATE_ENABLED = True
# Echo — сессионная информационная проекция. В Master Direction не вмешивается.
ECHO_ENABLED = True
ECHO_HORIZONS_H1 = (1, 2, 4, 8)
ECHO_MIN_ANALOGS = 30
ECHO_MAX_ANALOGS = 50
ECHO_MAX_DISTANCE = 2.6
# Echo Ensemble V4: normalized Top-K analogues are ranked by local shape and
# market-regime compatibility. These thresholds affect Echo navigation only.
ECHO_MAX_REGIME_DISTANCE = 0.95
ECHO_REGIME_DISTANCE_WEIGHT = 0.85
ECHO_SHAPE_CORRELATION_WEIGHT = 0.70
ECHO_MIN_CONFIDENCE = 0.62
# Флаг сохранён для совместимости; торговый veto через Echo сейчас выключен.
# Самостоятельный Echo: отдельная карточка с графиком, вне торгового лимита.
ECHO_ALERT_MIN_CONFIDENCE = 0.72
ECHO_CHART_CANDLES = 40
ECHO_CONTEXT_MIN_SCORE = 0.68
ECHO_STRENGTH_MIN_GAP = 0.04
# Сессионные Эхо + Next Pivot: один парный media-group (2 изображения) на каждую из семи пар.
# Они не входят в лимит обычных торговых уведомлений.
SESSION_PROJECTIONS_ENABLED = True
# Если Railway пропустил открытие сессии, недоставленные карточки догоняются
# при ближайшем сканировании в пределах той же сессии.
SESSION_PROJECTIONS_CATCH_UP = True
SESSION_PROJECTIONS_OPEN_WINDOW_MIN = 20
# Почасовые одиночные карточки отключены, чтобы не дублировать сессионные.
# Next Pivot Projection — информационная зона возможного следующего экстремума.
NEXT_PIVOT_ENABLED = True
NEXT_PIVOT_MIN_SAMPLES = 8
NEXT_PIVOT_MIN_PROBABILITY = 65
NEXT_PIVOT_MIN_ZONE_ATR = 0.25
NEXT_PIVOT_NEAR_ATR = 0.55
NEXT_PIVOT_ZONE_TOUCH_ATR = 0.35
NEXT_PIVOT_ZONE_RECENCY_BARS = 96
# Классические D1/W1 Pivot Points — только read-only контекст Next Pivot.
# Они не выбирают направление, не меняют вероятность и не владеют TR/отменой.
NEXT_PIVOT_CLASSIC_LEVELS_ENABLED = True
# Ранний локальный сценарий: только завершённый AMD, подтверждённые M15/M5
# и ещё не более 45% уже пройденного структурного маршрута.
LOCAL_AMD_EARLY_ENABLED = True
LOCAL_AMD_MIN_STRENGTH_GAP = 0.08
# Новая карточка Навигатора допустима только в ранней части всего маршрута
# от anchor до последней доступной структурной цели TR3.
SIGNAL_INITIAL_MAX_PROGRESS_PCT = 35
# Levels breakout is a time-sensitive market fact: never let the hourly module
# budget hide it. Navigator still rejects a late NEW entry after TR1 progress.
LEVEL_BREAKOUT_MANDATORY_DELIVERY = True
LEVEL_NEWS_CONTEXT_ENABLED = True
LEVEL_NEWS_HIGH_WINDOW_MINUTES = 60
LEVEL_NEWS_MEDIUM_WINDOW_MINUTES = 30
# Не присылать предположительные предупреждения о близости к цели:
# только фактическое достижение TR1/TR2/TR3 или подтверждённая отмена.
SIGNAL_NEAR_TARGET_ALERTS = False
# Откат внутри уже присланного сигнала: предупреждение, не новый вход.
SIGNAL_PULLBACK_ALERTS = True
SIGNAL_PULLBACK_MIN_RETRACE_PCT = 8
SIGNAL_PULLBACK_DEEP_PCT = 35
SIGNAL_PULLBACK_DONE_RECOVER_PCT = 3
MASTER_NEWS_BLOCK_BEFORE_MINUTES = 60
MASTER_NEWS_BLOCK_AFTER_MINUTES = 30

LOCAL_TZ_NAME = "Europe/Amsterdam"
SESSIONS = [
    {"key": "ASIA", "name": "АЗИАТСКАЯ СЕССИЯ", "start_hm": "00:00"},
    {"key": "EUROPE", "name": "ЕВРОПЕЙСКАЯ СЕССИЯ", "start_hm": "09:00"},
    {"key": "AMERICA", "name": "АМЕРИКАНСКАЯ СЕССИЯ", "start_hm": "15:00"},
]
# Публичный /indices Twelve Data не содержит DXY; time_series на тарифе часто отдаёт DXY.
# Рабочий тикер можно задать в ENV, не меняя код.
DXY_SYMBOL = (os.getenv("DXY_SYMBOL") or "DXY").strip() or "DXY"
USDSEK_SYMBOL = "USD/SEK"
DXY_SEK_MAX_LAG_HOURS = int(os.getenv("DXY_SEK_MAX_LAG_HOURS") or "2")
DXY_MIN_PRICE = 50.0
DXY_MAX_PRICE = 200.0
BRIEFING_ENABLED = True
# Живой брифинг: только подтверждённые изменения на новой закрытой H1.
# Не создаёт входы, не сокращает новостной защитный интервал.
LIVE_BRIEFING_ENABLED = True
# При значимом пересмотре вслед за компактным отчётом идут семь свежих карточек.
LIVE_BRIEFING_SEND_FULL = True
# Обновлять объединённую картинку Echo + Next Pivot + ZigZag для изменённых пар.
LIVE_BRIEFING_SEND_PROJECTIONS = True
# Дедупликация H1 + ограничение частоты некритических пересмотров.
LIVE_BRIEFING_MIN_REPORT_INTERVAL_MINUTES = 60
# Часовой брифинг выключен: одна простыня на открытие Азии / Европы / Америки.
BRIEFING_SESSION_ONLY = True
BRIEFING_SESSION_CATCH_UP = True
# Small pause only between briefing messages; does not slow market scanning.
BRIEFING_SEND_PAUSE_SEC = 0.6
NEWS_WARN_MINUTES = 60
NEWS_CACHE_MAX_AGE_HOURS = 168
# Forex Factory updates the weekly file about hourly and rate-limits
# more than ~2 downloads / 5 minutes / IP. Scan+briefing used to hit it
# every minute and then saw HTML 429 as "calendar does not exist".
NEWS_FETCH_MIN_MINUTES = 45
# Live calendar pre-release/actual provenance, observational only. No new API costs.
MACRO_EVENT_JOURNAL_ENABLED = True
# Только реализованные результаты OHLC H1 × макроновости, НЕ торговый фильтр.
# Требует STATE_DIR и OHLC_JOURNAL_ENABLED=1 (включённый OHLC-архив).
MACRO_PRICE_REACTION_ENABLED = True
# CPI — отдельный строгий фундаментальный слой.
# Сюрприз измеряется в процентных пунктах (например 3.2 vs 3.1 = +0.1 п.п.).
CPI_MIN_SURPRISE_PP = 0.05
CPI_BLOCK_BEFORE_MINUTES = 60
CPI_BLOCK_AFTER_MINUTES = 30
BRIEFING_OPEN_WINDOW_MIN = 15
LEVELS_ENABLED = True
LEVEL_NOTIFY_NEW = False
# Не объединять далёкие уровни в одну чрезмерно широкую торговую зону.
LEVEL_MAX_ZONE_H1_ATR = 3.0
LEVEL_MAX_ZONE_PIPS = 45
LEVEL_EVENT_COOLDOWN_MINUTES = 55
LEVEL_EXACT_EVENT_HISTORY = 1500
LEVEL_MIN_EVENT_QUALITY = 74
LEVEL_MIN_EVENT_CONFIDENCE = 70
LEVEL_CHART_IMAGES_ENABLED = True
LEVEL_CHART_LOOKBACK = 72
# Отбой отправляется только после следующей H1 и при поддержке силы валют.
LEVEL_BOUNCE_REQUIRE_FOLLOW_THROUGH = True
LEVEL_BOUNCE_MIN_STRENGTH_GAP = 0.05
LEVEL_FALSE_BREAK_MIN_STRENGTH_GAP = 0.05
# Связывать противоположные подтверждённые реакции одной пары внутри дня.
LEVEL_DIRECTION_MEMORY_HOURS = 12
# Levels remain context-first: touch alone is never a LONG/SHORT fact.
LEVEL_TOUCH_COOLDOWN_BARS = 3  # consecutive H1 candles inside one visit count as one test
ZIGZAG_SCANNER_ENABLED = True
# Подтверждённая H1 swing-структура и A-B-C — диагностический слой поверх
# существующего ZigZag. Не имеет права менять сторону/сигнал/цели.
ZIGZAG_CORRECTION_STRUCTURE_ENABLED = True
# Волны Эллиотта: read-only счёт импульса 1–5 и A–B–C по подтверждённому ZigZag.
# Ни Master, ни Killer, ни Telegram-отправка сигналов не используют его как gate.
ELLIOTT_WAVES_OBSERVE_ONLY_ENABLED = True
ZIGZAG_CHART_IMAGES_ENABLED = True
PATTERNS_ENABLED = True
# Impulse Displacement: shared confirmation layer (not FVG and not Disbalance/BOS).
DISPLACEMENT_ENABLED = True
DISPLACEMENT_MIN_BODY_ATR = 1.00
DISPLACEMENT_MIN_BODY_RATIO = 0.65
DISPLACEMENT_MIN_CLOSE_EFFICIENCY = 0.78
DISPLACEMENT_MIN_RANGE_ATR = 1.15
DISPLACEMENT_MIN_SCORE = 72

DISBALANCE_ENABLED = True
DISBALANCE_CHART_IMAGES_ENABLED = True
DISBALANCE_MIN_BODY_ATR = 1.25
DISBALANCE_MIN_BODY_RATIO = 0.62
DISBALANCE_BOS_LOOKBACK = 12
DISBALANCE_MIN_STRENGTH_GAP = 0.06
DISBALANCE_MIN_QUALITY = 76
IMBALANCE_ENABLED = True
IMBALANCE_CHART_IMAGES_ENABLED = True
IMBALANCE_MIN_GAP_ATR = 0.08
IMBALANCE_MIN_STRENGTH_GAP = 0.05
IMBALANCE_MIN_QUALITY = 74
# FVG должен быть создан реальным displacement, а не случайным микрогэпом.
IMBALANCE_MIN_IMPULSE_ATR = 0.80
IMBALANCE_MIN_BODY_RATIO = 0.60
# Structural FVG: повышенный вес только если FVG рождается после реальной смены структуры + displacement.
# Это НЕ отдельное семейство/голос и не делает обычный FVG недействительным.
IMBALANCE_STRUCTURAL_SWING_BARS = 4
IMBALANCE_STRUCTURAL_CLOSE_BUFFER_ATR = 0.05
IMBALANCE_STRUCTURAL_FVG_BONUS = 7
# Ретест считается подтверждённым только после заметного входа в FVG и свечи-отказа.
# Consolidation Zone — отдельный событийный детектор. Зону ведёт молча;
# наружу отправляет только подтверждённый LONG/SHORT выход, чтобы не спамить.
CONSOLIDATION_ZONE_ENABLED = True
CONSOLIDATION_CHART_IMAGES_ENABLED = True
CONSOLIDATION_RANGE_BARS = 14
CONSOLIDATION_MIN_WIDTH_ATR = 0.65
CONSOLIDATION_MAX_WIDTH_ATR = 3.20
CONSOLIDATION_MAX_EFFICIENCY = 0.28
CONSOLIDATION_MIN_EDGE_TOUCHES = 2
CONSOLIDATION_MIN_CONTAINMENT = 0.72
CONSOLIDATION_MIN_QUALITY = 76
CONSOLIDATION_BREAK_BUFFER_ATR = 0.08
CONSOLIDATION_BREAK_MIN_BODY_ATR = 0.35
CONSOLIDATION_MIN_STRENGTH_GAP = 0.05
CONSOLIDATION_CHART_LOOKBACK = 100
CONSOLIDATION_LIQUIDITY_EDGE_TOL_ATR = 0.12
CONSOLIDATION_LIQUIDITY_LOOKBACK_M15 = 24
CONSOLIDATION_LIQUIDITY_LIFECYCLE_BONUS = 3
CONSOLIDATION_MAX_COMPRESSION_RATIO = 0.92
CONSOLIDATION_BREAK_MIN_BODY_RATIO = 0.60
CONSOLIDATION_BREAK_MIN_EXPANSION_RATIO = 1.15
CONSOLIDATION_H1_BREAK_BUFFER_ATR = 0.04
CONSOLIDATION_MAX_COMPRESSION_PERCENTILE = 35.0
CONSOLIDATION_COMPRESSION_PERCENTILE_LOOKBACK = 100
CONSOLIDATION_MIN_BOUNDARY_SCORE = 55.0
CONSOLIDATION_MAX_AGE_M15_BARS = 96
CONSOLIDATION_FAILED_RECLAIM_MAX_BARS = 2

# AMD FAMILY — два связанных, но семантически разных движка.
# 1) Accumulation/Distribution: старший фазовый контекст D1/H4/H1.
# 2) Power of Three: H1 sequence range -> sweep/reclaim -> structure -> expansion.
# Общие параметры FAMILY_* задают единые требования к границам/подтверждению,
# не смешивая Wyckoff-подобную distribution-фазу с ICT distribution-expansion.
ACCUMULATION_DISTRIBUTION_ENABLED = True
AMD_POWER_OF_THREE_ENABLED = True
AMD_FAMILY_MIN_EDGE_TOUCHES = 2
AMD_FAMILY_BREAK_BUFFER_ATR = 0.08
AMD_FAMILY_MIN_STRENGTH_GAP = 0.06
AMD_FAMILY_PO3_PRIORITY = True

AMD_RANGE_BARS = 20
AMD_MAX_MANIPULATION_AGE_BARS = 6
AMD_MAX_RANGE_ATR = 5.5
AMD_MAX_RANGE_EFFICIENCY = 0.35
AMD_MIN_EDGE_TOUCHES = AMD_FAMILY_MIN_EDGE_TOUCHES
AMD_MIN_SWEEP_ATR = 0.08
AMD_MAX_SWEEP_ATR = 1.50
AMD_MIN_RECLAIM_DEPTH = 0.08
AMD_BREAK_BUFFER_ATR = AMD_FAMILY_BREAK_BUFFER_ATR
AMD_BREAK_BODY_ATR = 0.50
AMD_MIN_DISPLACEMENT_BODY_RATIO = 0.60
AMD_MIN_STRENGTH_GAP = AMD_FAMILY_MIN_STRENGTH_GAP
AMD_MAX_ENTRY_AGE_H1 = 2
AMD_MAX_ENTRY_EXTENSION_ATR = 1.20
AMD_CHART_IMAGES_ENABLED = True
AMD_CHART_LOOKBACK = 48
MOVEMENT_PROGRESS_MIN_STRENGTH_GAP = 0.03
MOVEMENT_PULLBACK_MAX_OPPOSITE_STRENGTH = 0.03
MOVEMENT_PROGRESS_MIN_TARGET_ATR = 0.8
MOVEMENT_PROGRESS_MIN_REPORT_PCT = 15
MOVEMENT_PROGRESS_MIN_CHANGE_PCT = 8
# Внутренний кандидат живёт только 1.5 часа: этого достаточно для согласования
# закрытых M15/H1, но старый сценарий уже не участвует в свежей агрегации.
# Это НЕ задержка исходной карточки и не разрешение позднего входа.
SIGNAL_CANDIDATE_TTL_HOURS = 1.5
# Одно предупреждение перед структурной целью; промежуточные проценты не спамят.
SIGNAL_NEAR_TARGET_PCT = 85
# Экстремумы H4/D1 ближе этого расстояния объединяются в одну цель TR.
MOVEMENT_TARGET_MERGE_ATR = 0.15
# TR1 closer than this H1 ATR fraction is part of the entry/reaction zone, not a milestone.
NAVIGATOR_MIN_TR1_ATR = 0.60
NAVIGATOR_TARGET_MIN_GAP_ATR = 0.35
# Повторный модуль может присоединиться к уже активному маршруту только если
# его фактическая цена события геометрически совместима с этим маршрутом.
NAVIGATOR_ROUTE_MERGE_SPAN_MULTIPLIER = 1.50
# Fresh-entry quality: a correct direction is not automatically a good new entry.
SIGNAL_MIN_FINAL_TR1_ATR = 0.60
SIGNAL_MIN_FINAL_ROUTE_ATR = 1.35
SIGNAL_MAX_TREND_MATURITY_ATR = 3.20
SIGNAL_MAX_SOURCE_DISPLACEMENT_ATR = 1.80
LIQUIDITY_SWEEP_ENABLED = True
LIQUIDITY_MIN_SWEEP_ATR = 0.08
LIQUIDITY_EQUAL_TOLERANCE_ATR = 0.20
LIQUIDITY_CHOCH_LOOKBACK = 5
LIQUIDITY_CHOCH_BUFFER_ATR = 0.05
LIQUIDITY_CONFIRM_BODY_ATR = 0.35
LIQUIDITY_MAX_CONFIRM_BARS = 6
LIQUIDITY_INVALIDATION_ATR = 0.15
LIQUIDITY_MIN_STRENGTH_GAP = 0.05
# POC / TPO price-acceptance profile (spot FX OHLC proxy, not centralized exchange volume)
POC_ENABLED = True
POC_LOOKBACK_H1 = 72
POC_PROFILE_BINS = 48
POC_VALUE_AREA = 0.70
POC_TOUCH_ATR = 0.12
POC_CONFIRM_BODY_ATR = 0.22
POC_MIN_STRENGTH_GAP = 0.04
POC_MAX_ENTRY_DISTANCE_ATR = 0.65
POC_CHART_IMAGES_ENABLED = True
POC_CHART_LOOKBACK = 72
# VWAP/POC lifecycle. A true VWAP is used ONLY when the provider supplies
# positive volume for the actual candles. Physical FX Twelve Data normally
# supplies OHLC without volume, so the bot must not manufacture a fake VWAP.
VALUE_APPROACH_ATR = 0.30
VALUE_RETEST_LOOKBACK = 6
# Conservative lifecycle: first touch is context only; direction requires a later retest.
VALUE_REQUIRE_RETEST = True
# If real provider-volume VWAP exists and sits near POC, use only a small quality bonus.
VALUE_POC_VWAP_CONFLUENCE_ATR = 0.20
VALUE_REQUIRE_STRUCTURE_CONFIRM = True
# Module 11 geometry/lifecycle extensions. All are context/evidence only.
POC_COMPOSITE_LOOKBACK_H1 = 120
POC_INITIAL_BALANCE_H1_BARS = 2
POC_NAKED_PROFILE_H1 = 24
POC_NAKED_MAX_PROFILES = 5
POC_NAKED_TOUCH_ATR = 0.10
POC_NODE_NEAR_ATR = 0.18

ORDER_BLOCK_ENABLED = True
ORDER_BLOCK_PIVOT_BARS = 3
ORDER_BLOCK_BOS_BUFFER_ATR = 0.08
ORDER_BLOCK_IMPULSE_BODY_ATR = 0.75
ORDER_BLOCK_SEARCH_BACK = 7
ORDER_BLOCK_REACTION_BODY_ATR = 0.30
ORDER_BLOCK_INVALIDATION_ATR = 0.12
ORDER_BLOCK_MAX_RETEST_H1_BARS = 24
ORDER_BLOCK_MIN_STRENGTH_GAP = 0.05
ORDER_BLOCK_REQUIRE_LTF_STRUCTURE = True
ORDER_BLOCK_REACTION_MAX_TOUCH_AGE = 3
ORDER_BLOCK_MIN_THRUST_ATR = 0.90
ORDER_BLOCK_PRECISE_WIDTH_ATR = 0.80
ORDER_BLOCK_REPEAT_TOUCH_PENALTY = 3
ORDER_BLOCK_M15_BIAS_STRICT = False  # Stage31: True = старое правило (M15-уклон уже по направлению), давало 0 карточек
# Breaker Block получает только реально пробитые Order Blocks и ждёт обратный ретест.
BREAKER_BLOCK_ENABLED = True
BREAKER_BLOCK_REACTION_BODY_ATR = 0.25
BREAKER_BLOCK_INVALIDATION_ATR = 0.18
# Primary lifecycle is H1. M15 is reaction/structure confirmation only.
BREAKER_BLOCK_MAX_RETEST_H1_BARS = 8
BREAKER_BLOCK_MIN_STRENGTH_GAP = 0.05
BREAKER_BLOCK_MIN_BREAK_DISPLACEMENT_ATR = 0.35
BREAKER_BLOCK_REACTION_MAX_TOUCH_AGE = 3
BREAKER_BLOCK_REQUIRE_STRUCTURE = True
BREAKER_BLOCK_REPEAT_TOUCH_PENALTY = 3

# Mitigation Block — context layer only; never an independent Telegram signal.
MITIGATION_BLOCK_ENABLED = True
MITIGATION_BLOCK_SWEEP_LOOKBACK = 6
MITIGATION_BLOCK_SEARCH_BACK = 8
MITIGATION_BLOCK_DISPLACEMENT_BODY_ATR = 0.75
MITIGATION_BLOCK_CONTEXT_BONUS = 2
PHASE_RANGE_BARS = 24
PHASE_PRIOR_BARS = 16
PHASE_MAX_WIDTH_ATR = 7.5
PHASE_MAX_EFFICIENCY = 0.32
PHASE_MIN_PRIOR_MOVE_ATR = 1.8
PHASE_MIN_QUALITY = 74
PHASE_EXIT_STRENGTH_GAP = AMD_FAMILY_MIN_STRENGTH_GAP
PHASE_BREAK_BUFFER_ATR = AMD_FAMILY_BREAK_BUFFER_ATR
PHASE_MIN_EDGE_TOUCHES = AMD_FAMILY_MIN_EDGE_TOUCHES
# Сам диапазон рассчитывается внутри; наружу идёт только подтверждённый выход.
PHASE_NOTIFY_FORMATION = False
PHASE_CHART_IMAGES_ENABLED = True
PHASE_CHART_LOOKBACK = 120
# Неотправленная карточка выхода живёт не дольше N закрытых H1 после выхода
# и только пока цена за границей диапазона (иначе — провал выхода).
PHASE_EXIT_MAX_AGE_H1 = 1
# Картинка брифинга: если торговые фильтры не оставили фигуру, рисовать
# старшую обнаруженную фигуру из текста (только наблюдение). False — откат.
PATTERN_BRIEFING_IMAGE_OBSERVED_FALLBACK = True
DAILY_HIGH_LOW_ENABLED = True
DAILY_HIGH_LOW_CHART_IMAGES_ENABLED = True
DAILY_LEVEL_CHART_LOOKBACK = 60
DAILY_LEVEL_BREAK_BUFFER_ATR = 0.08
# PDH/PDL geometry: require a real excursion beyond the level and a real close back inside.
# Kept separate from breakout acceptance so sweep/reclaim can be calibrated independently.
DAILY_LEVEL_SWEEP_BUFFER_ATR = 0.04
DAILY_LEVEL_RECLAIM_BUFFER_ATR = 0.04
DAILY_LEVEL_MAX_SWEEP_DEPTH_ATR = 0.65
DAILY_LEVEL_MIN_CONFIRMATIONS = 2
DAILY_LEVEL_MIN_STRENGTH_GAP = 0.05
# PDH/PDL: previous-day external liquidity context for Master Direction.
PDH_PDL_CONTEXT_ENABLED = True
PDH_PDL_SWEEP_LOOKBACK_H1 = 12
PDH_PDL_NEAR_ATR = 1.0
PDH_PDL_UNSWEPT_PENALTY = 2
CHAIN_ENTRIES_ENABLED = True
CHAIN_PIVOT_BARS = 3
CHAIN_BOS_BUFFER_ATR = 0.08
CHAIN_BOS_BODY_ATR = 0.45
CHAIN_RETEST_TOLERANCE_ATR = 0.22
CHAIN_INVALIDATION_ATR = 0.32
CHAIN_MAX_RETEST_BARS = 12  # legacy fallback; age is now measured in closed H1 bars
CHAIN_MAX_RETEST_H1_BARS = 12
CHAIN_REACTION_BODY_ATR = 0.20
CHAIN_MAX_ENTRY_DISTANCE_ATR = 0.75
CHAIN_MIN_ADVANCE_ATR = 0.45
CHAIN_MIN_LEVEL_ADVANCE_ATR = 0.15
CHAIN_MIN_H1_BARS_BETWEEN_ENTRIES = 2
CHAIN_MAX_ENTRIES = 4
CHAIN_MIN_CONFIRMATIONS = 2
CHAIN_MIN_STRENGTH_GAP = 0.06
CHAIN_CHART_IMAGES_ENABLED = True
CHAIN_CHART_LOOKBACK = 96
RETEST_CONFIRMATION_ENABLED = True
RETEST_PIVOT_BARS = 3
RETEST_BOS_BUFFER_ATR = 0.08
RETEST_BOS_BODY_ATR = 0.50
RETEST_HOLD_BUFFER_ATR = 0.08
RETEST_TOUCH_TOLERANCE_ATR = 0.18
RETEST_REACTION_BODY_ATR = 0.30
RETEST_INVALIDATION_ATR = 0.18
RETEST_MAX_H1_BARS = 12
RETEST_MIN_STRENGTH_GAP = 0.05
FIBONACCI_ENABLED = True
FIBONACCI_MIN_IMPULSE_ATR = 2.0
FIBONACCI_REACTION_BODY_ATR = 0.30
FIBONACCI_MIN_STRENGTH_GAP = 0.05
FIBONACCI_CHART_IMAGES_ENABLED = True
FIBONACCI_CHART_LOOKBACK = 60
PATTERN_MIN_QUALITY = 72
PATTERN_MIN_CONFIDENCE = 70
PATTERN_LOOKBACK = {"W1": 80, "D1": 150, "H4": 180, "H1": 180, "M15": 160, "M5": 140}
PATTERN_PIVOT = {"W1": 3, "D1": 3, "H4": 3, "H1": 2, "M15": 2, "M5": 2}
# Допуски Фибоначчи для гармонических и ABCD.
FIB_TOL = 0.06
HARMONIC_RATIOS = {
    "gartley": {"xb": (0.56, 0.66), "ac": (0.382, 0.886), "bd": (1.13, 1.618), "xd": (0.72, 0.85)},
    "bat": {"xb": (0.382, 0.50), "ac": (0.382, 0.886), "bd": (1.618, 2.618), "xd": (0.82, 0.95)},
    "alt_bat": {"xb": (0.30, 0.382), "ac": (0.382, 0.886), "bd": (2.0, 3.618), "xd": (1.08, 1.18)},
    "butterfly": {"xb": (0.76, 0.81), "ac": (0.382, 0.886), "bd": (1.618, 2.24), "xd": (1.20, 1.50)},
    "crab": {"xb": (0.382, 0.618), "ac": (0.382, 0.886), "bd": (2.24, 3.618), "xd": (1.55, 1.68)},
    "deep_crab": {"xb": (0.84, 0.924), "ac": (0.382, 0.886), "bd": (2.0, 3.618), "xd": (1.55, 1.68)},
    # Акула в разметке XABCD = 0-X-A-B-C: AB расширяет XA, BC расширяет AB,
    # точка C завершается на 0.886-1.13 ноги 0X. Старый откат XB был другой фигурой.
    # В наших обозначениях: "ac" = BC/AB (расширение ноги XA акулы),
    # "bd" = CD/BC (её BC/AB), "xd" = |A−D|/XA (её C на 0.886–1.13 ноги 0X).
    "shark": {"ac": (1.13, 1.618), "bd": (1.618, 2.24), "xd": (0.886, 1.13)},
    # Сайфер: B откатывает XA, C — расширение XA (не AB), D — откат XC около 0.786.
    "cypher": {"xb": (0.382, 0.618), "xc": (1.272, 1.414), "dxc": (0.75, 0.82)},
    "five_o": {"xb": (1.13, 1.618), "ac": (1.618, 2.24), "cd": (0.48, 0.62)},
    "abcd": {"bc": (0.382, 0.886), "cd_ab": (0.88, 1.12)},
}
ABCD_TIME_SYM = 0.45  # Minimum CD/AB temporal symmetry (shorter duration / longer).
ABCD_PRICE_SYM_TOL = 0.12  # Strict |CD/AB - 1| bound, independent of FIB_TOL.
PATTERN_MAIN_TFS = ["W1", "D1", "H4", "H1"]
PATTERN_CONFIRM_TFS = ["M15", "M5"]
# Technical lifetime/cache bounds only; do NOT change trade admission limits.
PATTERN_PENDING_TTL_SECONDS = 900  # Matches UNIFIED_OUTBOX_TTL_SECONDS.
PATTERN_ANALYSIS_CACHE_MAX_SYMBOLS = 8  # Signatures + pattern summaries only.
PATTERN_CHART_IMAGES_ENABLED = True
PATTERN_CHART_LOOKBACK = 55
PATTERN_CHART_HISTORY = {"W1": 79, "D1": 120, "H4": 80, "H1": 60, "M15": 48, "M5": 42}  # < PATTERN_LOOKBACK
PATTERN_CHART_PIVOT_LIMIT = 16
PATTERN_CHART_BREAK_BUFFER_ATR = 0.05
PATTERN_CHART_BREAK_MIN_BODY_ATR = 0.35
PATTERN_LINE_MIN_R2 = 0.55
PATTERN_LINE_MAX_MAE_ATR = 0.28
# Этап 18: фигура, перерисованная через свечу уже случившегося пробоя
# (свеча пробоя стала новым пивотом границы), не даёт второй карточки ни
# в ту же, ни в обратную сторону. Откат: False.
PATTERN_CHART_BLOCK_REDRAW = True
PATTERN_CONVERGENCE_MAX_RATIO = 0.82
PATTERN_NEWS_BEFORE_MINUTES = 60
PATTERN_NEWS_AFTER_MINUTES = 30
# Structural pattern late-entry/residual-potential guard.
PATTERN_LATE_MIN_REMAINING_ATR = 0.45
PATTERN_LATE_MIN_REMAINING_RATIO = 0.35
PATTERN_LATE_MAX_REALIZED_RATIO = 0.65
# 1-2-3 lifecycle (AGP123R-compatible, integrated into the existing Pattern Scanner).
PATTERN_123_ATR_LENGTH = 14
PATTERN_123_MIN_P1_P2_ATR = 0.65
PATTERN_123_P3_MIN_RETRACE = 0.30
PATTERN_123_P3_MAX_RETRACE = 0.85
PATTERN_123_P3_HOLD_ATR = 0.05
PATTERN_123_BREAK_BUFFER_ATR = 0.05
PATTERN_123_INVALIDATION_ATR = 0.05
PATTERN_123_RETEST_POCKET_ATR = 0.20
# Max completed bars *after* P3 (not P3 bar itself), preserving the old
# n+6 scanner window. Changing these values changes signal eligibility.
PATTERN_123_MAX_BARS_AFTER_P3 = {"W1": 8, "D1": 8, "H4": 8, "H1": 7, "M15": 7, "M5": 7}
# Up to this many minor pivots may form INSIDE a live 1-2-3 (highs not above
# P2, lows not below P3; mirrored for SHORT) without replacing P1-P2-P3 by a
# micro triple. 0 restores the old "last three pivots only" behaviour.
PATTERN_123_MAX_INNER_PIVOTS = 2
# Stage 17: count the wait for the P2 break from the LAST inner pivot instead
# of P3 (older triples only). Default OFF: compare on history before enabling.
PATTERN_123_WINDOW_FROM_LAST_INNER = False
# Head & Shoulders geometry. ATR-normalized so the same rules work on W1/D1/H4/H1.
PATTERN_HS_SHOULDER_TOL_ATR = 0.40
# Minor pivots allowed after the right shoulder (inside the figure) before the
# neckline break; 0 = old behaviour (the last five pivots only).
PATTERN_HS_MAX_TRAILING_PIVOTS = 2
PATTERN_HS_HEAD_MIN_ATR = 0.60
PATTERN_HS_MAX_TIME_RATIO = 3.0
PATTERN_HS_MAX_BARS_AFTER_SHOULDER = 20  # neckline break must be recent
# Double top/bottom: real depth and spacing, recent second extreme.
PATTERN_DOUBLE_MIN_DEPTH_ATR = 0.80
PATTERN_DOUBLE_MIN_SEPARATION_BARS = 4
PATTERN_DOUBLE_MAX_BARS_AFTER_SECOND = 20
# Triangles / wedges / rectangles: one threshold classifies each boundary as
# flat / rising / falling, so classifications are mutually exclusive.
PATTERN_BOUNDARY_FLAT_ATR = 0.015
# Japanese candles: reversal shapes need a preceding move; no micro-candles.
PATTERN_CANDLE_REQUIRE_PRIOR_TREND = True
PATTERN_CANDLE_PRIOR_TREND_ATR = 0.50
PATTERN_CANDLE_MIN_RANGE_ATR = 0.50
PATTERN_CANDLE_MIN_BODY_ATR = 0.30
# Гармоническая геометрия сама по себе не является торговым сигналом.
# Для отправки требуется закрытый пробой H1 (HARMONIC_CONFIRM_*) в сторону
# реакции и относительная сила валют. M15/M5 в подтверждении НЕ участвуют.
HARMONIC_MIN_STRENGTH_GAP = 0.05
# Защита от позднего входа по гармоникам: точка D подтверждается пивотом
# (минимум PATTERN_PIVOT свечей после неё). Карточка разрешена, пока D не
# старше этого числа свечей СВОЕГО ТФ и цена не дальше N ATR от D.
HARMONIC_MAX_BARS_AFTER_D = {"H1": 4, "H4": 5, "D1": 5, "W1": 5}
HARMONIC_MAX_REACTION_ATR = 2.0
HARMONIC_CONFIRM_BODY_ATR = 0.35
HARMONIC_CONFIRM_LOOKBACK = 8
# Этап 19: пробой H1 считается по свечам начиная с D (свеча D включена),
# а не по 8 H1 до него. Иначе для H1-гармоник подтверждающее закрытие
# почти всегда дальше 2 ATR от D и запрещено HARMONIC_MAX_REACTION_ATR.
# Тело, ATR и сила валют не меняются. По умолчанию ВЫКЛЮЧЕНО: H1-гармоник
# станет примерно в 15 раз больше (синтетика), сначала сравнить на истории.
HARMONIC_CONFIRM_FROM_D = True  # Stage60: было False — подтверждение по 8 H1 ДО D и запрет «>2 ATR от D» исключали друг друга (H1: 1 из 45 гармоник достижима; стало 12 из 45)

RETEST_CHART_ENABLED = True
ORDER_BLOCK_CHART_IMAGES_ENABLED = True
ORDER_BLOCK_CHART_LOOKBACK = 72
BREAKER_BLOCK_CHART_IMAGES_ENABLED = True
BREAKER_BLOCK_CHART_LOOKBACK = 72
LIQUIDITY_SWEEP_CHART_IMAGES_ENABLED = True
LIQUIDITY_SWEEP_CHART_LOOKBACK = 72
# Navigator Time Horizon Engine: вероятностное окно, не таймер закрытия сделки.
NAVIGATOR_TIME_MIN_SAMPLES = 5
NAVIGATOR_TIME_PULLBACK_MAX_H1 = 4
NAVIGATOR_TIME_LOCAL_MAX_H1 = 3
NAVIGATOR_TIME_IMPULSE_MAX_H1 = 6

# Echo V4 — News Risk Layer

# Smart Money 62-26 — отдельный строгий SMC-модуль.
SMART_MONEY_62_26_ENABLED = True
SMART_MONEY_62_26_CHART_IMAGES_ENABLED = True
SMC_62_26_RETRACE = 0.618
# 62/26 are timing counts, not a 26%-wide price zone.
SMC_62_26_ZONE_ATR = 0.18
SMC_62_26_MAX_ZONE_RATIO = 0.08
# Legacy tolerance retained for state/config compatibility.
SMC_62_26_TIME_MAJOR_BARS = 62
SMC_62_26_TIME_CORRECTION_BARS = 26
SMC_62_26_TIME_MAJOR_TOLERANCE = 10
SMC_62_26_TIME_CORRECTION_TOLERANCE = 5
SMC_62_26_TIME_RATIO_ERROR = 0.22
SMC_62_26_SWEEP_ATR = 0.06
SMC_62_26_BOS_ATR = 0.05
SMC_62_26_DISPLACEMENT_ATR = 0.65
SMC_62_26_MIN_STRENGTH_GAP = 0.05
SMC_62_26_SETUP_LOOKBACK_H1 = 6
SMC_62_26_MAX_AGE_H1 = 8
SMC_62_26_INVALIDATION_ATR = 0.12
# Stage32 (2026-11-30): SMC 62-26 geometry/time fixes. All flags roll back to old behaviour.
SMC_62_26_TIME_ANCHOR_LOOKBACK_H1 = 20      # 62±10 M15 needs >=13 H1; old 12 H1 capped it at 48 M15
SMC_62_26_SWEEP_MUST_HOLD = True            # deeper extreme before BOS = failed sweep
SMC_62_26_EXTEND_IMPULSE_UNTIL_TOUCH = True # 61.8% of the full leg until first return
SMC_62_26_PULLBACK_EXCLUDES_REACTION = True # pullback measured before the reaction bar
SMC_62_26_RETEST_OVERRIDES_LATE = True      # zone retest is not 'late_after_impulse'
SMC_62_26_RETEST_MAX_DIST_ATR = 0.35
# Stage34 (2026-11-30): аудит SMC 62-26. False = поведение до этапа 34.
SMC_62_26_TIME_FROM_LEG_EXTREME = True     # коррекция 26 M15 считается от экстремума ноги, а не от свечи displacement
SMC_62_26_AGE_FROM_LEG_EXTREME = True      # возраст setup (MAX_AGE_H1) тоже от экстремума ноги
SMC_62_26_TOMBSTONE = True                 # снятый/истёкший setup не открывается повторно тем же sweep
SMC_62_26_TOMBSTONE_KEEP_H1 = 72           # сколько часов помнить снятые setup
STAGE34_SMC_CARD_INVALIDATION = True       # строка «Отмена: закрытие H1 за …» в карточке SMC

# CRT / Candle Range Theory — событийный модуль, связанный с AMD.
CRT_CANDLE_RANGE_ENABLED = True
CRT_REFERENCE_LOOKBACK_H1 = 8
CRT_MIN_RANGE_ATR = 0.70
CRT_MAX_RANGE_ATR = 2.80
CRT_MIN_SWEEP_ATR = 0.06
CRT_MID_CONFIRM_ATR = 0.05
CRT_MIN_CONFIRM_BODY_ATR = 0.22
CRT_MAX_SWEEP_AGE_H1 = 3
# Канонический CRT: reference -> manipulation идут подряд. Старый расширенный поиск можно вернуть False.
CRT_STRICT_THREE_CANDLE_SEQUENCE = True
CRT_MAX_CONFIRM_AGE_H1 = 1
CRT_MIN_STRENGTH_GAP = 0.04
CRT_CHART_IMAGES_ENABLED = True

# Fib + SMC — строгая конфлюэнция Fibonacci и Smart Money Concepts.
FIB_SMC_ENABLED = True
FIB_SMC_CHART_IMAGES_ENABLED = True
FIB_SMC_CHART_LOOKBACK = 72
FIB_SMC_MIN_IMPULSE_ATR = 2.2
FIB_SMC_MIN_IMPULSE_EFFICIENCY = 0.55
FIB_SMC_BOS_LOOKBACK_H1 = 5
FIB_SMC_H1_BOS_BUFFER_ATR = 0.03
FIB_SMC_H1_CONFIRM_BODY_ATR = 0.20
FIB_SMC_RETRACE_MIN = 0.618
FIB_SMC_RETRACE_MAX = 0.786
FIB_SMC_OTE_REFERENCE = 0.705
FIB_SMC_DEEP_RETRACE_MAX = 0.85
FIB_SMC_REACTION_LOOKBACK_H1 = 4
FIB_SMC_OB_SEARCH_BACK = 8
FIB_SMC_SWEEP_LOOKBACK_H1 = 6
FIB_SMC_SWEEP_TOLERANCE_ATR = 0.12
FIB_SMC_MIN_STRENGTH_GAP = 0.05
FIB_SMC_NEWS_FILTER_ENABLED = True
FIB_SMC_NEWS_BEFORE_MINUTES = 30
FIB_SMC_NEWS_AFTER_MINUTES = 15

# ATS Reversal Point — event-driven only; candidates are tracked silently.
ATS_REVERSAL_ENABLED = True
ATS_REVERSAL_SWEEP_ATR = 0.08
ATS_REVERSAL_WICK_BODY_RATIO = 1.25
ATS_REVERSAL_WICK_CONTEXT_BARS = 20
ATS_REVERSAL_WICK_ANOMALY_RATIO = 1.80
ATS_REVERSAL_TRIGGER_LOOKBACK = 5
ATS_REVERSAL_MAX_H1_BARS = 2
ATS_REVERSAL_INVALIDATION_ATR = 0.12
ATS_REVERSAL_CONFIRM_BODY_ATR = 0.12
ATS_REQUIRE_H1_BIAS_FLIP = False  # Stage31: старое требование (H1-уклон уже развернулся) убивало 100% разворотов
ATS_VETO_OPPOSITE_H1_BIAS = False  # Stage31: True = строже, запрет при противоположном уклоне H1
# Stage33 (2026-11-30): аудит ATS Reversal Point. False = поведение до этапа 33.
STAGE33_ATS_TRUE_EXTREME = True        # sweep-свеча должна быть настоящим экстремумом после снятого pivot; trigger — из структуры после pivot
STAGE33_ATS_WALK_ALL_BARS = True       # проверка всех H1 с прошлого скана; возраст = реальные H1
STAGE33_ATS_RISK_GATE = False          # наблюдение: лог ATS_RISK_WIDE; True = запрет, если до отмены > ATS_REVERSAL_MAX_RISK_ATR
ATS_REVERSAL_MAX_RISK_ATR = 3.0
STAGE33_ATS_STRENGTH_NEEDS_DATA = True # нет данных силы валют ≠ +6 к баллу
ATS_REVERSAL_MIN_STRENGTH_GAP = 0.05
STAGE33_ATS_H1_CHART = True            # график карточки по закрытым H1 + линия trigger
STAGE34_ATS_NO_CONF_FLOOR = True       # Stage34: без пола 70 — уверенность = балл − 4 (слабый разворот не завышается)

# Internal HTF -> LTF confirmation handshake. No standalone Telegram alerts.
LTF_CONFIRM_ENABLED = True
LTF_CONFIRM_TIMEFRAMES = ("M15", "M5")
LTF_CONFIRM_LOOKBACK = 40
LTF_CONFIRM_STRUCTURE_BARS = 6
LTF_CONFIRM_DISPLACEMENT_ATR = 0.55
LTF_CONFIRM_MIN_SCORE = 2
LTF_CONFIRM_ALIGN_BONUS = 5
LTF_CONFIRM_CONFLICT_PENALTY = 5


# Balanced Price Range — зона копится молча; карточка только после реакции + OHLC
# и только через общий контур Master / Navigator, не отдельным входом.
BPR_ENABLED = True
BPR_TIMEFRAMES = ("H1", "M15", "M5")  # internal confluence
BPR_ALERT_TIMEFRAMES = ("H1",)  # standalone Telegram events: closed H1 only
BPR_LOOKBACK = 80
BPR_MAX_AGE_BARS = 24
BPR_MIN_FVG_ATR = 0.06
BPR_MIN_OVERLAP_ATR = 0.04
BPR_REQUIRE_CLEAN_FORMATION = True
BPR_MIN_DISPLACEMENT_BODY_ATR = 0.35
BPR_INVALIDATION_BUFFER_ATR = 0.03
BPR_MIN_DIRECTIONAL_BARS = 3
BPR_EQUIVALENT_MOVE_ATR = 0.85
BPR_CHART_IMAGES_ENABLED = True
BPR_CONFLICT_PENALTY = 4


# Propulsion Block — internal continuation confluence only; no standalone alerts.
PROPULSION_ENABLED = True
PROPULSION_TIMEFRAMES = ("H1", "M15")
PROPULSION_LOOKBACK = 60
PROPULSION_STRUCTURE_BARS = 6
PROPULSION_DISPLACEMENT_ATR = 0.65
PROPULSION_MIN_BLOCK_ATR = 0.12
PROPULSION_MAX_AGE_BARS = 18
PROPULSION_TOUCH_BUFFER_ATR = 0.10
PROPULSION_INVALIDATION_ATR = 0.08
PROPULSION_CONFLICT_PENALTY = 4


# CHOCH — internal market-structure confirmation only; no standalone alerts.
CHOCH_ENABLED = True
CHOCH_TIMEFRAMES = ("H1", "M15", "M5")
CHOCH_LOOKBACK = 70
CHOCH_SWING_BARS = 4
CHOCH_DISPLACEMENT_ATR = 0.55
CHOCH_CLOSE_BUFFER_ATR = 0.05
CHOCH_CONFLICT_PENALTY = 6


# ERL — External Range Liquidity (internal only)
ERL_ENABLED = True
ERL_TIMEFRAMES = ("H4", "H1")
ERL_LOOKBACK = 40
ERL_OVERSHOOT_ATR = 0.20

# Shared IRL/ERL Liquidity Context — internal only, no Telegram module.
LIQUIDITY_CONTEXT_ENABLED = True
LIQUIDITY_CONTEXT_TIMEFRAMES = ("H4", "H1")
LIQUIDITY_CONTEXT_LOOKBACK = 40
LIQUIDITY_CONTEXT_ERL_NEAR_ATR = 0.35
LIQUIDITY_CONTEXT_OPEN_BONUS = 3

# Premium / Discount / Equilibrium (internal only)
PD_ENABLED = True
PD_LOOKBACK = 48
PD_EQ_BAND = 0.08
PD_ALIGN_BONUS = 2
PD_CONFLICT_PENALTY = 2

# MSS — отдельный строгий внутренний Market Structure Shift; без standalone-спама.
MSS_ENABLED = True
MSS_TIMEFRAMES = ("H1", "M15", "M5")
MSS_LOOKBACK = 80
MSS_SWING_BARS = 5
MSS_DISPLACEMENT_ATR = 0.85
MSS_CLOSE_BUFFER_ATR = 0.08
MSS_MIN_BODY_RATIO = 0.55
# Структура: память цепочки CISD -> MSS (в закрытых барах ТФ события) и
# насколько раньше MSS может стоять CISD. Смена держится, пока цена не вернула
# уровень MSS; одной свечи (5 минут на M5) больше не хватает и не требуется.
STRUCTURE_SHIFT_MEMORY_BARS = {"H1": 8, "M15": 16, "M5": 24}
STRUCTURE_SHIFT_CISD_LEAD_BARS = 6
MSS_CONFLICT_PENALTY = 7

# Market Regime Controller — weights context, never direction by itself.
REGIME_HIGH_VOL_RATIO = 1.45
REGIME_TREND_EFF = 0.48
REGIME_RANGE_EFF = 0.24
REGIME_RANGE_PENALTY = 3
REGIME_HIGH_VOL_PENALTY = 2

# ICT Silver Bullet — внутрисессионный execution-модуль.
# Он может быть источником для Master/Navigator, но не голосует отдельно в Echo/Next Pivot/Briefing:
# иначе один и тот же sweep/displacement/FVG был бы посчитан дважды как направление сессии.
# Окна задаются по New York и автоматически учитывают DST.
SILVER_BULLET_ENABLED = True
SILVER_BULLET_WINDOWS_NY = ((3, 4), (10, 11), (14, 15))
SILVER_BULLET_MIN_STRENGTH_GAP = 0.05
SILVER_BULLET_MIN_FVG_ATR = 0.08
SILVER_BULLET_MIN_DISPLACEMENT_ATR = 0.55
SILVER_BULLET_MAX_SETUP_AGE_M5 = 12
SILVER_BULLET_ENTRY_TOUCH_TOL_ATR = 0.05
SILVER_BULLET_STOP_BUFFER_ATR = 0.10
SILVER_BULLET_MAX_CHASE_ATR = 0.45
SILVER_BULLET_MIN_TR1_RR = 1.00
SILVER_BULLET_NEWS_BLOCK_MINUTES = 60
SILVER_BULLET_CHART_IMAGES_ENABLED = True
SILVER_BULLET_CHART_LOOKBACK = 72

# Unified BSL/SSL Liquidity Map — internal shared SMC context; no standalone alerts.
LIQUIDITY_MAP_ENABLED = True
LIQUIDITY_MAP_EQUAL_TOLERANCE_ATR = 0.20
LIQUIDITY_MAP_MERGE_ATR = 0.16
LIQUIDITY_MAP_APPROACH_ATR = 0.35
LIQUIDITY_MAP_STATUS_LOOKBACK_M15 = 16
LIQUIDITY_LEVELS_MIN_STRENGTH = 68
LIQUIDITY_MAP_EQUAL_TOLERANCE_ATR_H4 = 0.16
LIQUIDITY_MAP_EQUAL_TOLERANCE_ATR_H1 = 0.18
LIQUIDITY_MAP_EQUAL_TOLERANCE_ATR_M15 = 0.20

# Global new-signal significance gate (ZIP 29 refinement).
# Detectors still see/store every event internally. Telegram gets a NEW trade
# signal only when there is enough estimated H1 life AND enough price travel.
# Общий слой фактов: склейка модулей, подпись отката, запрет позднего входа.
SIGNAL_CONTEXT_ENABLED = True
CONTEXT_MIN_JUNIOR_AGREE = 2
CONTEXT_MIN_DIRECTED_GAP = 0.03
CONTEXT_ALLOW_LABELED_PULLBACK = True
CONTEXT_PULLBACK_MAX_PROGRESS_PCT = 25
CONTEXT_PULLBACK_MAX_OPPOSITE_GAP = 0.12

SIGNAL_SIGNIFICANCE_GATE_ENABLED = True
SIGNAL_MIN_REMAINING_H1 = 2
# A strong fresh OHLC/displacement event must not wait for another H1 candle.
SIGNAL_EARLY_OHLC_SCORE = 68
# If a source explicitly carries its close time, never present it as a NEW entry
# after more than ~1.25 trigger candles have elapsed. Existing routes are only managed.
SIGNAL_SOURCE_FRESHNESS_ENABLED = True
SIGNAL_SOURCE_MAX_CANDLES_AGE = 1.25
SIGNAL_MIN_ROUTE_ATR = 0.75
SIGNAL_MIN_MEDIAN_H1_BODY_ATR = 0.18
SIGNAL_STRONG_ROUTE_ATR_OVERRIDE = 1.25
SIGNAL_RANGE_EFFICIENCY_FLOOR = 0.18

# Ранний вход: новый сигнал не после уже состоявшегося крупного слива.
# Импульс на текущей или предыдущей H1 — рано. Импульс 2+ бара назад
# и цена уже далеко от его origin — поздно, в том числе для паттернов.
EARLY_ENTRY_GATE_ENABLED = True
EARLY_IMPULSE_MIN_BODY_ATR = 1.15
EARLY_IMPULSE_MIN_RANGE_ATR = 1.30
EARLY_IMPULSE_LOOKBACK_H1 = 10
EARLY_IMPULSE_MAX_AGE_BARS = 1
EARLY_MAX_TRAVEL_ATR = 2.0
EARLY_ORIGIN_RETEST_ATR = 0.40
# Fresh displacement is not automatically an early entry. If the just-closed
# H1 candle itself has already consumed an abnormal amount of movement and
# closes near its directional extreme, keep the event internal instead of
# presenting a chase entry in Telegram.
EARLY_FRESH_EXHAUST_BODY_ATR = 1.55
EARLY_FRESH_EXHAUST_RANGE_ATR = 1.80
EARLY_FRESH_CLOSE_EDGE_PCT = 0.22
# Also block a mature 4-H1 staircase even without one giant candle.
EARLY_RUN_BARS_H1 = 4
EARLY_RUN_MIN_DIRECTIONAL_BARS = 3
EARLY_RUN_MAX_TRAVEL_ATR = 2.2

# Unified OHLC movement layer (ZIP 30 -> 31). Internal filter, never a standalone alert.
OHLC_MOVEMENT_FILTER_ENABLED = True

# Unified market-context layer (internal, no Telegram alerts)
MARKET_STATE_ENABLED = True
EXHAUSTION_ENABLED = True
LIQUIDITY_NARRATIVE_ENABLED = True
REGIME_COMPRESSION_VOL_RATIO = 0.78
REGIME_EXPANSION_VOL_RATIO = 1.22

# Quasimodo Engine — scenario reversal; zone formation is internal only.
QUASIMODO_ENABLED = True
QUASIMODO_ALERT_TIMEFRAMES = ("H1",)  # standalone Telegram events: closed H1 only
QUASIMODO_LOOKBACK = 100
QUASIMODO_PIVOT_BARS = 2
QUASIMODO_MAX_AGE_BARS = 30
QUASIMODO_MIN_SWEEP_ATR = 0.10
QUASIMODO_MSS_DISPLACEMENT_ATR = 0.70
QUASIMODO_ZONE_ATR = 0.16
QUASIMODO_INVALIDATION_ATR = 0.10
QUASIMODO_MIN_DIRECTIONAL_BARS = 3
QUASIMODO_EQUIVALENT_MOVE_ATR = 0.85
QUASIMODO_CHART_IMAGES_ENABLED = True
# Patch 4b: quality/freshness. First/second distinct QML retest allowed; worn levels expire.
QUASIMODO_MAX_RETESTS = 2
QUASIMODO_RETEST_QUALITY_PENALTY = 7
QUASIMODO_MIN_QUALITY = 78

# CISD (Change in State of Delivery) — internal early delivery-shift context.
# Never a standalone Telegram source; correlated with MSS/BOS as one family.
CISD_ENABLED = True
CISD_TIMEFRAMES = ("H1", "M15", "M5")
CISD_LOOKBACK = 60
CISD_DELIVERY_BARS = 4
CISD_SWEEP_LOOKBACK = 8
CISD_ANCHOR_MAX_AGE = 6
CISD_CLOSE_BUFFER_ATR = 0.03
CISD_MIN_BODY_ATR = 0.35
CISD_MIN_BODY_RATIO = 0.50
CISD_MIN_SWEEP_ATR = 0.03

# Shared Zone Reaction Confirmation (internal shared layer; no Telegram module)
ZONE_REACTION_MAX_TOUCH_AGE = 2
ZONE_REACTION_SWEEP_LOOKBACK = 3
ZONE_REACTION_RECLAIM_BUFFER_ATR = 0.03
ZONE_REACTION_RECOVERY_BODY_FRACTION = 0.50

IMBALANCE_REACTION_MIN_DIRECTIONAL_BARS = 3
IMBALANCE_REACTION_EQUIVALENT_MOVE_ATR = 0.85

# KILLER meta-selector — rare high-convergence setups only.
KILLER_ENABLED = True
KILLER_HUNTER_ENABLED = True  # active scan of all pairs/sides; execution gates remain strict
# 84 вместо 88: тот же класс сетапа, чуть больше проходов по баллу.
# Пол независимости не трогаем — по-прежнему 5 разных семейств.
KILLER_SCORE_THRESHOLD = 84
# KILLER has a stricter hard news veto than ordinary entries. Reuse the shared
# economic calendar; never create a second calendar/feed. Both currencies of
# the pair are checked for HIGH-impact events.
KILLER_NEWS_GUARD_ENABLED = True
KILLER_NEWS_BLOCK_BEFORE_MINUTES = 120
KILLER_NEWS_BLOCK_AFTER_MINUTES = 90  # Stage49: после NFP/ФРС рынок дёргается 1–2 часа (было 30)
KILLER_MIN_FAMILIES = 5
KILLER_CHART_IMAGES_ENABLED = True
# Memory of confirmed families survives Railway restarts when STATE_DIR is set.
KILLER_PERSIST_MEMORY = True
# Meta-card is not competing with its own source modules for the H1 budget.
KILLER_BYPASS_HOURLY_CAP = True
# Separate, passive candidate/replay/forward-outcome audit (never auto-resurrects trades).
KILLER_AUDIT_ENABLED = True
KILLER_REPLAY_BATCH_PER_H1 = 16

# PO3 x FVG shared scenario context. Internal only; never a Telegram source.
PO3_FVG_CONTEXT_ENABLED = True

# Precision Entry / Entry Refinement: OTE + CE + IOFED are one correlated
# execution/location family. Internal context only; never a standalone alert.
PRECISION_ENTRY_ENABLED = True
PRECISION_ENTRY_OTE_MIN = 0.618
PRECISION_ENTRY_OTE_MAX = 0.786
PRECISION_ENTRY_MIN_IMPULSE_ATR = 1.20
PRECISION_ENTRY_ZIGZAG_PCT = 0.18
PRECISION_ENTRY_CE_TOLERANCE_ATR = 0.12
PRECISION_ENTRY_READY_SCORE_BONUS = 4.0

# Market Maker Model — internal orchestration context only; never a Telegram detector.
MARKET_MAKER_MODEL_ENABLED = True
MARKET_MAKER_MODEL_CONFIRMED_BONUS = 3.0

# Demand/Supply — shared PD Array context only; never a standalone Telegram signal.
DEMAND_SUPPLY_CONTEXT_ENABLED = True
DEMAND_SUPPLY_TIMEFRAMES = ("H4", "H1")
DEMAND_SUPPLY_SEARCH_BACK = 12
DEMAND_SUPPLY_BOS_LOOKBACK = 6
DEMAND_SUPPLY_MIN_DISPLACEMENT_ATR = 0.75
DEMAND_SUPPLY_STRONG_DISPLACEMENT_ATR = 1.00
DEMAND_SUPPLY_CONTEXT_BONUS = 2
DEMAND_SUPPLY_FLIP_BREAK_BODY_ATR = 0.35
DEMAND_SUPPLY_FLIP_STRONG_BREAK_ATR = 0.75
DEMAND_SUPPLY_FLIP_RETEST_MAX_BARS = 3

# Weekly audit patch 78+: conservative context additions.
SIGNAL_PULLBACK_MIN_H1_BARS = 3
SIGNAL_PULLBACK_EQUIVALENT_MOVE_ATR = 0.85
# Shared pullback-vs-flat geometry: net/path efficiency on closed H1.
PULLBACK_MIN_PATH_EFFICIENCY = 0.34
# Early post-signal protection for confirmed Liquidity Sweep routes.
# Three closed M15 candles are required; one candle is never treated as a pullback/cancel.
LIQUIDITY_POST_SIGNAL_M15_CONTROL_ENABLED = True
LIQUIDITY_POST_SIGNAL_M15_COUNTER_BARS = 3
LIQUIDITY_POST_SIGNAL_M15_MIN_ATR = 0.35
LIQUIDITY_POST_SIGNAL_M15_STOP_NEAR_ATR = 0.25
PUMP_DUMP_CONTEXT_ENABLED = True
PUMP_DUMP_IMPULSE_BARS = 3
PUMP_DUMP_MIN_IMPULSE_ATR = 1.35
DIVERGENCE_CONTEXT_ENABLED = True
SESSION_CYCLE_CONTEXT_ENABLED = True
SESSION_CYCLE_ACCUM_MAX_ATR = 1.05
SESSION_CYCLE_EXPANSION_MIN_ATR = 1.35

# Continuation liquidity formation: context-only lifecycle, never a signal/family.
CONTINUATION_LIQUIDITY_CONTEXT_ENABLED = True
CONTINUATION_BOS_BUFFER_ATR = 0.04
CONTINUATION_RANGE_MAX_ATR = 2.20
CONTINUATION_RANGE_NET_ATR = 0.80
CONTINUATION_TRENDLINE_TOL_ATR = 0.18
CONTINUATION_LIQUIDITY_READY_BONUS = 4

# CHOCH lifecycle: CHOCH is an early shift, never an automatic full reversal.
CHOCH_LIFECYCLE_LOOKBACK = 90
CHOCH_LIFECYCLE_EVENT_BARS = 18

# Context package 86+: no standalone signals/families; bounded quality adjustments only.
AUCTION_CONTEXT_ENABLED = True
MULTI_TF_NARRATIVE_ENABLED = True
SETUP_MEMORY_ENABLED = True
SETUP_MEMORY_MIN_SAMPLES = 5

# Turtle / Turtle Soup book-derived breakout lifecycle. Context only: never a
# standalone Telegram source and never an independent KILLER family.
TURTLE_BREAKOUT_CONTEXT_ENABLED = True
TURTLE_MEMORY_LOOKBACK_BARS = 32
TURTLE_LEVEL_TOLERANCE_ATR = 0.10
TURTLE_LEVEL_MATURITY_BARS = 8
TURTLE_REENTRY_MIN_BODY_ATR = 0.45
TURTLE_FAILED_BREAK_MAX_BARS = 4
# Layer 48: accepted high-quality breakout -> later boundary failure.
TURTLE_ACCEPTED_BREAK_BASE_BARS = 2
TURTLE_ACCEPTED_FAILURE_LOOKBACK_BARS = 12
TURTLE_ACCEPTED_FAILURE_MIN_PROGRESS_ATR = 0.35
TURTLE_ACCEPTED_FAILURE_MIN_QUALITY = 68
# Pattern failure (Farley-style) is correlated context only, never a signal/family.
PATTERN_FAILURE_CONTEXT_ENABLED = True
PATTERN_FAILURE_LOOKBACK_BARS = 8
PATTERN_FAILURE_RECLAIM_ATR = 0.08
PATTERN_FAILURE_DISPLACEMENT_ATR = 0.40

# Unified trade lifecycle: NEW_ENTRY / MANAGE / WATCH / STAND_DOWN.
# Context only — does not create a strategy or a KILLER family.
TRADE_LIFECYCLE_ENABLED = True
TRADE_LIFECYCLE_USE_NEWS_REGIME = True
TRADE_LIFECYCLE_CORRELATED_USD = True

# Numerical calibration telemetry (OBSERVE_ONLY).
# These settings only control what is recorded/reported. They never alter a verdict.
NUMERICAL_CALIBRATION_ENABLED = True
NUMERICAL_CALIBRATION_SCHEMA = 1

# Unified ICT liquidity route: PD -> IDM sweep -> structure -> open ERL. Context only.
ICT_ROUTE_ENABLED = True
ICT_ROUTE_CONFIRM_BONUS = 2
ICT_ROUTE_CONFLICT_PENALTY = 3

# Weekly Rhythm — shared context only; never a standalone signal/KILLER family.
WEEKLY_RHYTHM_ENABLED = True
# Stage 17: the Sunday-open H4 (20:00 UTC) and later Sunday bars belong to the
# NEW trading week and count as its Monday session. False = ISO weeks.
WEEKLY_RHYTHM_SUNDAY_OPEN_NEW_WEEK = True
WEEKLY_RHYTHM_EQ_BAND = 0.08
WEEKLY_RHYTHM_H4_PD_LOOKBACK = 30
WEEKLY_RHYTHM_D1_PD_LOOKBACK = 20
WEEKLY_RHYTHM_RECLAIM_ATR = 0.12
WEEKLY_RHYTHM_EXTREME_RECENT_H4 = 6
WEEKLY_RHYTHM_EXPANSION_REALIZATION = 0.55
WEEKLY_RHYTHM_MATURE_REALIZATION = 0.90
WEEKLY_RHYTHM_DIRECTION_MIN_CONFIDENCE = 68
WEEKLY_RHYTHM_INVALIDATED_CONFIDENCE = 35
WEEKLY_RHYTHM_OVEREXTENDED_REALIZATION = 1.15
WEEKLY_RHYTHM_CHART_IMAGES_ENABLED = True
WEEKLY_RHYTHM_EXTREME_AWAY_ATR = 0.35
WEEKLY_RHYTHM_EXTREME_MAX_AGE_HOURS = 72
WEEKLY_RHYTHM_EXTREME_MIN_CONFIDENCE = 58
WEEKLY_RHYTHM_FRIDAY_MATURE_REALIZATION = 0.70
WEEKLY_RHYTHM_BASELINE_WEEKS = 8
WEEKLY_RHYTHM_TRAP_TOLERANCE_ATR = 0.10
WEEKLY_RHYTHM_TRAP_LOOKBACK_H4 = 8
WEEKLY_RHYTHM_MONDAY_TOLERANCE_ATR = 0.10
WEEKLY_RHYTHM_MONDAY_ACCEPT_CLOSES = 2
WEEKLY_RHYTHM_MIN_MATH_QUALITY = 65
WEEKLY_RHYTHM_LOW_MATH_CONFIDENCE_CAP = 57
WEEKLY_RHYTHM_EXTREME_MIN_DEPARTURE_H4 = 2
# Anti-lag early candidate: observation only, strict confirmation above is unchanged.
WEEKLY_RHYTHM_EARLY_AWAY_ATR = 0.18
WEEKLY_RHYTHM_EARLY_MIN_DEPARTURE_H4 = 1
WEEKLY_RHYTHM_EARLY_MAX_AGE_HOURS = 48
WEEKLY_RHYTHM_TRAP_CONFLICT_PENALTY = 18

# SMC route lifecycle: a confirmed route bonus requires the source-side
# external liquidity (SSL for LONG / BSL for SHORT) to be swept and reclaimed.
# This strengthens the existing liquidity family; it does not create a signal.
ICT_ROUTE_REQUIRE_SOURCE_SWEEP_RECLAIM = True
ICT_ROUTE_UNRECLAIMED_SOURCE_IS_CONFLICT = True

# Liquidity post-event refinement (2026-10-04): context only, no new signal family.
# FVG remains imbalance/PD-array context and is never promoted to a stop-liquidity pool.

# Текущее направление сессии: H1/M15 должны подтверждаться относительной силой.
BRIEFING_SESSION_MIN_STRENGTH_GAP = 0.03

# Layer 7 structural-break persistence guard. OBSERVE_ONLY; never changes live signals.
STRUCTURAL_BREAK_GUARD_ENABLED = True
STRUCTURAL_BREAK_WINDOW = 8
STRUCTURAL_BREAK_MIN_HISTORY = 24
STRUCTURAL_BREAK_Z_WARN = -1.5
STRUCTURAL_BREAK_Z_CONFIRM = -2.25
STRUCTURAL_BREAK_CONFIRM_WINDOWS = 2
STRUCTURAL_BREAK_RECOVERY_WINDOWS = 2
STRUCTURAL_BREAK_COOLDOWN_WINDOWS = 1

# Layer 8 — Evidence Uncertainty / Diversity (OBSERVE_ONLY).
# Measures conflict, entropy, effective independent evidence and redundancy.
# It never creates/vetoes LONG/SHORT and does not change any trading threshold.
EVIDENCE_UNCERTAINTY_ENABLED = True

# Layer 9 — Lagged Information Flow / Dependency Map (OBSERVE_ONLY).
# Learns directional lagged dependencies between evidence families from past batches.
# Never creates/vetoes LONG/SHORT and never changes scores or trading thresholds.
INFORMATION_FLOW_ENABLED = True
INFORMATION_FLOW_MIN_HISTORY = 20
INFORMATION_FLOW_HISTORY_LIMIT = 240
INFORMATION_FLOW_MIN_SUPPORT = 6
INFORMATION_FLOW_STRONG_LIFT = 1.50
INFORMATION_FLOW_STRONG_PHI = 0.30
INFORMATION_FLOW_LOW_NOVELTY = 0.35

# Layer 10 — Evidence Reliability / Calibration Readiness (OBSERVE_ONLY).
# Synthesizes Layers 8/9; diagnostic only, never changes live trading decisions.
EVIDENCE_RELIABILITY_ENABLED = True
EVIDENCE_RELIABILITY_MIN_HISTORY = 30
EVIDENCE_RELIABILITY_TARGET_FAMILIES = 3.0
EVIDENCE_RELIABILITY_MIN_EFFECTIVE_FAMILIES = 1.75
EVIDENCE_RELIABILITY_STRONG = 0.72


# Layer 11 — Concept Drift / Change-Point Brain (OBSERVE_ONLY).
# Detects persistent multivariate market/evidence shifts; never changes live trades.
LAYER11_CHANGE_POINT_ENABLED = True
LAYER11_MIN_HISTORY = 24
LAYER11_HISTORY_LIMIT = 240
LAYER11_BASELINE_WINDOW = 24
LAYER11_RECENT_WINDOW = 6
LAYER11_WARN_DISTANCE = 1.45
LAYER11_CONFIRM_DISTANCE = 1.90
LAYER11_MIN_MEAN_SHIFT = 0.12
LAYER11_CONFIRM_WINDOWS = 3
LAYER11_ADAPT_WINDOWS = 6

# Layer 12 — Recurring Context / Regime Memory (OBSERVE_ONLY).
# Remembers stable evidence-context prototypes after Layer 11 changes.
# Never creates/vetoes LONG/SHORT and never changes live thresholds.
LAYER12_REGIME_MEMORY_ENABLED = True
LAYER12_BOOTSTRAP_SNAPSHOTS = 12
LAYER12_RECUR_SIMILARITY = 0.88
LAYER12_NOVEL_CONFIRM_SNAPSHOTS = 4
LAYER12_MAX_PROTOTYPES = 8


# Layer 13 — Drift Attribution & Context Transition Brain (OBSERVE_ONLY).
# Explains confirmed Layer-11 shifts and learns sparse Layer-12 transitions.
# Never creates/vetoes LONG/SHORT and never changes live trading thresholds.
LAYER13_DRIFT_ATTRIBUTION_ENABLED = True
LAYER13_HISTORY_LIMIT = 240
LAYER13_ATTRIBUTION_BASELINE = 12
LAYER13_ATTRIBUTION_MIN_DELTA = 0.12
LAYER13_PRIMARY_DELTA = 0.20
LAYER13_TRANSITION_MIN_SAMPLES = 6


# Layer 14 — Adaptive Confidence Calibration Brain (OBSERVE_ONLY)
LAYER14_ADAPTIVE_CONFIDENCE_ENABLED = True
LAYER14_MIN_SAMPLES = 20
LAYER14_HISTORY_LIMIT = 400
LAYER14_TARGET_COVERAGE = 0.80
LAYER14_COVERAGE_WARN = 0.10
LAYER14_BRIER_WARN = 0.25
LAYER14_MISS_STREAK_WARN = 3

# Layer 15 — Event Sequence / Setup State Brain (OBSERVE_ONLY)
LAYER15_EVENT_SEQUENCE_ENABLED = True
LAYER15_MONDAY_SWEEP_ATR = 0.05
LAYER15_DISPLACEMENT_ATR = 0.45

# Layer 16 — Structured Intelligence Bus (OBSERVE_ONLY)
LAYER16_STRUCTURED_INTELLIGENCE_ENABLED = True

# Layer 17 — causal market-state graph. OBSERVE_ONLY.
LAYER17_MARKET_STATE_GRAPH_ENABLED = True

# Layer 18 — scenario integrity / causal reasoning. OBSERVE_ONLY.
LAYER18_SCENARIO_INTEGRITY_ENABLED = True

# Layer 19 — evidence independence / correlated-family audit (OBSERVE_ONLY)
LAYER19_EVIDENCE_INDEPENDENCE_ENABLED = True

# Layer 20 — final decision-readiness synthesis (OBSERVE_ONLY)
LAYER20_DECISION_READINESS_ENABLED = True

# Layer 21 — Unified Mathematical Core (OBSERVE_ONLY)
# Common coordinates for evidence, uncertainty, reliability and probability calibration.
# Never changes live direction, probability, thresholds, vetoes or Telegram output.
LAYER21_MATHEMATICAL_CORE_ENABLED = True
LAYER21_TARGET_EFFECTIVE_FAMILIES = 3.0
LAYER21_MIN_CALIBRATION_SAMPLES = 30

# Layer 22 — Mathematical Stability & Consensus (OBSERVE_ONLY)
LAYER22_MATHEMATICAL_STABILITY_ENABLED = True

# Layer 23 — Mathematical Confidence & Sensitivity (OBSERVE_ONLY)
LAYER23_MATHEMATICAL_CONFIDENCE_ENABLED = True
LAYER23_TARGET_EFFECTIVE_FAMILIES = 3.0
LAYER23_WEIGHT_STRESS_PCT = 15.0


# Layer 24 — Mathematical Resilience & Margin (OBSERVE_ONLY)
LAYER24_MATHEMATICAL_RESILIENCE_ENABLED = True
LAYER24_REFERENCE_MARGIN_PCT = 18.0


# Layer 25 — Evidence Information Value (OBSERVE_ONLY)
# Measures novelty/diversity of mathematical evidence; never changes live trading.
LAYER25_INFORMATION_VALUE_ENABLED = True
LAYER25_TARGET_INFORMATION_MASS = 2.0

# Layer 26 — Mathematical Coherence / Cross-Estimator Agreement (OBSERVE_ONLY)
LAYER26_MATHEMATICAL_COHERENCE_ENABLED = True
LAYER26_MAX_ESTIMATOR_GAP_PCT = 18.0
LAYER26_MAX_SCORE_DISPERSION_PCT = 16.0


# Layer 27 — Mathematical Uncertainty Budget (OBSERVE_ONLY)
LAYER27_UNCERTAINTY_BUDGET_ENABLED = True
LAYER27_UNCERTAINTY_WARN_PCT = 38.0
LAYER27_UNCERTAINTY_HIGH_PCT = 52.0


# Layer 28 — Mathematical Decision Margin (OBSERVE_ONLY)
LAYER28_DECISION_MARGIN_ENABLED = True
LAYER28_DIAGNOSTIC_BOUNDARY_PCT = 55.0
LAYER28_STRONG_MARGIN_PCT = 12.0


# Layer 29 — Mathematical Support Geometry (OBSERVE_ONLY)
# Diagnoses broad/balanced support versus concentration in a few coordinates.
LAYER29_SUPPORT_GEOMETRY_ENABLED = True
LAYER29_MIN_EFFECTIVE_DIMENSION_RATIO = 0.78
LAYER29_MAX_SUPPORT_SPREAD_PCT = 28.0
LAYER29_STRONG_GEOMETRY_PCT = 72.0

# Layer 30 — Mathematical Stack Consistency (OBSERVE_ONLY)
# Audits cross-layer invariants and contradictory derived diagnostics only.
LAYER30_STACK_CONSISTENCY_ENABLED = True
LAYER30_RELATION_TOLERANCE_PCT = 12.0
LAYER30_CONSISTENCY_WARN_PCT = 72.0
LAYER30_CONSISTENCY_STRONG_PCT = 88.0


# Layer 31 — Joint Mathematical Robustness (OBSERVE_ONLY)
# Stress-tests the whole derived stack under small simultaneous adverse perturbations.
LAYER31_JOINT_ROBUSTNESS_ENABLED = True
LAYER31_JOINT_STRESS_PCT = 8.0
LAYER31_ROBUST_FLOOR_PCT = 60.0
LAYER31_STRONG_ROBUSTNESS_PCT = 76.0
LAYER31_MAX_DEGRADATION_PCT = 10.0

# Layer 32 — Local Mathematical Stability (OBSERVE_ONLY)
# Tests whether the Layers 21–31 conclusion survives small mixed local perturbations.
LAYER32_LOCAL_STABILITY_ENABLED = True
LAYER32_LOCAL_PERTURBATION_PCT = 4.0
LAYER32_PRESERVE_RATIO = 0.94
LAYER32_WARNING_STABILITY_PCT = 72.0
LAYER32_STRONG_STABILITY_PCT = 88.0


# Layer 33 — Mathematical Dependency Audit (OBSERVE_ONLY)
# Leave-one-coordinate-out audit for hidden single-point dependency.
LAYER33_DEPENDENCY_AUDIT_ENABLED = True
LAYER33_MAX_SINGLE_INFLUENCE_PCT = 6.0
LAYER33_MAX_INFLUENCE_CONCENTRATION_PCT = 35.0

# Layer 34 — Recursive Mathematical Echo Guard (OBSERVE_ONLY)
# Prevents descendant meta-diagnostics from masquerading as independent support.
LAYER34_RECURSIVE_ECHO_GUARD_ENABLED = True
LAYER34_MAX_RECURSIVE_ECHO_PCT = 4.0
LAYER34_MAX_META_PRIMARY_GAP_PCT = 15.0

# Layer 35 — Mathematical Complexity Budget (OBSERVE_ONLY)
# Audits marginal diagnostic value versus redundancy/complexity of Layers 30–34.
LAYER35_COMPLEXITY_BUDGET_ENABLED = True
LAYER35_TARGET_MARGINAL_GAIN_PCT = 5.0
LAYER35_MAX_META_COMPLEXITY = 5.0
LAYER35_COMPLEXITY_PRESSURE_WARN_PCT = 70.0
LAYER35_COMPLEXITY_PRESSURE_HIGH_PCT = 88.0

# Layer 36 — Component Influence / Jackknife Audit (OBSERVE_ONLY)
LAYER36_COMPONENT_INFLUENCE_ENABLED = True
LAYER36_INFLUENCE_WARN_PCT = 7.0
LAYER36_INFLUENCE_HIGH_PCT = 12.0
LAYER36_DOMINANCE_SHARE_WARN_PCT = 32.0

# Layer 37 — Pairwise Interaction / Leave-Two-Out Audit (OBSERVE_ONLY)
# Detects hidden two-coordinate fragility without changing live decisions.
LAYER37_PAIRWISE_INTERACTION_ENABLED = True
LAYER37_PAIR_INFLUENCE_WARN_PCT = 10.0
LAYER37_PAIR_INFLUENCE_HIGH_PCT = 16.0
LAYER37_INTERACTION_EXCESS_WARN_PCT = 5.0
LAYER37_PAIR_DOMINANCE_WARN_PCT = 16.0

# Layer 38 — Coalition Robustness / Subset-Lattice Audit (OBSERVE_ONLY)
# Audits support breadth across all 4..9 coordinate coalitions; no live effect.
LAYER38_COALITION_ROBUSTNESS_ENABLED = True
LAYER38_MIN_COALITION_SIZE = 4
LAYER38_PRESERVE_RATIO = 0.88
LAYER38_MIN_PRESERVED_COALITIONS_PCT = 70.0
LAYER38_WARNING_ROBUSTNESS_PCT = 72.0
LAYER38_STRONG_ROBUSTNESS_PCT = 86.0

# Layer 39 — Coalition Marginal Attribution (OBSERVE_ONLY)
LAYER39_MARGINAL_ATTRIBUTION_ENABLED = True
LAYER39_DOMINANCE_SHARE_WARN_PCT = 24.0
LAYER39_DOMINANCE_SHARE_HIGH_PCT = 34.0
LAYER39_MIN_EFFECTIVE_ATTRIBUTION_RATIO = 0.68

# Layer 40 — Nonlinear Redundancy / Duplicate-Evidence Audit (OBSERVE_ONLY)
LAYER40_NONLINEAR_REDUNDANCY_ENABLED = True
LAYER40_REDUNDANCY_SCALE_PCT = 8.0
LAYER40_HIGH_SIMILARITY_PCT = 90.0
LAYER40_DUPLICATE_PAIR_WARN_PCT = 28.0
LAYER40_MIN_EFFECTIVE_EVIDENCE_RATIO = 0.62

# Layer 41 — Residual Information / Common-Mode Removal Audit (OBSERVE_ONLY)
LAYER41_RESIDUAL_INFORMATION_ENABLED = True
LAYER41_TARGET_RESIDUAL_RMS_PCT = 12.0
LAYER41_MIN_RESIDUAL_DIMENSION_RATIO = 0.55
LAYER41_MAX_RESIDUAL_DOMINANCE_PCT = 35.0

# Layer 42 — Downside Tail / Expected-Shortfall Audit (OBSERVE_ONLY)
LAYER42_DOWNSIDE_TAIL_ENABLED = True
LAYER42_TAIL_COORDINATES = 3
LAYER42_TAIL_FLOOR_PCT = 55.0
LAYER42_MAX_TAIL_GAP_PCT = 18.0
LAYER42_SEVERE_COORDINATE_PCT = 40.0

# Layer 43 — Downside/Upside Asymmetry Audit (OBSERVE_ONLY)
LAYER43_ASYMMETRY_ENABLED = True
LAYER43_WING_COORDINATES = 3
LAYER43_MAX_DOWNSIDE_ASYMMETRY_PCT = 16.0
LAYER43_MAX_SEMIDEVIATION_RATIO = 1.55
LAYER43_BALANCE_WARN_PCT = 68.0

# Layer 44 — Robust Aggregator Agreement (OBSERVE_ONLY)
# Checks estimator sensitivity across mean/median/trimmed/winsorized aggregation.
LAYER44_AGGREGATOR_AGREEMENT_ENABLED = True
LAYER44_TRIM_COORDINATES = 1
LAYER44_MAX_ESTIMATOR_SPREAD_PCT = 8.0
LAYER44_MAX_ESTIMATOR_MAD_PCT = 3.0
LAYER44_AGREEMENT_WARN_PCT = 72.0

# Layer 45 — Final Mathematical Consensus (OBSERVE_ONLY)
# Terminal integrity diagnostic. No direction/threshold/veto/Telegram effect.
LAYER45_FINAL_CONSENSUS_ENABLED = True
LAYER45_MAX_COORDINATE_SPREAD_PCT = 32.0
LAYER45_MAX_COORDINATE_MAD_PCT = 12.0
LAYER45_CONTRADICTION_PENALTY = 0.18
LAYER45_CONSENSUS_WARN_PCT = 68.0
LAYER45_CONSENSUS_STRONG_PCT = 82.0

# Briefing-only currency strength: minimum short-vs-long H1 score change shown as ↑/↓.
# Trading modules keep using canonical STRENGTH_LOOKBACK above.
BRIEFING_STRENGTH_TREND_EPS = 0.025

# Trap intelligence extension (2026-10-06). Internal context only; no standalone alerts.
# Thresholds are intentionally conservative and operate on CLOSED H1 candles.
GIANT_EXHAUSTION_ENABLED = True
GIANT_EXHAUSTION_MIN_RANGE_ATR = 1.55
GIANT_EXHAUSTION_MIN_BODY_ATR = 1.05
GIANT_EXHAUSTION_MIN_PRIOR_RUN_ATR = 0.75
GIANT_EXHAUSTION_MAX_FOLLOW_THROUGH_ATR = 0.18
OUTSIDE_DOUBLE_TRAP_ENABLED = True
OUTSIDE_DOUBLE_TRAP_MIN_RANGE_ATR = 0.85
OUTSIDE_DOUBLE_TRAP_CONFIRM_BODY_ATR = 0.20

# System Validation Brain — passive post-trade audit only.
SYSTEM_VALIDATION_BRAIN_ENABLED = True

# Weekly Rhythm projection (downstream only; never affects detection/direction)
WEEKLY_RHYTHM_PROJECTION_MIN_MATH_QUALITY = 65
WEEKLY_RHYTHM_W1_RANGE = 0.55
WEEKLY_RHYTHM_W2_RANGE = 0.85
WEEKLY_RHYTHM_W3_RANGE = 1.15
WEEKLY_RHYTHM_PROJECTION_SNAP_RANGE = 0.12
WEEKLY_RHYTHM_PROJECTION_ATR_PER_H4 = 0.28

# Pair Character — dynamic per-pair behaviour profile. OBSERVE_ONLY initially.
# No permanent stereotypes: profile is recomputed from CLOSED H1 candles.
PAIR_CHARACTER_OBSERVE_ONLY = True
PAIR_CHARACTER_LOOKBACK_H1 = 120
PAIR_CHARACTER_MIN_H1 = 48

# Pair Character Matrix v2 — quantitative, closed-H1, context-only.
# ER horizons: 8H / 24H / 72H. Hurst remains one bounded vote, not a signal.

# HMM Regime Context v1 — causal closed-H1, OBSERVE_ONLY.
HMM_REGIME_STATES = 3
HMM_REGIME_MIN_SAMPLES = 72
HMM_REGIME_LOOKBACK_H1 = 240
HMM_REGIME_LIVE_EFFECT = 0

# HMM V2 observation bridge: persists causal H1 context for later calibration only.
HMM_OBSERVATION_LOG = True
HMM_OBSERVATION_LIVE_EFFECT = 0

# HMM V3 calibration layer — walk-forward diagnostics, strictly OBSERVE_ONLY.
HMM_CALIBRATION_ENABLED = True
HMM_CALIBRATION_MIN_TRANSITIONS = 120
HMM_CALIBRATION_DIRICHLET_PRIOR = 2.0
HMM_CALIBRATION_LIVE_EFFECT = 0

# HMM V4 final adaptive context — calibrated metadata/reliability, still direction-neutral.
HMM_ADAPTIVE_EMPIRICAL_HALF_LIFE = 240
HMM_ADAPTIVE_LIVE_EFFECT = 0


# Короткий оценщик преимущества. Карточка только если условный сдвиг H1 больше издержек.
# Это не прогноз дня и не разрешение увеличить риск.
EDGE_ESTIMATOR_ENABLED = True
EDGE_MIN_BARS = 140
EDGE_TRAIN = 120
EDGE_EMBARGO = 6
EDGE_SPREAD_PIPS = 1.2
EDGE_FEE_RETURN = 0.0
EDGE_MIN_EDGE = 0.0
EDGE_MIN_HOLDOUT = 0.0
EDGE_RISK_FRACTION = 0.005
EDGE_MAX_DRAWDOWN = 0.08
EDGE_ALLOW_WHEN_MUTED = False
EDGE_MAX_CARDS_PER_H1 = 1  # Stage31: не более 1 карточки EDGE (аналитика) за H1; 0 = без лимита
# OBSERVE_ONLY: parallel calibration candidates. These do not change Telegram decisions.
EDGE_CALIBRATION_OBSERVE_ONLY = True
EDGE_CALIBRATION_WINDOWS = (120, 240, 480)
EDGE_CALIBRATION_EMBARGOS = (1, 3, 6)
EDGE_CALIBRATION_RECENT = 100

# ── SP500 book-logic parity layer for Forex (2026-10-27) ────────────────
# Soft shared context only. These layers do not create their own signals/targets.
MARKET_DIRECTION_REGIME_ENABLED = True
WEEKLY_BIAS_CONTEXT_ENABLED = True
STRATEGY_BOOK_POLICY_ENABLED = True

# Forex briefing strength quality (display only; trading 4H strength unchanged).
# At session opening, refuse to present stale or cross-pair-misaligned H1 values.
BRIEFING_STRENGTH_MAX_CLOSED_H1_AGE_MINUTES = 45
# Fixed anchor in percentage points of raw basket strength for the DISPLAY INDEX.
# This is a presentation heuristic, not a probability or calibrated indicator.
BRIEFING_STRENGTH_INDEX_SCALE_PCT = 0.50

# Informational watch of S1/S2/R1/R2 frozen on delivery of a session briefing.
# Does not affect Levels alerts, Navigator, Master or Killer.
BRIEF_LEVEL_WATCH_ENABLED = True
BRIEF_LEVEL_WATCH_HOURS = 18


# ── Stage 24: revived OBSERVE_ONLY diagnostics (never change signals) ───────
DIAGNOSTICS_OBSERVER_ENABLED = True
DIAGNOSTICS_JOURNAL_MAX_BYTES = 5_000_000
MODULE_REPLAY_STEP_H1 = 12
MODULE_REPLAY_MAX_POINTS = 24

# Этап 26 · исправления совместимости Claude + проверка старых/новых правил.
# Каждый флаг можно временно отключить для воспроизводимого сравнения на истории.
PHASE_EXITED_RANGE_DEDUP = True
NAVIGATOR_PATTERN_MEASURED_FROM_EXTREME = True
NAVIGATOR_FIB_BASE_FROM_LEG_ORIGIN = True
NAVIGATOR_MODULE_TARGETS_MIN_DISTANCE = True
FIBONACCI_PROJECTION_FROM_PULLBACK_EXTREME = True
BRIEFING_STATE_D1_NEUTRAL_BRANCHES = True
BRIEFING_RELATION_TO_HEADLINE = True

# Этап 26: ранее скрытые значения по умолчанию. Введены явно без изменений логики.
LEVEL_BREAK_BUFFER_ATR = 0.12
LEVEL_BREAK_BUFFER_ZONE = 0.15
LEVEL_BREAK_CLOSE_EDGE_MAX = 0.40
LEVEL_BREAK_MIN_BODY_ATR = 0.25
LEVEL_BREAK_SPREAD_MULTIPLIER = 2.5
LEVEL_DEFAULT_SPREAD_PIPS = 1.5
LEVEL_ESTIMATED_SPREAD_PIPS = {}
LEVEL_LOCK_STALE_SECONDS = 600
ECHO_SWEEP_MAX_DISTANCE_ATR = 1.5
POST_SIGNAL_M15_CONTROL_ENABLED = LIQUIDITY_POST_SIGNAL_M15_CONTROL_ENABLED
KILLER_FAMILY_FRESHNESS_SECONDS = {"D1": 36*3600, "H4": 12*3600,
                                  "H1": 4*3600, "M15": 90*60, "M5": 30*60}

# Этап 26: одно ценовое место не показываем дважды с противоречивым статусом.
BRIEFING_LEVELS_NO_OVERLAP = True


# Этап 27A — независимые флаги отката, не меняют Master/Killer/ATR/H1-close.
STAGE27A_OWNER_CHAT_GUARD = True
STAGE27A_SOURCE_IDENTITY_SINGLE_TABLE = True
STAGE27A_MODULE_EVENT_TIME = True
STAGE27A_MODULE_PENDING_TTL = True
STAGE27A_REQUIRE_EVENT_TIME = False  # Второй этап после Railway-логов по всем источникам.
STAGE27A_NEW_FVG_INFO_ONLY = True
STAGE27A_DIAGNOSTICS_BASKET_VECTOR = True
STAGE27A_UNIFIED_JOURNAL_CLEANUP = True
UNIFIED_JOURNAL_KEEP_ROTATED = 6
MODULE_PENDING_MAX_H1 = 2

# ── Этап 27B · реальные опоры/проекции, CRT, контроль потолка качества ───────
STAGE27B_PATTERN_ANCHORS_FROM_CARD = True
STAGE27B_FIB_TARGETS_FROM_CARD = True
STAGE27B_CRT_SETUP_INTEGRITY = True
CRT_MAX_CONFIRM_AFTER_SWEEP_H1 = 3
# 0.35 ATR keeps the existing H1 CRT regression case valid (0.40 ATR left);
# changing it to 0.50 requires replay against true closed H1 outcomes.
CRT_MIN_REMAINING_ATR = 0.35
STAGE27B_MODULE_QUALITY_CAP_AFTER_GUARD = True
STAGE27B_ZIGZAG_PIVOT_OBSERVE_ONLY = True


# Этап 27C — антидубли и корректность брифингов. True = новая логика.
STAGE27C_PHASE_CROSS_TF_DEDUP = True
PHASE_EXIT_MEMORY_H1 = 72
STAGE27C_LIQUIDITY_POOL_CONSUMED_ONCE = True
LIQUIDITY_POOL_MEMORY_H1 = 72
STAGE27C_NEWS_EVENT_CLASSIFICATION = True
STAGE27C_STRENGTH_RANK_WORDING = True
STAGE27C_BRIEFING_PARTIAL_TREND_BONUS = True
STAGE27C_LEVELS_FILTER_BEFORE_SLICE = True

# Этап 27D — защита Railway Volume. Только журналы OBSERVE_ONLY, не торговые пороги.
STAGE27D_JOURNAL_PROTECTION = True  # False: возврат к прямой записи без ротации.
STAGE27D_JOURNAL_SEGMENT_BYTES = 32_000_000  # Новый активный сегмент: до ~32 МБ.
STAGE27D_COMPRESS_NEW_SEGMENTS = True  # Проверенное SHA256+gzip-сжатие новых ротаций.
STAGE27D_AUTO_COMPRESS_MAX_BYTES = 128_000_000  # Старые огромные файлы НЕ сжимать автоматически.
STAGE27D_DISK_RESERVE_BYTES = 200_000_000  # При нехватке места приостановить только некритичные записи.


# Этап 27E: только РУЧНОЙ экспорт и сжатие устаревших ротированных JSONL.
# Без внешнего HTTPS PUT + обратной полной GET/SHA256 проверки удаление запрещено.
STAGE27E_ENABLE_MANUAL_OPERATIONS = True  # False полностью блокирует export и compact
STAGE27E_MIN_FREE_RESERVE_BYTES = 300_000_000  # Не расходовать последние 300 МБ тома

# Этап 28A: устранение устаревших событий и повторов, откат по одному флагу.
STAGE28_EVENT_CURRENT_H1_ONLY = True
STAGE28_CRT_PATH_TO_LAST_H1 = True
STAGE28_PENDING_TTL_ALL_SOURCES = True
STAGE28_RETIRE_EXPIRED_EVENTS = True

# Этап 28 A5/A6 — вложенные фазы и повторное снятие уже использованного пула.
# Независимые флаги отката, торговые пороги Master/Killer/ATR не изменяются.
STAGE28_PHASE_NESTED_AND_STORED_DEDUP = True
STAGE28_LIQUIDITY_REARM_BY_NEW_LEVEL = True

# Этап 28 · B/C: независимые флаги отката; базовые торговые пороги не изменены.
STAGE28_QUALITY_CAP_REMAINING = True
STAGE28_HS_HEIGHT_AT_HEAD = True
STAGE28_CRT_EXPLICIT_TR1_SL = True
STAGE28_ZIGZAG_PULLBACK_INFO_ONLY = True
STAGE28_NEWS_RATE_CLASSIFICATION = True
STAGE28_SOURCE_LEVELS_INFO_MARKERS = True
STAGE28_ZIGZAG_PHASE_TF_LABEL = True
STAGE28_ORDER_BLOCK_QUALITY_FLOOR = True
ORDER_BLOCK_MIN_EVENT_QUALITY = 74  # Этап 28 · C3

# Этап 28D: точная подпись эвристических баллов вместо ложной статистической вероятности.
STAGE28D_SCENARIO_SCORE_WORDING = True

# Этап 28E — объединять смежные S/R/Z только в изображении и подписи брифинга.
# Фактические зоны Levels, сигналы и SQLite-наблюдение НЕ изменяются.
STAGE28E_ADJACENT_ZONES_DISPLAY_ONLY = True  # False: прежнее отображение.

# Этап 29A — привязка CRT к реальной закрытой свече подтверждения и
# память фактически доставленного снятия ликвидности, включая заменённые setups.
STAGE29_CRT_EVENT_TIME_FROM_CONFIRM = True  # False: прежнее время последней H1.
STAGE29_LIQUIDITY_RECORD_FROM_PENDING = True  # False: прежний commit через setups.
STAGE29_PENDING_SETUP_ACK_PROTECT = True  # ATS/SMC: не удалять setup до подтверждения доставки.

# Этап 28F: только ручная диагностика на реальных OHLC и проверка W1.
# НЕТ автоизменения порогов, весов, Master/Killer, W1-свечей или журналов.
STAGE28F_CALIBRATION_DIAGNOSTICS = True  # False: скрыть ручной расчёт Disbalance.
STAGE28F_W1_FINALITY_DIAGNOSTICS = True  # False: скрыть W1-сверку.
STAGE28F_CALIBRATION_MAX_ANCHORS = 96  # Ограничение CPU при ручном replay по архиву.

# Этап 28G · только ручные наблюдательные проверки; торговые пороги не меняются.
STAGE28G_PDH_PDL_TIMEBASE_AUDIT = True
STAGE28G_STORAGE_GROWTH_AUDIT = True  # создаёт ТОЛЬКО маленький файл снимков, не трогает архивы


# Этап 29B — независимый откат, без изменения Master/Killer, H1 или журналов.
STAGE29_NAVIGATOR_SOURCE_TR1_WINS = True  # Приоритет собственной TR1 над близким свингом H4/D1.
STAGE29_PDH_AUDIT_SAME_DATE = True  # Только диагностическая D1 той же даты NY-сессии.
STAGE29_ZIGZAG_INFO_ACK = True  # Подтверждать успешную отправку INFO-карточки ZigZag.
STAGE29_CALIBRATION_ALL_HOURS = True  # Последовательный replay с сохранением курсора.
STAGE29_CALIBRATION_BATCH_ANCHORS = 96  # Не более H1-якорей за одну ручную команду.
STAGE29_CALIBRATION_TIME_BUDGET_SECONDS = 20  # Ограничение обработки Railway.


# Этап 29C — наблюдение без изменения сигналов, целей, ATR и H1-close.
STAGE29_RAW_QUALITY_JOURNAL = True  # Исходные баллы до потолка, только в журнале решений.
STAGE29_EVENT_TIME_MISSING_OBSERVE = True  # Один диагностический лог на пару/источник/H1.
STAGE29_PENDING_STALE_H1_OBSERVE = True  # Наблюдаем старые pending, пока TTL=2 сохранён.
# STAGE27A_REQUIRE_EVENT_TIME оставлен False до подтверждения полных живых логов.


# Этап 29D: устойчивость картинок паттернов в брифинге (только представление).
STAGE29D_BRIEFING_OHLC_FALLBACK = True  # Не выдумывать фигуру: обзор реальных закрытых OHLC.
STAGE29D_BRIEFING_IMAGE_DIAGNOSTICS = True  # Последний исход картинки в /pattern_image_status.


# Этап 29E: закрытие замечаний B1/B2/C3/C4. Все изменения обратимы.
STAGE29E_CRT_LOW_RR_INFO = True  # R:R до собственной TR1 <1 => аналитика, не торговый сигнал.
CRT_MIN_RR_TO_TR1 = 1.0  # До исходной границы CRT, без замены TR1/SL.
STAGE29E_CRT_INFO_ACK = True  # Подтверждать pending только после успешной отправки INFO.
STAGE29E_CONSOLIDATION_QUALITY_CAP95 = True  # Единый потолок 95 до/после lifecycle.
STAGE29E_H1_ONLY_PENDING_0 = True  # Только проверенные H1-источники; M15/M5 прежний TTL.
STAGE29E_STRICT_EVENT_TIME = True  # Без проверяемого времени закрытия не выпускать торговую карточку.
STAGE29E_QUALITY_JOURNAL_TAIL_BYTES = 4000000  # Читать только хвост активного журнала, без архивов.


# Этап 30A — только наблюдение за активной старшей фигурой и пояснение
# конфликтов в брифинге. Не меняет отбор/доставку сигналов, TR, Master/Killer.
STAGE30_PATTERN_SENIOR_CONTEXT = True  # False: не вычислять активные старшие фигуры.
STAGE30_PATTERN_BRIEFING_VERDICT = True  # False: текст брифинга побайтно как до 30A.
PATTERN_SENIOR_ACTIVE_BARS = {"W1": 2, "D1": 3, "H4": 6, "H1": 8}
# Этап 30A-FIX (Claude, 27.11.2026). Каждый флаг False = поведение как до исправления.
STAGE30A_CAPTION_VERDICT = True  # A1: «Ведущая/Контекст/Вывод» попадают в подпись брифинга.
STAGE30A_LEADER_NO_CANDLES = True  # A2: свечной паттерн не становится ведущей фигурой.
STAGE30A_ONE_LEVEL_MAP = True  # B1: блок Echo/Pivot берёт те же уровни, что и доска.
STAGE30A_MATRIX_BAND_ROUNDED = True  # B3: подпись матрицы по напечатанному баллу.
STAGE30A_DIVERGENCE_RU = True  # B4: дивергенция по-русски, без кодов.
STAGE30A_PIVOT_SIDE_GUARD = True  # B5: пройденная зона Next Pivot без направления.
STAGE30A_ECHO_BADGE_THRESHOLD = True  # B6: Echo ниже ECHO_MIN_CONFIDENCE без цвета.
STAGE30A_ONE_STRENGTH_GAP = True  # B7: один порог «сила против» для лидера и прогноза.
# Этап 30B (Claude, 27.11.2026): торговая часть шаблона 30 (П2–П4).
STAGE30B_PATTERN_ROLE_CARD = True  # П2: строки «Старшая фигура / Роль / Предел отката», штраф отката.
PATTERN_COUNTER_SENIOR_PENALTY = 8  # П2: минус к уверенности фигуры-отката против старшей.
STAGE30B_PATTERN_BREAK_AS_INFO = True  # П2: «ВОЗМОЖНЫЙ СЛОМ» идёт как наблюдение, не сделка.
STAGE30B_NAVIGATOR_PULLBACK_CAP = True  # П3: Навигатор не ставит цели за предел отката.
STAGE30B_PATTERN_TF_PRIORITY = True  # П4: на пару сначала роль и старший TF, потом качество.
# Stage44: длинная карточка — фото с компактной подписью (решение, уровни, отмена),
# полный текст идёт ОТВЕТОМ на это фото. False = прежняя заглушка + отдельный текст.
STAGE44_COMPACT_PHOTO_CAPTION = True
STAGE44_DETAILS_AS_REPLY = True
# Stage45: связка H4 (контекст) → H1 (карточка паттерна) → M15 (точка входа).
# После отправки карточки H1/H4 бот ждёт ретест зоны уровня и закрытую M15-свечу
# разворота в сторону карточки. M15 сам направление не выбирает.
# "off" — выключено; "observe" — только логи PATTERN_M15_* и журнал; "send" — сообщения.
PATTERN_M15_ENTRY_MODE = "observe"
PATTERN_M15_ENTRY_TFS = ("H4", "H1")      # от каких карточек ищем вход по M15
PATTERN_M15_ALL_SOURCES = True            # 45b: и для карточек ВСЕХ модулей (Killer, OB, уровни, QM…)
PATTERN_M15_INCLUDE_CANDLES = False       # одиночные японские свечи не уточняем
PATTERN_M15_ZONE_ATR = 0.25               # зона ретеста = уровень ± 0.25 ATR ТФ фигуры
PATTERN_M15_MAX_DIST_ATR = 1.0            # дальше 1 ATR от уровня — не догоняем
PATTERN_M15_MIN_BODY_ATR = 0.30           # тело M15-триггера ≥ 0.30 ATR(M15)
PATTERN_M15_STOP_BUFFER_ATR = 0.10        # стоп за экстремумом ретеста + 0.1 ATR(M15)
PATTERN_M15_FRESH_MINUTES = 20            # триггер только на свежей закрытой M15
PATTERN_M15_MAX_HOURS = {"H1": 6, "H4": 16}  # сколько часов ждём ретест
PATTERN_M15_REQUIRE_H4 = True             # структура H4 против — входа нет
PATTERN_M15_COOLDOWN_MINUTES = 120        # антиспам: пара+сторона
PATTERN_M15_NOTIFY_CANCEL = True          # в режиме send: «сценарий снят»
PATTERN_M15_NOTIFY_EXPIRY = False         # в режиме send: «вход не состоялся»
PATTERN_M15_HISTORY_MAX = 300
# Этап 30C (Claude, 30.11.2026) — аудит брифинга 30.11 09:00. Только отображение.
# Каждый флаг False = поведение как до 30C.
STAGE30C_LEVEL_MAP_FREEZE = True  # C1: первый снимок уровней на (пара, H1) не перезаписывается.
STAGE30C_DIVERGENCE_SIDE = True  # C2: SMT по-русски + «за/против сценария» в прогнозе.
STAGE30C_PIVOT_IN_ZONE = True  # C3: цена уже в зоне Next Pivot → без стрелки направления.
STAGE30C_WEAK_ECHO_NO_THESIS = True  # C4: слабое Echo (< ECHO_MIN_CONFIDENCE) не задаёт «основной» сценарий отката.
STAGE30C_BOARD_NO_REVIVE = True  # C5: доска не возвращает направление, снятое вето ZigZag H4.
STAGE30C_LEADER_REASONS = True  # C6: кандидат в лидеры — сначала с направлением сессии; причина блокировки названа.

# Stage31 audit fixes
STAGE31_KILLER_EVENT_TIME = True  # KILLER-карточка получает время закрытия H1, иначе её всегда блокировал release guard

# Этап 32 (Claude, 30.11.2026) — аудит доработок 30C + 31. Флаг False = как до этапа 32.
STAGE32_CALENDAR_FAIL_CLOSED = True  # B1: недоступный календарь ≠ «новостей нет»; Master/KILLER не выпускают вход; кэш прошлой недели не используется
STAGE32_LEVEL_MAP_PREFER_SYNCED = True  # A1: проверенная карта уровней заменяет непроверенную первую на той же H1
STAGE32_ATS_H1_BIAS_SCORE = True  # A2: ATS +5 только при H1 за, 0 при нейтральном, −6 при H1 против; строка «H1-уклон»
STAGE32_ATS_MICRO_WORDING = True  # A3: «M15/M5: СОГЛАСОВАНО» только при реальном согласии
STAGE32_OB_BODY_DIRECTION_OBSERVE = True  # A4: лог OB_REACTION_AGAINST_BODY, если H1 реакции против направления
STAGE32_OB_BODY_DIRECTION_BLOCK = True   # A4: запрет включён в Stage107 (наблюдали с 30.11)
STAGE32_SMT_TIME_ALIGN = True  # C1: SMT сравнивает одинаковые часы; при рассинхроне пира — без SMT
STAGE32_SMT_REQUIRE_RECLAIM = True  # C1: SMT «подтверждена» только после возврата цены внутрь диапазона
STAGE32_BRIEF_INVALIDATION = True  # B2: строки «Отмена …» в доске, прогнозе и Next Pivot (только отображение)
STAGE32_INVALIDATION_BUFFER_ATR = 0.12  # B2: буфер за свингом ZigZag, как *_INVALIDATION_ATR модулей
STAGE32_FORECAST_VETO_NOTES = True  # B3: прогноз помечает конфликт ZigZag H4 / новости; при конфликте балл ≤ 55
STAGE32_FORECAST_CONFLICT_MAX = 55

# Этап 35 (Claude, 02.12.2026) — идеи из ZhuLinsen/daily_stock_analysis (MIT).
# Всё в режиме наблюдения: считает и пишет в лог, сигналы не меняет.
# A. Исход реальной карточки: TR1 и уровень отмены, которые ушли в Telegram.
STAGE35_CARD_OUTCOME_ENABLED = True   # False = журнал как до этапа 35 (только стандартный тест ±ATR)
STAGE35_CARD_OUTCOME_MAX_H1 = 24      # горизонт проверки TR1/отмены, торговые H1
STAGE35_CARD_STOP_BASIS = "close"     # "close" = отмена по закрытию H1 (как в карточках), "wick" = по тени
# B. Байесовский вес модулей по журналу (только отчёт: лог, /module_weights, недельный журнал).
STAGE35_MODULE_WEIGHTS_ENABLED = True
STAGE35_MODULE_WEIGHTS_IN_WEEKLY = True
STAGE35_WEIGHT_MIN_SAMPLES = 30       # до 30 завершённых сигналов вес строго 1.00
STAGE35_WEIGHT_PRIOR_STRENGTH = 30.0  # «фора» в сигналах на уровне безубытка
STAGE35_WEIGHT_MIN = 0.83
STAGE35_WEIGHT_MAX = 1.2
STAGE35_WEIGHT_LOOKBACK_DAYS = 90
# C. Антиспам поверх event ID и кулдауна семейства.
STAGE35_NOISE_GUARD_ENABLED = True
STAGE35_NOISE_GUARD_ENFORCE = False   # True = блокировать; сейчас только лог NOISE_GUARD_OBSERVE
STAGE35_NOISE_PAIR_SIDE_COOLDOWN_MIN = 60   # та же пара+направление от любого модуля
STAGE35_NOISE_FLIP_GUARD_MIN = 120          # противоположное направление по той же паре
STAGE35_NOISE_MAX_CARDS_PER_HOUR = 4        # скользящий час, KILLER не считается (KILLER_BYPASS_HOURLY_CAP)
STAGE35_NOISE_TEXT_DEDUP_HOURS = 24

# Этап 36 (Claude, 02.12.2026) — подсчёт семейств KILLER / Master. Флаг False = как до этапа 36.
STAGE36_TITLE_FAMILY_FIRST = True      # K1: семейство по заголовку карточки (FIB + SMC больше не «Liquidity»)
STAGE36_RANGE_PHASE_FAMILY = True      # K2: в KILLER «ВЫХОД ИЗ ФАЗЫ» (накопление/распределение) = семейство Levels
STAGE36_KILLER_TF_CONTRACT = True      # K3: срок жизни факта по TF источника, а не по первому слову D1/H4 в тексте
STAGE36_KILLER_OUTCOME_BY_FAMILIES = True  # K4: в дневном журнале итог 6H1 отклонённых по числу семейств

# ── ЭТАП 37 (02.12.2026) — исправления по аудиту этапов 35–36 ──
STAGE37_CARD_CLOSE_TP_FIRST = True         # отмена по закрытию: касание TR1 в той же H1 = TP (было AMBIGUOUS)
STAGE37_MASTER_TITLE_FAMILY_FIRST = False  # Master считает семейства как до этапа 36 (True = как в KILLER)
STAGE37_KILLER_FIB_SMC_DEDUP = True        # FIB + SMC не голосует второй раз, если его снятие/OB уже есть отдельно

# ── ЭТАП 38 (Claude, 02.12.2026) — аудит KILLER. Флаг False = как до этапа 38 ──
STAGE38_KILLER_SOURCE_FAMILY = True          # Levels «УДЕРЖАНИЕ», «ЛОЖНЫЙ ПРОБОЙ», «СМЕНА РОЛИ» получают семейство по модулю-источнику
STAGE38_KILLER_EVENT_TIME_FRESHNESS = True   # срок жизни факта от закрытия свечи события, а не от последнего повтора карточки
STAGE38_KILLER_SHADOW_NEXT_GATES = True      # кандидат без 1 семейства проходит остальные фильтры в тени (только журнал)

# ── ЭТАП 39 (Claude, 02.12.2026) — KILLER-3 / KILLER-4: карточки-наблюдения ──
# Полный KILLER (5 семейств, балл 84) не изменён. 3–4 семейства дают отдельную
# карточку «НАБЛЮДЕНИЕ · НЕ ВХОД», если: засчитаны только факты H1 и старше,
# H1 и H4 оба в сторону сценария, пройдены ловушки/новости/поздний вход/маршрут.
# M15/M5 показываются, но не решают. False = как до этапа 39.
KILLER_TIERS_ENABLED = True
KILLER_TIER_MIN_FAMILIES = 3        # 3 = KILLER-3 и KILLER-4; 4 = только KILLER-4
KILLER_TIER4_SCORE_MIN = 50         # Stage109: было 74 (см. README_STAGE109)
KILLER_TIER3_SCORE_MIN = 40         # Stage109: было 64 — его проходили 2 кандидата из 31
KILLER_TIER_MAX_PER_H1 = 3          # не больше 3 наблюдений за час по всем парам
KILLER_TIER_COOLDOWN_H1 = 4         # та же пара+сторона не чаще раза в 4 H1 (кроме роста 3 -> 4)

# ── ЭТАП 40 (Claude, 03.12.2026) — на картинке KILLER рисуются совпавшие семейства ──
STAGE40_KILLER_FAMILY_CHART = True   # зоны/уровни каждого семейства + легенда «какие семейства совпали»

# ── ЭТАП 41 (Claude, 03.12.2026) — аудит KILLER-3/4 и картинки Imbalance/Disbalance ──
STAGE41_TIER_FOR_FULL_REJECTS = True   # 5+ семейств, не прошедшие только балл 84 или M15/M5, дают наблюдение KILLER-5
STAGE41_TIER_SCORE_HTF_ONLY = True     # балл наблюдения без веса семейств, найденных только на M15/M5
STAGE41_TIER_LTF_FRESH_SOFT = True     # запоздавшие M15/M5 не отменяют наблюдение (пока H1 свежая)
STAGE41_INFO_CARD_IMAGES = True        # карточки «📖 АНАЛИТИКА» (Imbalance «НОВАЯ FVG» и др.) с картинкой
STAGE41_MODULE_IMAGE_FALLBACK = True   # Imbalance/Disbalance: картинка из сохранённого состояния, если карточка пришла из очереди

# ── ЭТАП 42 (03.12.2026): полный аудит KILLER ─────────────────────────────
STAGE42_STRUCTURE_SHIFT_TF = True        # смена структуры через CISD/MSS на M15/M5 больше не считается фактом H4
STAGE42_PRECISION_ZONE_TF = True         # OTE+CE с зоной из карточки M15/M5 — семейство M15/M5, не H1
STAGE42_TIER_SCORE_NO_LTF_VOTES = True   # балл KILLER-3/4/5 без голосов M15/M5 (+1.5 за каждый)
STAGE42_KILLER_FULL_COOLDOWN = True      # полный KILLER: та же пара+сторона не чаще раза в 4 H1 (кроме роста семейств)
KILLER_FULL_COOLDOWN_H1 = 4
STAGE42_OUTCOME_OLDEST_FIRST = True      # журнал: исходы 6H1 сначала для старых кандидатов (не теряются)
KILLER_OUTCOME_BATCH_PER_H1 = 40         # сколько исходов 6H1 считать за одну H1 (было 20)
STAGE42_TIER_STATS_COOLDOWN = True       # статистика наблюдений без повторов той же пары в окне 4 H1

# ── Stage43: исправления по аудиту 03.12.2026. False = прежнее поведение. ──
STAGE43_MEMORY_CACHE_WEEK_CHECK = True     # A1: события прошлой недели в памяти ≠ «календарь готов»
STAGE43_NEWS_FAIL_BACKOFF = True           # A2: после сбоя FF не долбить его каждым вызовом
NEWS_FAIL_RETRY_MINUTES = 3                # A2: пауза между повторами (FF режет >2 запросов за 5 мин)
STAGE43_MASTER_SKIP_KILLER_FAMILY = True   # B1: KILLER не добавляет фантомное семейство в Master
STAGE43_KILLER_KEEPS_CONTEXT_PENALTIES = True  # B2: при KILLER не платим бонусы дважды, но штрафы остаются
STAGE43_MASTER_DEDUP_PENALTIES = True      # B3: одно противоречие = один штраф (LTF, старшие ТФ)
STAGE43_MASTER_GRADED_TF_POINTS = True     # B4: 0/3 ТФ не получает баллы как 2/3

# ── Stage46: один сигнал = одна ветка в Telegram ──
# Фото с короткой подписью (решение, качество и статус Навигатора, уровни, TR1,
# новости) + ОДИН ответ на фото: разбор без повторов + сопровождение Навигатора.
# False — как в этапе 44 (фото, ответ с полной карточкой, Навигатор отдельно).
STAGE46_ONE_THREAD = True

# ── Stage46b: цель ближе отмены — не сделка ──
# RR = (расстояние до TR1 Навигатора) / (расстояние до уровня отмены источника,
# того же, по которому Навигатор снимает сценарий). Ниже порога — карточка не уходит.
# "enforce" — блокировать (для источников из FINAL_RR_ENFORCE_SOURCES, остальные — только лог);
# "observe" — только лог FINAL_RR_OBSERVE; "off" — выключено.
FINAL_RR_GATE_MODE = "enforce"
FINAL_RR_ENFORCE_SOURCES = ("ПАТТЕРН ПОДТВЕРЖДЁН",)   # пусто () — блокировать для всех модулей
FINAL_MIN_RR_TR1 = 1.0

# ── Этап 48 — аудит KILLER по журналу 03.12 ─────────────────────────────
STAGE48_KILLER_NO_DOUBLE_COUNT = True   # факт Hunter, ставший семейством, не даёт второй бонус (+7 структура, +2 D/S, +4 OTE)
STAGE48_KILLER_DS_SAME_SIDE = True      # Demand/Supply засчитывается семейством только в сторону кандидата
STAGE48_TIER_LINE_ALWAYS = True         # в журнале всегда строки KILLER-5/4/3, даже с нулём
STAGE48_KILLER_ORIGIN_LINE = True       # журнал: какие семейства пришли из карточек модулей, какие только из Hunter
STAGE48_JOURNAL_REAL_PROGRESS = True    # журнал: «ранний вход/остаток 100%» больше не берётся из маршрута Навигатора, который всегда начинается с 0%
STAGE49_MODULE_FUNNEL = True            # дневная воронка по каждому модулю: нашёл → H1 → фильтры → отправлено + причина остановки


# ── ЭТАП 49 (Claude, 04.12.2026) — разбор KILLER-3 AUD/USD SHORT 12:00 ────────
# Карточка вышла в 12:00 (Amsterdam), а в 14:30 был NFP — внутри окна оценки 6H1.
# Уровень отмены 0.65746 стоял ВНУТРИ своей же зоны Levels/POC 0.65700–0.65815:
# обычный ретест зоны, давшей сценарий, отменял его. Пара НЕ перевёрнута.
STAGE49_NEWS_HORIZON = True
KILLER_TIER_NEWS_HORIZON_MINUTES = 360   # KILLER-3/4/5: HIGH-новость в ближайшие 6 H1 -> нет карточки
KILLER_FULL_NEWS_HORIZON_MINUTES = 240   # полный KILLER: HIGH-новость в ближайшие 4 H1 -> отказ
STAGE49_TIER_GEOMETRY = True
STAGE49_TIER_MAX_ZONE_DISTANCE_ATR = 1.0 # цена ушла от зоны семейств дальше 1 ATR -> ждать ретест, не карточка
STAGE49_TIER_STOP_BUFFER_ATR = 0.25      # отмена переносится за зону семейств + 0.25 ATR
STAGE49_TIER_MIN_RR_TR1 = 0.6            # после переноса TR1/риск ниже 0.6 -> карточки нет

# Stage51 (2026-12-06) — микроаудит структуры графика. Откат любого пункта: False.
STAGE51_PROTECTED_SWING_FINAL_ONLY = True   # защищённый swing / «Отмена» только по ПОДТВЕРЖДЁННОМУ свингу
STAGE51_ENSEMBLE_REJECT_IS_FORMING = True   # пара HH/HL без ансамбля 2/3 = RANGE, а не старая противоположная сторона
STAGE51_HTF_GATE_FAIL_CLOSED = True         # нет уровня/H1 → смена структуры старшего ТФ не подтверждается
STAGE51_CISD_SERIES_ANCHOR = True           # уровень CISD = open первой свечи серии, а не последней

# Stage50/52 — отчёты (OBSERVE_ONLY). Флаги раньше жили только как default в getattr.
STAGE50_FUNNEL_LATE_BLOCK = True      # воронка: блок маршрута/антишума после фильтров = «после фильтров: причина»
STAGE50_CARD_TIGHT_STOP_ATR = 0.25    # веса модулей: «стопов уже N ATR»

# ── Stage53 (06.12.2026): микроаудит 26 пунктов. Откат любого пункта: False / 0.
STAGE53_MASTER_PENALTIES_AFTER_CAP = True    # Master: штрафы контекста/режима/истощения после потолка 94, а не до него
STAGE53_STRUCTURE_FIRST_CLOSE_ONLY = True    # MSS/CHOCH: только ПЕРВОЕ закрытие за уровнем, без повторов 2–4 H1 подряд
STAGE53_CISD_SWEEP_BASE_BARS = 20            # CISD: пул ликвидности = экстремум 20 закрытых баров до окна снятия (0 = старые 6)

# ── Stage54 (06.12.2026): помодульный аудит, раунд 1. Откат любого пункта: False.
STAGE54_SWING_PROFILE_FINAL_LEG = True       # профиль свинга по последней ЗАВЕРШЁННОЙ ноге, а не по растущей
STAGE54_HMM_STRICT_NEXT_H1 = True            # калибровка HMM: переход только H1 → следующий торговый H1 (без дыр и дублей)
STAGE54_PARAMETER_SNAPSHOT_BY_ID = True      # журнал решений: id снимка параметров вместо 35 КБ чисел в каждой строке

# ── Stage55 (06.12.2026): раунд 2 — математические слои 21–24 и их вход (Layer 16). Только OBSERVE_ONLY.
STAGE55_L16_CONTEXT_SIDE_FROM_ALIGNMENT = True  # L16: P/D и маршрут ERL несут сторону своего модуля (премиум для LONG = против), а не всегда «за»
STAGE55_L16_BUS_BOTH_SIDES = True               # L16: шина модулей отдаёт события обеих сторон, встречные модули больше не теряются
STAGE55_L21_TF_WEIGHTED_CONFLICT = True         # L21: конфликт и энтропия с весами ТФ (как в L22–24), M5 ≠ H4
STAGE55_L21_BRIER_SKILL_BASE_RATE = True        # L21: навык Brier против базовой частоты попаданий, а не против 0.25
STAGE55_L24_SIGNED_MARGIN = True                # L24: запас доказательств со знаком (перевес ПРОТИВ кандидата = 0, а не «запас»)

# Stage56 — помодульный аудит, раунд 2 (завершение). Откат любого пункта: False.
STAGE56_ELLIOTT_FINAL_PIVOTS_ONLY = True        # Эллиотт: растущий последний свинг ZigZag (final=False) не считается концом волны
STAGE56_ZZ_CORRECTION_FINAL_PIVOTS_ONLY = True  # A-B-C/HH-HL H1: растущий свинг = кандидат, а не «подтверждённая опора»
STAGE56_L25_ALIGNED_INFORMATION = True          # L25: масса/разнообразие только по фактам ЗА кандидата; перевес против = OPPOSED_INFORMATION
STAGE56_NEWS_PCT_SURPRISE_PP = True             # Новости: сюрприз для значений в % — в п.п. (как CPI), а не относительный 4%
NEWS_PCT_MIN_SURPRISE_PP = 0.05                 # п.п.: минимальный сюрприз для %-релизов (безработица 4.1 vs 4.0 = 0.1 → направленный)
STAGE56_CAPTION_SINGLE_VALUE_ROWS = True        # Подпись брифинга: одна строка «Текущая зона/Поддержка/Сопротивление/…», без двух разных статусов

# Stage57 — раунд 3: математические слои 15, 26–45 (только телеметрия журнала, на сделки не влияют)
STAGE57_L26_SAME_QUANTITY_ESTIMATORS = True     # L26: сравнивать долю «за» L21 (1−conflict) с постериором L23 вне 80% полосы, а не сжатую shadow с несжатым постериором
STAGE57_L45_AGREEMENT_AS_PENALTY = True         # L45: согласие агрегаторов L44 только вычитает (≤ LAYER45_AGREEMENT_PENALTY), а не 24% уровня
LAYER45_AGREEMENT_PENALTY = 0.10                # макс. вычет L45 при полном несогласии агрегаторов
STAGE57_L28_SMOOTH_MARGIN = True                # L28: запас = 0.5+0.5·tanh(raw/strong) вместо линейной шкалы, которая упиралась в 0
STAGE57_L27_TRUE_WEAKEST_LINK = True            # L27: LOCAL_WEAK_LINK по самой слабой координате, а не по наибольшему взвешенному вкладу

# Stage58 — раунд 4: зоны и стратегии (OB, Breaker, Mitigation, BPR, Imbalance, CRT, Quasimodo)
STAGE58_ZONE_REACTION_STATELESS_TOUCH = True    # Общая реакция зоны: без сохранённого касания ищем первое касание в окне max_touch_age (иначе Recovery Closure у OB/MB был недостижим)
STAGE58_OB_IMPULSE_CLOSE_TIMEBASE = True        # OB H4: ретест и окно реакции M15 начинаются с ЗАКРЫТИЯ импульсной H4, а не с её открытия
STAGE58_IMBALANCE_QUALITY_FROM_BASE = True      # Imbalance: бонусы контекста считаются от базового качества FVG, без накопления при каждой перепроверке
STAGE58_IMBALANCE_PENDING_EXPIRY = True         # Imbalance: непрошедшая фильтры реакция ждёт не больше N баров, потом нужна новая реакция
IMBALANCE_REACTION_MAX_PENDING_BARS = 3         # баров ТФ зоны после реакции, пока ждём OHLC/контекст
STAGE58_BPR_REACTION_LIFETIME = True            # BPR: зона живёт BPR_MAX_REACTION_AGE_BARS после образования, потом «ЗОНА УСТАРЕЛА»
BPR_MAX_REACTION_AGE_BARS = 48                  # H1-баров жизни зоны BPR для реакции
STAGE58_BPR_CONTEXT_ROLE_ONLY = True            # BPR в Master/брифинге/Next Pivot: голос только в роли зоны (поддержка/сопротивление), как у карточки
STAGE58_QM_EXTREME_INTEGRITY = True             # Quasimodo: «голова» должна оставаться экстремумом до слома MSS; сетап, уже сломанный за экстремум, не сохраняется
STAGE58_CRT_SWEEP_BAR_TARGET_CHECK = True       # CRT: свеча манипуляции, которая уже коснулась противоположной границы, = цель выполнена, не сетап

# ── Stage59 / раунд 5: ZigZag, Liquidity Sweep, Structure/D-S ──
STAGE59_ZIGZAG_TENTATIVE_BREAK_ONLY = True      # ZigZag: формирующийся свинг решает структуру, только если уже ломает прошлый экстремум (HH/LL); формирующийся HL/LH ждёт подтверждения
STAGE59_ZIGZAG_FINGERPRINT_FINAL = True         # ZigZag: отпечаток карточки по окончательным экстремумам; продление той же ноги не создаёт «СТРУКТУРА ПРОДОЛЖЕНА»
STAGE59_ZIGZAG_DURATION_FINAL_LEGS = True       # ZigZag: окно движения считается только по завершённым ногам
STAGE59_LIQUIDITY_FRESH_POOL_ONLY = True        # Liquidity Sweep: пул, через который цена уже проходила после его образования, — не ликвидность (снятие только первое)
STAGE59_DS_FLIP_RETEST_AFTER_BREAK_CLOSE = True # Demand/Supply flip: первый ретест ищется после ЗАКРЫТИЯ пробойной свечи (94% «ретестов» находились внутри неё)
STAGE59_DS_SPENT_FLIP_NOT_BLOCKING = True       # Demand/Supply: использованный/проваленный flip не скрывает свежую зону той же стороны
STAGE59_DS_SPENT_FLIP_FALLTHROUGH = True        # ... и не возвращается как «актуальная зона», если свежей зоны на этом ТФ нет
STAGE59_LIQUIDITY_NEAREST_DIRECTIONAL = True    # Liquidity map: «ближайший BSL» только выше цены, «ближайший SSL» только ниже (было по модулю расстояния)

# ── Stage60 (07.12.2026): контрольный аудит Stage53–59 + раунд 6 (Patterns) ──
STAGE60_SWEPT_CONTEXT_FRESH_POOL_ONLY = True    # Liquidity map → ICT route/Silver Bullet/Echo: пул, уже снятый ДО окна статуса, не «sweep» (как карточка Liquidity Sweep Stage59)
STAGE60_PATTERN_BOS_REQUIRES_STRUCTURE = True   # Patterns: BOS только при установленной HH/HL или LH/LL; без структуры пробой не выпускается в обе стороны
STAGE60_PATTERN_SOLDIERS_FIRST_ONLY = True      # Patterns: «Три солдата/вороны» — одна карточка на движение; 4-я свеча той же серии не даёт новую фигуру
STAGE60_PATTERN_MEASURED_HEIGHT_FROM_CARD = True  # Patterns: поздний вход и цель старшей фигуры считают ту же высоту, что карточка (шея→голова/дальняя вершина)
STAGE60_PATTERN_HARMONIC_NOT_SENIOR = True      # Patterns: гармоника не «старшая фигура» (у неё нет измеренной цели; раньше подставлялось ±1 ATR)

# ── Stage61 (07.12.2026): раунд 7 — Silver Bullet, Echo, Pair Character, AMD, Pullback ──
STAGE61_SB_FRESH_POOL_ONLY = True               # Silver Bullet: sweep только по пулу, который ещё не снимали (как Liquidity Sweep F59-4 / swept_context F60-1)
STAGE61_SB_WINDOW_FROM_LAST_CLOSED_M5 = True    # Silver Bullet: окно по последней ЗАКРЫТОЙ M5, а не по часам сканера (последняя M5 окна 10:55 закрывается в 11:00)
STAGE61_SB_MAX_BAR_LAG_MIN = 15                 # ... и старше 15 мин после закрытия M5 данные не используются
STAGE61_SB_FVG_MIDDLE_DISPLACEMENT = True       # Silver Bullet: FVG вокруг displacement-свечи 2 (классика ICT), а не только когда displacement = свеча 3
STAGE61_SB_FILL_BAR_STOP_GUARD = True           # Silver Bullet: свеча входа, достающая стоп, = сетап уже провален
STAGE61_SB_TARGET_BEYOND_REACHED = True         # Silver Bullet: цель — пул дальше уже достигнутого экстремума (снятый пул не цель)
STAGE61_SB_NO_DOUBLE_SWEEP_VOTE = True          # Silver Bullet: тот же снятый пул из liquidity_map не второе подтверждение
STAGE61_ECHO_EFFECTIVE_SAMPLE = True            # Echo: доля аналогов должна быть значима по n_eff (кластеры без перекрытия будущего окна)
STAGE61_ECHO_EFFECTIVE_Z = 1.28                 # ... z для 90% односторонней границы
STAGE61_PCM_CONSISTENT_HISTORY = True           # Pair Character: история той же оценкой, что текущее значение (ER72, окно AC), без текущего бара
STAGE61_PCM_AC_WINDOW = 72                      # ... окно лаг-1 автокорреляции (текущее и история)
STAGE61_AMD_STRUCTURE_IN_WINDOW = True          # AMD: CHoCH/MSS ищется на закрытых H1/M15/M5 между манипуляцией и выходом (не только последняя свеча в момент скана)
STAGE61_AMD_FIRST_EXIT_ONLY = True              # AMD: выход — первое закрытие H1 за противоположной границей
STAGE61_AMD_MANIPULATION_EXTREME_HELD = True    # AMD: экстремум манипуляции не обновлён до выхода

# ── Stage62 (07.12.2026): раунд 8 — Master и Killer (+ перепроверка F53-1, F54-1, F59-5, F59-6) ──
STAGE62_MASTER_PROFILE_FOR_SIDE = True          # Master: профиль свинга (+4/−3) считается для стороны Master, а не для стороны ZigZag (знак был обратным в ~29% проверок)
STAGE62_DS_FLIP_CONFIRM_SAME_BAR = True         # Demand/Supply: подтверждённый flip виден всем модулям до следующей закрытой свечи (Continuation «съедал» его до Killer)
STAGE62_LIQUIDITY_CURRENT_PRICE = True          # Liquidity Context: остаток пути до ERL от текущей цены (M15/H1), а не от закрытия H4 до 4 ч назад
STAGE62_PATH_DELTA_NO_RESIDUAL = True           # Path Quality в Master/Killer: без остатка ERL (он уже в Liquidity Context −8/−12) — один факт, один штраф
STAGE62_KILLER_QUALITY_COUNTED_FAMILIES = True  # Killer: средняя оценка карточек только по засчитанным семействам (без схлопнутых OB/FVG/сессии/Fib)

# ── Stage63 (07.12.2026): раунд 9 — Navigator и Release Guard ──
STAGE63_NAV_PULLBACK_KEEPS_ROUTE = True    # «ОТКАТ… СДЕЛКУ НЕ СНИМАЕМ» больше не закрывает маршрут
STAGE63_NAV_POST_ENTRY_BARS = True         # цели/откат/M15-контроль только по свечам после входа
STAGE63_GUARD_SHARED_INVALIDATION = True   # Release Guard читает «Отмена…» единым парсером
STAGE63_NAV_SHARED_INVALIDATION = True     # Navigator: стоп модуля → край зоны → ключевой уровень
STAGE63_NAV_PIVOT_MIN_TR1 = True           # Next Pivot ближе NAVIGATOR_MIN_TR1_ATR не становится TR1
STAGE63_NAV_CARD_FIELDS = True             # прогресс и режим маршрута читаются из карточки правильно

# Stage64 — раунд 10: movement_progress / trade_lifecycle (07.12.2026)
STAGE64_MOVEMENT_FRESH_TARGETS = True      # цели TR H4/D1 и «встречный пул» — только не пройденные ценой экстремумы
STAGE64_LIFECYCLE_SNAPSHOT_CLOCK = True    # сессия Lifecycle по времени снимка, а не по часам сервера (C62-1)
STAGE64_LIFECYCLE_LATE_REASONS = True      # «движение уже растянуто» → СОПРОВОЖДЕНИЕ с русским текстом

# Stage65 — раунд 11: ohlc_movement и контекстные кирпичики (07.12.2026)
STAGE65_PROPULSION_DEPARTURE_RETEST = True # Propulsion: «ретест» только после ухода цены от блока (≥ PROPULSION_DEPARTURE_ATR); закрытие сквозь блок на ретесте = встречная реакция
PROPULSION_DEPARTURE_ATR = 0.25            # ... на сколько ATR цена должна уйти за дальний край блока до ретеста
STAGE65_IDM_FINAL_LEVEL = True             # IDM: только окончательный свинг ZigZag; уровень, пробитый закрытием, = BROKEN (нейтрально), а не «не снят» (−3)
STAGE65_IRL_CURRENT_PRICE = True           # HTF IRL: расстояние и сторона от текущей цены (M15/H1), заполнение FVG проверяется и по H1 после закрытия H4/D1
STAGE65_ERL_WICK_TAKEN = True              # ERL: цель, снятая тенью последней свечи, больше не «впереди»
STAGE65_INSIDE_BAR_CLOSE_TIME = True       # Inside Bar: свежесть по времени ЗАКРЫТИЯ свечи события; внутри ТФ — самое новое событие

# Stage66 — раунд 12: levels (08.12.2026)
STAGE66_LEVELS_NO_CONTINUATION_INVALID = True  # Levels: продолжение после «удержания» больше не делает уровень «недействительным» (было в 85% удержаний) и не расходует его
STAGE66_LEVELS_FLIP_FAILURE_INVALID = True     # Levels: удержание/ретест/смена роли отменяются, когда H1 закрылась обратно за дальним краем зоны (с запасом пробоя)
STAGE66_LEVELS_ROLE_ZONE_LIVE = True           # Levels: зона после смены роли снова даёт отбой (раньше после «роль изменена» уровень не видел ни отбоя, ни пробоя)
STAGE66_LEVELS_BOUNCE_APPROACH_SIDE = True     # Levels: отбой только при подходе со стороны роли (свеча, пришедшая из-за зоны, — это пересечение, а не отбой)
STAGE66_LEVELS_CLUSTER_SPAN = True             # Levels: кластер одного ТФ не шире допуска слияния и LEVEL_MAX_ZONE_PIPS (цепочка растягивала зону D1 до 8 ATR H1)

# Stage67 — раунд 13: next_pivot_projection / market_direction_regime / signal_context (08.12.2026)
STAGE67_PIVOT_ORIGIN_INTACT = True         # Next Pivot: нет проекции, пока закрытие за точкой начала ноги (лой/хай ещё формируется; было 10% проекций со стороной против цены)
STAGE67_UNIFIED_PIVOT_SIDE = True          # Единый график сессии: Pivot без стороны (ничья / зона пройдена) не рисуется красным маршрутом к «ОСНОВАНИЮ»; пройденная зона — серым
STAGE67_KAMA_FILTER = True                 # Adaptive Direction (KAMA): направление только при наклоне AMA > KAMA_FILTER_F × σ(изменений AMA за 20 баров) — фильтр Кауфмана; иначе структурный bias
KAMA_FILTER_F = 0.5                        # ... множитель фильтра (Кауфман: 0.1 быстрый … 1.0 медленный)
STAGE67_CONTEXT_OPPOSITE_TIE = True        # Signal Context: точная ничья LONG/SHORT одной пары (структура, ТФ, качество) — обе стороны снимаются, а не первая по порядку сканеров
STAGE67_CONTEXT_OPPOSITE_JOURNAL = True    # Signal Context: союзники вытесненной стороны тоже записываются в журнал как BLOCKED/opposite_weaker

# Stage68 — раунд 14: smart_money_62_26 / daily_high_low / disbalance / fib_smc (08.12.2026)
STAGE68_SMC6226_POOL_PIVOT = True          # 62-26: снятый уровень = подтверждённый свинг (фрактал 2+2), а не лой/хай соседней свечи (было 67% сетапов)
STAGE68_SMC6226_BOS_FIRST_CLOSE = True     # 62-26: MSS — первое закрытие за уровнем; если структуру сломала свеча без displacement, сетапа нет
STAGE68_PDHL_SWEEP_FIRST_TAKE = True       # PDH/PDL: «СНЯТИЕ И ВОЗВРАТ» только если уровень ещё не снимали после закрытия дня (79% карточек были повторными)
STAGE68_PDHL_FRESH_TR1 = True              # PDH/PDL: TR1 — только H4/D1 экстремум, который цена ещё не проходила (60% TR1 были пройдены)
STAGE68_PDHL_CONTEXT_STATE = True          # PDH/PDL контекст Master: «возвращён» — пока цена по ту сторону; пройденный уровень не «не снят»
STAGE68_DISBALANCE_FINAL_SWING_BOS = True  # Disbalance: BOS только через подтверждённый свинг, ещё не пробитый закрытием (51% — формирующийся свинг)
STAGE68_FIBSMC_CONFIRMED_PULLBACK_LEG = True  # Fib+SMC: импульс = предыдущая нога, когда откат уже записан ZigZag как новый свинг
STAGE68_FIBSMC_DEEP_SINCE_END = True       # Fib+SMC: закрытие за 85% с конца импульса отменяет сетап (было: только последние 4 H1)
STAGE68_FIBSMC_OB_IN_LEG = True            # Fib+SMC: OB — встречная свеча внутри импульса, перекрывающая OTE (было: свеча самого отката)
STAGE68_FIBSMC_H1_KEY = True               # Fib+SMC: ключ сетапа по подтверждающей H1 (было: по M15 — новый ключ каждые 15 минут)
# --- Stage69 · раунд 15: consolidation_zone / accumulation_distribution / chain_entries / retest_confirmation
STAGE69_CZ_AGE_FROM_LAST_SEEN = True        # Consolidation: возраст зоны — от последнего подтверждения сканером, а не от первого (85% выходов отсекались как «старая зона»)
STAGE69_CZ_ARMED_H1_CONFIRM = True          # Consolidation: M15-выход в начале часа ждёт закрытия своей H1 (раньше подтверждались только выходы последней M15 часа)
STAGE69_CZ_QUALITY_ON_SUCCESS = True        # Consolidation: бонус ликвидности к качеству — только при отправке (раньше копился при каждой отклонённой попытке)
STAGE69_CZ_REARM_H1_INSIDE = True           # Consolidation: зона снова «заряжена» только после закрытия H1 внутри коробки (2 M15 внутри — обычный ретест; повтор той же карточки через 1–5 ч)
STAGE69_CZ_ONE_CARD_PER_EXIT = True         # Consolidation: перекрывающиеся зоны одного выхода дают одну карточку (старший ТФ/качество)
STAGE69_PHASE_INVALIDATE_OPPOSITE = True    # Накопление/распределение: фаза снимается, когда цена закрепилась за ПРОТИВОПОЛОЖНОЙ границей (44% выходов приходили из коробки, пробитой в другую сторону сотни часов назад)
PHASE_INVALID_OPPOSITE_H1 = 3               # столько закрытых H1 подряд за противоположной границей = фаза сломана (1–2 — допустимый spring/UTAD)
PHASE_INVALID_OPPOSITE_WIDTH = 1.0          # или одно закрытие H1 дальше 1.0 ширины диапазона за противоположной границей
STAGE69_PHASE_AGE_FROM_LAST_SEEN = True     # Накопление/распределение: выход — только пока сканер видит фазу; через PHASE_MAX_AGE_H1 после последнего подтверждения фаза закрывается
PHASE_MAX_AGE_H1 = 72
STAGE69_CHAIN_BOS_FIRST_CLOSE = True        # Chain Entries: BOS — первое закрытие за свингом (23% BOS были повторным закрытием после уже состоявшегося пробоя)
STAGE69_CHAIN_RETEST_AFTER_BOS_CLOSE = True # Chain Entries: для H4-структуры ретест — только H1 после закрытия H4-свечи BOS (6 из 8 H4-входов были самой пробойной свечой)
STAGE69_RETEST_BOS_FIRST_CLOSE = True       # Structural Retest: тот же BOS, что Chain Entries — только первое закрытие за свингом (21% BOS были повторными)
STAGE69_RETEST_AFTER_BOS_CLOSE = True       # Structural Retest: для H4 «удержание» и ретест — только H1 после закрытия H4-свечи BOS; возраст — по закрытым H1, а не по числу сканов
STAGE69_RETEST_ONE_PENDING = True           # Structural Retest: пока карточка сетапа не доставлена, тот же сетап не выдаёт вторую карточку

# ── Stage70 · раунд 16: Turtle-контекст / MMM / макрореакция / ATS (наблюдение) ──
STAGE70_TURTLE_ACTIVE_POOL = True           # Turtle: оценивается уровень, с которым цена работает (тест в окне памяти), а не самый «ранговый» за 5.6 ATR; уровень, пробитый до окна памяти, — не «принятие пробоя» (−4 направлению)
STAGE70_MACRO_ATR_SKIP_WEEKEND = True       # Макрореакция: ATR до релиза — по 15 ТОРГОВЫМ H1 (раньше календарные часы: у релизов понедельника до ~13:00 UTC ATR не было, выходная котировка поставщика могла войти в окно)
STAGE70_MACRO_OVERLAP_EDGE = True           # Макрореакция: релиз сразу перед началом окна выборки учитывается как пересечение для первых событий окна
STAGE70_DOL_AHEAD_ONLY = True               # Draw on Liquidity: цель — только пул ВПЕРЕДИ цены (7.6% целей были старым уровнем позади цены, все давали +2 Master / +1 брифинг / +2 Echo)

# ---- Stage71 · доработка C70-1 (ATS) и C70-2 (Turtle на H1) ----
STAGE71_ATS_REJECTION_BAR_TRIGGER = True    # ATS: подтверждение — закрытие H1 за противоположным краем sweep-свечи (пробой rejection/kangaroo-свечи), если он ближе уровня структуры; уровень структуры остаётся на карточке как следующая отметка (было 0 подтверждений из 46 кандидатов)
STAGE71_TURTLE_H1_LIFECYCLE = True          # Turtle-контекст: весь цикл пробоя (acceptance 2 закрытия, reclaim, Plus One, Wyckoff test) — по закрытым H1, а не M15 (правило «решают H1/H4, M15 — только вход»)

# ── Stage72 · раунд 17: setup_memory / multi_tf_narrative / weekly_rhythm_context ──
STAGE72_SETUP_MEMORY_REPLAY_OUTCOMES = True # Setup Memory: исходы берутся из decision_replay.jsonl (8 закрытых H1 после решения); в decision_journal.jsonl mfe_atr никогда не пишется — модуль всегда отвечал «недостаточно истории» (балл Master/Killer ±2 был мёртв)
SETUP_MEMORY_HORIZON_H1 = '8'               # ... горизонт исхода (созревает только при 8 непрерывных H1)
SETUP_MEMORY_OUTCOME_TAIL_ROWS = 12000      # ... сколько последних строк decision_replay.jsonl читать (кэш по mtime/size)
STAGE72_SETUP_MEMORY_WILSON = True          # Setup Memory: ±2 только если и точечная оценка (≥65% / ≤35%), и односторонняя 95% граница Уилсона по ту же сторону от 50% (4 из 5 = 80% — не доказательство)
SETUP_MEMORY_WILSON_Z = 1.645
STAGE72_WR_ISO_WEEKDAY = True               # Ритм недели: дни недели по ISO (1=ПН). «Модель недели» сдвигалась на день (экстремум ПН → «ВТОРНИК»), «ПЯТНИЦА_ПОДВЕДЕНИЕ_ИТОГА» ставилась в четверг
STAGE72_WR_TRAP_FULL_RUN = True             # Ритм недели: 2+ закрытия H4 за диапазоном ПН–ВТ подряд = принятие; возврат после принятия больше не называется «ловушкой» (счёт шёл только вперёд от последнего закрытия)
STAGE72_WR_DROP_TRUNCATED_WEEK = True       # Ритм недели: самая ранняя неделя загрузки (обрезана лимитом 250 H4) не входит в медиану нормального недельного диапазона

# ── Stage73 · раунд 18: C72-1 + trading_intelligence_context / baskerville_context / pump_dump_context / pattern_failure_context ──
STAGE73_NARRATIVE_M15_TRIGGER_ONLY = True    # Multi-TF Narrative (C72-1): триггер — только M15; M5 показывается в тексте, но не голосует (одна закрытая M5 меняла балл Master/Killer 0↔−5 / 0↔+3 за 5 минут)
STAGE73_TI_NO_DOUBLE_COUNT = True            # Торговый контекст: снятие экстремума/провал свечной идеи/баланс/растянутость и аукцион уже идут в балл через Candle Context и Auction — в дельту ТК больше не входят (остаются в тексте)
STAGE73_BASKERVILLE_STABLE_ARM = True        # Баскервиль: уровни фиксируются при постановке, возраст — в закрытых H1 от бара постановки, реакция — лучшее закрытие с постановки; раньше скользящее 12-барное окно перевзводило сценарий каждый час и проглатывало сам провал
BASKERVILLE_REACTION_ATR = 1.5               # ... «реакция состоялась» = лучшее закрытие ≥ 1.5 ATR H1 от закрытия постановки (было 0.35% цены ≈ 3 ATR H1 на EUR/USD)
BASKERVILLE_MAX_AGE_H1 = 24                  # ... сценарий снимается, если за 24 закрытых H1 нет ни реакции, ни провала
STAGE73_PUMP_DUMP_EMPIRICAL_IMPULSE = True   # Pump/Dump: «аномальный импульс» = выше 90-го перцентиля той же меры по истории пары (1.35 ATR за 3 H1 выполнялось ~50% часов, ±2 Killer — каждый ~8-й час)
PUMP_DUMP_IMPULSE_QUANTILE = 0.90
PUMP_DUMP_QUANTILE_HISTORY = 240
PUMP_DUMP_QUANTILE_MIN_SAMPLE = 60
STAGE73_PF_CONSECUTIVE_RUN = True            # Провал паттерна: «2 возврата» = 2 закрытия подряд за триггером до текущего бара, а не сумма всех закрытий с подтверждения
STAGE73_RETEST_TOLERANCE_IN_CONTRACT = True  # (C69-1) общий контракт «настоящего слома» принимает ретест в пределах допуска самого модуля (Chain 0.22 ATR, Structural Retest 0.18 ATR); строгое касание уровня отклоняло 40 из 102 ретестов Chain Entries

# ── Stage74 · доработка C73-1..C73-4 (Баскервиль / Торговый контекст / Pump-Dump / Провал паттерна) ──
STAGE74_BASKERVILLE_RESTORE = True           # Баскервиль (C73-1): после рестарта/деплоя сценарий восстанавливается по закрытым H1 (повтор автомата за последние MAX_AGE+EXTRA часов); раньше взведённый сценарий терялся, а уже отработанный эпизод мог взвестись заново
BASKERVILLE_RESTORE_EXTRA_H1 = 48            # ... запас часов сверх BASKERVILLE_MAX_AGE_H1 при восстановлении (реплей: 48 → 388/388 точек рестарта совпали с непрерывной работой; 6 → 367/388 — «отработанный» эпизод старше окна взводился заново)
STAGE74_TI_PULLBACK_SPLIT = True             # Торговый контекст (C73-2): слабый дрейф против сделки — «ОТКАТ», а не «КОНТРОЛИРУЕМЫЙ»; +5 только «ОТКАТ К УРОВНЮ» (закрытие у прошлого свинга H1 на защитной стороне), вдали от уровня 0
TI_CONTROLLED_MIN_DIRECTIONAL = 0.15         # ... «контролируемый» = направленное тело 5 H1 ≥ +0.15 ATR по сделке
TI_ENTRY_LEVEL_ATR = 0.6                     # ... «у уровня входа» = закрытие в пределах 0.6 ATR от непробитого фрактала 2/2
TI_ENTRY_LEVEL_LOOKBACK = 40                 # ... фракталы ищутся в последних 40 H1
STAGE74_PUMP_DUMP_EXTERNAL_RAID = True       # Pump/Dump (C73-3): рейд = импульс снял внешний непробитый свинг (фрактал 2/2 до импульса), возврат = закрытие обратно за этот уровень; событие живёт до PUMP_DUMP_EVENT_LIFE_H1, пока возврат держится
PUMP_DUMP_POOL_LOOKBACK = 48                 # ... свинги-пулы ищутся в 48 H1 до импульса
PUMP_DUMP_EVENT_LIFE_H1 = 2                  # ... сколько закрытых H1 событие остаётся в силе (было 1; 4 давало ±2 Killer в 4.3% часов, 2 — 2.7%)
STAGE74_PF_WINDOW_HOURS = True               # Провал паттерна (C73-4): фигура H4/D1/W1 учитывается, только если её бар подтверждения закрылся не раньше PATTERN_FAILURE_MAX_AGE_H1 закрытых H1 назад (было 8 баров своего ТФ: у W1 — 8 недель)
PATTERN_FAILURE_MAX_AGE_H1 = 120             # ... ≈ одна торговая неделя

# ── Stage75 · раунд 19: POC / классические Pivot / цикл сессии / MTF-сила валют ──
STAGE75_SESSION_RANGE_BY_AGE = True          # Цикл сессии (C75-3): диапазон сессии сравнивается с прошлыми диапазонами пары из ТОГО ЖЕ числа закрытых H1 (перцентиль), а не с фиксированными 1.05/1.35 ATR: 2 H1 почти всегда «узкие», 8 H1 — почти никогда
SESSION_CYCLE_ACCUM_MAX_PCT = 0.25           # ... НАКОПЛЕНИЕ: диапазон не выше 25-го перцентиля (и эффективность < 0.45)
SESSION_CYCLE_EXPANSION_MIN_PCT = 0.50       # ... РАСШИРЕНИЕ: не ниже 50-го перцентиля (и эффективность ≥ 0.48)
SESSION_CYCLE_BALANCE_MIN_PCT = 0.40         # ... БАЛАНС: не ниже 40-го перцентиля (и эффективность < 0.35)
SESSION_CYCLE_MIN_HISTORY_WINDOWS = 60       # ... меньше окон истории — прежние пороги в ATR
STAGE75_POC_PRIOR_PROFILE = True             # POC (C75-1): профиль строится по H1 ДО бара реакции (detect) и до двух оцениваемых закрытий (Режим направления: «принятие выше/ниже value»); раньше бар-подтверждение сам двигал POC/VA к себе
STAGE75_POC_SYMMETRIC_TIES = True            # POC (C75-2): при равных весах POC — ближайшая к центру диапазона ячейка, Value Area расширяется в обе стороны (раньше: нижняя цена и сторона вверх — зеркальный рынок давал не зеркальный профиль)
STAGE75_POC_NAKED_BY_DAY = True              # POC (C75-4): Naked POC — по завершённым торговым дням Forex (смена дня 22:00 UTC), а не по 24-часовым кускам, отсчитанным от последнего бара (их границы сдвигались каждый час)
POC_NAKED_MIN_DAY_H1 = 12                    # ... день короче 12 закрытых H1 профиль не даёт

# ── Stage76 · C72-2: Multi-TF Narrative без двойного счёта ──
STAGE76_NARRATIVE_W1_ONLY = True             # Narrative (C72-2): в балл Master/Killer идёт только W1. Согласие D1/H4/H1 и M15 Master и Killer уже считают сами (senior/junior); +3 «согласован» / −4 «конфликт» / −5 «каскад» платили за него второй раз. Состояние и текст остаются прежними
NARRATIVE_W1_WITH_DELTA = 1                  # ... W1 по направлению сигнала
NARRATIVE_W1_AGAINST_DELTA = -2              # ... W1 против направления (штраф сильнее бонуса, как было и раньше: +3 против −4/−5)

# ── Stage77 · Раунд 20: fibonacci_grid, edge_estimator, briefing_level_watch, information_flow, livermore ──
STAGE77_FIB_INVALIDATE_BEYOND_START = True    # Fibonacci: сетка недействительна, если откат прошёл 100% импульса (лой ниже начала LONG / хай выше начала SHORT), в том числе тенью свечи реакции
STAGE77_EDGE_CAUSAL_PREDICT_SCALE = True      # EDGE: x последнего часа нормируется так же, как при подгонке (σ 24 доходностей ДО него); раньше σ включала сам последний доход
STAGE77_LEVEL_WATCH_CLOSE_CONFIRM = True      # Сопровождение брифинга: вторая H1 подтверждает пробой закрытием за зоной (+буфер) любого цвета; пересечение после брифинга не теряется, если промежуточная H1 осталась за зоной
STAGE77_TELEMETRY_PER_SIDE = True             # Телеметрия Layer 9 (information_flow) и Layer 11–13: история отдельно для пары+стороны (раньше LONG и SHORT одного скана чередовались в одной истории пары)
STAGE77_PRECISION_OTE_INVALIDATE = True      # Precision Entry (класс F77-1): OTE импульса, начало которого уже пройдено после его конца, не считается (reason impulse_invalidated, балл 0)

# ── Stage78 · Раунд 21: bot.py (проводка и доставка) + notification_guard (антиспам) ──
STAGE78_TRADE_SEND_ISOLATED = True           # bot.py (F78-1): ошибка Telegram на одной торговой карточке больше не обрывает весь скан — остальные пары, сопровождение Навигатора и прогнозы сессии этого скана идут дальше; карточка остаётся в outbox и проходит гейты заново на следующем скане
STAGE78_BRIEFING_ISOLATED = True             # bot.py (F78-2): сбой сессионного брифинга вне его собственного try (проверка силы, SQLite-claim) не останавливает сканы модулей и новости
STAGE78_NEWS_ONE_FRESH_FETCH = True          # bot.py (F78-3): одна принудительная перезагрузка рынка на запуск для предупреждений о новостях, а не по одной на каждую новость (3 релиза в 13:30 = 3 полные корзины кредитов Twelve Data)
STAGE78_M15_ENTRY_RETRY = True               # bot.py (F78-4): сообщение M15-входа не теряется при ошибке Telegram (pattern_entry_m15 закрывает наблюдение до отправки) — ещё одна попытка на следующих сканах
STAGE78_M15_ENTRY_RETRY_TTL_SECONDS = 600    # ... не позже 10 минут: позднее вход M15 уже неактуален
STAGE78_NOISE_HASH_STABLE = True             # Антиспам (N78-1): TEXT_DUP считает хэш без блока «контекст соседних модулей» и строк оценок (Качество, Killer Score…): в блоке живая сила валют и прогресс маршрута, из-за них один и тот же сетап никогда не совпадал

# ── Stage79 · C75-6 (закрытие D1 поставщика) + Раунд 22 ──
STAGE79_D1_VENDOR_CLOSE_20UTC = True         # C75-6: D1 Twelve Data с меткой дня X — это 20:00 UTC X-1 … 20:00 UTC X (проверено /ohlc_timebase на 7 парах). Свеча закрыта в 20:00 UTC дня метки, а не через 24 ч от полуночи; формирующаяся по-прежнему не учитывается. Единое правило analysis.bar_close_utc для всех модулей
STAGE79_D1_VENDOR_CLOSE_HOUR_UTC = 20        # ... час закрытия суток поставщика (UTC)
STAGE79_CARD_PARTIAL_IS_DELIVERED = True     # bot.py (F79-1): торговая карточка считается доставленной, как только первая часть/фото видны в чате; сбой следующей части только в лог. Раньше (Stage78) такая карточка оставалась в outbox и следующий скан присылал её целиком ещё раз — дубль сигнала
STAGE79_LIVE_LEADER_LOST_URGENT = True       # live_briefing (L79-1): если ЛИДЕР брифинга потерял подтверждение (lost), пересмотр уходит сразу, без часового лимита — как разворот. Признак leader_invalidated считался, но нигде не использовался

# ── Stage80 · Раунд 23 (телеметрия и наблюдатели, OBSERVE_ONLY) ──
STAGE80_ROBUST_DECISION_ORDER = True         # robustness_audit (F80-1): OOS-окна, embargo-блоки, просадка, структурный слом и деградация edge идут в порядке времени РЕШЕНИЯ (observed_h1_dt), а не времени оценки replay. Архивный проход (раз в 6 ч) оценивает старые SENT на дни позже и ставил их в конец ряда. Структурный слом раньше получал ряд вообще без сортировки
STAGE80_VALIDATION_SENT_ONLY = True          # system_validation_brain (F80-2): калибровка уверенности, успешность по источнику, классы провалов и walk-forward — только по SENT, в порядке решения. Раньше в них смешивались BLOCKED/ALLOWED кандидаты, которые никогда не отправлялись

# ── Stage81 · Раунд 24: служебные модули (ohlc_*, storage_*, patterns_history_*, h1_backfill_pilot, w1_finality) + C79-2 ──
STAGE81_REPLAY_LIVE_WEEKEND_VIEW = True      # Офлайн-реплеи и архивные проверки (F81-2) видят рынок как живой бот: без H1/M15/M5 внутри закрытия Пт 22:00 – Вс 21:00 UTC и без D1 с меткой Сб/Вс (market_hours). historical_module_replay и historical_direction_calibration оценивали ~28% часов выходных (живой бот в них не сканирует) и строили модели на выходных свечах; Patterns-история оставляла в проверке H1 Пт 22–23 и Вс 20 с движением. Котировки выходных у поставщика — известное свойство ленты (24.11), а не «сомнительный источник»: доля исходов Patterns больше не блокируется из-за них навсегда
STAGE81_SERVICE_D1_CLOSE_20UTC = True        # C79-2: служебные журналы и офлайн-реплеи считают D1 закрытой по тому же правилу, что живой бот (analysis.bar_close_utc: 20:00 UTC дня метки), а не через 24 ч от полуночи. Архив SQLite сохраняет D1 после 5 минут стабилизации и только из ответа, запрошенного после закрытия

# ── Stage82 · Раунд 25: daily_calibration_report, killer_audit, decision_journal (F54-5), news (F56-4) ──
STAGE82_DAILY_REPORT_SESSION_WINDOW = True   # Daily Calibration + разделы KILLER и воронки (F82-3): окно отчёта — от прошлого отчёта (22:35 предыдущего рабочего дня) до текущего 22:35, а не календарные сутки. Решения 22:35–24:00 (Пн–Пт, рынок ещё открыт до 23:00) раньше не попадали ни в один отчёт
STAGE82_KILLER_OUTCOME_CONSECUTIVE_H1 = True # killer_audit (F82-4): итог 6H1 отказа считается только по 6 ПОДРЯД идущим H1 после решения. Через выходные (Пт 17:00+ UTC → Вс 21:00) или пропуск ленты окно было не 6 часов, а до 2 суток; теперь такой отказ получает пометку «окно с разрывом» и не входит в доли TR1/стоп
STAGE82_KILLER_DEDUP_WINDOW = True           # killer_audit (F82-1): при рестарте защита от повторов killer_decisions читает последние KILLER_AUDIT_DECISION_DEDUP_ROWS строк, а не 50 000 (id решения содержит H1, повтор возможен только в той же H1). 50 000 строк по ~70 КБ = распаковка ~3,5 ГБ gzip на первом скане после деплоя
KILLER_AUDIT_DECISION_DEDUP_ROWS = 3000      # ... строк (~4–7 торговых дней)

# ── Stage83 · решения C81-5, C82-1, C82-7 ──
STAGE83_DISBALANCE_D1_NEXT_DAY_HORIZON = True  # Калибровка Disbalance (C81-5): D1-событие (решение в 20:00 UTC) меряется до закрытия СЛЕДУЮЩИХ суток поставщика — 24 подряд торговых H1, единица ATR(H1)×√3 (при случайном блуждании шансы «+1 раньше −0,75» те же, что у окна 8 H1). Раньше окно 8 H1 всегда переходило полночь и все D1 уходили в OVERNIGHT_WINDOW. Разрыв TRAIN/TEST — 24 H1; прежняя когорта (версия 29) начинается заново
STAGE83_NEWS_INDEX_SURPRISE_POINTS = True      # Новости (C82-1): индексы (PMI, Ifo, настроения, ZEW, региональные ФРБ) — сюрприз в ПУНКТАХ индекса, а не 4% от прогноза. Flash PMI 49.0 при 50.1 (−1,1 п.) — сюрприз, ISM 49.5 при 48.8 (0,7 п.) — нет; Empire −0.2 при 0.1 — нет (было «сюрприз 300%»)
NEWS_INDEX_SURPRISE_POINTS = (                 # ... (метка в названии, порог в пунктах); первое совпадение
    ("zew", 3.0), ("empire state", 3.0), ("philly fed", 3.0), ("philadelphia fed", 3.0),
    ("richmond", 3.0), ("kansas city", 3.0), ("dallas fed", 3.0), ("chicago pmi", 2.0),
    ("pmi", 1.0), ("ifo", 1.0), ("business climate", 1.0), ("tankan", 2.0),
    ("sentiment", 2.0), ("confidence", 2.0),
)
STAGE83_WEEKLY_JOURNAL_MONDAY = True           # Недельный журнал сигналов (C82-7): в понедельник утром за всю прошлую неделю Пн–Пт (как дневной итог за вчера), а не в Пт 22:30. Раньше сигналы Пт 22:30–23:00 не попадали ни в одну неделю, а пятничные — без 8-часовых итогов
JOURNAL_WEEKLY_MONDAY_HM = (9, 15)             # ... время отправки (Амстердам), после дневного итога 09:10

# ── Stage84 · раунд 26: потребители MSS/CHoCH/CISD после Stage53 (F53-2/3/4) ──
STAGE84_STRUCTURE_SHIFT_WINDOW = True          # Order Block, Breaker Block, Layer 16: CHoCH/CISD/MSS ищутся на КАЖДОЙ закрытой M15/H1 (у L16 и M5) окна, а не только на последней свече. OB/Breaker — от касания зоны (M15) до закрытия H1 реакции; встречный слом в момент последнего согласного или позже отменяет подтверждение. L16 — с открытия последней закрытой H1. После Stage53 детекторы срабатывают только на ПЕРВОМ закрытии, и слом M15 в :15/:30 к закрытию H1 уже не был виден
STAGE84_MASTER_SHIFT_PENALTY_WINDOW = True     # Master (C84-1, решение 09.12): штраф −7 (MSS) / −6 (CHoCH) за ВСТРЕЧНЫЙ слом на любой закрытой H1 или M15 с открытия последней закрытой H1, если после него не было согласного слома. M5 не участвует (12 шансов в час — шум). Раньше спрашивалась только последняя свеча H1/M15/M5. Синтетика: штраф в 5,2% снимков (было 4,0%)
STAGE85_PIVOT_PROBABILITY_SHRINK = True        # Next Pivot (C67-1): «вероятность структуры» = (k + a)/(n + 2a) вместо max(p̂, 1−p̂). На 10–18 ногах прежняя оценка при честных 50% давала в среднем ≈59%, и 21% чистого шума проходил порог Navigator 65. Сторона (HH/LH) не меняется
NEXT_PIVOT_PRIOR_STRENGTH = 7.0                # сила априорных 50% (a) — 14 «условных ног»; шум проходит порог 65 в 4,6% окон (a=5: 6,8%, было 21%). Подобрать по журналу, когда накопятся исходы Pivot
STAGE85_EDGE_CLUSTERED_OUTCOMES = True         # Robustness / Research / Direction calibration (C80-2): PSR, MTRL, DSR считаются по кластерам — исходы одной пары с решениями ближе горизонта (3 H1, у калибровки направления 4 H1) усредняются в одно наблюдение. Только файлы отчётов
ROBUST_EDGE_CLUSTER_H1 = 3                     # горизонт прокси MFE−MAE в robustness_audit (3 H1)
STAGE85_JOURNAL_AGE_FROM_CLOSE = True          # decision_journal (C82-2): tf_snapshot.age_min от ЗАКРЫТИЯ свечи (D1 — 20:00 UTC поставщика), а не от открытия. Только журнал
STAGE85_JOURNAL_H1_CLOSED_LABEL = True         # decision_journal (C82-3): h1_closed_at = последняя ЗАКРЫТАЯ H1, а не формирующаяся. Только подпись
STAGE85_EARLY_ENTRY_BEYOND_ORIGIN_LABEL = True # ohlc_movement (C65-3): цена дальше начала импульса против стороны (travel < −0,40 ATR) — метка beyond_origin вместо retest_of_origin. Решение (пропуск) то же
STAGE85_SETUP_MEMORY_HORIZON_CLUSTER = True    # Setup Memory (класс C80-2): один исход на окно 8 H1 по паре+стороне. Карточки той же пары и стороны через 1–7 H1 делят путь цены 8-часового исхода, а сравнивались только точные совпадения часа — n и граница Уилсона завышались. Влияет на ±2 Master/Killer (реже, пока история короткая)

# ── Stage86 · раунд 28 · правила бота (C64-3, C64-4, C65-4, C67-8) и PBO (C85-1) ──
STAGE86_LIFECYCLE_OPPOSITE_ROUTE = True        # C64-3: есть АКТИВНЫЙ маршрут бота по этой же паре в обратную сторону → новый вход = наблюдение (opposite_active_route)
STAGE86_NEWS_SURPRISE_SETTLE = True            # C64-3: после новости «в нашу сторону» новый вход только через NEWS_SURPRISE_WITH_SETTLE_MINUTES (до этого — наблюдение post_surprise_settling)
NEWS_SURPRISE_WITH_SETTLE_MINUTES = 15
STAGE86_EUROPE_BALANCE_AFTER_OPEN = True       # C64-4: правило «накопление/баланс → наблюдение» действует и для Европы, начиная с EUROPE_BALANCE_MIN_CLOSED_H1 закрытых H1 сессии (первые 2 H1 — нормальная подготовка к выходу)
EUROPE_BALANCE_MIN_CLOSED_H1 = 3
STAGE86_ICT_ROUTE_SOFT_CONFLICT = True         # C65-4: −3 только при сломанном маршруте (структура против / ERL исчерпан / сбор не возвращён); P/D против, IDM против, малый ERL → ICT_ROUTE_SOFT_CONFLICT_PENALTY (P/D уже штрафуется отдельно PD_CONFLICT_PENALTY)
ICT_ROUTE_SOFT_CONFLICT_PENALTY = 1
STAGE86_TRANSITION_AS_PULLBACK = True          # C67-8: режим TRANSITION (D1/H4 против, откат не подтверждён) проверяется как откат — порог пройденного пути 25%, подпись «ПЕРЕХОД · против старших ТФ»
STAGE86_PBO_CLUSTERED_ROWS = True              # C85-1: строки матрицы PBO калибровки направления — по кластерам 4 H1 (как DSR). Только отчёт
# Stage87 · эхо недоставленных карточек (только журнал/отчёты, торговля не меняется)
STAGE87_JOURNAL_ECHO_SUPPRESS = True           # повтор уже записанной карточки с причиной h1_not_fresh / event_not_current_h1 / event_too_old в decision_journal не пишется
STAGE87_FUNNEL_ECHO_KEEPS_FIRST = True         # в дневной воронке эхо «опоздала/не текущая H1» не затирает первую причину блокировки

# ── Stage88 · раунд 30 · CRT, путь карточки после ALLOWED, /h1_blocks ──
STAGE88_CRT_FRESH_CANDIDATE = True             # CRT (F88-1): лучший сетап выбирается только из НОВЫХ (без уже отправленных/ожидающих/списанных) и только с подтверждением на последней закрытой H1. Раньше старый CRT с более высоким качеством заслонял новый, а подтверждение часовой давности всегда блокировалось гейтом как event_not_current_h1
CRT_TELEGRAM_MAX_CONFIRM_AGE_H1 = 0            # возраст подтверждения CRT для Telegram (0 = последняя закрытая H1; гейт H1 старше не пропускает). Брифинг и Next Pivot по-прежнему используют CRT_MAX_CONFIRM_AGE_H1
STAGE88_JOURNAL_SILENT_EXITS = True            # F88-2: DUPLICATE_EVENT_BLOCKED и неудачная отправка в Telegram теперь пишутся в decision_journal (раньше карточка после ALLOWED/MASTER пропадала без следа)

# ── Stage89 · раунд 31 · последние служебные модули ──
STAGE89_PDH_AUDIT_FULL_SESSION = True          # F89-1: /pdh_pdl_audit — сессия NY «OK» только при всех 24 H1 (раньше 20–24 без внутренних разрывов: без первых/последних часов максимум/минимум мог быть не тот, а |Δ| списывался на D1 поставщика)
STAGE89_FX_CALENDAR_BOTH_DST = True            # F89-3: «точно закрыто» = закрыто и летом, и зимой: вся суббота, Пт с 22:00, Вс до 21:00 UTC (было: Сб и Вс до 20:00); «точно торгуется» — Пт до 21:00 (было до 20:00). Отчёты /ohlc_*, /patterns_history, /diagnostics
STAGE89_REPLAY_WEEKEND_ONLY_IS_CLEAN = True    # C81-4: выходные котировки поставщика (они в архиве всегда) больше не делают источник «негодным»: они и так исключаются; подпись источника и предупреждение — только по реальным ошибкам сетки/цен
STAGE89_D1_TIME_BASIS_VERIFIED = True          # C81-1: в отчётах D1 = сутки поставщика 20:00–20:00 UTC (проверено в Stage79); W1 по-прежнему «не подтверждена»

# ── Stage90 · брифинг без повторов + единый график сессии (ATR / QM / тренд / KILLER) ──
# Всё ниже — только отображение. На сигналы, KILLER, Levels и журналы не влияет.
STAGE90_BRIEFING_CLEAN = True                  # брифинг: убраны дубли (второй срез H1, «Направление текущей сессии» = заголовку, отдельная строка «Согласие», «СТАТУС НЕ ПРОВЕРЕН» у каждой зоны при несверенном журнале), пояснения силы в одну строку, нейтральные пары прогноза — одной строкой
STAGE90_CHART_ATR_LEVELS = True                # график Эхо/Pivot/ZigZag: дневные ATR-уровни (минимум дня + ATR D1, максимум дня − ATR D1) и % пройденного ATR
STAGE90_CHART_QUASIMODO = True                 # график: активная QM-зона H1 (тот же поиск, что в quasimodo_engine, только чтение)
STAGE90_CHART_TREND = True                     # график: линия тренда H1 по двум последним подтверждённым свингам + состояние D1/H4/H1 и сравнение с прошлой сессией
STAGE90_CHART_KILLER = True                    # график и подпись: сколько семейств KILLER сейчас за ЛОНГ / ШОРТ и что было в прошлую сессию

# ── Stage91 · Levels-сопровождение брифинга: отдельная карточка на каждую пару ──
STAGE91_LEVEL_WATCH_PER_PAIR = True            # вместо общего дайджеста по всем парам — карточка на пару: картинка H1 с зонами брифинга, что значит событие, пересчитанное направление ЛОНГ/ШОРТ (события уровней + структура H1), цель и отмена. Правила касаний/пробоев не меняются

# ── Stage92 · H4 OPEN SWEEP (h4_open_sweep.py) ───────────────────────────────
# Линия открытия H4 (Лондон/НЙ) → снятие лоу/хая на M15 → закрытие M15 за
# максимумом/минимумом после открытия → вход. Свои фильтры, своя отправка.
H4_OPEN_SWEEP_ENABLED = True          # False — модуль полностью выключен
H4_OPEN_SWEEP_MODE = "send"           # "observe" — только строки H4OS_OBSERVE в логе, без карточек
H4OS_SESSIONS_UTC = {8: "Лондон", 12: "Нью-Йорк"}  # открытия H4 по UTC (сетка Twelve Data)
H4OS_PAIRS = None                     # None = все PAIRS; можно список, напр. ["EUR/USD", "GBP/USD"]
H4OS_WINDOW_MINUTES = 120             # снятие и разворот — в первые 2 часа свечи H4
H4OS_MIN_SWEEP_ATR = 0.10             # прокол линии не меньше 0.1 × ATR(H1)
H4OS_MAX_GAP_ATR = 0.15               # гэп открытия больше этого — свеча пропускается
H4OS_ATR_PERIOD = 14
H4OS_STOP_BUFFER_ATR = 0.15           # запас за снятым экстремумом (плюс спред)
H4OS_DEFAULT_SPREAD_PIPS = 1.2
H4OS_SPREAD_PIPS = {"GBP/USD": 1.5, "NZD/USD": 1.8, "USD/CAD": 1.8, "USD/CHF": 1.6}
H4OS_MAX_STOP_ATR = 1.0               # стоп шире 1 × ATR(H1) — сделка пропускается
H4OS_FIB_EXTENSION = 1.618            # TP2 от прошлой свечи H4
H4OS_H1_FILTER = "strict"             # strict: ЛОНГ только при H1 вверх · soft: не против · off
H4OS_H4_NOT_AGAINST = True            # H4 против — пропуск
H4OS_NEWS_MINUTES = 30                # HIGH-новость по валюте пары ±30 мин — нет входа
H4OS_MAX_LATE_MINUTES = 20            # карточка старше 20 мин после закрытия M15 не уходит
H4OS_MAX_RUN_R = 0.5                  # цена уже ушла > 0.5R от входа — поздно
H4OS_MAX_HOLD_HOURS = 24              # сопровождение и бэктест: закрытие по времени
H4OS_CLOSE_BEFORE_WEEKEND = True      # Stage95/96: сделка не переносится через выходные — закрытие по последней M15 до 17:00 Нью-Йорка в пятницу (зимой 22:00 UTC, летом 21:00 UTC; оба модуля)
H4OS_FOLLOWUPS = True                 # сообщения TP1 / стоп / безубыток / TP2
H4OS_CHART_IMAGES = True
H4OS_TEST_LABEL = True                # строка «Новый модуль — проверяем на демо»
H4OS_BACKTEST_M15_BARS = 5000         # /h4sweep_backtest: ~50 дней истории M15

# ── Stage93 · H4 OPEN DRIVE (h4_open_drive.py) ───────────────────────────────
# Пара к Sweep. Рывок от линии открытия H4 (Лондон/НЙ) в первый час →
# откат, который НЕ касается линии → закрытие M15 за прошлой свечой → вход.
# Сессии, спред и окно новостей — общие с Sweep (H4OS_SESSIONS_UTC,
# H4OS_SPREAD_PIPS, H4OS_NEWS_MINUTES).
H4_OPEN_DRIVE_ENABLED = True          # False — модуль полностью выключен
H4_OPEN_DRIVE_MODE = "send"           # "observe" — только строки H4OD_* в логе, без карточек
H4OD_PAIRS = None                     # None = все PAIRS
H4OD_WINDOW_MINUTES = 120             # вход — в первые 2 часа свечи H4
H4OD_DRIVE_MINUTES = 60               # рывок — в первый час
H4OD_MIN_DRIVE_ATR = 0.5              # рывок: закрытие M15 дальше линии на 0.5 × ATR(H1)
H4OD_MAX_COUNTER_ATR = 0.10           # до рывка другая сторона не снята глубже 0.1 ATR (иначе это Sweep)
H4OD_MIN_PULLBACK = 0.25              # откат минимум 25 % рывка
H4OD_CANCEL_BUFFER_ATR = 0.0          # касание линии до входа = рывок ложный (❌)
H4OD_MAX_GAP_ATR = 0.15
H4OD_ATR_PERIOD = 14
H4OD_STOP_BUFFER_ATR = 0.15           # запас за минимумом отката (плюс спред)
H4OD_MAX_STOP_ATR = 1.0               # стоп шире 1 × ATR(H1) — вход пропускается
H4OD_FIB_EXTENSION = 1.618            # TP2 от прошлой свечи H4
H4OD_H1_FILTER = "strict"             # strict: ПОКУПКА только при H1 вверх · soft: не против · off
H4OD_H4_NOT_AGAINST = True
H4OD_WAIT_CARDS = True                # карточка «⏳ ЖДЁМ» с картинкой, когда рывок найден
H4OD_MAX_LATE_MINUTES = 20            # карточка старше 20 мин после закрытия M15 не уходит
H4OD_MAX_RUN_R = 0.5                  # цена уже ушла > 0.5R от входа — поздно
H4OD_MAX_HOLD_HOURS = 24
H4OD_FOLLOWUPS = True                 # TP1 / стоп / безубыток / TP2
H4OD_CHART_IMAGES = True
H4OD_TEST_LABEL = True                # строка «Новый модуль — проверяем на демо»
# Sweep: карточка «⏳ ЖДЁМ РАЗВОРОТ» с картинкой, когда линия снята, а разворота ещё нет
H4OS_WAIT_CARDS = True
H4OS_WAIT_MIN_SWEEP_ATR = 0.25        # «ждём разворот» — только если линия снята глубже 0.25 ATR
# Итог закрытой свечи H4 Лондона (13:00) и Нью-Йорка (17:00): одно сообщение по всем парам
H4_OPEN_REPORT_ENABLED = True
H4OPEN_REPORT_MAX_LATE_MINUTES = 60   # бот был недоступен дольше — итог за эту свечу не шлём

# ── Stage97 (13.12.2026) — аудит модуля «Паттерны» (Claude). False = поведение до аудита.
STAGE97_CANDLE_AT_EXTREME = True          # Нисон: свечной разворот только на новом экстремуме (не ниже/выше 5 свечей до фигуры)
STAGE97_CANDLE_EXTREME_LOOKBACK = 5
STAGE97_DOUBLE_STRICT_BREAK = True        # Двойная вершина/дно: пробой шеи с ATR-буфером и телом по направлению (как у всех фигур)
STAGE97_DOUBLE_REQUIRE_PRIOR_TREND = True # Балковски: цена входит в фигуру из-за линии шеи (есть что разворачивать)
STAGE97_HS_STRICT_BREAK = True            # Голова и плечи: тот же ATR-буфер пробоя шеи; правое плечо не перекрыто
STAGE97_HS_REQUIRE_PRIOR_TREND = True     # Голова и плечи: до левого плеча цена была по ту сторону шеи
STAGE97_BOS_ZIGZAG_LEVEL = True           # BOS: уровень = свинг ZigZag той же структуры HH/HL, а не микро-фрактал
STAGE97_BOS_BUFFER_INSIDE = True          # BOS: «впервые» считается с тем же буфером, что и сам пробой
STAGE97_CHART_CONVERGENCE_OWN_SPAN = True # Треугольник/клин: сужение меряется от начала самой фигуры, не «18 свечей назад»
STAGE97_CHART_REQUIRE_INTERLEAVE = True   # Касания верхней и нижней границ должны чередоваться во времени
STAGE97_HARMONIC_TRAILING_PIVOTS = 2      # Гармоники: малые пивоты реакции после D не теряют фигуру (0 = как раньше)
STAGE97_MEASURED_MOVE_CHARTS = True       # Поздний вход/цель: высота треугольника у его начала, флаг — длина флагштока
STAGE97_FLAG_MAX_RETRACE = 0.50           # Флаг: откат не глубже 50% флагштока (было 0.65)
# Stage98 — аудит свечных фигур по скриншотам + доработка Stage97 (13.12.2026)
STAGE98_CANDLE_HARAMI_CROSS = True        # Харами-крест: доджи внутри крупного тела (раньше доджи не ловился вовсе)
STAGE98_DOJI_MAX_BODY_RANGE = 0.10        # Доджи: тело не больше 10% диапазона свечи
STAGE98_CANDLE_THREE_INSIDE = True        # Три внутри вверх/вниз: 3-я свеча закрылась за открытием 1-й
STAGE98_THREE_LINE_STRICT = True          # Солдаты/вороны: тело >= PATTERN_CANDLE_MIN_BODY_ATR, закрытие у экстремума
STAGE98_THREE_LINE_CLOSE_SHADOW_MAX = 0.25  # Тень со стороны закрытия не больше 25% диапазона
STAGE98_TWEEZER_TOL_ATR = 0.10            # Пинцет: допуск экстремумов только в ATR (0 = как раньше)
STAGE98_BOS_FINAL_SWING = True            # BOS: уровень только из подтверждённых свингов ZigZag
STAGE98_THREE_LINE_EXTREME_WITH_PRIOR = True  # Солдаты/вороны: экстремум ищется вместе со свечой перед фигурой (вершина — тень последней бычьей)

# ───────────────── Дневной блок отказа (Daily CRT + rejection block) ─────────────────
# План на день после закрытия D1 (17:00 Нью-Йорка), Лондон, подтверждение M30 из M15.
# Только предупреждение и план: не семья KILLER, не голос в направлении брифинга.
RB_ENABLED = True                     # False — модуль полностью выключен
RB_MODE = "send"                      # "observe" — только строки RB_OBSERVE в логе, без карточек
RB_PAIRS = None                       # None = все PAIRS
RB_MIN_DAY_H1_BARS = 18               # FX-день собирается из H1; меньше баров — день неполный
RB_MIN_REF_RANGE_DATR = 0.40          # свеча 1 не уже 0.4 × средний дневной диапазон
RB_MIN_SWEEP_DATR = 0.05              # снятие экстремума свечи 1 минимум на 0.05 × ATR(D1)
RB_MIN_WICK_SHARE = 0.30              # тень отказа — не меньше 30% диапазона свечи
RB_LONDON_START_LOCAL = 8             # Лондон 08:00 по местному (зимой 08:00 UTC, летом 07:00 UTC)
RB_WINDOW_HOURS = 3                   # окно возврата в блок: 08:00–11:00 Лондона
RB_CONFIRM_GRACE_MIN = 30             # подтверждение может закрыться на 30 мин позже окна
RB_CONFIRM_BODY_ATR = 0.6             # тело подтверждающей M30 ≥ 0.6 × ATR(M30)
RB_STOP_BUFFER_ATR = 0.15             # стоп за тенью + 0.15 × ATR(H1) + спред (H4OS_SPREAD_PIPS)
RB_MIN_RR = 1.5                       # риск/цель до цели 2 меньше 1:1.5 — только наблюдение
RB_NEWS_MINUTES = 30                  # HIGH-новость ±30 мин от подтверждения — только наблюдение
RB_MAX_LATE_MINUTES = 30              # карточка входа / «цена в блоке» не уходит позже 30 мин
RB_MAX_HOLD_HOURS = 30                # сопровождение до 30 ч (и закрытие до выходных)
RB_PLAN_CARDS = True                  # карточка «план на день» с картинкой
RB_WAIT_CARDS = True                  # карточка «цена в блоке — ждём реакцию»
RB_CANCEL_MESSAGES = True             # короткое сообщение об отмене (если план был отправлен)
RB_FOLLOWUPS = True                   # цель 1 / безубыток / цель 2 / стоп
RB_CHART_IMAGES = True                # картинки в стиле поста
RB_BRIEFING_LINES = True              # строка в брифинге + предупреждение о противоречии

# ─── STAGE 100 · аудит переноса Блока отказа D1 (13.12.2026) ───
STAGE100_RB_FROZEN_ATR = True          # ATR(M30) — по свечам до Лондона, ATR(H1) — до закрытия свечи отказа (без пересчёта задним числом)
STAGE100_RB_DATA_COVERAGE = True       # «нет возврата / нет реакции» — только когда свечи до конца окна уже пришли
STAGE100_RB_STALE_DATA_MINUTES = 90    # если данных нет дольше — решение по часам, как раньше
STAGE100_RB_STICKY = True              # отправленный вход/отмена не пересчитываются; брифинг и /rb показывают то же

# ── Stage101 · аудит блока отказа и последних доработок · 13.12.2026 ──
STAGE101_RB_DAY_COMPLETE = True         # день закрыт, только когда пришёл его последний час (16:00 NY)
STAGE101_RB_DAY_SETTLE_MINUTES = 5      # и прошло 5 мин после 17:00 NY (свеча отказа без промежуточных цен)
STAGE101_RB_FINAL_H1 = True             # H1, скачанный до своего закрытия, не считается закрытым (правило A8)
STAGE101_RB_DATR_BEFORE_B = True        # средний дневной диапазон — по дням до свечи отказа (как /rb_stats)
STAGE101_RB_CANCEL_AFTER_WAIT = True    # отмена приходит и после карточки «⏳ цена в блоке»
STAGE101_RB_LATE_NOTICE = True          # «подтверждение было, карточка опоздала — не догоняем»
STAGE101_RB_TIME_COVERAGE = True        # закрытие по времени — только когда пришли свечи до конца удержания

# ── Stage102 · аудит паттернов по книгам (Карни, Песавенто, Сперандео, Росс, Пректер) · 13.12.2026 ──
STAGE102_HARMONIC_DEFINING_TOL = 0.03      # Карни: точки B и D задают фигуру — допуск XB/XD/XC/D-XC ±0.03 (FIB_TOL 0.06 остаётся для AC/BC)
STAGE102_HARMONIC_ABCD_IN_PRZ = True       # Карни: AB=CD (1.0 / 1.27 / 1.618) в PRZ — показать в карточке и +2 к качеству (не запрет)
STAGE102_HARMONIC_ABCD_TOL = 0.12          # относительный допуск CD/AB к 1.0 / 1.272 / 1.618 (как ABCD_PRICE_SYM_TOL)
STAGE102_HARMONIC_TARGETS = True           # Карни: TR1 = 0.382·AD, TR2 = 0.618·AD от D в карточке гармоники
STAGE102_HARMONIC_T1_LATE = False          # True = не отправлять, если цена уже касалась TR1 после D (по Карни вход поздний). ВЫКЛ: при H1-подтверждении цена почти всегда уже прошла 0.38–0.58 AD — сначала проверить на журнале
STAGE102_123_PRIOR_TREND = True            # Сперандео/Росс: P1 — экстремум предшествующего движения (есть что разворачивать)
STAGE102_123_PRIOR_LOOKBACK = 20           # свечей до P1 для проверки тренда
STAGE102_123_PRIOR_MOVE_ATR = 1.0          # ход к P1 не меньше 1 ATR
STAGE102_123_TRENDLINE_BREAK = True        # Сперандео, правило 1: до пробоя P2 закрытие за линией предшествующего тренда
STAGE102_ABC_ZIGZAG_C_BEYOND_A = True      # Пректер-Фрост: в зигзаге волна C уходит за конец A
STAGE102_ELLIOTT_W5_CAP = True             # Пректер-Фрост: если волна 3 короче 1, волна 5 не может быть длиннее 3

# ── Stage103 · доработка аудита по книгам · 13.12.2026 ──
STAGE103_HARMONIC_PRZ_STOP = True          # Карни: отмена гармоники за PRZ (Гартли — X, Мышь — 1.13 XA, Альт. мышь — 1.27, Бабочка — 1.414, Крабы — 2.0, Акула — 1.27, Сайфер — X, 5-0 — 0.618 BC, AB=CD — 1.27 AB) вместо D − 0.1 ATR
STAGE103_M15_STOP_SPREAD = True            # стоп M15 = экстремум ретеста + 0.1 ATR + спред пары (таблица H4OS_SPREAD_PIPS)
STAGE103_TRIANGLE_APEX_CHECK = True        # Эдвардс-Маги / Балковски: пробой у самой вершины не сигнал; % пути к вершине пишется в «Факт»
STAGE103_TRIANGLE_MAX_APEX_POS = 0.90      # дальше 90% пути — фигура выдохлась (лучшие пробои 50–75%)
STAGE103_FLAG_VARIABLE_LENGTH = True       # Балковски: флаг/вымпел любой длины 5–12 свечей (сначала классические 9)
STAGE103_FLAG_MIN_BARS = 5
STAGE103_FLAG_MAX_BARS = 12

# ── Stage104 · аудит ICT-цепочки (снятие → слом → FVG → откат) · 16.12.2026 ──
STAGE104_SOURCE_NAME_HEADER_FIRST = True         # имя модуля по заголовку карточки (Breaker ≠ Order Block, Fib+SMC ≠ Liquidity Sweep, BPR ≠ Imbalance)
STAGE104_M15_SWEEP_ANCHORS = True                # вход M15: Liquidity Sweep ждёт ретест сломанного уровня, AMD — границы диапазона; отмена — за экстремумом снятия
STAGE104_SMC6226_FVG_MIDDLE_DISPLACEMENT = True  # 62-26: классический FVG вокруг импульсной свечи 2 (виден после закрытия свечи 3)
STAGE104_FIBSMC_FVG_IN_OTE = True                # Fib+SMC: «+ FVG» только если FVG импульса лежит в OTE и не закрыт телом
STAGE104_SWEEP_FVG_AFTER_EXTREME = True          # Liquidity Sweep: FVG-конфлюэнс только после экстремума снятия

# ── Stage105 · 4 МОДЕЛИ ICT (ict_entry_models.py) · 16.12.2026 ──────────────────
# Зона D1/H4 → снятие на H1 (в том числе 2–3 свечами) → слом → откат в FVG/к коробке →
# реакция закрытой M15 → вход. Свои фильтры и отправка, в KILLER не голосует.
ICT_MODELS_ENABLED = True              # False — модуль полностью выключен
ICT4_MODE = "send"                     # "observe" — без карточек, только строки ICT4_OBSERVE в логе
ICT4_PAIRS = None                      # None = все PAIRS
ICT4_WAIT_CARDS = True                 # карточка «⏳ ждём откат» после слома
ICT4_CHART_IMAGES = True
ICT4_TEST_LABEL = True
ICT4_ZONE_IMPULSE_ATR = 0.8            # зона H4/D1: тело импульса ≥ 0.8 ATR своего ТФ
ICT4_ZONE_MAX_WIDTH_ATR = 4.0          # зона не шире 4 ATR(H1)
ICT4_ZONE_OVERSHOOT_ATR = 0.5          # снятие может выйти за зону не дальше 0.5 ATR(H1)
ICT4_ZONE_LEVELS = True                # зоной считается и уровень H4/D1 (не только FVG и Order Block)
ICT4_ZONE_MAX_AGE_DAYS = 45            # глубже живой истории H4 (250 свечей) не смотрим
ICT4_SWING_LOOKBACK_H1 = 40            # ищем снимаемый минимум/максимум за 40 H1
ICT4_MIN_SWING_ATR = 0.8               # ход от минимума до уровня слома ≥ 0.8 ATR
ICT4_MIN_SWEEP_ATR = 0.05
ICT4_MAX_SWEEP_ATR = 2.5               # глубже — это пробой, а не снятие
ICT4_RETURN_BARS = 3                   # возврат за уровень: та же свеча или до 3 следующих H1
ICT4_MAX_BREAK_BARS = 16               # слом не позже 16 H1 после экстремума
ICT4_MIN_FVG_ATR = 0.10
ICT4_EQUAL_TOL_ATR = 0.25              # допуск «равных минимумов»
ICT4_BOX_MIN_BARS = 10
ICT4_BOX_MAX_BARS = 36
ICT4_BOX_MIN_LOWS = 3                  # коробка: минимум 3 отдельных касания дна
ICT4_BOX_MAX_WIDTH_ATR = 3.5
ICT4_IDM_MIN_ATR = 0.35                # приманка: откат и отскок от неё ≥ 0.35 ATR
ICT4_MIN_PULLBACK_LEG = 0.20           # откат не меньше 20% импульса
ICT4_MAX_WAIT_H1 = 24                  # ждём откат с реакцией до 24 ч торгов
ICT4_RAN_AWAY_ATR = 6.0
ICT4_REACTION_BODY_ATR = 0.30          # тело M15-реакции ≥ 0.3 ATR(M15)
ICT4_MAX_CHASE_ATR = 0.6               # вход не дальше 0.6 ATR от зоны
ICT4_STOP_BUFFER_ATR = 0.15            # запас стопа (плюс спред из H4OS_SPREAD_PIPS)
ICT4_MIN_STOP_ATR = 0.35
ICT4_MAX_STOP_ATR = 2.0
ICT4_MIN_RR = 1.5                      # до TP2 не меньше 1.5R
ICT4_SENIOR_FILTER = True              # D1 и H4 вместе против — входа нет
ICT4_SKIP_HOURS_UTC = (21, 22, 23)     # ночной спред; новости — H4OS_NEWS_MINUTES
ICT4_MAX_LATE_MINUTES = 20             # карточка входа не старше 20 мин
ICT4_WAIT_LATE_MINUTES = 60
ICT4_MAX_RUN_R = 0.5
ICT4_MAX_HOLD_HOURS = 48
ICT4_SCAN_H1 = 64                      # живой скан: снятия за последние 64 H1

# ── Stage106 · аудит модуля «4 модели ICT» · 16.12.2026 ─────────────────────────
STAGE106_ICT4_M15_COVERAGE = True      # сетап судим, только если M15 есть с самого слома (иначе падал /ict4_backtest)
STAGE106_ICT4_FINAL_HTF = True         # H4/D1, скачанные до закрытия свечи, не считаются закрытыми
ICT4_MIN_HOURS_TO_WEEKEND = 3          # за 3 ч до закрытия недели входа нет: сделку всё равно закроет правило выходных (0 = выкл)

# ── Stage107 · доработки после полного аудита · 16.12.2026 (False = как раньше) ──────
STAGE107_RB_PRICE_CHECK = True         # блок отказа: вход не уходит, если цена задела стоп / цель 2 / ушла дальше RB_MAX_RUN_R
RB_MAX_RUN_R = 0.5
STAGE107_OPPOSITE_GUARD = True         # Sweep, Drive, блок отказа, ICT: нет входа против открытой сделки друг друга
ICT4_ZONE_MAX_VISITS = 1               # сколько заходов в зону D1/H4 допустимо ДО снятия (0 = только свежая, -1 = не проверять)
STAGE107_FX_HOLIDAYS = True            # праздники: рынок закрыт с 17:00 NY накануне до 17:00 NY праздника
FX_HOLIDAYS_MMDD = ("12-25", "01-01")
FX_HOLIDAY_EVE_BLOCK_HOURS = 5         # за столько часов до праздничного закрытия новых входов нет (0 = выкл)
STAGE107_MODULE_JOURNAL = True         # входы четырёх новых модулей — в общий журнал, отчёты и веса
STAGE107_NET_R = True                  # итог в R — за вычетом спреда (H4OS_SPREAD_PIPS)
STAGE107_ASYNC_FETCH = True            # котировки грузятся в отдельном потоке, команды отвечают сразу
STAGE107_LEVEL_OTHER_EVENTS = True     # Levels: события других зон той же свечи — строками в той же карточке
STAGE107_LEVEL_DECAY_BY_TIME = True    # Levels: сила неподтверждённой зоны −4 за час, а не за каждый скан
STAGE107_EDGE_RECOVERY = True          # EDGE: выход из тишины, когда «теневые» прогнозы снова в плюсе
EDGE_RECOVERY_MIN_N = 20
STAGE107_NAV_RETRY = True              # Navigator: «ОТКАТ» считается объявленным только после доставки
STAGE107_FVG_MAX_AGE = True            # Imbalance: срок жизни зоны в свечах её ТФ (около 8 нед. / 3 нед. / 1 нед.)
IMBALANCE_ZONE_MAX_AGE_BARS = {"D1": 40, "H4": 90, "H1": 120}
DISBALANCE_D1_MAX_AGE_HOURS = 6        # карточка D1 не позже 6 торговых часов после закрытия дня (0 = без срока)
STAGE107_SETUP_MEMORY_OWN_SOURCE = True  # KILLER: своя история исходов, когда набралось SETUP_MEMORY_OWN_MIN_SAMPLES
SETUP_MEMORY_OWN_MIN_SAMPLES = 20
HMM_CALIBRATION_TAIL_ROWS = 14000
STAGE107_HMM_ONE_CALIBRATION = True

# ── Stage109 · разбор выгрузки /audit_export · 17.12.2026 (False = как раньше) ──────
STAGE109_PATTERN_MIN_STOP = True       # Паттерны: уровень отмены не ближе минимума ниже; плохой RR после этого = отказ
PATTERN_MIN_STOP_ATR = 0.5             # ... в ATR(H1)
PATTERN_MIN_STOP_SPREADS = 3.0         # ... и не меньше трёх спредов пары (H4OS_SPREAD_PIPS)
STAGE109_JOURNAL_SHARED_PARSER = True  # журнал сделок узнаёт карточки Levels «ПРОБОЙ», ATS и Silver Bullet
STAGE109_USD_LIMIT = True              # Sweep, Drive, блок отказа, ICT: одно движение доллара = одна сделка
USD_LIMIT_WINDOW_HOURS = 4             # ... за столько часов
USD_LIMIT_IN_WINDOW = 1                # ... не больше стольких открытых входов в одну сторону доллара
USD_LIMIT_OPEN = 2                     # ... и не больше стольких открытых вообще
STAGE109_SWEEP_SHADOW = True           # H4 Open Sweep: журнал исходов отсеянных разворотов (только статистика)
STAGE109_PIVOT_PULLBACK_TEXT = True    # брифинг: Next Pivot против тренда пишется как откат, а не ЛОНГ/ШОРТ

# ── Stage110 · ZigZag одним сообщением · 17.12.2026 (False = фото + ответ, как раньше) ──
STAGE110_ZIGZAG_ONE_MESSAGE = True     # «📖 АНАЛИТИКА» ZigZag: весь разбор в подписи к фото

# ── Stage111 · белая картинка сессии + Эхо D1/H4/H1 + аудит брифинга · 20.12.2026 (False = как раньше) ──
STAGE111_WHITE_SESSION_CHART = True    # картинка Эхо + Next Pivot + ZigZag: белая, крупная, с пояснениями (как блок отказа / ICT)
STAGE111_ECHO_MTF = True               # Эхо считается ещё на D1 и H4 — только для картинки и строки подписи, на сигналы не влияет
STAGE111_ECHO_TF_HORIZONS = {"H4": (1, 2, 3, 4, 5, 6), "D1": (1,)}   # горизонты в свечах своего ТФ (H4: до 24 ч, D1: следующее закрытие дня)
STAGE111_ECHO_TF_MIN_ANALOGS = 20      # меньше похожих ситуаций — линия ТФ не рисуется
STAGE111_ECHO_TF_MIN_EFFECTIVE = 8     # меньше 8 независимых эпизодов (без перекрытия будущего окна) — линия серая, «без перевеса»
STAGE111_CHART_H1_BARS = 48            # сколько закрытых H1 на картинке
STAGE111_CHART_MAX_FUTURE_H1 = 30      # максимум H1 вперёд (линия D1 обрезается у края с пометкой)
STAGE111_TREND_SIDE_STRINGS = True     # брифинг: Stage109 «откат, не вход» получал строки LONG/SHORT и молча не срабатывал
STAGE111_BRIEFING_FIXES = True         # прогноз сессии: пробитая отмена = сценарий снят; «сила не подтверждена» вместо +0.00; «сила ПРОТИВ»; ритм недели без «_»; «у зоны» вместо «до зоны 0 п.»

# ── Stage112 · белые картинки всех сигнальных модулей + аудит Stage111 · 20.12.2026 (False = как раньше) ──
STAGE112_WHITE_MODULE_CARDS = True     # картинка сигнала = белая карточка: пара, сторона, цифры карточки, график, «КАК ЧИТАТЬ»
STAGE112_WHITE_NATIVE_CHARTS = True    # 9 модулей на matplotlib (OB, Sweep, Ретест, Breaker, Fib+SMC, POC, SB, 62-26, ATS): новый белый график со временем
STAGE112_WHITE_BRIEFING_IMAGES = True  # брифинг: карточки уровней и картинки паттернов — светлые (текст брифинга не меняется)
STAGE112_CARD_MAX_FACTS = 9            # сколько строк карточки выносить на картинку (остальное — в тексте под фото)
STAGE112_LIGHTEN_COLOR_CAP = 0.40      # насколько притемнять яркие цвета при перекраске тёмного графика (0..1, меньше = темнее)
STAGE112_CHART_TRADING_TIME = True     # белая картинка сессии: цели Эхо D1/H4 и шкала времени — в торговых часах (через выходные)

# ── Stage113 · аудит белых карточек Stage112 · 20.12.2026 (False = как в Stage112) ──
STAGE113_WHITE_CARD_FIXES = True       # плашка ЖДЁМ/НАБЛЮДЕНИЕ/АНАЛИТИКА, сначала вход/стоп/цели, подписи не налезают, ✓/✗ в строках

# ── Stage114 · аудит Stage111–113 (только картинки, на сигналы не влияет) ──
STAGE114_WHITE_POLISH = True           # одна колонка цифр в белой карточке; без «Качество» = Score у KILLER; шапка Silver Bullet «· M5»; легенда Эхо цветом своих линий; подпись Эхо не закрывает линию; первая метка времени с днём

# ── Stage115 · белый график паттернов + аудит паттернов (20.12.2026) ──
STAGE115_PATTERN_WHITE_CHART = True     # «Паттерны»: родной белый график (время, цены, подписи у линий, отмена и цели) вместо перекрашенного тёмного
STAGE115_PATTERN_CHART_ZOOM = True      # окно графика по размеру фигуры: маленькая 1-2-3 / флаг не прижимаются к правому краю
STAGE115_HARMONIC_CARNEY_POINTS = False # гармоники: B и D строго по точкам Карни ±0.03 (Гартли D 0.786, Мышь 0.886, Краб 1.618 …). ВЫКЛ: на истории гармоник в 3–7 раз меньше — решение за владелицей
STAGE115_CARD_TF_DEDUP = True           # белая карточка: строка «Таймфрейм: H1 (час)» не повторяет шапку «EUR/USD · H1»

# ── Stage116 · ловушка outside-свечи (20.12.2026) ──
STAGE116_OUTSIDE_CLOSE_RESOLVES = True  # outside-свеча, закрытая за экстремумом прошлой свечи телом ≥0.2 ATR, сама разрешает «двустороннюю ловушку» (раньше — вечный double_trap_unresolved). Откат: False

# ── Stage117 · аудит Stage111–116 (20.12.2026, False = как в Stage116) ──
STAGE117_OUTSIDE_NO_DOUBLE_COUNT = True       # две outside-свечи подряд: одно закрытие не даёт ±6 дважды (Stage116 считал +12)
STAGE117_PATTERN_LABELS_AVOID_CANDLES = True  # график «Паттернов»: плашки ПОДТВЕРЖДЕНИЕ/опор/линий сначала ищут место, где не закрывают свечи
STAGE117_SESSION_LEGEND_PRESENT_ONLY = True   # картинка сессии: в легенде нет Pivot/ATR, если их нет на графике; есть Квазимодо, если он нарисован

# ── Stage118 · «5 манипуляций рынка» (Monxaiding_Traid) для «Паттернов» (20.12.2026) ──
# Правила 1–4 в боте уже есть (ловушка пробоя/снятие ликвидности — killer_trap_guard для всех модулей,
# Turtle Soup, CRT, IDM, H4 Open Sweep). Новое только правило 5: разгон 1–3 свечами прямо в уровень.
STAGE118_PATTERN_CHASE_INTO_LEVEL = True   # «Паттерны»: блок входа после 1–3 свечей подряд с телами >2 ATR у уровня (±0.5 ATR). Откат: False
STAGE118_CHASE_BODY_SUM_ATR = 2.0          # сумма тел серии по направлению, в ATR(H1)
STAGE118_CHASE_LEVEL_ATR = 0.5             # расстояние закрытия до сопротивления/поддержки, в ATR(H1)
STAGE118_CHASE_LEVEL_LOOKBACK_H1 = 18      # где искать уровень: 18 H1 до серии

# ── Stage119 · PDH/PDL по дню терминала (20.12.2026) ──
STAGE119_PDHL_NY_DAY = True   # «Максимум/минимум дня»: вчерашний день = закрытие Нью-Йорка 17:00 из H1 (как AvaTrade и «Блок отказа»), а не D1 Twelve Data 20:00 UTC. Откат: False

# ── Stage120 · белые картинки всех модулей (20.12.2026) ──────────────────────
STAGE120_WHITE_NATIVE_ALL = True      # 15 модулей (Уровни, PDH/PDL, BPR, QM, KILLER, FVG, ZigZag, AMD, Ритм недели, CRT, Фибо, Chain, Консолидация, Фазы, Дисбаланс): родной белый график со временем и ценами вместо перекрашенного тёмного
STAGE120_RETEST_IMAGE_ROUTE = True    # «Ретест» уходил без картинки (слово «уровень» в карточке) + стрелка ЛОНГ/ШОРТ и метки BOS/удержание
STAGE120_WHITE_TEXT_POLISH = True     # на картинке: без повтора названия модуля и стороны в подзаголовке, без повтора цифр, коды по-русски

# ── Stage121 · аудит Stage117–120 (20.12.2026) ──
STAGE121_PDHL_DAY_OF_BAR = True        # PDH/PDL: «вчера» — относительно проверяемой H1, а не часов сервера (последний час дня брал свой же день как PDH/PDL). Откат: False
STAGE121_PDHL_CHART_NY_DAY = True      # картинка PDH/PDL: серый блок «вчерашний день» — 17:00–17:00 Нью-Йорка, а не полночь–полночь UTC. Откат: False
STAGE121_LTF_EVENT_SPAN = True         # стрелка «выход» на M15: Консолидация — сама M15 выхода; Фазы H4/D1 — последняя M15 этой свечи. Откат: False
