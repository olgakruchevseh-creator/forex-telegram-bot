STAGE59 — раунд 5: ZigZag, Liquidity Sweep / карта ликвидности, Demand/Supply, Structure
Ставится поверх Stage58. Все правки откатываются флагами STAGE59_* в конце config.py.

ЗАМЕНИТЬ:
  zigzag_scanner.py
  liquidity_map.py
  liquidity_sweep.py
  demand_supply_context.py
  config.py
  AUDIT_LEDGER_RU.md
ДОБАВИТЬ:
  test_stage59_round5_structure_liquidity_20261207.py
  README_STAGE59_ROUND5_20261207_RU.txt

ИСПРАВЛЕНО
1. ZigZag: формирующийся HL/LH больше не решает структуру (STAGE59_ZIGZAG_TENTATIVE_BREAK_ONLY).
   Формирующийся свинг учитывается, только если уже ломает прошлый экстремум (HH/LL) — такая
   подпись уже не изменится. Реплей: 54% решений LONG/SHORT стояли на формирующемся HL/LH,
   4.7% из них позже стали LL/HH (перерисовка направления).
2. ZigZag: отпечаток карточки по окончательным экстремумам (STAGE59_ZIGZAG_FINGERPRINT_FINAL).
   Продление той же ноги больше не даёт «СТРУКТУРА ПРОДОЛЖЕНА». Реплей: 90 → 73 карточки.
3. ZigZag: «окно движения» только по завершённым ногам (STAGE59_ZIGZAG_DURATION_FINAL_LEGS).
4. Liquidity Sweep: снятие только по свежему пулу (STAGE59_LIQUIDITY_FRESH_POOL_ONLY).
   У пулов появилось время образования (formed_dt). Реплей: 85% «снятий PDH» были 2-м…n-м
   проколом за день; карточек 277 → 179. У S/R-зон времени образования нет — без изменений.
5. Карта ликвидности: «ближайший BSL» только выше цены, SSL — ниже
   (STAGE59_LIQUIDITY_NEAREST_DIRECTIONAL). Было 16% / 13% снимков с пулом не с той стороны.
   Доходит до Master/Killer через Liquidity Context (ERL-цель, OPEN/LOW).
6. Demand/Supply flip: первый ретест ищется после закрытия пробойной свечи
   (STAGE59_DS_FLIP_RETEST_AFTER_BREAK_CLOSE). 94% «ретестов» находились внутри самой пробойной
   свечи, поэтому настоящий ретест всегда был «использован».
7. Demand/Supply: использованный flip не скрывает свежую зону (STAGE59_DS_SPENT_FLIP_*).

Проверено без ошибок: liquidity_context, ict_liquidity_route, structure_context,
manipulation_leg_projection, swing_profile (F54-1 для ZigZag).
Найдено, не исправлено: AUDIT_LEDGER_RU.md, раздел C59.
