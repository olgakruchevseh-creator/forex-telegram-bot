STAGE62 — раунд 8: Master Direction и KILLER (07.12.2026)
Ставится поверх Stage61. Загрузить файлы в корень репозитория с заменой.
Все правки откатываются флагами STAGE62_* в конце config.py.

ЗАМЕНИТЬ:
  master_direction.py
  killer_engine.py
  demand_supply_context.py
  liquidity_context.py
  path_quality_context.py
  config.py
  AUDIT_LEDGER_RU.md
ДОБАВИТЬ:
  test_stage62_round8_master_killer_20261207.py
  README_STAGE62_ROUND8_MASTER_KILLER_20261207_RU.txt

ИСПРАВЛЕНО
1. Master: профиль свинга (+4 / −3) — знак был относительно стороны ZigZag, а не стороны
   Master (STAGE62_MASTER_PROFILE_FOR_SIDE). Реплей: обратный знак в 29% проверок.
2. Demand/Supply: подтверждённая смена роли зоны (flip) видна всем модулям до следующей
   закрытой свечи (STAGE62_DS_FLIP_CONFIRM_SAME_BAR). Раньше её «съедал» Continuation
   Liquidity, который Killer вызывает первым, и у Killer семья Demand/Supply от flip
   была недостижима. Реплей: терялись 3 из 4, стало 0.
3. Liquidity Context: остаток пути до цели ERL — от текущей цены (последняя закрытая
   M15/H1), а не от закрытия H4 до 4 часов назад (STAGE62_LIQUIDITY_CURRENT_PRICE).
   Реплей: OPEN/LOW/EXHAUSTED менялся в 28% проверок. ДОХОДИТ ДО MASTER И KILLER.
4. Path Quality: остаток ERL больше не штрафуется второй раз в Master/Killer
   (STAGE62_PATH_DELTA_NO_RESIDUAL). Оценка, текст и запрет «зрелый тренд» прежние.
5. Killer: средняя оценка карточек — только по засчитанным семействам; схлопнутые
   (OB под D/S, FVG+сессия внутри PO3, Fib+SMC) больше не входят 2–3 раза
   (STAGE62_KILLER_QUALITY_COUNTED_FAMILIES).

ПЕРЕПРОВЕРЕНО
F53-1 (штрафы после потолка) — потребителей качества Master, кроме порога 78, нет: закрыто.
F54-1, F59-5, F59-6 — закрыты (подробности в AUDIT_LEDGER_RU.md).

ВЛИЯНИЕ (реплей Master, 1392 проверки на синтетическом рынке, одна карточка уровня на сторону):
решений Master было 132, стало 114 (+17 новых, −35 ушло), качество изменилось у 26 из 97 общих.

НАЙДЕНО, НЕ ИСПРАВЛЕНО: AUDIT_LEDGER_RU.md, раздел C62.
Тесты: test_stage62_round8_master_killer_20261207.py (12 из 13 падают на старом коде).
Всего 2298 тестов, все проходят.
