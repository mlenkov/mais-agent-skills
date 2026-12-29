#!/usr/bin/env python3
"""L1-классификация интента и сборка «Семантического ядра» (G4/G6/G9).

Единый источник истины: data/semantic-core.yaml. Из него пересчитываются
lemmas.yaml, structure.yaml, minus-phrases.yaml.

Запуск:
  python3 scripts/clusterize.py --root <project_dir>
  python3 scripts/clusterize.py --root <project_dir> --legacy-rules   # legacy rules из remap_golden
"""

from __future__ import annotations
import argparse, csv, json, re, subprocess, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    CONTRACTS,
    now,
    load_yaml,
    save_yaml,
    chars_no_spaces,
    log_decision,
    set_gates,
    STOPWORDS,
)

try:
    from remap_golden import classify as classify_legacy
except ImportError:
    classify_legacy = None


def load_imperative_serp_decisions(root: Path, serp_path: Path | None = None) -> dict:
    """Load imperative decisions from serp-evidence.yaml.
    Supports explicit per-evidence `decisions` list and also verdict-based homonym/other_brand entries.
    Canonical evidence is imperative: generic rebuild rules must not override these decisions."""
    se_path = serp_path or (root / "data/serp-evidence.yaml")
    se = load_yaml(se_path) or {}
    out = {}
    for item in (se.get("evidence") or []):
        # explicit decisions (preferred, unambiguous)
        for d in (item.get("decisions") or []):
            ph = str(d.get("phrase") or "").strip().lower()
            if not ph:
                continue
            out[ph] = {
                "phrase": str(d.get("phrase") or ph),
                "phrase_status": d.get("phrase_status"),
                "decision_status": d.get("decision_status"),
                "reason_id": d.get("reason_id") or f"serp_{item.get('verdict') or 'evidence'}",
                "cluster": d.get("cluster"),
                "comment": d.get("comment") or item.get("note"),
                "source_query": item.get("query"),
                "source_verdict": item.get("verdict"),
                "serp_imperative": True,
            }
        # verdict-based imperative exclusions (other brand/homonym/person)
        verdict = str(item.get("verdict") or "").lower()
        if verdict in {"other_brand", "homonym", "homonym_person", "off_category", "irrelevant"}:
            for ph in (item.get("covered_phrases") or []):
                k = str(ph).strip().lower()
                if not k or k in out:
                    continue
                out[k] = {
                    "phrase": str(ph),
                    "phrase_status": "Исключить",
                    "decision_status": "Омоним/Исключить" if "homonym" in verdict or verdict == "other_brand" else "Исключить",
                    "reason_id": f"serp_{verdict}",
                    "cluster": None,
                    "comment": item.get("note") or f"SERP verdict {verdict}: {item.get('query')}",
                    "source_query": item.get("query"),
                    "source_verdict": verdict,
                    "serp_imperative": True,
                }
    return out


def triage_r8(phrase: str, brand_tokens: set[str], product_tokens: set[str] | None = None) -> tuple:
    """D3: minimal triage for R8. Returns (decision_status, phrase_status, reason_id, comment).
    Known homonyms/off-category => Исключить with reason; ambiguous => Кандидат with reason."""
    p = str(phrase or "").lower().replace("ё", "е")
    # obvious off-category / homonym patterns (domain-general)
    rules = [
        (r"\b(корм|корма|собак|щенк\w*|кошк\w*|котят\w*|клетк\w*|питомц\w*)\b", "Исключить", "Омоним/Исключить", "R8_triage_pet_food", "Омоним/оффтоп: зоотовары/корма"),
        (r"\b(ванн\w*|раковин\w*|унитаз\w*|смесител\w*|душ\w*|сантехник\w*)\b", "Исключить", "Омоним/Исключить", "R8_triage_sanitary", "Омоним/оффтоп: сантехника/ванная"),
        (r"\b(фильм\w*|сериал\w*|песн\w*|музык\w*|актер\w*|актрис\w*|кино\w*|клип\w*)\b", "Исключить", "Омоним/Исключить", "R8_triage_media", "Омоним/оффтоп: медиа/развлечения"),
        (r"\b(ваканс\w*|резюме\w*|зарплат\w*|работа\b)\b", "Исключить", "Инфо", "R8_triage_jobs", "Оффтоп: вакансии/HR"),
        (r"\b(скачать|pdf|инструкц\w*|драйвер\w*)\b", "Исключить", "Инфо", "R8_triage_info", "Оффтоп: инфо/файлы"),
        (r"\b(авито|ozon|озон|wildberries|вб|маркетплейс\w*)\b", "Исключить", "Омоним/Исключить", "R8_triage_marketplace", "Оффтоп: маркетплейс"),
        (r"\b(одежд\w*|обув\w*|плать\w*|куртк\w*)\b", "Исключить", "Омоним/Исключить", "R8_triage_apparel", "Омоним/оффтоп: одежда/обувь"),
    ]
    for rx, phrase_status, decision_status, reason_id, comment in rules:
        if re.search(rx, p):
            return decision_status, phrase_status, reason_id, comment
    # ambiguous: contains brand token but meaning unclear, or completely unclassified
    t = set(re.findall(r"[a-zа-яё0-9]+", p))
    if t & brand_tokens:
        return "Кандидат", "Кандидат", "R8_triage_brand_ambiguous", "Брендовый токен есть, но интент неоднозначен; нужен ручной/SERP разбор"
    return "Кандидат", "Кандидат", "R8_triage_unclassified", "Не классифицировано автоматически; требуется ручной разбор"


def build_core_from_wordstat(root: Path, legacy_rules: bool = False, prev_core: dict | None = None,
                             serp_decisions: dict | None = None, scope: str = "all") -> dict:
    brief = load_yaml(root / "data/brief.resolved.yaml") or {}
    products = load_yaml(root / "data/products.yaml") or {}
    brands = load_yaml(root / "data/brands.yaml") or {}
    tax = load_yaml(CONTRACTS / "taxonomy.yaml") or {}
    canon = set(tax.get("canonical_clusters", []))
    csv_path = root / "data/wordstat.csv"
    if not csv_path.exists():
        raise SystemExit("Нет data/wordstat.csv — сначала 02-wordstat")

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    seen = {}
    for r in rows:
        if r.get("status") == "not_done" or r.get("count") == "":
            continue
        # skip associations: they are not mask matches and must not inflate core
        if str(r.get("type") or "").lower() == "association":
            continue
        phrase = r["phrase"].strip()
        if not phrase:
            continue
        cnt = int(r["count"])
        if phrase not in seen or cnt > seen[phrase]["freq"]:
            seen[phrase] = {
                "phrase": phrase,
                "freq": cnt,
                "clean_count": cnt,
                "raw_query_id": r.get("query_id") or None,
                "geo": r.get("region_name") or r.get("region") or r.get("geo") or None,
                "mask": (r.get("requested_phrase") or r.get("mask") or phrase).strip(),
            }

    # Guard: suspiciously low unique phrases from a large CSV (T54/iter17)
    if len(rows) >= 500 and len(seen) < 200:
        raise SystemExit(
            f"clusterize guard: CSV rows={len(rows)} but unique phrases={len(seen)} (<200). "
            "Possible CSV parse/encoding/filter issue; refusing to silently produce tiny core."
        )

    # Продуктовые посадочные из дерева evidence (не додумываются)
    landings = {}
    for n in products.get("nodes", []) + products.get("evidence", []):
        if n.get("url") and n.get("group"):
            landings[n["group"].lower()] = {
                "url": n["url"],
                "http": n.get("http_status"),
                "title": n.get("title"),
            }
    # schema-tolerant: products.yaml may use catalog{category:{items:[{name,url,...}]}}
    catalog = products.get("catalog") or {}
    if isinstance(catalog, dict) and not landings:
        for cat, node in catalog.items():
            if not isinstance(node, dict):
                continue
            for item in (node.get("items") or []):
                if not isinstance(item, dict):
                    continue
                name = (item.get("name") or item.get("id") or "").strip()
                url = (item.get("url") or "").strip()
                if name and url:
                    landings[name.lower()] = {"url": url, "http": item.get("http_status"), "title": item.get("title")}
            # category itself can be a landing hint
            if cat and cat not in landings:
                # no url known at category level; skip
                pass
    brand_campaign = tax["campaigns"]["naming"]["brand"]
    product_campaign = tax["campaigns"]["naming"]["product"]
    naming = brief.get("naming") or {}
    site_host = (brief.get("site") or (brief.get("project") or {}).get("domain") or "").split("//", 1)[-1].split("/", 1)[0]
    brand_token = site_host.replace("www.", "").split(".")[0].upper() or "BRAND"
    bname = naming.get("brand_campaign", "").replace("_BRAND_SEARCH", "") or brand_token
    brand_campaign = brand_campaign.replace(
        "{BRAND}", bname if bname != "{BRAND}" else brand_token
    )
    product_campaign = product_campaign.replace(
        "{BRAND}", bname if bname != "{BRAND}" else brand_token
    )

    brand_tokens = set(brands.get("cyrillic", [])) | set(brands.get("latin", []))
    # schema-tolerant: brands.yaml may use own_brands[].{name,latin,variants,typo_prone}
    for ob in (brands.get("own_brands") or []):
        if not isinstance(ob, dict):
            continue
        core = []
        for k in ("name", "latin", "slug"):
            v = ob.get(k)
            if isinstance(v, str) and v.strip():
                brand_tokens.add(v.strip())
                core.extend(re.findall(r"[a-zа-яё0-9]+", v.lower().replace("ё", "е")))
        core_set = {t for t in core if len(t) >= 2}
        # typo_prone are brand-specific misspellings -> safe
        for x in (ob.get("typo_prone") or []):
            if isinstance(x, str) and x.strip():
                brand_tokens.add(x.strip())
        # variants: keep tokens that are core brand tokens (avoid generic words like "завод")
        for x in (ob.get("variants") or []):
            if isinstance(x, str) and x.strip():
                for t in re.findall(r"[a-zа-яё0-9]+", x.lower().replace("ё", "е")):
                    if t in core_set:
                        brand_tokens.add(t)
        # brand_line_names are NOT brand identifiers (they contain generic product words)
    # normalize brand tokens to lowercase single tokens for matching
    brand_tokens_norm = set()
    for bt in brand_tokens:
        for t in re.findall(r"[a-zа-яё0-9]+", bt.lower().replace("ё", "е")):
            if len(t) >= 2:
                brand_tokens_norm.add(t)
    # drop overly generic tokens that can never be a brand id
    _generic_brand_block = {"завод", "ооо", "оао", "зао", "компания", "группа", "ru", "com", "www"}
    brand_tokens = {t for t in brand_tokens_norm if t not in _generic_brand_block}

    product_tokens = {w.lower() for w in (brief.get("product_lexicon") or [])}
    for g in landings:
        product_tokens.update(re.findall(r"[a-zа-яё0-9]+", g.lower().replace("ё", "е")))
    # schema-tolerant: extract product tokens from catalog item names/categories
    if isinstance(catalog, dict):
        for cat, node in catalog.items():
            product_tokens.update(re.findall(r"[a-zа-яё0-9]+", str(cat).lower().replace("ё", "е")))
            if isinstance(node, dict):
                for item in (node.get("items") or []):
                    if isinstance(item, dict):
                        for k in ("name", "id"):
                            v = item.get(k)
                            if isinstance(v, str):
                                product_tokens.update(re.findall(r"[a-zа-яё0-9]+", v.lower().replace("ё", "е")))
    # also from services/description hints (minimal)
    # remove overly generic tokens
    product_tokens = {t for t in product_tokens if len(t) >= 3 and t not in {"для", "или", "под", "при", "www", "https", "http", "com", "ru"}}
    protected = set(brief.get("protected") or [])

    # evidence-based landing fallbacks from serp-evidence landing_checks (no blind fallback)
    landing_evidence = {}
    se = load_yaml(root / "data/serp-evidence.yaml") or {}
    for chk in (se.get("landing_checks") or []):
        if str(chk.get("verdict", "")).lower() != "passed":
            continue
        url = (chk.get("url") or "").strip()
        camp = (chk.get("campaign") or "").strip()
        if url:
            # map by campaign name hint
            if "BRAND" in camp.upper():
                landing_evidence.setdefault("brand", url)
            if "PRODUCT" in camp.upper():
                landing_evidence.setdefault("product", url)
            landing_evidence.setdefault("any", url)
    site_root = f"https://{site_host}/" if site_host else None

    # previous decisions index (D1/D2)
    prev_by_phrase = {}
    if prev_core:
        for pp in (prev_core.get("phrases") or []):
            k = str(pp.get("phrase") or "").strip().lower()
            if k:
                prev_by_phrase[k] = pp
    serp_decisions = serp_decisions or {}

    def _apply_landing(pnorm: str, cluster: str | None, phrase_status: str):
        is_brand_campaign = (cluster or "").startswith("1.")
        campaign = brand_campaign if is_brand_campaign else (product_campaign if cluster else None)
        group = None
        landing = None
        if cluster:
            group = cluster.split(" ", 1)[-1] if " " in cluster else cluster
        if phrase_status == "Включить" and cluster:
            for g, info in landings.items():
                g_toks = [t for t in re.findall(r"[a-zа-яё0-9]+", g.lower().replace('ё','е')) if len(t) >= 3 and t not in STOPWORDS]
                if g_toks and any(t in pnorm for t in g_toks):
                    landing = info["url"]
                    break
            if not landing:
                if cluster == "1.1 Навигационный":
                    landing = landing_evidence.get("brand") or site_root
                elif cluster.startswith("1."):
                    landing = landing_evidence.get("product") or landing_evidence.get("brand")
                else:
                    landing = landing_evidence.get("product")
        else:
            campaign = None
            group = None
            landing = None
        return campaign, group, landing

    phrases = []
    seen_out = set()
    for phrase, rec in sorted(seen.items()):
        p = phrase.lower().replace("ё", "е")
        # scope filter (D: rebuild close to iter14 means brand-focused core)
        toks = set(re.findall(r"[a-zа-яё0-9]+", p))
        has_brand = bool(toks & brand_tokens)
        prev = prev_by_phrase.get(p)
        in_prev = prev is not None
        if scope == "brand" and not (has_brand or in_prev):
            continue
        legacy_label = None
        if legacy_rules and classify_legacy:
            cluster, decision_status, phrase_status, reason_id = classify_legacy(phrase, None)
            comment = None
        else:
            cluster, decision_status, phrase_status, reason_id = classify_generic(
                p, brand_tokens, product_tokens, protected, brands.get("homonyms", [])
            )
            comment = None
            # D3: R8 triage (every R8 gets reason)
            if reason_id == "R8_unclassified":
                decision_status, phrase_status, reason_id, comment = triage_r8(phrase, brand_tokens, product_tokens)

        # D1: previous decisions import (Включить/Исключить preserved unless SERP-imperative conflicts)
        prev_applied = False
        if prev is not None:
            prev_status = prev.get("phrase_status")
            prev_reason = str(prev.get("reason_id") or "")
            # import previous explicit decisions (include/exclude) as baseline
            if prev_status in ("Включить", "Исключить"):
                # don't blindly keep a previous generic auto decision when we have a better specific one; but keep manual/serp/evidence/homonym/info
                preserve = True
                # If previous was just auto R4/R6 generic and new is same, fine. Preserve previous to be stable.
                cluster = prev.get("cluster") if prev.get("cluster") is not None or prev_status == "Исключить" else cluster
                decision_status = prev.get("decision_status")
                phrase_status = prev_status
                reason_id = prev.get("reason_id") or reason_id
                comment = prev.get("comment") or comment
                legacy_label = prev.get("legacy_label")
                prev_applied = True
            elif prev_status == "Кандидат":
                # keep candidate unless generic rule gives a stronger explicit exclude (homonym/info) or SERP says otherwise
                if reason_id not in {"R0_homonym", "R1_info"} and not str(reason_id).startswith("R8_triage_pet") and not str(reason_id).startswith("R8_triage_sanitary") and not str(reason_id).startswith("R8_triage_media") and not str(reason_id).startswith("R8_triage_jobs") and not str(reason_id).startswith("R8_triage_marketplace") and not str(reason_id).startswith("R8_triage_apparel"):
                    cluster = prev.get("cluster") if prev.get("cluster") is not None else cluster
                    decision_status = prev.get("decision_status") or decision_status
                    phrase_status = "Кандидат"
                    reason_id = prev.get("reason_id") or reason_id
                    comment = prev.get("comment") or comment
                    prev_applied = True

        # D1: SERP-evidence imperative override (highest priority)
        serp = serp_decisions.get(p)
        if serp:
            # imperative: SERP evidence wins over generic rebuild rules and over previous demotion
            if serp.get("phrase_status") in ("Включить", "Исключить", "Кандидат"):
                phrase_status = serp["phrase_status"]
            if serp.get("decision_status") is not None or serp.get("phrase_status") == "Исключить":
                decision_status = serp.get("decision_status")
            if serp.get("cluster") is not None or phrase_status == "Исключить":
                cluster = serp.get("cluster")
            reason_id = serp.get("reason_id") or reason_id
            comment = serp.get("comment") or comment
            prev_applied = True

        if cluster is not None and cluster not in canon:
            # if from SERP/prev keep but mark; otherwise fail
            if prev_applied:
                pass
            else:
                raise SystemExit(f"G4: неканонический кластер {cluster} для «{phrase}»")

        campaign, group, landing = _apply_landing(p, cluster, phrase_status)
        # preserve previous landing/campaign/group if still valid and included
        if prev_applied and phrase_status == "Включить":
            if prev and prev.get("landing_url") and not landing:
                landing = prev.get("landing_url")
            if prev and prev.get("campaign") and campaign is None:
                campaign = prev.get("campaign")
            if prev and prev.get("group") and group is None:
                group = prev.get("group")
        # For included, ensure campaign/group present
        if phrase_status == "Включить" and cluster:
            if not campaign:
                is_brand_campaign = cluster.startswith("1.")
                campaign = brand_campaign if is_brand_campaign else product_campaign
            if not group:
                group = cluster.split(" ", 1)[-1] if " " in cluster else cluster

        row = {
            "phrase": phrase,
            "mask": rec.get("mask") or (prev.get("mask") if prev else None) or phrase,
            "group_hint": rec.get("mask") or (prev.get("group_hint") if prev else None) or phrase,
            "freq": rec["freq"],
            "clean_count": rec["clean_count"],
            "raw_query_id": rec["raw_query_id"],
            "legacy_label": legacy_label,
            "cluster": cluster,
            "decision_status": decision_status,
            "phrase_status": phrase_status,
            "reason_id": reason_id,
            "campaign": campaign,
            "group": group,
            "geo": rec.get("geo") or (prev.get("geo") if prev else None),
            "landing_url": landing,
            "landing_status": "ok" if landing else "not_done",
        }
        if comment:
            row["comment"] = comment
        # preserve SERP check marker
        if prev and prev.get("serp_check"):
            row["serp_check"] = prev.get("serp_check")
        if serp:
            row["serp_check"] = serp.get("source_query") or row.get("serp_check") or "serp_evidence"
        phrases.append(row)
        seen_out.add(p)

    # D2: keep previous decisions absent in fresh CSV as stale (not dropped)
    for k, prev in prev_by_phrase.items():
        if k in seen_out:
            continue
        prev_status = prev.get("phrase_status")
        if prev_status not in ("Включить", "Исключить", "Кандидат"):
            continue
        stale = dict(prev)
        stale["phrase"] = prev.get("phrase") or k
        stale["stale"] = True
        stale["stale_reason"] = "absent_in_current_wordstat_csv"
        stale["freq"] = prev.get("freq")
        stale["clean_count"] = prev.get("clean_count")
        # keep decision as-is
        stale.setdefault("decision_status", prev.get("decision_status"))
        stale.setdefault("phrase_status", prev_status)
        stale.setdefault("reason_id", prev.get("reason_id"))
        stale.setdefault("cluster", prev.get("cluster"))
        stale.setdefault("landing_status", prev.get("landing_status") or "not_done")
        comment = str(prev.get("comment") or "")
        note = "STALE: отсутствует в текущем wordstat.csv, решение сохранено"
        stale["comment"] = (comment + " | " + note).strip(" |") if comment else note
        phrases.append(stale)
        seen_out.add(k)

    # sort for stability
    phrases.sort(key=lambda x: (str(x.get("phrase") or "").lower()))

    return {
        "schema_version": 1,
        "generated_at": now(),
        "source": "wordstat",
        "source_files": ["data/wordstat.csv"],
        "phrases": phrases,
    }


def classify_generic(p, brand_tokens, product_tokens, protected, homonyms):
    t = set(re.findall(r"[a-zа-яё0-9]+", p))
    has_brand = bool(t & brand_tokens)
    has_product = bool(t & product_tokens)
    for h in homonyms:
        if h.lower().replace("ё", "е") in p:
            return None, "Омоним/Исключить", "Исключить", "R0_homonym"
    if re.search(r"\b(инн|реквизиты|вакансии|вакансия|карьера|резюме|тендер|лаборант\w*|суд|арест|расстрел|смерть|криминал\w*)\b", p):
        return None, "Инфо", "Исключить", "R1_info"
    if (
        has_brand
        and not has_product
        and re.search(r"\b(отзывы|репутация|история|новости)\b", p)
    ):
        return "1.3 Справочно-имиджевый", None, "Включить", "R2_brand_image"
    if (
        has_brand
        and not has_product
        and re.search(r"\b(купить|заказ|цена|прайс|стоимость)\b", p)
    ):
        return (
            "1.2 Общие транзакции по бренду",
            None,
            "Включить",
            "R3_brand_transaction",
        )
    if has_brand and not has_product:
        return "1.1 Навигационный", None, "Включить", "R4_brand_nav"
    if re.search(
        r"\b(артикул|модель|ту\s*\d|гост\s*\d|размер|толщина|\d+\s*(?:мм|см|м|кг|т|шт))\b",
        p,
    ):
        # T53-semantic: no auto-include without SERP/Geo/mapping evidence
        return (
            "2.3 Детальный параметрический и артикульный",
            "Кандидат",
            "Кандидат",
            "R5_product_parameter",
        )
    if has_brand and has_product:
        # Brand+product is a strong signal but still requires evidence for tail phrases;
        # keep as Включить only as explicit rule (brand token present) — review via SERP.
        return "2.1 Брендовый категорийный", None, "Включить", "R6_product_branded"
    if has_product:
        # No auto-include for generic tail without SERP/Geo/mapping coverage
        return "2.2 Общий категорийный", "Кандидат", "Кандидат", "R7_product_generic"
    return None, "Кандидат", "Кандидат", "R8_unclassified"


def validate_core(doc: dict, tax: dict) -> list[str]:
    errs = []
    canon = set(tax["canonical_clusters"])
    seen = defaultdict(list)
    for i, p in enumerate(doc["phrases"], 2):
        cl = p.get("cluster")
        if cl is not None and cl not in canon:
            errs.append(f"G4 core:{i} неканонический кластер {cl} для «{p['phrase']}»")
        if p.get("phrase_status") == "Включить":
            if not p.get("landing_url"):
                errs.append(f"G9 core:{i} нет посадочной для «{p['phrase']}»")
            if len(p["phrase"].split()) > 7:
                errs.append(f"G5 core:{i} >7 слов: «{p['phrase']}»")
            if not p.get("campaign") or not p.get("group"):
                errs.append(f"G4 core:{i} нет кампании/группы: «{p['phrase']}»")
        seen[p["phrase"].lower()].append(
            (p.get("campaign"), p.get("group"), p.get("freq"))
        )
    for ph, entries in seen.items():
        if len(entries) > 1 and len(set(entries)) > 1:
            errs.append(f"G5/G6 конфликт одной фразы «{ph}»: {entries}")
    return errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument(
        "--legacy-rules", action="store_true", help="Использовать правила R0–R8 Берит"
    )
    ap.add_argument("--skip-sub", action="store_true")
    ap.add_argument("--rebuild", action="store_true", help="Пересобрать semantic-core из wordstat.csv (игнорировать существующий yaml)")
    ap.add_argument("--import-decisions", default=None, help="Path to previous semantic-core.yaml to import Включить/Исключить decisions from (D1/D2)")
    ap.add_argument("--serp-evidence", default=None, help="Path to canonical serp-evidence.yaml (defaults to root/data/serp-evidence.yaml)")
    ap.add_argument("--scope", default="all", choices=["all","brand"], help="Scope: all CSV phrases or brand-only (plus previous decisions)")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    tax = load_yaml(CONTRACTS / "taxonomy.yaml") or {}
    core_path = root / "data/semantic-core.yaml"
    rebuilt = False
    if core_path.exists() and not args.rebuild:
        core = load_yaml(core_path)
    else:
        prev_core = None
        if args.import_decisions:
            prev_core = load_yaml(Path(args.import_decisions))
        else:
            # auto-detect previous decisions file in data/
            for cand in sorted(root.glob("data/semantic-core.prev*.yaml")):
                prev_core = load_yaml(cand)
                break
        serp_path = Path(args.serp_evidence) if args.serp_evidence else None
        serp_decisions = load_imperative_serp_decisions(root, serp_path)
        core = build_core_from_wordstat(root, args.legacy_rules, prev_core=prev_core,
                                        serp_decisions=serp_decisions, scope=args.scope)
        save_yaml(core_path, core)
        rebuilt = True
    if rebuilt:
        # no gate inheritance after rebuild (debt #6 / D5)
        set_gates(root, {"G7": "not_done", "G8": "not_done", "G10": "not_done", "G9": "not_done"})
        state = load_yaml(root / "state.yaml") or {}
        state["last_rebuild_at"] = now()
        state["run_status"] = "partial"
        state["run_status_reason"] = "rebuilt: gates G7/G8/G9/G10 require recomputation/validation"
        save_yaml(root / "state.yaml", state)
        log_decision(root, "03-clusterize", "rebuild", "rebuilt", "semantic-core rebuilt; G7/G8/G9/G10 reset to not_done (no gate inheritance)", "scripts/clusterize.py")
    errs = validate_core(core, tax)
    g4 = "failed" if any("G4" in e for e in errs) else "passed"
    g9 = (
        "failed"
        if any("G9" in e for e in errs)
        else (
            "passed"
            if all(
                p.get("landing_status") == "ok"
                for p in core["phrases"]
                if p.get("phrase_status") == "Включить"
            )
            else "not_done"
        )
    )
    set_gates(root, {"G4": g4, "G9": g9})
    for e in errs:
        print("ERROR:", e)
    print(f"core phrases: {len(core['phrases'])} | G4: {g4} | G9: {g9}")
    if not args.skip_sub and not errs:
        py = sys.executable
        scripts = Path(__file__).resolve().parent
        for name in ("lemmas.py", "cross_minus.py"):
            rc = subprocess.call([py, str(scripts / name), "--root", str(root)])
            if rc:
                return rc
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
