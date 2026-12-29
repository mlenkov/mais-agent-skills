#!/usr/bin/env python3
"""Детерминированный расчёт лемм, статусов, имён групп и структуры (it-agency).

Единый источник истины — «Семантическое ядро» (data/semantic-core.yaml или
 XLSX-лист «Семантическое ядро»). Пересчёт из任何其他 вкладки запрещён.

Формулы:
  DoleWeight      = WS / N                 (N — значимых слов после чистки стоп-слов)
  SumWeightParts  = Σ DoleWeight           (по всем фразам/вхождениям с леммой)
  Weight          = CountLemmas × SumWeightParts
  Status          = 10000 + 10 × rank       (сортировка по Weight ↓)
  123             = минус-лемма

Использование:
  python3 scripts/lemmas.py --root <project_dir>
  python3 scripts/lemmas.py --xlsx <golden.xlsx> --out /tmp/lemmas.yaml --structure-out /tmp/structure.yaml
"""

from __future__ import annotations
import argparse, collections, sys
from functools import lru_cache
from pathlib import Path
import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    STOPWORDS,
    CONTRACTS,
    now,
    load_yaml,
    save_yaml,
    r2,
    significant_tokens,
    log_decision,
)

try:
    from pymorphy3 import MorphAnalyzer
except ImportError:
    MorphAnalyzer = None

STATUS_BASE = 10000
STATUS_STEP = 10
MINUS_LEMMA_STATUS = 123


@lru_cache(maxsize=1)
def morph():
    return MorphAnalyzer() if MorphAnalyzer else None


def load_dictionary(root: Path | None, dict_path: Path | None = None) -> dict[str, str]:
    if dict_path is not None:
        d = load_yaml(dict_path) or {}
    elif root is not None:
        d = load_yaml(root / "data/lemma-dictionary.yaml") or {}
    else:
        return {}
    _DICT_SLOT["loaded"] = [e for e in d.get("entries", []) if e.get("word") and e.get("lemma")]
    return {
        e["word"].lower().replace("ё", "е"): e["lemma"]
        for e in d.get("entries", [])
        if e.get("word") and e.get("lemma")
    }


@lru_cache(maxsize=100000)
def lemma_of(word: str, dictionary_key: int = 0):
    """Вернуть (lemma, was_ambiguous). dictionary передаётся через глобальный кэш-слот."""
    dic = _DICT_SLOT.get("dic", {})
    if word in dic:
        return dic[word], False
    m = morph()
    if m is None:
        return word, False
    parses = m.parse(word)
    if not parses:
        return word, False
    best = parses[0].normal_form
    forms = {p.normal_form for p in parses[:3]}
    return best, len(forms) > 1


_DICT_SLOT: dict = {}


def read_core_from_yaml(path: Path) -> list[dict]:
    data = load_yaml(path) or {}
    out = []
    for p in data.get("phrases", []):
        # must match builder: only included phrases with cluster
        if p.get("phrase_status") != "Включить" or not p.get("cluster"):
            continue
        freq = (
            p.get("clean_count") if p.get("clean_count") is not None else p.get("freq")
        )
        out.append(
            {
                "phrase": p["phrase"],
                "freq": freq,
                "cluster": p["cluster"],
                "campaign": p.get("campaign") or "",
                "group": p.get("group") or "",
                "legacy_label": p.get("legacy_label"),
            }
        )
    return out


def read_core_from_xlsx(path: Path) -> list[dict]:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["Семантическое ядро"]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    hdr = [str(c or "").strip() for c in rows[0]]

    def col(*names):
        for n in names:
            if n in hdr:
                return hdr.index(n)
        return None

    pi = col("Исходная фраза", "Запросы со словами", "Фраза", "Запрос")
    fi = col("Число запросов", "Частотность РФ (мес.)", "Частотность", "WS")
    ci = col("Кластер ядра", "Кластер")
    ki = col("Кампания")
    gi = col("Группа", "AdGroup")
    if pi is None or fi is None or ci is None:
        raise SystemExit(
            "В листе «Семантическое ядро» нет колонок фразы/частотности/кластера"
        )
    out = []
    for r in rows[1:]:
        if not r[pi] or not r[ci]:
            continue
        try:
            freq = float(r[fi]) if r[fi] is not None else None
        except (TypeError, ValueError):
            freq = None
        out.append(
            {
                "phrase": str(r[pi]),
                "freq": freq,
                "cluster": str(r[ci]),
                "campaign": str(r[ki] or "") if ki is not None else "",
                "group": str(r[gi] or "") if gi is not None else "",
            }
        )
    return out


def compute_cluster_lemmas(rows: list[dict], root: Path | None = None, dict_path: Path | None = None):
    """Вернуть (lemma_rows, phrase_lemmas, ambiguities).
    phrase_lemmas: список для каждой строки {phrase, tokens_lemmas} в порядке вхождения.
    """
    dic = load_dictionary(root, dict_path)
    _DICT_SLOT["dic"] = dic
    by_cluster = collections.defaultdict(list)
    for row in rows:
        if not row.get("cluster"):
            continue
        by_cluster[row["cluster"]].append(row)

    all_lemma_rows = []
    phrase_entries = []
    ambiguities = []
    for cluster, crows in by_cluster.items():
        stats = collections.defaultdict(
            lambda: {"count": 0, "sum_parts": 0.0, "words": set()}
        )
        per_phrase = []
        for row in crows:
            tokens = significant_tokens(row["phrase"])
            n = len(tokens)
            if n == 0 or row["freq"] is None:
                per_phrase.append({"row": row, "lemmas": []})
                continue
            dole = float(row["freq"]) / n
            lemmas = []
            for tok in tokens:
                lem, ambig = lemma_of(tok, 0)
                if ambig and tok not in dic:
                    key = f"{cluster}:{tok}"
                    if key not in ambiguities:
                        ambiguities.append(key)
                lemmas.append((tok, lem))
                s = stats[lem]
                s["count"] += 1
                s["sum_parts"] += dole
                s["words"].add(tok)
            per_phrase.append({"row": row, "lemmas": lemmas})

        ranked = sorted(
            stats.items(),
            key=lambda kv: (-r2(kv[1]["count"] * kv[1]["sum_parts"]), kv[0]),
        )
        status_by_lemma = {}
        for idx, (lem, s) in enumerate(ranked):
            status = STATUS_BASE + STATUS_STEP * idx
            status_by_lemma[lem] = status
            all_lemma_rows.append(
                {
                    "Кластер ядра": cluster,
                    "Word": " | ".join(sorted(s["words"])),
                    "Lemma": lem,
                    "CountLemmas": s["count"],
                    "SumWeightParts": r2(s["sum_parts"]),
                    "Weight": r2(s["count"] * s["sum_parts"]),
                    "Status": status,
                }
            )
        for entry in per_phrase:
            phrase_entries.append(
                {
                    "phrase": entry["row"]["phrase"],
                    "cluster": cluster,
                    "campaign": entry["row"]["campaign"],
                    "freq": entry["row"]["freq"],
                    "lemmas": [
                        (tok, lem, status_by_lemma.get(lem))
                        for tok, lem in entry["lemmas"]
                    ],
                }
            )
    return all_lemma_rows, phrase_entries, ambiguities


def group_name(phrase_entry: dict, status_filter: set | None = None) -> str:
    items = [x for x in phrase_entry["lemmas"] if x[2] is not None]
    if status_filter is not None:
        items = [x for x in items if x[2] not in status_filter]
    ordered = sorted(items, key=lambda x: (x[2], x[1]))
    return " | ".join(dict.fromkeys(x[1] for x in ordered))



def enlarge_groups(phrase_entries: list[dict], root_lemmas: set | None = None, threshold_pct: float = 5.0) -> dict[int, str]:
    """Итеративное укрупнение снизу вверх: группы <5% кластера сливаются в родительскую
    путём снятия одной последней (наименее важной) леммы. Корневой бренд не схлопывается.
    Возвращает {индекс phrase_entry: итоговое имя группы}.
    """
    # Root brand tokens must not be collapsed by enlargement.
    # Caller may pass project brand tokens; if none provided, infer as tokens
    # present in most phrase entries (generic brand-root heuristic, no project hardcode).
    if root_lemmas:
        roots = {str(x).lower() for x in root_lemmas}
    else:
        token_sets = []
        for pe in phrase_entries:
            toks = {x[1].lower() for x in pe.get("lemmas", []) if x[2] is not None and x[2] != 123}
            if toks:
                token_sets.append(toks)
        if token_sets:
            counts = collections.Counter(t for ts in token_sets for t in ts)
            threshold = 0.7 * len(token_sets)
            roots = {t for t, c in counts.items() if c >= threshold}
        else:
            roots = set()
    result = {i: group_name(pe) for i, pe in enumerate(phrase_entries)}
    for _ in range(100):
        by_cluster = collections.defaultdict(lambda: collections.defaultdict(lambda: {"freq": 0.0, "idxs": []}))
        cluster_sum = collections.defaultdict(float)
        for i, pe in enumerate(phrase_entries):
            by_cluster[pe["cluster"]][result[i]]["idxs"].append(i)
            if pe["freq"] is not None:
                by_cluster[pe["cluster"]][result[i]]["freq"] += float(pe["freq"])
                cluster_sum[pe["cluster"]] += float(pe["freq"])
        best = None
        for cluster, groups in by_cluster.items():
            for name, agg in groups.items():
                pct = agg["freq"] / (cluster_sum[cluster] or 1.0) * 100
                parts = name.split(" | ")
                if pct >= threshold_pct or len(parts) < 2:
                    continue
                parent = " | ".join(parts[:-1])
                # Не схлопывать в корневой бренд и требовать существование родительской группы
                if parent in roots:
                    continue
                if best is None or pct < best[0]:
                    best = (pct, cluster, name, parent, agg["idxs"])
        if best is None:
            break
        _, _, _, parent, idxs = best
        for i in idxs:
            result[i] = parent
    return result


def compute_structure(
    rows: list[dict], phrase_entries: list[dict], group_map: dict[int, str] | None = None, generated_at: str | None = None
):
    """Групповые проценты: сумма группы / сумма кластера или ядра."""
    cluster_totals = collections.defaultdict(float)
    core_total = 0.0
    for r in rows:
        if r["freq"] is not None:
            cluster_totals[r["cluster"]] += float(r["freq"])
            core_total += float(r["freq"])
    by_group = collections.defaultdict(lambda: {"count": 0, "sum": 0.0})
    for i, pe in enumerate(phrase_entries):
        g = (group_map.get(i) if group_map else None) or group_name(pe) or "(без значимых лемм)"
        key = (pe["cluster"], pe["campaign"], g)
        by_group[key]["count"] += 1
        if pe["freq"] is not None:
            by_group[key]["sum"] += float(pe["freq"])
    out = []
    for (cluster, campaign, g), agg in sorted(by_group.items(), key=lambda kv: (str(kv[0][0] or ""), str(kv[0][1] or ""), str(kv[0][2] or ""))):
        c_total = cluster_totals[cluster] or 1.0
        out.append(
            {
                "Кластер ядра": cluster,
                "Кампания": campaign,
                "Группа": g,
                "Фраза": g,
                "CountOfPhrase": agg["count"],
                "SumOfWS": r2(agg["sum"]),
                "% группы в кластере": r2(agg["sum"] / c_total * 100),
                "% AdGroup в ядре": r2(agg["sum"] / core_total * 100)
                if core_total
                else 0.0,
                # Канонические поля схемы structure.schema.yaml
                "cluster": cluster,
                "campaign": campaign,
                "AdGroup": g,
                "CountOfPhrase_": agg["count"],
                "SumOfWS_": r2(agg["sum"]),
                "Percent": r2(agg["sum"] / c_total * 100),
            }
        )
    group_pct = {(g["Кластер ядра"], g["Группа"]): g for g in out}
    phrase_rows = []
    for i, pe in enumerate(phrase_entries):
        g = (group_map.get(i) if group_map else None) or group_name(pe) or "(без значимых лемм)"
        agg = group_pct.get((pe["cluster"], g)) or {}
        phrase_rows.append({
            "Кластер ядра": pe["cluster"],
            "Группа": g,
            "Фраза": pe["phrase"],
            "Число запросов": pe["freq"],
            "% группы в кластере": agg.get("% группы в кластере", 0.0),
            "% AdGroup в ядре": agg.get("% AdGroup в ядре", 0.0),
        })
    _tax = load_yaml(CONTRACTS / "taxonomy.yaml") or {}
    _order = list(_tax.get("legacy_labels", [])) + list(_tax.get("canonical_clusters", []))
    _rank = {c: i for i, c in enumerate(_order)}
    phrase_rows.sort(key=lambda r: (_rank.get(r["Кластер ядра"], len(_order)), r["Группа"], r["Фраза"]))
    for pr in phrase_rows:
        for k in ("Число запросов", "% группы в кластере", "% AdGroup в ядре"):
            v = pr.get(k)
            if isinstance(v, float) and v.is_integer():
                pr[k] = int(v)
    return {
        "schema_version": 1,
        "source": "Семантическое ядро",
        "basis": "cluster",
        "generated_at": now(generated_at),
        "total_freq": r2(core_total),
        "phrase_rows": phrase_rows,
        "groups": [{k: v for k, v in g.items() if not k.endswith("_")} for g in out],
        "legacy_view": [
            {k: v for k, v in g.items() if k not in ("cluster", "campaign", "AdGroup")}
            for g in out
        ],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--core", default=None)
    ap.add_argument(
        "--xlsx", default=None, help="Пересчёт из листа «Семантическое ядро» эталона"
    )
    ap.add_argument("--out", default=None)
    ap.add_argument("--structure-out", default=None)
    ap.add_argument("--dict", default=None, help="Словарь разрешения неоднозначных лемм")
    ap.add_argument("--enlarge", action="store_true", help="Укрупнение групп <5%% (it-agency)")
    ap.add_argument("--scope", choices=["all", "brand"], default="all")
    ap.add_argument("--generated-at", default=None, help="Deterministic timestamp (ISO) or use SOURCE_DATE_EPOCH")
    args = ap.parse_args()
    root = Path(args.root).resolve()

    if args.xlsx:
        rows = read_core_from_xlsx(Path(args.xlsx))
        if args.scope == "brand":
            rows = [r for r in rows if "_BRAND_SEARCH" in (r["campaign"] or "")]
        src = Path(args.xlsx).name
    else:
        rows = read_core_from_yaml(
            Path(args.core) if args.core else root / "data/semantic-core.yaml"
        )
        src = "data/semantic-core.yaml"

    dict_path = Path(args.dict) if args.dict else (None if args.xlsx else root / "data/lemma-dictionary.yaml")
    lemma_rows, phrase_entries, ambiguities = compute_cluster_lemmas(
        rows, None if args.xlsx else root, dict_path
    )
    if args.xlsx:
        out_rows = [
            {
                "Кластер ядра": r["Кластер ядра"],
                "Word": r["Word"],
                "Lemma": r["Lemma"],
                "CountLemmas": r["CountLemmas"],
                "SumWeightParts": r["SumWeightParts"],
                "Weight": r["Weight"],
                "Status": r["Status"],
            }
            for r in lemma_rows
        ]
    else:
        out_rows = lemma_rows

    doc = {
        "schema_version": 1,
        "source": src,
        "method": "it-agency",
        "generated_at": now(args.generated_at),
        "precision": 0.01,
        "lemmas": out_rows,
        "ambiguous_lemmas": ambiguities,
        "phrase_groups": [
            {
                "phrase": pe["phrase"],
                "cluster": pe["cluster"],
                "group": group_name(pe),
                "lemmas": [
                    {"word": t, "lemma": l, "status": s} for t, l, s in pe["lemmas"]
                ],
            }
            for pe in phrase_entries
        ],
    }
    group_map = enlarge_groups(phrase_entries) if args.enlarge else None
    if group_map:
        for i, pe in enumerate(phrase_entries):
            pe["group"] = group_map[i]
            doc["phrase_groups"][i]["group"] = group_map[i]
    out_path = Path(args.out) if args.out else root / "data/lemmas.yaml"
    save_yaml(out_path, doc)
    structure = compute_structure(rows, phrase_entries, group_map, args.generated_at)
    st_path = (
        Path(args.structure_out) if args.structure_out else root / "data/structure.yaml"
    )
    save_yaml(st_path, structure)
    if ambiguities and not args.xlsx:
        log_decision(
            root,
            "03-clusterize",
            "ambiguous_lemmas",
            "dictionary_or_morph",
            "Неоднозначные леммы разрешены словарём/pymorphy3: "
            + ", ".join(ambiguities[:10]),
            "scripts/lemmas.py",
        )
    print(
        f"lemmas: {len(out_rows)} | phrase_groups: {len(phrase_entries)} | ambiguous: {len(ambiguities)} | source: {src}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
