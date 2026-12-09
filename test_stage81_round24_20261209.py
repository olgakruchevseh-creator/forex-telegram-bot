"""Stage81 · раунд 24: служебные модули + C79-2. Только синтетика, без API и Telegram."""
from __future__ import annotations

import csv
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import config as cfg
from analysis import Candle
import ohlc_history_journal as journal

UTC = timezone.utc
PAIR = cfg.PAIRS[0]


def _bar(opened: datetime, price: float = 1.1) -> Candle:
    return Candle(journal.iso(opened), price, price + 0.001, price - 0.001, price + 0.0002)


class _Basket(dict):
    def __init__(self, tf, bars, requested):
        super().__init__({PAIR: {tf: bars}})
        self.source_by_series = {(PAIR, tf): "BOT_SCAN_API_RESPONSE"}
        self.request_started_by_series = {(PAIR, tf): requested}


# ── F81-1: ohlc_quality_audit не читает весь архив в память ──

def _archive(tmp_path: Path, hours: int) -> Path:
    path = tmp_path / "forex_ohlc_history.sqlite"
    db = journal.init_db(path)
    start = datetime(2026, 9, 7, tzinfo=UTC)  # понедельник
    rows = []
    for pair in cfg.PAIRS:
        for i in range(hours):
            t = start + timedelta(hours=i)
            rows.append((pair, "H1", journal.iso(t), 1.1, 1.101, 1.099, 1.1, "X",
                         journal.iso(t + timedelta(minutes=65)), journal.iso(t + timedelta(minutes=65))))
    with db:
        db.executemany("INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    db.close()
    return path


def test_quality_audit_keeps_only_comparison_windows(tmp_path, monkeypatch):
    import ohlc_quality_audit as qa
    path = _archive(tmp_path, 2000)
    seen = {}
    original = qa._alignment

    def spy(archive, large, small, offsets, windows):
        seen[(large, small)] = {k: len(v) for k, v in archive.items()}
        return original(archive, large, small, offsets, windows)

    monkeypatch.setattr(qa, "_alignment", spy)
    report = qa.audit(path, as_of=datetime(2026, 12, 1, tzinfo=UTC))
    assert report["counts"]["total_rows"] == 2000 * len(cfg.PAIRS)
    # H1 is only the large TF of H1_vs_M15 (90 windows); no D1/W1/H4/M15 in the archive.
    assert seen[("H1", "M15")][(PAIR, "H1")] == 90
    assert report["h1_coverage"]["shared_open_times"] == 2000


def test_quality_audit_weekend_is_live_closure(tmp_path):
    import ohlc_quality_audit as qa
    assert qa._weekend_bar(datetime(2026, 11, 22, 21, tzinfo=UTC), "H1") is False  # Вс 21:00 — рынок открыт
    assert qa._weekend_bar(datetime(2026, 11, 20, 22, tzinfo=UTC), "H1") is True   # Пт 22:00 — закрыт
    assert qa._weekend_bar(datetime(2026, 11, 21, tzinfo=UTC), "D1") is True
    assert qa._weekend_bar(datetime(2026, 11, 21, tzinfo=UTC), "W1") is False


# ── C79-2: архив SQLite сохраняет D1 по правилу живого бота ──

def test_archive_stores_d1_at_vendor_close_after_settling(tmp_path):
    label = datetime(2026, 11, 18, tzinfo=UTC)          # D1 «18.11» = 17.11 20:00 … 18.11 20:00 UTC
    close = label.replace(hour=20)
    db = tmp_path / "ohlc.sqlite"
    early = _Basket("D1", [_bar(label)], requested=(close + timedelta(seconds=20)).timestamp())
    r = journal.capture_market(early, db_path=db, as_of=close + timedelta(minutes=2), timeframes=("D1",))
    assert r["inserted"] == 0 and r["skipped_settling"] == 1
    stale = _Basket("D1", [_bar(label)], requested=(close - timedelta(minutes=1)).timestamp())
    r = journal.capture_market(stale, db_path=db, as_of=close + timedelta(minutes=30), timeframes=("D1",))
    assert r["inserted"] == 0 and r["skipped_preclose_snapshot"] == 1
    r = journal.capture_market(early, db_path=db, as_of=close + timedelta(minutes=30), timeframes=("D1",))
    assert r["inserted"] == 1                            # раньше — только после 00:00 UTC 19.11


def test_archive_d1_legacy_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "STAGE81_SERVICE_D1_CLOSE_20UTC", False)
    label = datetime(2026, 11, 18, tzinfo=UTC)
    basket = _Basket("D1", [_bar(label)], requested=None)
    r = journal.capture_market(basket, db_path=tmp_path / "o.sqlite",
                               as_of=label + timedelta(hours=21), timeframes=("D1",))
    assert r["inserted"] == 0 and r["skipped_open"] == 1


def test_validate_row_accepts_d1_after_20utc():
    label = datetime(2026, 11, 18, tzinfo=UTC)
    row = {"datetime": "2026-11-18", "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1}
    journal.validate_row(row, "D1", label.replace(hour=20, minute=1))
    with pytest.raises(ValueError):
        journal.validate_row(row, "D1", label.replace(hour=19, minute=59))


# ── F81-2 + C79-2: офлайн-реплей видит рынок как живой бот ──

def _write_csv(path: Path, start: datetime, n: int, minutes: int):
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(("datetime", "open", "high", "low", "close"))
        for i in range(n):
            t = start + timedelta(minutes=i * minutes)
            w.writerow((t.strftime("%Y-%m-%d %H:%M:%S"), "1.1000", "1.1010", "1.0990", "1.1000"))


def test_replay_basket_and_frames_drop_weekend(tmp_path):
    import historical_direction_calibration as hdc
    import historical_module_replay as hmr
    start = datetime(2026, 11, 2, tzinfo=UTC)  # понедельник, две недели непрерывной ленты
    for pair in cfg.PAIRS:
        code = pair.replace("/", "")
        _write_csv(tmp_path / f"{code}_H1.csv", start, 24 * 14, 60)
        _write_csv(tmp_path / f"{code}_M15.csv", start, 4 * 24 * 14, 15)
        _write_csv(tmp_path / f"{code}_D1.csv", start, 14, 1440)
    basket = hdc.read_basket(tmp_path)
    stamps = basket[PAIR]
    assert datetime(2026, 11, 6, 22, tzinfo=UTC) not in stamps   # Пт 22:00
    assert datetime(2026, 11, 8, 20, tzinfo=UTC) not in stamps   # Вс 20:00
    assert datetime(2026, 11, 8, 21, tzinfo=UTC) in stamps       # Вс 21:00 — открытие
    assert len(stamps) == 24 * 14 - 2 * 47
    index = hmr._index(basket, tmp_path)
    m15 = index[PAIR]["M15"][0]
    assert datetime(2026, 11, 7, 12, tzinfo=UTC) not in m15
    d1 = index[PAIR]["D1"][0]
    assert datetime(2026, 11, 7, tzinfo=UTC) not in d1 and datetime(2026, 11, 8, tzinfo=UTC) not in d1
    # D1 «11.11» закрыта в 20:00 UTC 11.11, как в живом closed_candles
    at_20 = hmr.snapshot(index[PAIR], datetime(2026, 11, 11, 20, tzinfo=UTC))
    at_19 = hmr.snapshot(index[PAIR], datetime(2026, 11, 11, 19, tzinfo=UTC))
    assert at_20["D1"][-1].dt.startswith("2026-11-11")
    assert at_19["D1"][-1].dt.startswith("2026-11-10")


def test_replay_prefix_may_span_the_closure():
    import historical_module_replay as hmr
    fri = datetime(2026, 11, 6, 21, tzinfo=UTC)
    sun = datetime(2026, 11, 8, 21, tzinfo=UTC)
    assert hmr._trading_step(fri, sun)
    assert not hmr._trading_step(datetime(2026, 11, 4, 10, tzinfo=UTC), datetime(2026, 11, 4, 12, tzinfo=UTC))


def test_pdh_audit_d1_closed_at_vendor_close():
    import pdh_pdl_audit_28g as pdh
    wed = datetime(2026, 11, 4, tzinfo=UTC)
    h1 = [Candle((wed - timedelta(hours=2) + timedelta(hours=i)).isoformat(), 1.1, 1.11, 1.09, 1.1)
          for i in range(25)]
    d1 = [Candle((wed - timedelta(days=1)).isoformat(), 1.1, 1.12, 1.08, 1.1),
          Candle(wed.isoformat(), 1.1, 1.11, 1.09, 1.1)]
    found = pdh.inspect_pair({"H1": h1, "D1": d1}, as_of=wed + timedelta(hours=23))
    assert found["status"] != "VENDOR_D1_NOT_CLOSED_YET"
    assert found["vendor_d1_stamp_utc"].startswith("2026-11-04")


def test_patterns_replay_drops_closure_edge_hours():
    from patterns_history_sources import choose_replay_h1
    start = datetime(2026, 11, 2, tzinfo=UTC)
    bars = [Candle((start + timedelta(hours=i)).isoformat(), 1.1, 1.101, 1.099, 1.1) for i in range(24 * 8)]
    selected, _, _ = choose_replay_h1(bars, [], bars, set(), as_of=datetime(2026, 12, 1, tzinfo=UTC))
    opens = {datetime.fromisoformat(c.dt) for c in selected}
    assert datetime(2026, 11, 6, 22, tzinfo=UTC) not in opens
    assert datetime(2026, 11, 8, 20, tzinfo=UTC) not in opens
    assert datetime(2026, 11, 8, 21, tzinfo=UTC) in opens


def test_replay_calibration_archive_has_no_weekend_quotes(tmp_path, monkeypatch):
    import replay_calibration as rc
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    monkeypatch.setattr(rc, "_root", lambda: tmp_path)
    db = journal.init_db(tmp_path / "forex_ohlc_history.sqlite")
    start = datetime(2026, 11, 6, 6, tzinfo=UTC)
    with db:
        for i in range(30):
            t = start + timedelta(hours=i)
            db.execute("INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (PAIR, "H1", journal.iso(t), 1.1, 1.101, 1.099, 1.1, "X",
                        journal.iso(t), journal.iso(t)))
    db.close()
    rec = {"pair": PAIR, "observed_h1_dt": journal.iso(datetime(2026, 11, 6, 15, tzinfo=UTC))}
    bars = rc._archived_h1(rec)
    opens = [b.dt for b in bars]
    assert journal.iso(datetime(2026, 11, 6, 22, tzinfo=UTC)) not in opens
    assert journal.iso(datetime(2026, 11, 6, 21, tzinfo=UTC)) in opens


# ── Мелкие: SQL без двойных кавычек, гонка stat, порядок хвоста ручных проверок ──

def test_sql_literals_work_without_double_quoted_strings(tmp_path, monkeypatch):
    if not hasattr(sqlite3, "SQLITE_DBCONFIG_DQS_DML"):
        pytest.skip("нет setconfig")
    import ohlc_backfill_preview
    import ohlc_conflict_trace
    real = sqlite3.connect

    def strict(*args, **kwargs):
        con = real(*args, **kwargs)
        con.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        return con

    path = _archive(tmp_path, 48)
    monkeypatch.setattr(sqlite3, "connect", strict)
    assert ohlc_backfill_preview.preview(path)["state"] != "НЕТ_СХЕМЫ"
    report = ohlc_conflict_trace.inspect(PAIR, db_path=path, cache=[], as_of=datetime(2026, 12, 1, tzinfo=UTC))
    assert report["state"] == "OK"


def test_storage_growth_tolerates_vanishing_file(tmp_path, monkeypatch):
    import storage_growth_28g as sg
    (tmp_path / "state.json").write_text("{}")
    ghost = tmp_path / "state.json.tmp"
    ghost.write_text("x")
    real_stat = Path.stat

    def flaky(self, *a, **k):
        if self.name == "state.json.tmp" and k.get("follow_symlinks", True) and not a:
            raise FileNotFoundError(self)
        return real_stat(self, *a, **k)

    monkeypatch.setattr(sg.volume_status, "inventory", lambda *a, **k: {"available": 1, "used": 1})
    monkeypatch.setattr(Path, "stat", flaky)
    data = sg.collect(tmp_path, at=datetime(2026, 12, 9, tzinfo=UTC))
    assert data["file_count"] == 1


def test_manual_vendor_history_keeps_newest_rechecks(tmp_path, monkeypatch):
    import json
    import ohlc_conflict_vendor_manual as m
    db = journal.init_db(tmp_path / "forex_ohlc_history.sqlite")
    db.close()
    out = tmp_path / m.REPORT_NAME
    old = [{"pair": PAIR, "tf": "H1", "archive_label_utc": f"2026-10-{1 + i // 24:02d}T{i % 24:02d}:00:00Z",
            "status": "HTTP_500"} for i in range(m.MAX_SAVED_CASES)]
    out.write_text(json.dumps({"mode": "OBSERVE_ONLY", "cases": old}))
    first = old[0]["archive_label_utc"]

    def fake(**kw):
        return {"requested_utc": "2026-12-09T10:00:00Z",
                "cases": [{"pair": PAIR, "tf": "H1", "archive_label_utc": first, "status": "MATCH"},
                          {"pair": PAIR, "tf": "H1", "archive_label_utc": "2026-11-20T10:00:00Z", "status": "MATCH"}]}

    monkeypatch.setattr(m, "audit_once", fake)
    m.check(pair=PAIR, timestamps=[first, "2026-11-20T10:00:00Z"], db_path=tmp_path / "forex_ohlc_history.sqlite",
            execute=True, approve_api_requests=True, api_key="k", session=object(),
            as_of=datetime(2026, 12, 9, 10, tzinfo=UTC))
    saved = json.loads(out.read_text())["cases"]
    labels = [c["archive_label_utc"] for c in saved]
    assert first in labels and labels[-2] == first   # перепроверка не вытеснена
