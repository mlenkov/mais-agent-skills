#!/usr/bin/env python3
"""Общие утилиты конвейера keyword-plan."""

from __future__ import annotations
import datetime as dt, json, re
from pathlib import Path
import yaml

SKILL_DIR = Path(__file__).resolve().parents[1]
CONTRACTS = SKILL_DIR / "contracts"

# Предлоги, союзы, частицы, междометия — удаляются ДО взвешивания (it-agency).
STOPWORDS = {
    "и",
    "в",
    "во",
    "не",
    "на",
    "с",
    "со",
    "по",
    "из",
    "от",
    "до",
    "для",
    "при",
    "к",
    "ко",
    "у",
    "о",
    "об",
    "обо",
    "а",
    "но",
    "или",
    "да",
    "же",
    "бы",
    "ли",
    "это",
    "тот",
    "та",
    "те",
    "то",
    "как",
    "что",
    "где",
    "когда",
    "за",
    "под",
    "над",
    "между",
    "через",
    "без",
    "про",
    "все",
    "всех",
    "сам",
    "сама",
    "том",
    "также",
    "либо",
    "ни",
    "уж",
    "иже",
    "един",
    "впрочем",
    "однако",
    "почти",
    "qui",
    "et",
    "de",
    "la",
    "le",
    "les",
    "des",
    "du",
    "un",
    "une",
    "for",
    "the",
}


def now(generated_at: str | None = None) -> str:
    """Deterministic timestamp (T6): explicit arg > SOURCE_DATE_EPOCH env > current UTC."""
    if generated_at:
        return generated_at
    import os
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        try:
            return dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            pass
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_yaml(path: Path):
    return (
        yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if Path(path).exists()
        else {}
    )


def save_yaml(path: Path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def load_json(path: Path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save_json(path: Path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def append_unique(log: list, entry: dict):
    if not log or log[-1] != entry:
        log.append(entry)


def log_decision(
    root: Path, stage: str, key: str, decision: str, reason: str, source=None
):
    state_path = root / "state.yaml"
    state = load_yaml(state_path)
    if not state:
        return
    state.setdefault("decision_log", [])
    append_unique(
        state["decision_log"],
        {
            "ts": now(),
            "stage": stage,
            "key": key,
            "decision": str(decision),
            "reason": reason,
            "source": source,
        },
    )
    save_yaml(state_path, state)


def set_gates(root: Path, updates: dict):
    state_path = root / "state.yaml"
    state = load_yaml(state_path)
    if not state:
        return
    state.setdefault("gates", {})
    state["gates"].update(updates)
    save_yaml(state_path, state)


def norm_text(s: str) -> str:
    return str(s or "").lower().replace("ё", "е")


def significant_tokens(phrase: str, stopwords: set | None = None) -> list[str]:
    sw = STOPWORDS if stopwords is None else stopwords
    return [t for t in re.findall(r"[a-zа-я0-9]+", norm_text(phrase)) if t not in sw]


def r2(x: float) -> float:
    return round(float(x) + 0.0, 2)


def chars_no_spaces(s: str) -> int:
    return len(re.sub(r"\s+", "", str(s or "")))


def save_raw_verified(root: Path, rel_path: str, payload: dict, required_keys: list[str] | None = None,
                      row_count_path: str | None = None, expected_rows: int | None = None) -> Path:
    """T35/T55: save raw response then read-back+parse+verify before considering call done.
    row_count_path: dot path to list in payload (e.g. "result.rows") to verify count.
    expected_rows: if provided, verified count must equal it.
    """
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    # write (chunked for large payloads to avoid huge single memory spikes in callers)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with tmp.open('w', encoding='utf-8') as f:
        chunk = 1024 * 1024
        for i in range(0, len(text), chunk):
            f.write(text[i:i+chunk])
    tmp.replace(path)
    # read-back verify
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f"raw not a JSON object: {path}")
    for k in (required_keys or []):
        if k not in data:
            raise ValueError(f"raw missing required key {k}: {path}")
    if path.stat().st_size < 20:
        raise ValueError(f"raw too small: {path}")
    if row_count_path:
        obj = data
        for part in row_count_path.split('.'):
            obj = obj.get(part) if isinstance(obj, dict) else None
        if not isinstance(obj, list):
            raise ValueError(f"raw row_count_path {row_count_path} not a list: {path}")
        if expected_rows is not None and len(obj) != expected_rows:
            raise ValueError(f"raw row count mismatch: {len(obj)} != {expected_rows} at {row_count_path}: {path}")
    return path


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Common helpers for keyword-plan scripts (library module).")
    ap.parse_args()
    ap.print_help()

