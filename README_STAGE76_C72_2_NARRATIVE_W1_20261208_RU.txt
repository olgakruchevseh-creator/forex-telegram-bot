STAGE76 · C72-2 · MULTI-TF NARRATIVE БЕЗ ДВОЙНОГО СЧЁТА (08.12.2026)
Ставится поверх Stage75.

ЗАМЕНИТЬ:
  multi_tf_narrative.py
  config.py
  AUDIT_LEDGER_RU.md
  test_multi_tf_hierarchy_v114.py
  test_stage73_round18_20261208.py
ДОБАВИТЬ:
  test_stage76_narrative_w1_20261208.py
  README_STAGE76_C72_2_NARRATIVE_W1_20261208_RU.txt

ЧТО БЫЛО
Master и Killer сами дают баллы за согласие таймфреймов: старшие D1/H4/H1 и
младшие H1/M15/M5. Narrative смотрел на те же таймфреймы (тот же bias analyze_tf)
и платил за это ещё раз: +3 «согласован», −4 «конфликт», −5 «каскадный конфликт».
W1 при этом не считал никто, кроме Narrative.

ЧТО СТАЛО (флаг STAGE76_NARRATIVE_W1_ONLY)
- В балл Master/Killer от Narrative идёт только W1:
  W1 по направлению +1, против −2, нейтрально 0
  (NARRATIVE_W1_WITH_DELTA / NARRATIVE_W1_AGAINST_DELTA).
- Состояния (СОГЛАСОВАН, КОНФЛИКТ, КАСКАДНЫЙ КОНФЛИКТ …) считаются как раньше.
  Текст тот же, в конце добавлено «в балл только W1: +1». Этот текст лежит в
  результате Master (журнал), в карточки Telegram он не выводится.
- LONG и SHORT считаются зеркально.

РЕПЛЕЙ (синтетика: 4 пары × 1200 H1, шаг 6 H1, обе стороны, 1608 точек)
- Балл Narrative не изменился в 43% точек.
- «Согласован» (+3) → +1 (иногда 0 или −2, если W1 нейтральна/против): у согласованных
  сетапов балл Master/Killer на 1–3 ниже.
- «Конфликт» (−4) и «каскад» (−5) → от −2 до +1: штраф за H4/H1/M15 против уже
  есть у Master/Killer (senior/junior, critical_tf_contradiction).
- Сдвиг балла: −1…−3 в 21% точек, +1…+6 в 36% (почти всё — в конфликтах,
  где Master/Killer и так редко дают карточку).
Цифры с синтетики, не с живого рынка. Сколько карточек добавится/пропадёт,
синтетика не покажет: у Master/Killer нет входных карточек модулей.
Смотреть на живом: KILLER/Master около порога (84 / 78).

ПЕРЕПРОВЕРКА СОСЕДЕЙ
- Другие модули с тем же bias (signal_navigator, signal_release_guard,
  movement_progress, сканеры) используют его как фильтр своей карточки,
  в балл Master/Killer не идут.
- ltf_confirmation меряет micro-BOS/displacement на M15/M5 — другой факт, не повтор.

ОТКАТ: STAGE76_NARRATIVE_W1_ONLY = False в конце config.py.

ТЕСТЫ: test_stage76_narrative_w1_20261208.py (8 тестов, 6 падают на Stage75).
Старые тесты Narrative (v114, Stage73) проверяют прежний балл по состояниям —
в них включён флаг False, их проверки не менялись.
