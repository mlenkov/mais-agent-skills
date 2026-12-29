#!/usr/bin/env python3
"""Кросс-минусовка 3 уровней и проверка лимитов Яндекс.Директ (G5).

Уровни:
  1. frequency  — очистка пересечений частотности (clean_count), НЕ маршрутизация трафика
  2. campaign   — разведение {BRAND}_BRAND_SEARCH ↔ {BRAND}_PRODUCT_SEARCH
  3. ad_group   — разведение групп объявлений внутри кампаний

Проверки: защищённые слова, двойной учёт, лимиты Директа.
Никогда не подменяет отсутствующие данные нулями.
"""

from __future__ import annotations
import argparse, collections, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    CONTRACTS,
    now,
    load_yaml,
    save_yaml,
    chars_no_spaces,
    set_gates,
    log_decision,
)


def words(s: str) -> set[str]:
    return set(re.findall(r"[a-zа-яё0-9]+", str(s or "").lower().replace("ё", "е")))


def build(root: Path) -> dict:
    tax = load_yaml(CONTRACTS / "taxonomy.yaml") or {}
    brief = load_yaml(root / "data/brief.resolved.yaml") or {}
    products = load_yaml(root / "data/products.yaml") or {}
    brands = load_yaml(root / "data/brands.yaml") or {}
    core = load_yaml(root / "data/semantic-core.yaml") or {}
    lim = tax.get("direct_limits", {})
    protected = set(w.lower().replace("ё", "е") for w in (brief.get("protected") or []))

    phrases = core.get("phrases", [])
    included = [
        p for p in phrases if p.get("phrase_status") == "Включить" and p.get("cluster")
    ]
    excluded = [p for p in phrases if p.get("phrase_status") == "Исключить"]

    # --- Уровень 1: частотностная очистка (только по зафиксированным clean_count) ---
    freq = []
    for p in included:
        if (
            p.get("clean_count") is not None
            and p.get("freq") is not None
            and p["clean_count"] < p["freq"]
        ):
            minus = sorted(
                words(p["phrase"])
                - words(
                    " ".join(
                        q["phrase"]
                        for q in included
                        if q["phrase"] != p["phrase"]
                        and words(q["phrase"]).issubset(words(p["phrase"]))
                    )
                )
            )
            freq.append(
                {
                    "wide_phrase": p["phrase"],
                    "minus_tokens": minus,
                    "clean_count": p["clean_count"],
                    "raw_query_id": p.get("raw_query_id"),
                }
            )

    # --- Лексика для кросс-минуса ---
    product_lex = set()
    for n in products.get("nodes", []) + products.get("evidence", []):
        product_lex.update(words(n.get("group", "")))
    for w in brief.get("product_lexicon") or []:
        product_lex.update(words(w))
    homonym_lex = set()
    for h in brands.get("homonyms", []) + (brief.get("exclusions") or []):
        homonym_lex.update(words(h))
    info_lex = {
        "инн",
        "реквизиты",
        "вакансии",
        "карьера",
        "резюме",
        "тендер",
        "адрес",
        "телефон",
        "контакты",
    }
    brand_lex = set()
    for v in list(brands.get("cyrillic", [])) + list(brands.get("latin", [])):
        brand_lex.update(words(v))
    # also read from own_brands structure
    for ob in (brands.get("own_brands") or []):
        if isinstance(ob, dict):
            for k in ("name","latin"):
                val = ob.get(k)
                if isinstance(val,str): brand_lex.update(words(val))
            for k in ("variants","aliases","typo_prone"):
                for v in (ob.get(k) or []):
                    if isinstance(v,str): brand_lex.update(words(v))
    protected |= brand_lex

    camp_rows = []
    campaigns = sorted({p.get("campaign") for p in included if p.get("campaign")})
    for camp in campaigns:
        if "_BRAND_SEARCH" in camp:
            toks = product_lex | homonym_lex | info_lex
            purpose = "Отсечь продуктовый/омоним/инфо интент (BRAND ядро)"
        else:
            toks = homonym_lex | info_lex
            purpose = "Отсечь омоним/инфо интент (PRODUCT ядро)"
        toks -= protected
        for tok in sorted(toks):
            camp_rows.append(
                {
                    "campaign": camp,
                    "minus_phrase": tok,
                    "chars_no_spaces": chars_no_spaces(tok),
                    "reason": purpose,
                }
            )

    # --- Уровень 3: минусы групп ---
    by_camp_group = collections.defaultdict(list)
    for p in included:
        by_camp_group[(p["campaign"], p["group"])].append(p)
    ad_rows = []
    for (camp, grp), plist in sorted(
        by_camp_group.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))
    ):
        my_words = set().union(*(words(p["phrase"]) for p in plist))
        others = set()
        for (c2, g2), p2list in by_camp_group.items():
            if c2 != camp or g2 == grp:
                continue
            for q in p2list:
                qw = words(q["phrase"])
                if qw < my_words and qw:
                    others.update(qw)
        for tok in sorted(others - protected):
            ad_rows.append(
                {
                    "campaign": camp,
                    "group": grp,
                    "minus_phrase": tok,
                    "chars_no_spaces": chars_no_spaces(tok),
                    "reason": "Развести пересекающиеся группы объявлений",
                }
            )

    # --- Проверки ---
    all_minus = [r["minus_phrase"] for r in camp_rows] + [
        r["minus_phrase"] for r in ad_rows
    ]
    prot_viol = []
    if protected:
        for mp in set(all_minus):
            if words(mp) & protected:
                prot_viol.append(mp)
    seen_ph = collections.defaultdict(set)
    double = []
    for p in included:
        key = p["phrase"].lower()
        seen_ph[key].add((p["campaign"], p["group"]))
        if len(seen_ph[key]) > 1:
            double.append(p["phrase"])
    max_groups = lim.get("ad_groups_per_campaign", 1000)
    max_phrases = lim.get("phrases_per_ad_group", 200)
    max_c_chars = lim.get("campaign_minus_chars_no_spaces", 20000)
    max_g_chars = lim.get("ad_group_minus_chars_no_spaces", 4096)
    max_words = lim.get("phrase_max_words", 7)

    camp_chars = collections.defaultdict(int)
    for r in camp_rows:
        camp_chars[r["campaign"]] += r["chars_no_spaces"]
    grp_chars = collections.defaultdict(int)
    for r in ad_rows:
        grp_chars[(r["campaign"], r["group"])] += r["chars_no_spaces"]
    limits = {
        "ad_groups_per_campaign": {
            c: {
                "value": sum(1 for k in by_camp_group if k[0] == c),
                "limit": max_groups,
            }
            for c in campaigns
        },
        "phrases_per_ad_group": {
            f"{c} / {g}": {"value": len(pl), "limit": max_phrases}
            for (c, g), pl in by_camp_group.items()
        },
        "campaign_minus_chars_no_spaces": {
            c: {"value": v, "limit": max_c_chars} for c, v in camp_chars.items()
        },
        "ad_group_minus_chars_no_spaces": {
            f"{c} / {g}": {"value": v, "limit": max_g_chars}
            for (c, g), v in grp_chars.items()
        },
        "phrase_max_words": {
            "limit": max_words,
            "violations": [
                p["phrase"] for p in included if len(p["phrase"].split()) > max_words
            ],
        },
    }

    errs = []
    if prot_viol:
        errs.append(f"G5 защищённые слова отсекаются минусом: {prot_viol}")
    if double:
        errs.append(f"G5 двойной учёт фраз: {sorted(set(double))}")
    for section, vals in limits.items():
        if section == "phrase_max_words":
            if vals["violations"]:
                errs.append(f"G5 >{max_words} слов: {vals['violations'][:5]}")
            continue
        for k, v in vals.items():
            if v["value"] > v["limit"]:
                errs.append(
                    f"G5 лимит {section} превышен для {k}: {v['value']} > {v['limit']}"
                )

    return {
        "schema_version": 1,
        "generated_at": now(),
        "protected_words": sorted(protected),
        "levels": {"frequency": freq, "campaign": camp_rows, "ad_group": ad_rows},
        "checks": {
            "protected_words_violations": prot_viol,
            "double_count_violations": sorted(set(double)),
            "limits": limits,
        },
        "errors": errs,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    root = Path(args.root).resolve()
    doc = build(root)
    out = Path(args.out) if args.out else root / "data/minus-phrases.yaml"
    save_yaml(out, doc)
    set_gates(root, {"G5": "failed" if doc["errors"] else "passed"})
    for e in doc["errors"]:
        print("ERROR:", e)
    print(
        f"minus levels: freq={len(doc['levels']['frequency'])} campaign={len(doc['levels']['campaign'])} "
        f"ad_group={len(doc['levels']['ad_group'])} | G5: {'failed' if doc['errors'] else 'passed'}"
    )
    return 1 if doc["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
