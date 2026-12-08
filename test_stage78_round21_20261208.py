"""Stage78 · Раунд 21: bot.py (проводка и доставка) + notification_guard (антиспам)."""
import ast
import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

import config as cfg
import notification_guard as ng

BOT_SRC = Path(__file__).with_name("bot.py").read_text(encoding="utf8")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _func(name):
    tree = ast.parse(BOT_SRC)
    return next(n for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


class _App:
    """Telegram double: fails the first `fail` sends, records the rest."""

    def __init__(self, fail=0):
        self.fail = fail
        self.sent = []
        self.bot = self

    async def send_message(self, chat_id, text, **_kw):
        if self.fail > 0:
            self.fail -= 1
            raise RuntimeError("telegram down")
        self.sent.append(text)
        return SimpleNamespace(message_id=len(self.sent))

    async def send_photo(self, chat_id, photo, caption=None, **_kw):
        return await self.send_message(chat_id, caption or "")


@pytest.fixture
def bot_mod(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    import bot
    return bot


# ── F78-1: one failed trade card must not abort the scan ────────────────

CARD = "🧱 РЕТЕСТ ORDER BLOCK\nПара: EUR/USD\nНаправление: LONG\nКлючевой уровень: 1.10000\n"


def test_isolated_delivery_reports_failure_instead_of_raising(bot_mod):
    app = _App(fail=1)
    assert _run(bot_mod._deliver_trade_card_isolated(app, 1, CARD)) == (False, False)
    assert _run(bot_mod._deliver_trade_card_isolated(app, 1, CARD)) == (True, False)
    assert len(app.sent) == 1


def test_isolated_delivery_keeps_navigator_inline_flag(bot_mod):
    app = _App()
    ok, inline = _run(bot_mod._deliver_trade_card_isolated(app, 1, CARD, companion_text="🧭 НАВИГАТОР"))
    assert ok and inline
    assert "НАВИГАТОР" in app.sent[0]


def test_scan_loop_continues_without_ack_after_failed_send():
    body = ast.get_source_segment(BOT_SRC, _func("_scan_job_impl"))
    i_send = body.index("await _deliver_trade_card_isolated(")
    i_fail = body.index("if not card_delivered:", i_send)
    i_cont = body.index("continue", i_fail)
    i_ack = body.index("_mark_event_delivered(state, source_event_id)")
    i_remember = body.index("notification_guard.remember(")
    assert i_send < i_fail < i_cont < i_ack < i_remember
    # the outbox entry is written before the send and only ACKed after it
    assert body.index("_enqueue_source(state, source_text") < i_send < body.index("_ack_source(state, source_text)")


# ── F78-2: session briefing failure must not stop scans / news ──────────

@pytest.mark.parametrize("job", ["_scan_job_impl", "_briefing_job_impl"])
def test_session_briefing_call_is_isolated(job):
    func = _func(job)
    guarded = False
    for node in ast.walk(func):
        if isinstance(node, ast.Try):
            for inner in node.body:
                for sub in ast.walk(inner):
                    if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                            and sub.func.id == "_maybe_send_session_briefing"):
                        guarded = guarded or any(
                            isinstance(h.type, ast.Name) and h.type.id == "Exception"
                            and "SESSION_BRIEFING_MONITOR_FAILED" in ast.get_source_segment(BOT_SRC, h)
                            for h in node.handlers)
    assert guarded, job


# ── F78-3: one forced refetch per briefing job for advance news warnings ─

def test_news_warnings_share_one_fresh_fetch(bot_mod, monkeypatch):
    bot = bot_mod
    calls = {"force": 0, "sent": []}

    def fake_fetch(_key, force=False):
        if force:
            calls["force"] += 1
        return {}

    events = [SimpleNamespace(event_id=f"e{i}") for i in range(3)]
    monkeypatch.setattr(bot.market_schedule, "automatic_jobs_allowed", lambda: True)
    monkeypatch.setattr(bot, "load_state", lambda: {"chat_id": 1})
    monkeypatch.setattr(bot, "save_state", lambda state: None)
    monkeypatch.setattr(bot, "env", lambda name: "key")
    monkeypatch.setattr(bot, "fetch_market", fake_fetch)
    monkeypatch.setattr(bot, "market_coverage", lambda market: {"complete": False})

    async def no_health(*_a, **_k):
        return None

    async def fake_send(app, chat_id, text):
        calls["sent"].append(text)

    monkeypatch.setattr(bot, "_publish_market_health", no_health)
    monkeypatch.setattr(bot, "_send_parts", fake_send)
    monkeypatch.setattr(bot, "currency_strength", lambda *a, **k: {})
    monkeypatch.setattr(bot, "rank_currencies", lambda s: [])
    monkeypatch.setattr(bot.briefing, "collect_extras", lambda *a, **k: None)
    monkeypatch.setattr(bot.briefing.briefing_strength_verified, "calculate",
                        lambda m: SimpleNamespace(ok=False, scores={}, reason="test"))
    monkeypatch.setattr(bot.briefing, "format_news_warning", lambda e, *a: "warn " + e.event_id)
    monkeypatch.setattr(bot.newsmod, "load_events", lambda: events)
    monkeypatch.setattr(bot.newsmod, "needs_advance_warning", lambda e: True)
    monkeypatch.setattr(bot.newsmod, "minutes_left", lambda e, now: 55)
    monkeypatch.setattr(bot.newsmod, "has_released_actual", lambda e, now: False)
    _run(bot._briefing_job_impl(SimpleNamespace(application=None)))
    assert calls["sent"] == ["warn e0", "warn e1", "warn e2"]
    assert calls["force"] == 1


# ── F78-4: M15 entry messages survive a Telegram error ──────────────────

def test_m15_entry_retried_after_failure(bot_mod, monkeypatch):
    monkeypatch.setattr(bot_mod, "save_state", lambda s: None)
    state = {}
    app = _App(fail=1)
    sent = _run(bot_mod._deliver_m15_entries(app, 1, state, ["M15 ВХОД A", "M15 ВХОД B"], now=1000.0))
    assert sent == 0 and [x["text"] for x in state["m15_entry_outbox"]] == ["M15 ВХОД A", "M15 ВХОД B"]
    sent = _run(bot_mod._deliver_m15_entries(app, 1, state, ["M15 ВХОД B", "M15 ВХОД C"], now=1060.0))
    assert sent == 3 and app.sent == ["M15 ВХОД A", "M15 ВХОД B", "M15 ВХОД C"]
    assert state["m15_entry_outbox"] == []


def test_m15_entry_retry_expires(bot_mod, monkeypatch):
    monkeypatch.setattr(bot_mod, "save_state", lambda s: None)
    state = {"m15_entry_outbox": [{"text": "OLD", "saved_at": 0.0}]}
    app = _App()
    _run(bot_mod._deliver_m15_entries(app, 1, state, [], now=10_000.0))
    assert app.sent == [] and state["m15_entry_outbox"] == []


def test_m15_entry_wired_through_retry():
    body = ast.get_source_segment(BOT_SRC, _func("_scan_job_impl"))
    assert "await _deliver_m15_entries(context.application, int(chat_id), state, m15_texts)" in body


# ── N78-1: TEXT_DUP survives the volatile context block ─────────────────

SRC = ("🧱 РЕТЕСТ ORDER BLOCK\nПара: EUR/USD\nНаправление: LONG\nКачество: 78\n"
       "Ключевой уровень: 1.10000\n")


def _stamped(src, gap, progress):
    return (src + "\n—— контекст соседних модулей ——\n📈 Режим: ИМПУЛЬС по H4\n"
            f"H4 ZigZag: LONG · младшие ТФ за LONG: 2/3 · сила в сторону LONG: {gap:+.2f}\n"
            f"Подтверждают тот же факт: нет, факт одиночный\n"
            f"Пройдено до ближайшей структурной цели: {progress}%")


def test_text_dup_ignores_context_block_and_scores():
    a = _stamped(SRC, 0.37, 12)
    b = _stamped(SRC.replace("Качество: 78", "Качество: 81"), 0.41, 19)
    assert ng.text_hash(a) == ng.text_hash(b)
    state = {}
    ng.remember(state, "EUR/USD", "LONG", "Order Block", a, 1_000_000.0)
    verdict = ng.check(state, "EUR/USD", "LONG", b, 1_000_000.0 + 5 * 3600,
                       route_active=lambda *_: False)
    assert verdict.reasons == ["TEXT_DUP"]


def test_text_dup_still_separates_different_setups():
    a = _stamped(SRC, 0.37, 12)
    other = _stamped(SRC.replace("1.10000", "1.10250"), 0.37, 12)
    assert ng.text_hash(a) != ng.text_hash(other)


def test_text_hash_rollback_flag(monkeypatch):
    monkeypatch.setattr(cfg, "STAGE78_NOISE_HASH_STABLE", False)
    assert ng.text_hash(_stamped(SRC, 0.37, 12)) != ng.text_hash(_stamped(SRC, 0.41, 12))


def test_stage78_flags_default_on():
    for name in ("STAGE78_TRADE_SEND_ISOLATED", "STAGE78_BRIEFING_ISOLATED",
                 "STAGE78_NEWS_ONE_FRESH_FETCH",
                 "STAGE78_M15_ENTRY_RETRY", "STAGE78_NOISE_HASH_STABLE"):
        assert getattr(cfg, name) is True, name


def test_final_gates_fail_closed_per_card():
    body = ast.get_source_segment(BOT_SRC, _func("_scan_job_impl"))
    i_try = body.index("final_reviews = [signal_release_guard.review(")
    assert "UNIFIED_FINAL_RECHECK_FAILED" in body[i_try:i_try + 900]
    assert "final_unified_recheck_error" in body
    i_route = body.index("final_route_gate = signal_navigator.validate_final_trade_route(")
    assert '{"eligible": False, "reason": "gate_error"}' in body[i_route:i_route + 500]
