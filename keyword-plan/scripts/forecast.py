#!/usr/bin/env python3
"""Бэктест и прогноз спроса по кластерам ядра (G7, G8).

Правила:
  - обучение только по полным месяцам со статусом ok; missing/not_done/incomplete_month ≠ 0
  - MAPE по ненулевым фактическим месяцам; «точность = 100 − MAPE» НЕ публикуется
  - при MAPE > 50% точечный прогноз запрещён → диапазон/сезонное среднее
"""

from __future__ import annotations
import argparse, datetime as dt, math, sys
from collections import defaultdict
from pathlib import Path
import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CONTRACTS, now, load_yaml, save_yaml, set_gates, r2

MAPE_POINT_LIMIT = 50.0


def month_list(a: str, b: str) -> list[str]:
    y, m = map(int, a.split("-"))
    ey, em = map(int, b.split("-"))
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def ols(xs: list[float], ys: list[float]) -> tuple[float, float]:
    n = len(xs)
    if n < 2:
        return (sum(ys) / n if n else 0.0), 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return my, 0.0
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    return my - b * mx, b


def predict_a(
    train: dict[str, float], months: list[str], origin: list[str]
) -> list[float]:
    xs = list(range(len(origin)))
    a, b = ols(xs, [train[m] for m in origin])
    return [max(0.0, a + b * (len(origin) + i)) for i in range(len(months))]


def predict_b(
    train: dict[str, float], months: list[str], origin: list[str]
) -> list[float]:
    by_m = defaultdict(list)
    for m in origin:
        by_m[int(m.split("-")[1])].append(train[m])
    avg = {k: sum(v) / len(v) for k, v in by_m.items()}
    return [max(0.0, avg.get(int(m.split("-")[1]), 0.0)) for m in months]


def predict_c(
    train: dict[str, float], months: list[str], origin: list[str]
) -> list[float]:
    xs = list(range(len(origin)))
    a, b = ols(xs, [train[m] for m in origin])
    trend = {m: max(1e-9, a + b * i) for i, m in enumerate(origin)}
    ratios = defaultdict(list)
    for m in origin:
        ratios[int(m.split("-")[1])].append(train[m] / trend[m])
    idx = {k: sum(v) / len(v) for k, v in ratios.items()}
    out = []
    for i, m in enumerate(months):
        t = max(0.0, a + b * (len(origin) + i))
        out.append(max(0.0, t * idx.get(int(m.split("-")[1]), 1.0)))
    return out


MODELS = {
    "A. Линейный тренд (OLS)": predict_a,
    "B. Сезонный наивный (среднее по месяцу)": predict_b,
    "C. Тренд + сезонность (мультипликативная)": predict_c,
}


def mape(actual: list[float], pred: list[float]) -> float | None:
    pairs = [(a, p) for a, p in zip(actual, pred) if a > 0]
    if not pairs:
        return None
    return r2(sum(abs(a - p) / a for a, p in pairs) / len(pairs) * 100)


def read_dynamics_xlsx(path: Path) -> dict:
    """Построить dynamics.json из листа «Динамика» эталона (для тестов/бэктеста)."""
    ws = openpyxl.load_workbook(path, data_only=True)["Динамика"]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    hdr = [str(c or "") for c in rows[0]]
    months = [h for h in hdr[2:] if h]
    phrases = []
    for r in rows[1:]:
        if not r[0] or not r[1]:
            continue
        vals = []
        for m, v in zip(months, r[2:]):
            try:
                val = int(float(v)) if v is not None and str(v).strip() != "" else None
            except (TypeError, ValueError):
                val = None
            vals.append(
                {
                    "month": m,
                    "value": val,
                    "status": "ok" if val is not None else "missing",
                }
            )
        phrases.append(
            {
                "phrase": str(r[1]),
                "cluster": str(r[0]),
                "region_id": None,
                "values": vals,
            }
        )
    return {
        "schema_version": 1,
        "source": Path(path).name,
        "months": months,
        "incomplete_months": [],
        "phrases": phrases,
    }


def cluster_series(
    dyn: dict, phrase_cluster: dict[str, str], included: set[str] | None = None
) -> dict:
    """Сумма по кластерам; месяц с пропуском у любой фразы кластера не считается полным."""
    months = dyn.get("months", [])
    series = defaultdict(lambda: {m: None for m in months})
    for p in dyn.get("phrases", []):
        cl = phrase_cluster.get(p["phrase"]) or p.get("cluster")
        if not cl or (included is not None and p["phrase"] not in included):
            continue
        for v in p.get("values", []):
            m = v.get("month")
            if m not in series[cl]:
                continue
            if v.get("status") != "ok" or v.get("value") is None:
                series[cl][m] = None  # пропуск не превращается в 0
            elif series[cl][m] is None:
                series[cl][m] = int(v["value"])
            else:
                series[cl][m] += int(v["value"])
    return series


def run(dyn: dict, core: dict, last_complete: str, horizon_end: str) -> dict:
    phrase_cluster = {
        p["phrase"]: p.get("cluster")
        for p in core.get("phrases", [])
        if p.get("cluster") and p.get("phrase_status") == "Включить"
    }
    included = set(phrase_cluster)
    series = cluster_series(dyn, phrase_cluster, included)
    inc = set(dyn.get("incomplete_months", []))
    all_months = [
        m for m in dyn.get("months", []) if m <= last_complete and m not in inc
    ]
    if not all_months:
        return {
            "schema_version": 1,
            "status": "not_done",
            "reason": "Нет полных месяцев динамики",
            "clusters": {},
        }
    # Бэктест: последние 11 полных месяцев (или 20% истории, если короче)
    n_test = min(11, max(1, len(all_months) // 5))
    origin = all_months[:-n_test]
    test = all_months[-n_test:]
    forecast_months = (
        month_list(all_months[-1], horizon_end)[1:]
        if all_months[-1] <= horizon_end
        else []
    )

    out_clusters = {}
    for cl, vals in sorted(series.items()):
        train = {m: vals[m] for m in origin if vals[m] is not None}
        actual = [vals[m] for m in test]
        if any(a is None for a in actual):
            # месяцы с пропуском исключаются из оценки, не заменяются нулями
            pairs = [(m, vals[m]) for m in test if vals[m] is not None]
            test_m = [m for m, _ in pairs]
            actual = [a for _, a in pairs]
        else:
            test_m = test
        models = {}
        for name, fn in MODELS.items():
            pred = fn(train, test_m, list(train.keys()))
            models[name] = {
                "mape": mape(actual, pred),
                "backtest_predictions": [r2(x) for x in pred],
            }
        valid = {k: v["mape"] for k, v in models.items() if v["mape"] is not None}
        best = min(valid, key=valid.get) if valid else None
        best_mape = valid[best] if best else None
        point_allowed = best_mape is not None and best_mape <= MAPE_POINT_LIMIT
        # Прогноз на всю историю полных месяцев
        full_train = {m: vals[m] for m in all_months if vals[m] is not None}
        full_pred = (
            MODELS[best](full_train, forecast_months, list(full_train.keys()))
            if best
            else []
        )
        last12 = [vals[m] for m in all_months[-12:] if vals[m] is not None]
        low, high = (min(last12), max(last12)) if last12 else (None, None)
        seasonal_avg = r2(sum(last12) / len(last12)) if last12 else None
        out_clusters[cl] = {
            "models_mape_2026": models,
            "best_model": best,
            "best_mape": best_mape,
            "point_forecast_allowed": point_allowed,
            "forecast_restriction": None
            if point_allowed
            else (
                "MAPE > 50%: точечный прогноз запрещён; публиковать диапазон/сезонное среднее"
            ),
            "point_forecast": {m: r2(v) for m, v in zip(forecast_months, full_pred)}
            if point_allowed
            else None,
            "range": {"min": low, "max": high, "seasonal_avg": seasonal_avg},
            "year_total": r2(sum(full_pred)) if point_allowed else None,
        }
    return {
        "schema_version": 1,
        "generated_at": now(),
        "status": "done",
        "train_range": [origin[0], origin[-1]] if origin else None,
        "test_range": [test[0], test[-1]] if test else None,
        "forecast_range": [forecast_months[0], forecast_months[-1]]
        if forecast_months
        else None,
        "mape_point_limit": MAPE_POINT_LIMIT,
        "note": "«Точность = 100 − MAPE» не публикуется (G8).",
        "clusters": out_clusters,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--xlsx", default=None, help="Эталон для проверки бэктеста")
    ap.add_argument("--out", default=None)
    ap.add_argument("--last-complete")
    ap.add_argument("--horizon-end", default=None)
    args = ap.parse_args()
    root = Path(args.root).resolve()
    dyn = (
        read_dynamics_xlsx(Path(args.xlsx))
        if args.xlsx
        else load_yaml(root / "data/dynamics.json")
    )
    if not dyn:
        set_gates(root, {"G7": "not_done", "G8": "not_done"})
        print("Нет динамики → G7/G8: not_done (н/д, без нулей)")
        return 0
    core = load_yaml(root / "data/semantic-core.yaml") or {"phrases": []}
    if args.xlsx:
        # Для эталона кластеры берутся из листа «Динамика»
        core = {
            "phrases": [
                {
                    "phrase": p["phrase"],
                    "cluster": p.get("cluster"),
                    "phrase_status": "Включить",
                }
                for p in dyn["phrases"]
            ]
        }
    last_complete = (
        args.last_complete
        or (dyn.get("incomplete_months") or [None])[0]
        or (sorted(dyn.get("months", []))[-1] if dyn.get("months") else None)
    )
    if last_complete and last_complete in dyn.get("incomplete_months", []):
        idx = dyn["months"].index(last_complete)
        last_complete = dyn["months"][idx - 1] if idx > 0 else None
    today = dt.date.today()
    horizon_end = args.horizon_end or f"{today.year + 1}-12"
    if not last_complete:
        set_gates(root, {"G7": "not_done", "G8": "not_done"})
        print("Нет полных месяцев → G7/G8: not_done")
        return 0
    res = run(dyn, core, last_complete, horizon_end)
    out = Path(args.out) if args.out else root / "data/forecast.yaml"
    save_yaml(out, res)
    print(
        "best models:",
        {
            k: (v["best_model"], v["best_mape"], v["point_forecast_allowed"])
            for k, v in res["clusters"].items()
        },
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
