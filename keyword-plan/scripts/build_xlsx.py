#!/usr/bin/env python3
"""Сборка клиентского XLSX (8 вкладок) из типизированных YAML-артефактов (G10).

«Сводка» автогенерируется из фактического содержимого воркбука.
Ни одна вкладка не копируется из прошлого файла.
"""

from __future__ import annotations
import argparse, datetime as dt, sys
from collections import Counter, defaultdict
from pathlib import Path
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CONTRACTS, now, load_yaml, save_yaml, set_gates

HEADER_FILL = PatternFill("solid", fgColor="D9E1F2")
HEADER_FONT = Font(bold=True)


def write_sheet(wb, name: str, headers: list[str], rows: list[list]):
    ws = wb.create_sheet(name)
    ws.append(headers)
    for c in ws[1]:
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append([v for v in r])
    ws.freeze_panes = "A2"
    widths = {}
    for row in ws.iter_rows():
        for c in row:
            if c.value is not None:
                widths[c.column_letter] = min(
                    60, max(widths.get(c.column_letter, 10), len(str(c.value)) + 2)
                )
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    return ws


def build(root: Path, out: Path | None = None) -> Path:
    tax = load_yaml(CONTRACTS / "taxonomy.yaml") or {}
    brief = load_yaml(root / "data/brief.resolved.yaml") or {}
    core = load_yaml(root / "data/semantic-core.yaml") or {"phrases": []}
    lemmas = load_yaml(root / "data/lemmas.yaml") or {}
    structure = load_yaml(root / "data/structure.yaml") or {}
    minus = load_yaml(root / "data/minus-phrases.yaml") or {}
    dyn = load_yaml(root / "data/dynamics.json") or {}
    forecast = load_yaml(root / "data/forecast.yaml") or {}
    phrases = core.get("phrases", [])
    included = [
        p for p in phrases if p.get("phrase_status") == "Включить" and p.get("cluster")
    ]

    def eff(p):
        return (
            p.get("clean_count") if p.get("clean_count") is not None else p.get("freq")
        )

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    # 1. Фразы
    f_rows = []
    for p in phrases:
        f_rows.append(
            [
                p.get("mask") or p.get("requested_phrase") or p.get("group_hint") or p["phrase"],
                p["phrase"],
                eff(p),
                p.get("cluster"),
                p.get("campaign"),
                p.get("group"),
                p.get("geo"),
                p.get("serp_check"),
                p.get("phrase_status"),
                p.get("decision_status"),
                p.get("reason_id"),
                p.get("legacy_label"),
                p.get("comment"),
            ]
        )
    write_sheet(
        wb,
        "Фразы",
        [
            "Запрос",
            "Запросы со словами",
            "Число запросов",
            "Кластер ядра",
            "Кампания",
            "Группа",
            "Гео",
            "SERP проверка",
            "Статус",
            "Статус решения",
            "Причина",
            "legacy_label",
            "Комментарий",
        ],
        f_rows,
    )

    # 2. Минус-фразы
    m_rows = []
    for r in minus.get("levels", {}).get("frequency", []):
        m_rows.append(
            [
                r.get("minus_phrase") or r.get("phrase") or r.get("word"),
                r.get("campaign"),
                r.get("group"),
                r.get("reason") or "clean_count",
                "уровень частотности (чистка пересечений)",
            ]
        )
    for r in minus.get("levels", {}).get("campaign", []):
        m_rows.append(
            [
                r["minus_phrase"],
                r["campaign"],
                None,
                r.get("reason"),
                f"уровень кампании; {r['chars_no_spaces']} симв. без пробелов",
            ]
        )
    for r in minus.get("levels", {}).get("ad_group", []):
        m_rows.append(
            [
                r["minus_phrase"],
                r["campaign"],
                r["group"],
                r.get("reason"),
                f"уровень групп; {r['chars_no_spaces']} симв. без пробелов",
            ]
        )
    write_sheet(
        wb,
        "Минус-фразы",
        ["Минус-фраза", "Кампания", "Группа", "Назначение", "Комментарий"],
        m_rows,
    )

    # 3. Семантическое ядро (единый источник истины)
    core_rows = []
    for p in included:
        core_rows.append(
            [
                p["phrase"],
                p.get("cross_minus") or p["phrase"],
                eff(p),
                p["cluster"],
                p.get("campaign"),
                p.get("group"),
                p.get("landing_url"),
                p.get("legacy_label"),
                p.get("raw_query_id"),
            ]
        )
    write_sheet(
        wb,
        "Семантическое ядро",
        [
            "Исходная фраза",
            "Кросс-минус",
            "Число запросов",
            "Кластер ядра",
            "Кампания",
            "Группа",
            "Посадочная страница",
            "legacy_label",
            "raw_query_id",
        ],
        core_rows,
    )

    # 4. Леммы
    l_rows = [
        [
            r.get("Кластер ядра"),
            r["Word"],
            r["Lemma"],
            r["CountLemmas"],
            r["SumWeightParts"],
            r["Weight"],
            r["Status"],
        ]
        for r in lemmas.get("lemmas", [])
    ]
    write_sheet(
        wb,
        "Леммы",
        [
            "Кластер ядра",
            "Word",
            "Lemma",
            "CountLemmas",
            "SumWeightParts",
            "Weight",
            "Status",
        ],
        l_rows,
    )

    # 5. Структура
    s_rows = [
        [
            r.get(h)
            for h in [
                "Кластер ядра",
                "Группа",
                "Фраза",
                "Число запросов",
                "% группы в кластере",
                "% AdGroup в ядре",
            ]
        ]
        for r in structure.get("phrase_rows", [])
    ]
    write_sheet(
        wb,
        "Структура",
        [
            "Кластер ядра",
            "Группа",
            "Фраза",
            "Число запросов",
            "% группы в кластере",
            "% AdGroup в ядре",
        ],
        s_rows,
    )

    # 6. Динамика
    months = dyn.get("months", [])
    d_by_phrase = {
        p["phrase"]: {
            v["month"]: (v["value"] if v.get("status") == "ok" else None)
            for v in p.get("values", [])
        }
        for p in dyn.get("phrases", [])
    }
    d_rows = []
    for p in included:
        vals = d_by_phrase.get(p["phrase"])
        if vals is None:
            continue
        d_rows.append([p["cluster"], p["phrase"]] + [vals.get(m) for m in months])
    write_sheet(wb, "Динамика", ["Кластер ядра", "Месяц / Запрос"] + months, d_rows)

    # 7. Прогноз (без «Точность = 100−MAPE»)
    clusters = list(forecast.get("clusters", {}).keys())
    p_rows = []
    for label, key in [
        ("A. Линейный тренд (OLS) — MAPE (%)", "A. Линейный тренд (OLS)"),
        (
            "B. Сезонный наивный (среднее по месяцу) — MAPE (%)",
            "B. Сезонный наивный (среднее по месяцу)",
        ),
        (
            "C. Тренд + сезонность (мультипликативная) — MAPE (%)",
            "C. Тренд + сезонность (мультипликативная)",
        ),
    ]:
        p_rows.append(
            [label]
            + [
                forecast["clusters"][c]["models_mape_2026"].get(key, {}).get("mape")
                for c in clusters
            ]
        )
    p_rows.append([None] * (len(clusters) + 1))
    p_rows.append(
        ["Лучшая модель"]
        + [forecast["clusters"][c].get("best_model") for c in clusters]
    )
    p_rows.append(
        ["Best MAPE (%)"] + [forecast["clusters"][c].get("best_mape") for c in clusters]
    )
    p_rows.append(
        ["Точечный прогноз разрешён"]
        + [forecast["clusters"][c].get("point_forecast_allowed") for c in clusters]
    )
    p_rows.append([None] * (len(clusters) + 1))
    all_months = sorted(
        {
            m
            for c in clusters
            for m in (forecast["clusters"][c].get("point_forecast") or {})
        }
    )
    if all_months:
        p_rows.append(["Прогноз (лучшая модель)"] + clusters)
        for m in all_months:
            p_rows.append(
                [m]
                + [
                    forecast["clusters"][c].get("point_forecast", {}).get(m)
                    for c in clusters
                ]
            )
        p_rows.append(
            ["ИТОГО"] + [forecast["clusters"][c].get("year_total") for c in clusters]
        )
    else:
        p_rows.append(
            ["Диапазон / сезонное среднее (MAPE > 50%, точечный прогноз запрещён)"]
            + clusters
        )
        p_rows.append(
            ["min"] + [forecast["clusters"][c]["range"]["min"] for c in clusters]
        )
        p_rows.append(
            ["max"] + [forecast["clusters"][c]["range"]["max"] for c in clusters]
        )
        p_rows.append(
            ["seasonal_avg"]
            + [forecast["clusters"][c]["range"]["seasonal_avg"] for c in clusters]
        )
    p_rows.append([None] * (len(clusters) + 1))
    p_rows.append(
        [
            "Примечание",
            forecast.get(
                "note",
                "Бэктест по полным месяцам; «точность = 100−MAPE» не публикуется.",
            ),
        ]
    )
    write_sheet(wb, "Прогноз", ["Показатель / Месяц"] + clusters, p_rows)

    # 8. Сводка — автогенерация из фактического содержимого воркбука
    geo_items = brief.get("geo") or []
    reg_parts = []
    for r in geo_items:
        if isinstance(r, dict):
            name = r.get('name') or r.get('region') or r.get('title') or str(r)
            rid = r.get('region_id') or r.get('id')
            reg_parts.append(f"{name} (region_id {rid})" if rid else str(name))
        else:
            reg_parts.append(str(r))
    reg = ", ".join(reg_parts) or "н/д" 
    per = f"{months[0]} — {months[-1]} ({len(months)} мес.)" if months else "н/д"
    clusters_in_core = dict(Counter(p["cluster"] for p in included))
    campaigns = sorted({p.get("campaign") for p in included if p.get("campaign")})
    groups_by_campaign = {}
    for p in included:
        c = p.get("campaign")
        if not c:
            continue
        groups_by_campaign.setdefault(c, set()).add(p.get("group") or "(без группы)")
    campaigns_str = "; ".join(
        f"{c}: {len([x for x in included if x.get('campaign')==c])} фраз, {len(groups_by_campaign.get(c,()))} групп"
        for c in campaigns
    ) or "н/д"
    src = (
        ", ".join(
            sorted(
                {p.get("raw_query_id") or "" for p in included if p.get("raw_query_id")}
            )
        )
        or "н/д"
    )
    brands_data = load_yaml(root / "data/brands.yaml") or {}
    own = brands_data.get("own_brands") or []
    brand = (
        brief.get("client")
        or brief.get("brand")
        or brands_data.get("primary")
        or (own[0].get("name") if own and isinstance(own[0], dict) else None)
        or "BRAND"
    )
    summary = [
        [
            "Аналитическая записка: поисковая семантика (Яндекс Wordstat) — " + str(brand)
        ],
        [],
        ["Параметр", "Значение"],
        [
            "Проект/бренд",
            str(brand) + (f" ({brief.get('site')})" if brief.get("site") else ""),
        ],
        ["Период данных", per],
        ["География (фильтр Wordstat)", reg],
        ["Источник данных", "Yandex Wordstat API (сырые ответы: " + src + ")"],
        ["Единица измерения", "Count (Wordstat) — число запросов за месяц"],
        [
            "Объект анализа",
            f"{len(included)} фраз ядра; {len(clusters_in_core)} кластеров; кампании: {campaigns_str}",
        ],
        [
            "Кластеры",
            "; ".join(f"{k}: {v}" for k, v in sorted(clusters_in_core.items()))
            or "н/д",
        ],
        [
            "Методология: сбор",
            "Минимальные сиды, окна динамики ≤12 мес; сбои API помечаются not_done, не нули.",
        ],
        [
            "Методология: кросс-минусовка",
            "Частотность: чистка пересечений в расчёте чисел (clean_count). Кампании/группы: разведение трафика Директа и защита защищённых слов (3 уровня: frequency, campaign, ad_group).",
        ],
        [
            "Методология: кластеризация",
            "Правила L1 с приоритетом + леммы it-agency; legacy_label сохранён в evidence.",
        ],
        [
            "Методология: прогноз",
            "Бэктест по трём моделям, метрика MAPE; при MAPE > 50% точечный прогноз запрещён.",
        ],
        [
            "Ограничения и оговорки",
            "Count Wordstat — индикатор спроса, не визиты/клики; «точность = 100−MAPE» не публикуется.",
        ],
        [
            "Состав вкладок",
            ", ".join(f"«{s}» — {wb[s].max_row - 1} строк" for s in wb.sheetnames),
        ],
        ["Сформирован", now()],
    ]
    ws_sum = write_sheet(wb, "Сводка", ["Параметр", "Значение"], [])
    for r in summary:
        ws_sum.append(r)
    ws_sum["A1"].font = Font(bold=True, size=14)
    ws_sum["A3"].fill = HEADER_FILL
    ws_sum["B3"].fill = HEADER_FILL
    ws_sum.freeze_panes = "A4"

    # Канонический порядок вкладок из taxonomy
    order = tax.get("xlsx_sheet_schema", [])
    if order:
        wb._sheets = [wb[s] for s in order if s in wb.sheetnames] + [
            s for s in wb.sheetnames if s not in order
        ]

    out = (
        out
        or root
        / f"{str(brand).upper()} - Keyword plan - {dt.date.today():%Y-%m}.xlsx"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print("xlsx:", out.name, "| sheets:", ", ".join(wb.sheetnames))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    root = Path(args.root).resolve()
    out = build(root, Path(args.out) if args.out else None)
    # G10 status is set by validate.py after checks; builder only produces the file.
    print("NOTE: run validate.py to set G10 status")
    return 0


if __name__ == "__main__":
    sys.exit(main())
