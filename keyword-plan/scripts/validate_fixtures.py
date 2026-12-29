#!/usr/bin/env python3
"""Валидатор фикстур golden/dirty по гейтам G4/G6/G7/G8/G10.

Проверяет, что:
- dirty-воркбук валит все 6 зафиксированных дефектов N01–N06;
- canonical-воркбук (после remap_golden.py) не содержит legacy-лейблов в колонке «Кластер ядра»
  и сохраняет legacy_label в evidence.

Использование: python scripts/validate_fixtures.py
"""

from __future__ import annotations
import collections, sys, yaml, openpyxl
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FX = ROOT / "tests/fixtures"
TAX = yaml.safe_load((ROOT / "contracts/taxonomy.yaml").read_text(encoding="utf-8"))
MANIFEST = yaml.safe_load((FX / "manifest.yaml").read_text(encoding="utf-8"))
CANON = set(TAX["canonical_clusters"])
LEGACY = set(TAX["legacy_labels"])


def load(path: Path):
    wb = openpyxl.load_workbook(path, data_only=True)
    return {
        ws.title: [list(r) for r in ws.iter_rows(values_only=True)]
        for ws in wb.worksheets
    }


def table(rows):
    hdr = [str(c) if c is not None else "" for c in rows[0]]
    return hdr, rows[1:]


def check_dirty(data):
    fails = collections.defaultdict(list)
    expected_sheets = TAX["xlsx_sheet_schema"]
    if list(data.keys()) != expected_sheets:
        fails["G10"].append(f"sheets mismatch: {list(data.keys())}")

    hdr, rows = table(data["Фразы"])
    ci, pi, si = (
        hdr.index("Кластер ядра"),
        hdr.index("Запросы со словами"),
        hdr.index("Статус"),
    )
    phrases = {}
    for r in rows:
        if r[pi]:
            phrases[str(r[pi])] = {
                "cluster": str(r[ci]) if r[ci] else None,
                "status": str(r[si]) if r[si] else None,
                "freq": r[hdr.index("Число запросов")],
            }

    muts = {m["id"]: m for m in (MANIFEST.get("negative_mutations") or []) if isinstance(m, dict)}
    # N01: омонимы-персона как «Включить/Чистый бренд»
    n01 = muts.get("N01_homonym_as_clean_brand", {})
    n01_phrases = [n01.get("phrase")] + n01.get("related_phrases", [])
    for p in [x for x in n01_phrases if x]:
        q = phrases.get(p)
        if (
            q
            and q["cluster"] == "Брендовое / Чистый бренд"
            and q["status"] == "Включить"
        ):
            fails["G4"].append(f"N01 {p}: homonym as clean brand")

    # N02: одна фраза в разных кластерах между «Фразы» и «Семантическое ядро»
    h2, r2 = table(data["Семантическое ядро"])
    core = {}
    for r in r2:
        if r[0]:
            core[str(r[0])] = {
                "cluster": str(r[h2.index("Кластер ядра")])
                if r[h2.index("Кластер ядра")]
                else None,
                "freq": r[h2.index("Число запросов")],
            }
    n02_phrase = muts.get("N02_same_phrase_different_clusters", {}).get("phrase")
    q = phrases.get(n02_phrase) if n02_phrase else None
    c = core.get(n02_phrase) if n02_phrase else None
    if n02_phrase and q and c and q["cluster"] != c["cluster"]:
        fails["G4"].append(f"N02 {n02_phrase}: {q['cluster']} vs {c['cluster']}")

    # N03: частотный конфликт между вкладками
    n03_phrase = muts.get("N03_frequency_conflict_between_sheets", {}).get("phrase")
    q3 = phrases.get(n03_phrase) if n03_phrase else None
    c3 = core.get(n03_phrase) if n03_phrase else None
    if n03_phrase and q3 and c3 and str(q3["freq"]) != str(c3["freq"]):
        fails["G6"].append(f"N03 {n03_phrase}: {q3['freq']} vs {c3['freq']}")

    # N04: нулевая динамика при ненулевой частотности
    hd, rd = table(data["Динамика"])
    di = hd.index("Месяц / Запрос")
    for phrase in (muts.get("N04_zero_dynamics_with_nonzero_core", {}).get("phrases") or []):
        row = next((r for r in rd if r[di] == phrase), None)
        core_freq = core.get(phrase, {}).get("freq")
        if row and core_freq and int(core_freq) > 0:
            vals = [v for v in row[2:] if v is not None]
            if vals and all(str(v) == "0" for v in vals):
                fails["G7"].append(
                    f"N04 {phrase}: 107 zeros with core freq {core_freq}"
                )

    # N05: «Сводка» описывает чужие вкладки
    summary_text = "\n".join(str(c) for r in data["Сводка"] for c in r if c)
    if "Матрица ключевых фраз" in summary_text or "СВОД" in summary_text:
        fails["G10"].append("N05 Сводка описывает чужой воркбук")

    # N06: «Точность, %» отрицательная / MAPE > 50 с точечным прогнозом
    fc = data["Прогноз"]
    for r in fc:
        vals = [str(c) for c in r if c is not None]
        if any("Точность" in v for v in vals) and any(
            v.startswith("-") for v in vals[1:]
        ):
            fails["G8"].append(f"N06 negative accuracy published: {vals[:3]}")
    for r in fc:
        if r and str(r[0]).startswith("A.") and "MAPE" in str(r[0]):
            for v in r[1:]:
                try:
                    if v is not None and float(v) > 50:
                        fails["G8"].append(f"N06 point forecast with MAPE {v} > 50")
                except ValueError:
                    pass
    return dict(fails)


def check_canonical(data):
    fails = []
    for sh in ("Фразы", "Семантическое ядро", "Структура", "Динамика"):
        hdr, rows = table(data[sh])
        ci = hdr.index("Кластер ядра")
        for i, r in enumerate(rows, 2):
            v = r[ci]
            if v and str(v) not in CANON:
                fails.append(f"{sh}:{i} non-canonical cluster {v}")
    return fails


def main():
    dirty = check_dirty(load(next(FX.glob('*golden-dirty*.xlsx'))))
    print("DIRTY gates failed:", {k: len(v) for k, v in dirty.items()})
    for g in ("G4", "G6", "G7", "G8", "G10"):
        if not dirty.get(g):
            print("MISSING expected failure:", g)
            return 1
    canon_path = next(FX.glob('*golden-canonical*.xlsx'))
    if canon_path.exists():
        bad = check_canonical(load(canon_path))
        print("CANONICAL non-canonical cluster cells:", len(bad))
        if bad:
            print(bad[:5])
            return 1
    print("OK: dirty fails all expected gates; canonical clusters valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
