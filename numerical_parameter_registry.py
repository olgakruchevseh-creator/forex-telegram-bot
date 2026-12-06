"""Полный read-only снимок числовых параметров принятия решений.

OBSERVE_ONLY: ничего не меняет и не участвует в verdict; нужен только для
воспроизводимой калибровки и сравнения недель.
"""
from __future__ import annotations
import config as cfg

def _numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)

def _flatten(prefix, value, out):
    if _numeric(value):
        out[prefix] = value
    elif isinstance(value, dict):
        for key, item in value.items():
            _flatten(f"{prefix}.{key}", item, out)
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            if _numeric(item): out[f"{prefix}[{i}]"] = item

def snapshot() -> dict:
    out = {"schema": int(getattr(cfg, "NUMERICAL_CALIBRATION_SCHEMA", 1))}
    for key in sorted(k for k in dir(cfg) if k.isupper() and not k.startswith("__")):
        try: _flatten(key, getattr(cfg, key), out)
        except Exception: continue
    return out


# Stage54: every decision-journal row embedded the full snapshot (1011 numbers,
# ~35 KB) although it changes only on deploy. The row now stores a short id;
# the full snapshot is written ONCE per distinct id to parameter_snapshots.jsonl.
_WRITTEN_IDS: set[str] = set()


def _snapshots_path():
    import os
    from pathlib import Path
    root = os.getenv("STATE_DIR", "").strip()
    return (Path(root) if root else Path(__file__).resolve().parent) / "parameter_snapshots.jsonl"


def snapshot_ref() -> dict:
    import hashlib
    import json
    snap = snapshot()
    body = json.dumps(snap, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    sid = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    if sid not in _WRITTEN_IDS:
        try:
            path = _snapshots_path()
            known = False
            if path.exists():
                with path.open(encoding="utf-8") as stream:
                    known = any(f'"id":"{sid}"' in line for line in stream)
            if not known:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"id": sid, "snapshot": snap}, ensure_ascii=False,
                                            separators=(",", ":")) + "\n")
            _WRITTEN_IDS.add(sid)
        except OSError:
            pass
    return {"id": sid, "keys": len(snap), "store": "parameter_snapshots.jsonl"}


def load_snapshot(sid: str) -> dict | None:
    import json
    path = _snapshots_path()
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if f'"id":"{sid}"' in line:
                try:
                    return json.loads(line).get("snapshot")
                except ValueError:
                    return None
    return None
