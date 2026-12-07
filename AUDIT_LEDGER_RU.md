# Реестр помодульного аудита (AUDIT_LEDGER)

Один файл на весь аудит. Каждое исправление записывается сюда вместе со списком модулей,
которые им пользуются. Каждый раунд начинается с чтения этого файла: если модуль раунда стоит
в колонке «Перепроверить», его проверяют уже с учётом исправления.

Статусы: ОТКРЫТО — зависимый модуль ещё не проверен с учётом исправления;
ЗАКРЫТО — проверен, совместим (или доправлен — указать этап).

## Исправления

| ID | Этап | Модуль / функция | Что изменилось в смысле выхода | Перепроверить | Статус |
|---|---|---|---|---|---|
| F53-1 | Stage53 | master_direction.analyze_symbol | штрафы контекста/режима/истощения/книг после потолка 94 → итоговое quality может быть ниже, чем раньше | bot (лимиты Master), historical_module_replay (сравнение со старыми записями) | ОТКРЫТО |
| F53-2 | Stage53 | mss._confirmed_mss | MSS только на первом закрытии за уровнем; на следующих 2–4 барах — None | order_block, breaker_block, amd_power_of_three, structure_context, continuation_liquidity_context, layer16_structured_intelligence | ЧАСТИЧНО: structure_context (ищет MSS назад через _recent_delivery_shift) и continuation_liquidity_context (LTF shift 461→445 на 1800 снимках, READY не меняется) совместимы — Stage59; остальные ОТКРЫТО |
| F53-3 | Stage53 | choch._confirmed_choch | CHOCH только на первом закрытии | order_block, breaker_block, amd_power_of_three, continuation_liquidity_context, layer16_structured_intelligence | ЧАСТИЧНО: continuation_liquidity_context совместим (Stage59); остальные ОТКРЫТО |
| F53-4 | Stage53 | cisd._detect | пул ликвидности 20 баров → CISD реже (−38%) | structure_context, demand_supply_context, manipulation_leg_projection, order_block, breaker_block, continuation_liquidity_context, layer16_structured_intelligence | ЧАСТИЧНО: structure_context, demand_supply_context (CISD необязателен, есть путь через displacement), manipulation_leg_projection (ищет CISD 8 H1 назад), continuation_liquidity_context совместимы — Stage59; остальные ОТКРЫТО |
| F53-5 | Stage53 | analysis.already_closed_beyond | новая функция, старые выходы не меняет | — | ЗАКРЫТО |
| F54-1 | Stage54 | swing_profile.completed_swing_profile | профиль по последней ЗАВЕРШЁННОЙ ноге; при одной final-ноге — None | zigzag_scanner (profile_confirmation), master_direction (+4 / −3) | zigzag_scanner ЗАКРЫТО (Stage59: consensus по завершённой ноге согласован — при растущем свинге последняя завершённая нога противоположна, знак учитывается через pside); master_direction ОТКРЫТО (раунд 8) |
| F54-2 | Stage54 | hmm_regime | HMM_REGIME_*/HMM_OBSERVATION_LOG/HMM_CALIBRATION_* из config (значения те же) | pair_character_matrix | ОТКРЫТО (раунд 7) |
| F54-3 | Stage54 | hmm_calibration._pairs | переход только H1 → следующий торговый H1 | hmm_adaptive_context (через файл калибровки) | ЗАКРЫТО |
| F54-4 | Stage54 | hmm_adaptive_context.build | 0.0 ECE/Brier = значение; HALF_LIFE из config; длительность ≤ 10000 | pair_character_matrix | ОТКРЫТО (раунд 7) |
| F54-5 | Stage54 | decision_journal + numerical_parameter_registry.snapshot_ref | в строке журнала parameter_snapshot_ref {id} вместо parameter_snapshot; полный снимок — parameter_snapshots.jsonl | killer_audit, daily_calibration_report, replay_calibration, historical_module_replay (если начнут читать снимок) | ОТКРЫТО (раунды 14, 19) |
| F55-1 | Stage55 | layer16_structured_intelligence (P/D, маршрут ERL) | факт P/D несёт сторону модуля: премиум для LONG = −1, равновесие = 0, ТФ H1; маршрут ERL с остатком LOW/EXHAUSTED = 0. Раньше оба всегда «за» кандидата | layer17–20 (меньше бесплатных семей → реже DIVERSE/MATURE), layer21–25 | ЗАКРЫТО для 17–25 (раунд 2, Stage56) |
| F55-2 | Stage55 | layer16 → module_evidence_bus.snapshot(pair, 0) | в факты попадают события модулей обеих сторон (раньше только стороны кандидата) | layer17 (INTERNAL_SIDE_CONFLICT в семье → L18 CONFLICTED), layer18–25 | ЗАКРЫТО для 17–25 (Stage56: L25 считает массу только по фактам «за») |
| F55-3 | Stage55 | layer21.assess | conflict_ratio и directional_entropy с весами ТФ (как в L22–24); навык Brier против базовой частоты (coverage из L14) | layer25–45 (читают uncertainty / reliability / shadow_probability) | ЗАКРЫТО (Stage57: L26–45 перепроверены на 3000 наборах фактов, доправлены L26/L27/L28/L45) |
| F55-4 | Stage55 | layer22.assess | uncertainty 0.0 больше не читается как 100 (`x or 100`) | layer23–45 через shadow_interval | ЗАКРЫТО (Stage57: L26–45 перепроверены на 3000 наборах фактов, доправлены L26/L27/L28/L45) |
| F55-5 | Stage55 | layer24.assess | evidence_margin со знаком: перевес против кандидата = 0 | layer25–45 (mathematical_resilience) | ЗАКРЫТО (Stage57: L26–45 перепроверены на 3000 наборах фактов, доправлены L26/L27/L28/L45) |
| F56-1 | Stage56 | elliott_waves._swings | растущий последний свинг ZigZag (final=False) больше не конец волны: «формируется волна 4» → «формируется волна 3», пока цена обновляет экстремум. На синтетике метка менялась в 282 окнах из 367 | zigzag_scanner.briefing_status (только текст) | ЗАКРЫТО |
| F56-2 | Stage56 | zigzag_correction_structure._decorate | растущий свинг = кандидат; A-B-C с растущей C = C_FORMING_CANDIDATE, а не ABC_CONFIRMED; HH/HL — только по окончательным свингам | zigzag_scanner (только строки «H1 swing-структура», «A-B-C H1») | ЗАКРЫТО |
| F56-3 | Stage56 | layer25.assess | масса/разнообразие только по фактам «за»; 100% «против» = OPPOSED_INFORMATION (было INFORMATIVE 90.3) | layer26–45 (читают information_value) | ЗАКРЫТО (Stage57: L26–45 перепроверены на 3000 наборах фактов, доправлены L26/L27/L28/L45) |
| F56-4 | Stage56 | news.interpret_print | для %-релизов порог 0.05 п.п. вместо относительных 4% | trade_lifecycle.classify_news → Master (NEWS_SURPRISE_WITH/AGAINST), bot (карточка факта) | ОТКРЫТО (раунд Master/news в живом журнале) |
| F56-5 | Stage56 | briefing_delivery.compact_pair_caption | одна строка на «Текущая зона/Поддержка/Сопротивление/Отмена/…» | — | ЗАКРЫТО |
| F57-1 | Stage57 | layer26.assess | estimator gap = модуль разности доли «за» L21 (1−conflict_ratio) и постериора L23 сверх 80% полосы постериора (было: сжатая к 0.5 shadow против несжатого постериора) | layer27–45 (mathematical_coherence) | ЗАКРЫТО (Stage57) |
| F57-2 | Stage57 | layer28.assess | decision_margin = 0.5+0.5·tanh(raw/strong): больше не 0 у слабых стеков, порядок сохраняется | layer29–45 (margin) | ЗАКРЫТО (Stage57) |
| F57-3 | Stage57 | layer45.assess | уровень только из координат; согласие L44 — вычет ≤ 10 п.п. | mathematical_consensus_bridge → decision_journal (score_pct) | ЗАКРЫТО (Stage57); старые записи журнала не сравнимы с новыми по score_pct |
| F57-4 | Stage57 | layer27.assess | LOCAL_WEAK_LINK по минимальной координате; новые поля weakest_source/weakest_source_score | layer28 (читает только uncertainty_budget — не меняется) | ЗАКРЫТО |
| F57-5 | Stage57 | layer15.assess | новое поле setup_state (= state), которое L17 читал всегда и журналил None | layer17 (layer15_setup_state) | ЗАКРЫТО |
| F58-1 | Stage58 | zone_reaction_confirmation | без сохранённого касания ищется первое касание в окне max_touch_age; Recovery Closure стал достижим у OB/MB (OB на реплее: 1 → 4 карточки, 3 из них Recovery) | order_block, mitigation_block, breaker_block, imbalance, bpr, demand_supply_context | ЗАКРЫТО (все 6 вызовов проверены: окно не заходит за created_dt) |
| F58-2 | Stage58 | order_block.confirm_retest | H4-блок: часы ретеста и окно M15 начинаются с закрытия импульсной H4 | breaker_block (получает сломанные OB) | ЗАКРЫТО |
| F58-3 | Stage58 | imbalance.validate_zone / _update_zone | качество от базы (было накопление до +26); реакция, не прошедшая фильтры, истекает через 3 бара | Killer/Master (читают карточки Imbalance), po3_fvg_context | ЗАКРЫТО |
| F58-4 | Stage58 | bpr._reaction / analyze_symbol | жизнь зоны 48 H1 (было до 557); контекстный голос только в роли зоны (42% голосов были против роли) | master_direction, briefing, next_pivot_projection | ЗАКРЫТО |
| F58-5 | Stage58 | quasimodo_engine._newest_setup | «голова» = экстремум до слома (42% сетапов были на устаревшем экстремуме) | — | ЗАКРЫТО |
| F58-6 | Stage58 | crt_candle_range._invalid_crt_path | свеча sweep, коснувшаяся противоположной границы, = цель выполнена | — | ЗАКРЫТО |
| F59-1 | Stage59 | zigzag_scanner._structural_swings (_swing_side, _sequence) | формирующийся свинг решает структуру, только если уже ломает прошлый экстремум (HH/LL). Формирующийся HL/LH не учитывается: на реплее 54% решений LONG/SHORT стояли на нём, 4.7% из них потом стали LL/HH (перерисовка) | structure_context (labels из sequences), master_direction / echo / navigator (zigzag_directions), briefing (строка ZigZag), zigzag_correction_structure (получает confirmed_h1 — не меняется) | ЗАКРЫТО для structure_context (тесты hierarchy/stage51 прошли); остальные — в их раундах |
| F59-2 | Stage59 | zigzag_scanner._fingerprint | отпечаток по окончательным экстремумам (last_extremes): продление той же ноги больше не карточка «СТРУКТУРА ПРОДОЛЖЕНА». Карточек ZigZag на реплее 90 → 73 | bot (маршрутизация event_id) | ЗАКРЫТО |
| F59-3 | Stage59 | zigzag_scanner (окно движения) | медиана длительности только по завершённым ногам | session_projection_reports (duration_low/high) | ЗАКРЫТО |
| F59-4 | Stage59 | liquidity_map.LiquidityPool.formed_dt + liquidity_sweep._pool_already_swept | sweep только по пулу, через который цена не проходила после его образования. 85% «снятий PDH» были 2-м…n-м проколом за день; детекций 541 → 301, карточек 277 → 179 (у пулов со временем образования 191 → 38). У S/R-зон времени образования нет — без изменений | liquidity_map.snapshot (новое поле), все build_map-потребители (поле с default) | ЗАКРЫТО |
| F59-5 | Stage59 | liquidity_map.nearest | BSL только выше цены, SSL только ниже (16% / 13% снимков возвращали пул не с той стороны) | liquidity_context (ERL-цель, residual OPEN/LOW → score ±), ict_liquidity_route, continuation_liquidity_context | ОТКРЫТО: Master/Killer (раунд 8) |
| F59-6 | Stage59 | demand_supply_context._flip_context | первый ретест flip-зоны — после закрытия пробойной свечи (94% «ретестов» были внутри неё → реальный ретест всегда CONSUMED). FLIP_CONFIRMED 18 → 14 (4 были реакцией внутри пробоя) | killer_engine, master_direction, continuation_liquidity_context (score ±2) | ЗАКРЫТО для continuation; Master/Killer — раунд 8 |
| F59-7 | Stage59 | demand_supply_context.analyze_symbol | использованный/проваленный flip больше не возвращается и не скрывает свежую зону той же стороны | те же | ЗАКРЫТО |
| F60-1 | Stage60 | liquidity_map.swept_context | контрольный аудит F59-4: карточка Liquidity Sweep брала только первое снятие пула, а swept_context (статус по последним 16 M15) — любое. 162 из 389 выборов (42%) были пулом, снятым ещё до окна статуса; стало 5 из 248 (остаток — граница окна). Теперь пул, пробитый H1 между образованием и окном статуса, не «sweep» | liquidity_context (sweep_side/reclaimed), ict_liquidity_route (SWEPT_RECLAIMED → READY → +Master), silver_bullet_ict, echo_projection | ОТКРЫТО: silver_bullet_ict, echo (их раунды) |
| F60-2 | Stage60 | config.HARMONIC_CONFIRM_FROM_D False → True | П1 Stage44: подтверждение гармоники по 8 H1 ДО D и запрет «реакция > 2 ATR от D» исключали друг друга. Реплей 4×200 дней: достижимо H1 1 из 45 геометрий → 12 из 45; H4 без изменений (2 из 8) | patterns.process_market | ЗАКРЫТО |
| F60-3 | Stage60 | patterns.structural_patterns (BOS) | П3 Stage44: без установленной структуры (swing_character=None) BOS выпускался в обе стороны; теперь не выпускается (H1: 6 из 268 BOS) | patterns_mtf, pattern_failure_context (видит structural) | ЗАКРЫТО |
| F60-4 | Stage60 | patterns.candlestick_patterns | «Три солдата/вороны»: 4-я свеча той же серии давала вторую карточку через 1 бар (H1 16 из 65 солдат). Солдаты H1 65 → 49, вороны 51 → 44, H4 48 → 36, 37 → 32, повторов 0 | — | ЗАКРЫТО |
| F60-5 | Stage60 | patterns._figure_measurement / _residual_potential / senior_figure_state | П5 Stage44: карточка печатала высоту шея→голова (дальняя вершина), а поздний вход и цель старшей фигуры мерили до правого плеча (второй вершины). Г&П: медиана расхождения ×1.6–1.8; двойные — 23 из 122 >15%. Теперь одна высота | navigator (читает высоту из карточки — не меняется), stage30b роль «ОТКАТ/СЛОМ» | ЗАКРЫТО |
| F60-6 | Stage60 | patterns.senior_figure_state | П4 Stage44: гармоника была «старшей фигурой». _pattern_origin возвращал саму D → подставлялись выдуманные цель/отмена ±1 ATR; в пул попадали гармоники без H1-подтверждения и силы. Гармоника больше не старшая фигура | patterns_mtf (витрина брифинга), stage30b_card_role | ЗАКРЫТО |
| F60-7 | Stage60 | patterns._strength_confirms | П2 Stage44: нет данных силы = лог PATTERN_HARMONIC_NO_STRENGTH (раньше молча как «сила против») | — | ЗАКРЫТО |

## Найдено, не исправлено (ждёт реплея на журнале)

| ID | Где | Суть | Затронет |
|---|---|---|---|
| C53-1 | analysis.zigzag / ZIGZAG_PCT | порог свинга 2.14 ATR на M5 … 0.55 ATR на D1 | все модули структуры |
| C53-2 | killer_engine.evaluate | TR1 1.0 ATR при стопе 1.2 ATR (RR 0.83) | killer_audit, отчёты |
| C53-3 | killer_engine / master_direction | H1 считается и в старших, и в младших ТФ | пороги 84 / 78 |
| C53-4 | config.py | 84 параметра не читаются ни одним модулем | — |
| C53-5 | analysis.currency_strength | для 7 USD-пар gap ≡ доходность пары за 4 H1 | все *_MIN_STRENGTH_GAP |
| C54-1 | market_hours | зимой (ноябрь–март) рынок открывается в Вс 22:00 UTC, а бар Вс 21:00 считается торговым; летом бар Пт 21:00 считается торговым, хотя рынок уже закрыт. 1 котировка выходных в неделю попадает в H1 | все модули через bot.drop_weekend_bars; тест stage17 закрепляет нынешнее правило |
| C54-2 | layer14_adaptive_confidence | сравнивает «вероятность» (эвристику) с целевым покрытием 0.80, а не с точкой безубытка TR1 | только телеметрия |
| C54-3 | evidence_families | «Удержание», «Ложный пробой», «Смена роли», «Выход из фазы» без семьи; KILLER чинит это сам (Stage36/38), Master — через имя модуля; KILLER и Master классифицируют одну карточку по-разному (Stage37) | killer_engine, master_direction |
| C54-4 | hmm_calibration | «правильный ответ» = следующее состояние той же HMM, т.е. проверяется самосогласованность, а не рынок; температура подбирается на тех же данных (in-sample) | только телеметрия |
| C54-5 | hmm_regime.record_observation | каждый новый H1 по каждой паре перечитывает весь растущий jsonl для калибровки | диск/время на Railway |
| C55-1 | layer21–24 | все веса (0.28/0.22/…, веса ТФ 1.00…0.12, пороги состояний 0.70/0.72/0.48) — ручные, не подобраны на исходах; слои честно помечены OBSERVE_ONLY и statistical_guarantee=False | только телеметрия до реплея на журнале |
| C55-2 | layer21 | conflict учитывается дважды: в structural_score (directional_consistency) и отдельно −0.16·conflict в shadow | shadow_probability (не живая) |
| C55-3 | layer21–24 | _side/_tf_weight продублированы в 4 файлах — при правке весов менять во всех | — |
| C56-1 | news.classify_effect | подстроки без границ слова: «ism» ловит «Tourism», «refi» — любые слова с этим фрагментом | направление факта по редким событиям |
| C56-2 | news.cpi_pair_guard | минуты до релиза усекаются к нулю (59 с → «через 0 мин») | только текст |
| C56-3 | elliott_waves | границы отмены для волн 3 и 5 = конец волны 2/4 (новый экстремум отката считается «нарушением», а не продолжением волны 2/4); жёсткая граница по правилам — начало волны 1 | только текст |
| C56-4 | market_data_coherence.inspect | при сбое одной пары H1 добавляет вторую причину «26 закрытых свечей» (дубль в тексте причины) | только текст причины |
| C57-1 | layer40 / layer41 / layer35 | «избыточность» измеряется по близости 9 чисел в ОДНОМ снимке. Это не избыточность (для неё нужна корреляция по многим решениям), и она противоречит L26/L44, которые наказывают разброс тех же чисел. Итог на 2500 наборах: L40 REDUNDANCY_CONTROLLED — 0 раз, сильный сетап (8 фактов H4/H1 за) всегда REDUNDANCY_HIGH, у L41 — WARNING, у L35 — OVERCOMPLEXITY_RISK. Чинить нужно корреляцией по журналу: в журнал сейчас пишутся только итоги L45 | только телеметрия |
| C57-2 | layer21 | shadow_probability не может превысить ~0.66 даже при идеальной калибровке (raw ≤ 0.5+0.16) — для калибровки по исходам шкала сжата | только телеметрия |
| C57-3 | layer15 | generic_sequence — список присутствующих типов фактов в фиксированном порядке, а не порядок по времени; basis «ORDERED_EVENTS» это преувеличивает | только телеметрия |
| C57-4 | layer29–45 | все слои строятся из одних и тех же 9 координат; «независимых» проверок среди 26–45 нет, это 20 разных сводок одного вектора (L34 это честно помечает) | только телеметрия |
| C58-1 | order_block.confirm_retest | LONG-ретест может выйти на медвежьей H1 (тело против стороны); флаг STAGE32_OB_BODY_DIRECTION_BLOCK=False с Stage32, только лог OB_REACTION_AGAINST_BODY. Решать по логам | Order Block |
| C58-2 | mitigation_block._candidate | определение «sweep → слом → возврат» по ICT — это Breaker, а Mitigation Block — слом БЕЗ снятия экстремума. Влияет только на подпись/бонус +2 | OB-карточка (строка MB) |
| C58-3 | bpr.format_message | шире зона → выше качество (width·18), хотя узкая зона точнее | качество BPR |
| C58-4 | imbalance (зоны FVG) | у FVG нет срока жизни: ретест H1-FVG через недели допустим. Ограничено только 500 последними зонами | Imbalance |
| C58-5 | po3_fvg_context | «SWEEP» находится и в пути реакции SWEEP_RECLAIM карточки FVG → has_liquidity_sweep=True; влияет только на строку описания | KILLER/Master текст |
| C59-1 | continuation_liquidity_context | READY не достигнут ни разу на 1800 снимках (ни со Stage53, ни без): нужны одновременно BOS на последней H4/H1, sweep+reclaim, подтверждённая D/S-реакция и LTF shift на том же баре. Модуль даёт только +1/+2 за частичную готовность | Master/Killer (score_delta ≤ 4) |
| C59-2 | liquidity_sweep / liquidity_map | у S/R-зон нет времени образования → «снятие» зоны допускается повторно; после F59-4 зоны дают 141 из 179 карточек | Liquidity Sweep |
| C59-3 | liquidity_sweep.liquidity_levels | не вызывается ни одним модулем; помечает формирующийся свинг H4 как «подтверждённый экстремум» | — |
| C59-4 | demand_supply_context._candidate | зона не проверяется на свежесть: реакция на 2-е…n-е касание в пределах 12 баров поиска засчитывается как на первое | D/S (±2) |
| C59-5 | zigzag_scanner (строки «Последний максимум/минимум», extrema) | показывают формирующийся свинг; это текущий экстремум, не подтверждённый — только текст | — |
| C60-1 | patterns._chart_figure | П6 Stage44: «плоская» граница = наклон ≤0.015 ATR на свечу; за окно H1 (60) это до 0.9 ATR, D1 (120) — 1.8 ATR. Сходимость меряется от фиксированных 18 баров. На синтетике фигур-пробоев почти нет (H1: 2 за 800 дней), поэтому порог не подобрать без живой истории | классификация прямоугольник/треугольник |
| C60-2 | patterns._pattern_allowed | П7 Stage44: свечная фигура W1/D1 допускается по большинству D1/H4/H1 — младшие ТФ решают судьбу недельной свечи. Политика, не ошибка расчёта | свечи W1/D1 |
| C60-3 | patterns._flag_pennant_patterns | П8: окна жёсткие (древко 7, консолидация 9), нет geometry_id; на синтетике 3–5 флагов на 800 дней | флаги/вымпелы |
| C60-4 | patterns.structural_patterns | уровень BOS берётся из _pivots, а разрешение (структура) — из ZigZag swing_character: разные системы пивотов. Двойная вершина/дно не требует тела пробойной свечи в сторону (BOS, Г&П, фигуры требуют) | BOS, DT/DB |
| C60-5 | pattern_failure_context | П10: провал ищется только среди structural (двойные, BOS, Г&П) | Killer/Navigator/Master (провал фигуры) |

## Раунды

| № | Модули | Статус |
|---|---|---|
| 0 | ядро: analysis, mss, choch, cisd, master_direction, killer_engine, currency_strength_math, pattern_entry_m15, killer_trap_guard, strategy_book_policy | Stage53 |
| 1 | market_hours, signal_contract, mathematical_input_safety, module_evidence_bus, hmm_calibration, abc_correction_geometry, hmm_adaptive_context, swing_profile, score_wording_28d, journal_storage, stage29c_quality_observer, macro_event_journal, evidence_families, layer11–14, layer17–20, evidence_reliability_context, numerical_parameter_registry (+ hmm_regime, decision_journal — точечно) | Stage54 |
| 2 (часть) | математические слои 21–24 + их вход layer16 | Stage55 |
| 2 (завершение) | briefing_delivery, market_data_coherence, elliott_waves, zigzag_correction_structure, journal_tail, news, layer25 | Stage56 |
| 3 | математические слои 15, 26–45 (+ mathematical_consensus_bridge, проводка в signal_context) | Stage57 |
| 4 | order_block, breaker_block, mitigation_block, bpr, imbalance, crt_candle_range, quasimodo_engine, po3_fvg_context (+ zone_reaction_confirmation) | Stage58 |
| 5 | zigzag_scanner, liquidity_sweep, liquidity_map, liquidity_context, ict_liquidity_route, demand_supply_context, structure_context, continuation_liquidity_context, manipulation_leg_projection, swing_profile (F54-1) | Stage59 |
| контроль | повторная проверка Stage53–59: все 36 флагов STAGE53–59 на месте и читаются своими модулями; 2255 тестов; перепроверка F59-4 в соседних модулях → F60-1 | Stage60 |
| 6 | patterns (свечи, структура, фигуры, 1-2-3, гармоники, старшая фигура, поздний вход), patterns_mtf; pattern_entry_m15 — в раунде 0 | Stage60 |
