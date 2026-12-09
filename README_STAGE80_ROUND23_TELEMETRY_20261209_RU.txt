STAGE80 · РАУНД 23 · ТЕЛЕМЕТРИЯ И НАБЛЮДАТЕЛИ (09.12.2026)
Ставится поверх Stage79.

ЗАМЕНИТЬ:
  robustness_audit.py
  system_validation_brain.py
  volume_status.py
  config.py
  AUDIT_LEDGER_RU.md
ДОБАВИТЬ:
  test_stage80_round23_20261209.py
  README_STAGE80_ROUND23_TELEMETRY_20261209_RU.txt

ПРОВЕРЕНО (OBSERVE_ONLY, на сигналы не влияют): diagnostics_observer, data_quality_guard,
causality_guard, market_adaptation_context, pair_character, robustness_audit (+ structural_break_guard,
edge_drift_guard, research_edge_audit, cpcv_audit, parameter_stability), system_validation_brain,
volume_status, quality_calibration_29e, module_funnel, memory_runtime, memory_scan_stage8,
telegram_locale, market_schedule, stage27a_event_integrity, chart_snapshot.

ИСПРАВЛЕНО
1. robustness_audit: OOS-окна, embargo-блоки, просадка, структурный слом и деградация edge шли в
   порядке времени ОЦЕНКИ replay. Архивный проход (раз в 6 ч) дозревает старые SENT на дни позже,
   и они попадали в последнюю OOS-часть. Структурный слом получал ряд вообще без сортировки.
   Теперь порядок — по времени решения (observed_h1_dt). Флаг STAGE80_ROBUST_DECISION_ORDER.
2. system_validation_brain: калибровка уверенности, успешность по источнику, классы провалов и
   walk-forward считались по всем строкам replay, включая BLOCKED/ALLOWED (не отправленные).
   Теперь только SENT, в порядке решения. Флаг STAGE80_VALIDATION_SENT_ONLY.
3. /storage: если часть журнала сжималась или удалялась во время отчёта, команда падала целиком.
   Теперь такая часть пропускается (без флага).

ПРОВЕРЕНО БЕЗ ПРАВОК
- Детектор смены волатильности в /diagnostics: ложные тревоги 1,6% на шуме и 0,6% с реальным
  сессионным профилем H1 (Азия тише, Лондон/Нью-Йорк громче) — сессии ложную «смену» не дают.
- Русификация карточек: ни одна фраза не меняет кусок латинского слова.
- Срок жизни недоставленных карточек (27A), снимки графиков, расписание Пн–Пт — без ошибок.

ЧЕГО ЖДАТЬ ПОСЛЕ ДЕПЛОЯ
Карточки и брифинги не меняются. Меняются только файлы отчётов robustness_audit.json и
system_validation_report.json на Volume.

ОТКАТ: флаги STAGE80_* в конце config.py (False = как в Stage79).
НАЙДЕНО, НЕ ИСПРАВЛЕНО: AUDIT_LEDGER_RU.md, C80-1…C80-4. Главное — C80-2: исходы SENT пересекаются
по времени, а PSR/DSR считают их независимыми (доверие к edge завышено); решать после накопления журнала.
Проверить 25–26.12: /diagnostics на праздники (C80-4).
Тесты: test_stage80_round23_20261209.py (6 тестов, все падают на коде Stage79).

Следующий раунд: служебные модули (ohlc_*, storage_*, patterns_history_*, h1_backfill_pilot,
w1_finality_audit_28f) + C79-2 (D1 в служебных журналах).
