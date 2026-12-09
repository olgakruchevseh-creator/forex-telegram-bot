STAGE81 · РАУНД 24 · СЛУЖЕБНЫЕ МОДУЛИ + C79-2 · 09.12.2026

Загрузить в корень репозитория с заменой одноимённых файлов (28 файлов).

ЗАМЕНИТЬ:
  config.py, bot.py
  ohlc_quality_audit.py, ohlc_history_journal.py, ohlc_close_revision_observe.py, ohlc_vendor_probe.py
  ohlc_backfill_preview.py, ohlc_triplet_report.py, ohlc_origin_report.py, ohlc_conflict_trace.py,
  ohlc_conflict_vendor_manual.py, storage_growth_28g.py
  historical_module_replay.py, historical_direction_calibration.py, disbalance_calibration_28f.py,
  pdh_pdl_audit_28g.py, replay_calibration.py, patterns_history.py, patterns_history_sources.py
  AUDIT_LEDGER_RU.md
  test_ohlc_cache_finality_stage6_20261117.py, test_ohlc_calendar_profiles_stage2z_20261120.py,
  test_patterns_h1_finality_session_stage2l_20261120.py, test_patterns_history_segments_stage2e_20261120.py,
  test_stage28f_w1_disbalance_observe_20261126.py, test_stage29b_audit_fixes_20261126.py
  (старые тесты закреплены на прежнем поведении флагами = False, их проверки не изменены)
ДОБАВИТЬ:
  test_stage81_round24_20261209.py
  README_STAGE81_ROUND24_SERVICE_20261209_RU.txt

ПРОВЕРЕНО: ohlc_history_journal, ohlc_close_revision_observe, ohlc_vendor_probe, ohlc_quality_audit,
ohlc_calendar_profiles, ohlc_backfill_preview, ohlc_conflict_trace / evidence / verify_workflow /
vendor_manual, ohlc_origin_report, ohlc_triplet_report, ohlc_timebase_probe, storage_archive_27e,
storage_growth_28g, patterns_history (+ _integrity, _sources), h1_backfill_pilot, w1_finality_audit_28f.

ИСПРАВЛЕНО
1. Память (F81-1). Раз в 6 часов аудит качества OHLC читал в память ВЕСЬ архив SQLite, причём
   прямо в скане (event loop стоял). На синтетическом архиве за год (7 пар × 6 ТФ, ~1 млн свечей):
   пик 662 МБ и ~6 с остановки. Сейчас архиву ~1,5 месяца, но он растёт каждый день.
   Теперь таблица читается потоком, а свечи для сравнений ТФ — только в нужных окнах:
   отчёт побайтно тот же (сверено со старым кодом), пик 15 МБ, запуск в отдельном потоке.
   Без флага.
2. Реплеи видели выходные (F81-2). Поставщик котирует Forex в выходные (с движением), живой бот
   эти свечи выбрасывает и в выходные не сканирует. Офлайн-реплеи брали их из архива:
   - реплей направления силы и реплей модулей: ~28% часов ленты — внутри закрытия; модели
     (ZigZag, Echo, Pivot, сила валют) считались на выходных свечах;
   - Patterns-история оставляла в проверке H1 Пт 22–23 и Вс 20;
   - запасной путь replay_calibration мог дать пятничному сигналу «исход 8H» по свечам Пт 22–23.
   Теперь все они видят рынок как живой бот. Доля исходов в /patterns_history больше не
   заблокирована навсегда из-за выходных в архиве (они там есть всегда) — блокирует только
   конфликт цен архив/кеш. Флаг STAGE81_REPLAY_LIVE_WEEKEND_VIEW.
3. C79-2: D1 в служебных модулях закрыта в 20:00 UTC, как у живого бота (было 00:00).
   Архив сохраняет D1 после 5 минут стабилизации и только из ответа после закрытия; реплей
   Disbalance проверяет D1-кандидата в тот же час, что и живой бот; /pdh_audit не пишет
   «D1 ещё не закрыта» с 20:00 до 24:00 (/pdh_pdl_audit). Флаг STAGE81_SERVICE_D1_CLOSE_20UTC.
4. Мелкое, без флагов: SQL-запросы четырёх отчётов писали строку в двойных кавычках (на сборке
   SQLite без этой поблажки команда падала бы); /storage_growth падал, если временный файл
   исчезал во время обхода (класс F80-3); журнал ручных сверок Twelve Data вытеснял самые свежие
   перепроверки вместо самых старых.

ПРОВЕРЕНО БЕЗ ПРАВОК: storage_archive_27e (удаление только после внешней копии с полной
проверкой SHA-256 и локального gzip — условия соблюдены), h1_backfill_pilot (одна транзакция на
всю корзину, старые свечи не перезаписываются), w1_finality_audit_28f, ohlc_timebase_probe,
ohlc_conflict_*, ohlc_origin_report.

ЧЕГО ЖДАТЬ ПОСЛЕ ДЕПЛОЯ
Торговые карточки, брифинги и пороги не меняются. Меняются: файл ohlc_quality_observe.json
(метки выходных по календарю бота), D1 в архиве появляется в ~20:05 UTC вместо 00:05,
офлайн-отчёты (/module_replay, /strength_replay, /disbalance_calibration, /patterns_history) — без выходных часов.
В /patterns_history может появиться строка «+1 ATR раньше −0,75 ATR: …%», если выборка ≥ 10.

ОТКАТ: флаги STAGE81_* в конце config.py (False = как в Stage80).
НАЙДЕНО, НЕ ИСПРАВЛЕНО: AUDIT_LEDGER_RU.md, C81-1…C81-7. Главное — C81-5: после C79-2 D1-события
Disbalance (20:00 UTC) с горизонтом 8 H1 почти всегда «через ночь», калибровка D1 пустая — нужен
отдельный горизонт для D1 (решение).
Тесты: test_stage81_round24_20261209.py (13 тестов, все падают на коде Stage80); всего 2552 прошло.

Следующий раунд: по реестру — остаток (journal/briefing-служебные: daily_calibration_report,
killer_audit, decision_journal F54-5, news F56-4) или C81-5 по решению.
