"""Stage108: /audit_export и ответ на незнакомую команду."""
import asyncio
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import audit_export
import decision_journal

NOW = datetime(2026, 12, 16, 20, tzinfo=timezone.utc)


def _fill(root):
    new, old = (NOW - timedelta(days=1)).isoformat(), (NOW - timedelta(days=40)).isoformat()
    w = lambda n, rows: (root / n).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    w("decision_journal.jsonl", [{"event_id": "old", "recorded_utc": old},
                                 {"event_id": "a", "recorded_utc": new, "status": "SENT", "source": "Patterns",
                                  "pattern_name": "Гармонический Гартли", "harmonic_t1_touched": True}])
    w("decision_replay.jsonl", [{"decision_id": "a", "evaluated_utc": new, "targets_hit_8h": {"TR1": True, "TR2": False},
                                 "horizons_h1": {"3": {"mfe_atr": 1.5, "mae_atr": 0}}}])
    w("killer_decisions.jsonl", [{"id": "k", "recorded_utc": new, "family_count": 4, "families": ["levels"], "snapshot": {"D1": [1] * 99}}])
    w("killer_reviews.jsonl", [{"candidate_id": "k", "utc": new, "type": "FORWARD_OUTCOME_6H1", "first_touch_6h1": "TR1"}])
    (root / "state.json").write_text('{"chat_id": 777}')


def test_export_content(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    _fill(tmp_path)
    text, payload = audit_export.build(14, NOW)
    assert "Решений: 1 · с исходом 3 H1: 1" in text and "первым TR1 1" in text and "Гармоники с названием в журнале: 1" in text
    z = zipfile.ZipFile(io.BytesIO(payload))
    body = z.read("решения.csv").decode("utf-8-sig")
    assert "Гармонический Гартли,True" in body and "TR1" in body and "old" not in body
    assert "777" not in "".join(z.read(n).decode("utf-8-sig") for n in z.namelist())


def test_export_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    text, payload = audit_export.build(14, NOW)
    assert "Решений: 0" in text and zipfile.ZipFile(io.BytesIO(payload)).testzip() is None


def test_pattern_fields():
    f = decision_journal._pattern_fields
    assert f("Пара: EUR/USD\nПаттерн: Гармонический Краб\nTR1: 1 (уже касалась — вход поздний по Карни)") == {
        "pattern_name": "Гармонический Краб", "harmonic_t1_touched": True}
    assert f("Паттерн: Двойное дно") == {"pattern_name": "Двойное дно"} and f("⚡ ПРОБОЙ") == {}


def test_command_sends_file_and_unknown_answers(monkeypatch, tmp_path):
    import bot
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    sent = []

    class M:
        async def reply_text(self, t): sent.append(t)
        async def reply_document(self, document, filename, caption): sent.append(filename)
    u = SimpleNamespace(message=M())
    asyncio.run(bot.cmd_audit_export(u, SimpleNamespace(args=["7"])))
    assert sent[0].startswith("Собираю") and sent[-1].startswith("audit_export_7d_")
    asyncio.run(bot.cmd_unknown(u, SimpleNamespace()))
    assert "команды" in sent[-1]
