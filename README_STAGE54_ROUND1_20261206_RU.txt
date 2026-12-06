Stage54 — помодульный аудит, раунд 1 из 17 (06.12.2026). Включает Stage53. LONG/SHORT и пороги не менялись.

Проверены построчно 23 модуля (~2350 строк): market_hours, signal_contract, mathematical_input_safety,
module_evidence_bus, hmm_calibration, abc_correction_geometry, hmm_adaptive_context, swing_profile,
score_wording_28d, journal_storage, stage29c_quality_observer, macro_event_journal, evidence_families,
layer11/12/13/14/17/18/19/20, evidence_reliability_context, numerical_parameter_registry.

ЗАМЕНИТЬ (Stage54):
1. swing_profile.py
2. hmm_regime.py
3. hmm_calibration.py
4. hmm_adaptive_context.py
5. numerical_parameter_registry.py
6. decision_journal.py
7. config.py (3 флага STAGE54_* в конце; флаги STAGE53_* тоже там)
ДОБАВИТЬ:
8. test_stage54_round1_20261206.py
9. README_STAGE54_ROUND1_20261206_RU.txt
10. AUDIT_LEDGER_RU.md (реестр исправлений и связей между модулями)

Что исправлено:
- swing_profile: «профиль завершённого свинга» строился по ноге, которая ещё растёт
  (последний свинг ZigZag не окончательный). Контрольная цена и сторона двигались с каждым баром.
  Теперь — последняя нога с двумя окончательными концами. На синтетике смена контрольной цены
  на соседних H1: 20.4% → 15.2%. Влияет на profile_confirmation в ZigZag (Master +4/−3).
  Откат: STAGE54_SWING_PROFILE_FINAL_LEG = False.
- HMM: параметры HMM_* в config.py не читались (код брал числа из себя и переменных окружения).
  Теперь берутся из config (значения те же, поведение не меняется), окружение по-прежнему главнее.
- HMM-калибровка: «переход на следующий H1» включал дыры (3 ч, 10 ч после перезапуска) и дубли
  одного часа. Теперь только соседние торговые часы (через выходные — Пт 21:00 → Вс 21:00).
  Откат: STAGE54_HMM_STRICT_NEXT_H1 = False.
- HMM adaptive: идеальное ECE = 0.0 считалось «нет данных» и превращалось в худшее 1.0
  (ошибка `x or default`). Ожидаемая длительность режима ограничена 10000 H1 (было до 10^12).
- Журнал решений: каждая строка несла полный снимок 1011 параметров config (~35 КБ),
  хотя он меняется только при деплое. Теперь в строке parameter_snapshot_ref {id},
  а сам снимок пишется один раз на версию в parameter_snapshots.jsonl.
  Строка журнала легче примерно на 35 КБ. Откат: STAGE54_PARAMETER_SNAPSHOT_BY_ID = False.

Найдено, не исправлено (в AUDIT_LEDGER_RU.md, раздел C54): зимний бар Вс 21:00 UTC считается торговым,
Layer14 сравнивает эвристику с целью 0.80, HMM-калибровка проверяет самосогласованность, а не рынок.

Тесты: 2196 passed, 4 skipped.
