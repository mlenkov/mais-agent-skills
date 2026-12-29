#!/usr/bin/env python3
"""Переразметка golden-воркбука по contracts/taxonomy.yaml (v2).

НЕ механически переименовывает legacy-лейблы: сохраняет исходный legacy_label
в отдельном evidence-файле, а канонический кластер вычисляет Rules L1 с приоритетом.

Выход:
  tests/fixtures/golden-canonical.xlsx          — 8 вкладок с каноническими кластерами + колонка legacy_label
  tests/fixtures/golden-remap-evidence.yaml    — все решения ре-классификации с reason_id/legacy_label/phrase
"""

from __future__ import annotations
import json, re, sys, yaml, openpyxl
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tests/fixtures" / "source-golden.xlsx"  # override via --src
OUT = ROOT / "tests/fixtures" / "golden-canonical.xlsx"  # override via --out
EVIDENCE = ROOT / "tests/fixtures/golden-remap-evidence.yaml"
TAXONOMY = ROOT / "contracts/taxonomy.yaml"

tax = yaml.safe_load(TAXONOMY.read_text(encoding="utf-8"))
canon = set(tax["canonical_clusters"])
legacy = set(tax["legacy_labels"])

# --- Продуктовая лексика и паттерны (из проекта/брифа) ---
# Brand tokens must be provided via config; defaults empty (generic).
BRAND_TOKENS = set()
PRODUCT_TOKENS = {
    "плитка",
    "тротуарная",
    "брусчатка",
    "бордюр",
    "ступени",
    "лоток",
    "маф",
    "арматура",
    "сетка",
    "каркас",
    "стержень",
    "жби",
    "бетон",
    "блок",
    "вентблок",
    "перекрытие",
    "колодец",
    "кольцо",
    "плита",
    "фундамент",
    "изделие",
    "бетонный",
    "железобетонный",
    "сварная",
    "гнутый",
}
PARAMETER_PATTERNS = [
    r"\b(артикул|модель|ту\s*\d|гост\s*\d|сертификат|размер|толщина|длина|ширина|высота|марка|прочность|м\d{2,}|\d+\s*(?:мм|см|м|кг|т|шт|м2|м3))\b",
    r"\b(?:п[гвм]?\d{2,}|с\d{3,}|т\d{3,}|ц\d{2,})\b",
]
# Омонимы бренда (персона/чужая компания). «клей»/«фото» не омонимы бренда:
# чужая продукция с омонимичным именем (R0 только с брендом),
# «фото ...» у продуктовых запросов — инфо-интент (R1), а не омоним.
BRAND_HOMONYM_PATTERNS = [
    r"\b(песня|смерть|расстрел|дети|арест|хеммигхютт|камень)\b",
    r"\b(берберин|бериллий|берилл|бирюза|беретта|бериберу)\b",
]
CHILD_BRAND_HOMONYM_PATTERNS = [r"\b(клей|пур\s*501|пур)\b"]
TRANSACTION_PATTERNS = r"\b(купить|заказ|заказать|цена|прайс|стоимость)\b"
NONCOMMERCIAL_PATTERNS = r"\b(инн|реквизиты|вакансии|карьера|резюме|тендер)\b"
BRAND_IMAGE_PATTERNS = r"\b(отзывы|репутация|история|новости)\b"
GENERIC_INFO_PATTERNS = r"\b(фото|что такое|как сделать|инструкция)\b"
NAV_GEO_SITE_PATTERNS = r"\b(сайт|официальный|адрес|контакты|екатеринбург|березовский|сысерть|изоплит|телефон)\b"


def tokens(phrase: str) -> set[str]:
    return set(re.findall(r"[a-zа-яё0-9]+", phrase.lower().replace("ё", "е")))


def match_any(phrase: str, patterns) -> bool:
    return any(re.search(p, phrase.lower().replace("ё", "е")) for p in patterns)


def classify(phrase: str, legacy_label: str | None):
    p = phrase.lower().replace("ё", "е")
    t = tokens(p)
    has_brand = bool(t & BRAND_TOKENS)
    has_product = bool(t & PRODUCT_TOKENS)
    has_parameter = match_any(p, PARAMETER_PATTERNS)
    is_homonym = (
        match_any(p, BRAND_HOMONYM_PATTERNS)
        or (has_brand and match_any(p, CHILD_BRAND_HOMONYM_PATTERNS))
        or legacy_label == "Исключить / Омоним или чужая сущность"
    )
    is_noncommercial = bool(re.search(NONCOMMERCIAL_PATTERNS, p))
    is_generic_info = bool(re.search(GENERIC_INFO_PATTERNS, p))
    is_brand_image = bool(re.search(BRAND_IMAGE_PATTERNS, p))
    is_transaction = bool(re.search(TRANSACTION_PATTERNS, p))
    is_nav = bool(re.search(NAV_GEO_SITE_PATTERNS, p))

    # R0_homonym — приоритет над всем, включая «Чистый бренд»
    if is_homonym:
        return None, "Омоним/Исключить", "Исключить", "R0_homonym"
    # R1_info — некоммерческий интент; небрендовый общий инфо-запрос
    if is_noncommercial or (not has_brand and is_generic_info):
        return None, "Инфо", "Исключить", "R1_info"
    # R2_brand_image — 1.3 Справочно-имиджевый
    if has_brand and not has_product and is_brand_image:
        return "1.3 Справочно-имиджевый", None, "Включить", "R2_brand_image"
    # R3_brand_transaction — 1.2
    if has_brand and not has_product and is_transaction:
        return "1.2 Общие транзакции по бренду", None, "Включить", "R3_brand_transaction"
    # R4_brand_nav — 1.1
    if has_brand and not has_product and (
        legacy_label in {"Брендовое / Чистый бренд", "Брендовое / Навигация"} or is_nav
    ):
        return "1.1 Навигационный", None, "Включить", "R4_brand_nav"
    # R5_product_parameter — 2.3 (no auto-include without SERP/Geo/mapping evidence)
    if has_parameter or legacy_label == "Продуктовое / Параметрика и артикул":
        return "2.3 Детальный параметрический и артикульный", "Кандидат", "Кандидат", "R5_product_parameter"
    # R6_product_branded — 2.1 (clear brand+product rule)
    if has_brand and has_product:
        return "2.1 Брендовый категорийный", None, "Включить", "R6_product_branded"
    # R7_product_generic — 2.2 (no auto-include without SERP/Geo/mapping evidence)
    if has_product and not has_brand or legacy_label in {
        "Продуктовое / Общая категория", "Продуктовое / Бренд и продукт"
    }:
        return "2.2 Общий категорийный", "Кандидат", "Кандидат", "R7_product_generic"
    return None, "Кандидат", "Кандидат", "R8_unclassified"

def main():
    import argparse
    ap = argparse.ArgumentParser(description="Remap golden workbook to canonical clusters (utility).")
    ap.add_argument("--src", default=str(SRC))
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    src = Path(args.src)
    out = Path(args.out)
    wb = openpyxl.load_workbook(src)
    evidence = {
        "schema_version": 1,
        "source": SRC.name,
        "taxonomy_version": tax["taxonomy_version"],
        "decisions": [],
    }
    counts = {}
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        if not rows:
            continue
        hdr = [str(c) if c is not None else "" for c in rows[0]]
        if "Кластер ядра" not in hdr:
            continue
        ci = hdr.index("Кластер ядра")
        pi = (
            hdr.index("Запросы со_words")
            if "Запросы со_words" in hdr
            else (
                hdr.index("Запросы со словами")
                if "Запросы со словами" in hdr
                else hdr.index("Исходная фраза")
                if "Исходная фраза" in hdr
                else hdr.index("Фраза")
                if "Фраза" in hdr
                else hdr.index("Месяц / Запрос")
                if "Месяц / Запрос" in hdr
                else None
            )
        )
        if pi is None:
            continue
        si = hdr.index("Статус") if "Статус" in hdr else None
        li = hdr.index("legacy_label") if "legacy_label" in hdr else None
        if li is None:
            li = len(hdr)
            hdr.append("legacy_label")
            for r in rows[1:]:
                r.append(None)
            ws.cell(1, li + 1, "legacy_label")
        # нормализация колонок под канон
        for row_idx in range(2, len(rows) + 1):
            phrase = ws.cell(row_idx, pi + 1).value
            if not phrase:
                continue
            old = ws.cell(row_idx, ci + 1).value
            ws.cell(row_idx, li + 1).value = str(old) if old is not None else None
            cluster, decision_status, phrase_status, reason_id = classify(
                str(phrase), str(old) if old else None
            )
            ws.cell(row_idx, ci + 1).value = cluster
            if si is not None:
                raw_status = str(ws.cell(row_idx, si + 1).value or "")
                if raw_status == "Исключить из брендового ядра":
                    ws.cell(row_idx, si + 1).value = "Исключить"
                else:
                    ws.cell(row_idx, si + 1).value = phrase_status
            counts[reason_id] = counts.get(reason_id, 0) + 1
            if cluster not in canon and cluster is not None:
                raise SystemExit(f"BUG: non-canonical {cluster}")
            evidence["decisions"].append(
                {
                    "sheet": ws.title,
                    "row": row_idx,
                    "phrase": str(phrase),
                    "legacy_label": str(old) if old else None,
                    "canonical_cluster": cluster,
                    "decision_status": decision_status,
                    "phrase_status": phrase_status,
                    "reason_id": reason_id,
                }
            )
    wb.save(OUT)
    EVIDENCE.write_text(
        yaml.safe_dump(evidence, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    print("out", OUT.name, "evidence rows", len(evidence["decisions"]))
    print("reason counts", counts)


if __name__ == "__main__":
    main()
