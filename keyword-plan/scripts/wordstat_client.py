#!/usr/bin/env python3
"""Клиент/нормализатор Wordstat для keyword-plan.

MCP-выполнение делает агент (MAIS MCP); скрипт отвечает за детерминированный план масок,
append-only сохранение сырых ответов, нормализацию в CSV и аудит G3/G7.
Никогда не подставляет 0 вместо отсутствующего/ошибочного ответа.

Подкоманды:
  plan                       → data/wordstat-plan.json
  ingest --raw F --query-id Q → data/raw/<Q>.json + строки в data/wordstat.csv
  validate                   → проверка G3/G7 и обновление state.yaml
"""

from __future__ import annotations
import argparse, csv, datetime as dt, hashlib, json, sys
from pathlib import Path
import yaml

SKILL_DIR = Path(__file__).resolve().parents[1]
CONTRACTS = SKILL_DIR / "contracts"
CSV_COLS = [
    "query_id",
    "action",
    "seed",
    "type",
    "phrase",
    "count",
    "region_id",
    "region",
    "device",
    "period",
    "from_date",
    "to_date",
    "fetched_at",
    "source_raw_file",
    "status",
]


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_yaml(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def qid(prefix: str, *parts) -> str:
    raw = "|".join(str(p) for p in (prefix, *parts))
    return f"{prefix}_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}"


def month_windows(train_from: str, last_complete_month: str) -> list[dict]:
    """Разбить период на окна ≤12 календарных месяцев."""
    y, m = map(int, train_from[:7].split("-"))
    ey, em = map(int, last_complete_month.split("-"))
    windows = []
    while (y, m) <= (ey, em):
        end_y, end_m = y, min(m + 11, 12)
        if (end_y, end_m) > (ey, em):
            end_y, end_m = ey, em
        import calendar
        last_day = calendar.monthrange(end_y, end_m)[1]
        to_date = f"{end_y:04d}-{end_m:02d}-{last_day:02d}"
        n_months = (end_y - y) * 12 + (end_m - m) + 1
        windows.append({
            "query_id": qid("win", f"{y:04d}-{m:02d}", f"{end_y:04d}-{end_m:02d}"),
            "from_date": f"{y:04d}-{m:02d}-01",
            "to_date": to_date,
            "months": n_months,
        })
        if (end_y, end_m) >= (ey, em):
            break
        y, m = end_y, end_m + 1
        if m > 12:
            y, m = y + 1, 1
    return windows

def last_complete_month(today: dt.date) -> str:
    y, m = today.year, today.month - 1
    if m == 0:
        y, m = y - 1, 12
    return f"{y:04d}-{m:02d}"


def cmd_plan(args):
    root = Path(args.root).resolve()
    brief = load_yaml(root / "data/brief.resolved.yaml")
    products = load_yaml(root / "data/products.yaml")
    brands = load_yaml(root / "data/brands.yaml")
    tax = load_yaml(CONTRACTS / "taxonomy.yaml")

    regions = brief.get("geo") or []
    if not regions:
        raise SystemExit("G0: нет geo с region_id; сначала 01-intake")
    th = brief.get("thresholds") or {}
    thresholds = {
        "min_freq": th.get("min_freq", tax["wordstat"]["min_freq_default"]),
        "max_phrases_per_mask": th.get("max_phrases_per_mask"),
        "core_freq": th.get("core_freq"),
        "candidate_freq": th.get("candidate_freq"),
    }
    train_from = (brief.get("forecast") or {}).get("train_from") or "2018-01-01"
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    windows = month_windows(train_from, last_complete_month(today))

    seeds = []
    brand_campaign = tax["campaigns"]["naming"]["brand"]
    product_campaign = tax["campaigns"]["naming"]["product"]
    naming = brief.get("naming") or {}
    site_host = (brief.get("site") or "").split("//", 1)[-1].split("/", 1)[0]
    brand_token = site_host.replace("www.", "").split(".")[0].upper() or "BRAND"
    brand_name = naming.get("brand_campaign", "{BRAND}_BRAND_SEARCH").replace("_BRAND_SEARCH", "") or brand_token
    if brand_name == "{BRAND}":
        brand_name = brand_token

    def add(seed, source, group_hint, campaign, region_id, operator_note=None):
        seeds.append(
            {
                "query_id": qid("top", seed, region_id),
                "seed": seed,
                "action": "wordstat.top_requests.get",
                "source": source,
                "group_hint": group_hint,
                "target_campaign": campaign.replace("{BRAND}", brand_name),
                "region_id": region_id,
                "device": None,
                "params": {"phrase": seed, "regions": [region_id]},
                "operator_note": operator_note,
            }
        )

    for reg in regions:
        rid = reg["region_id"]
        # Минимальный сид: точная форма бренда через !, латиница отдельно; юрлицо — уточняющая маска.
        for b in brands.get("cyrillic", []):
            add(
                f"!{b.lower()}",
                "brand",
                "Бренд (кириллица)",
                brand_campaign,
                rid,
                "! точечно: форма бренда искажается Wordstat без фиксации",
            )
        for b in brands.get("latin", []):
            add(f"!{b.lower()}", "brand", "Бренд (латиница)", brand_campaign, rid)
        for b in brands.get("legal", [])[:3]:
            add(b.lower(), "brand", "Бренд (юрлицо)", brand_campaign, rid)
        # Продуктовые маски из доказательного дерева (уникальные группы каталога/фида)
        seen_groups = set()
        for node in products.get("nodes", []):
            grp = node.get("group")
            if not grp or grp in seen_groups or node.get("status") != "done":
                continue
            seen_groups.add(grp)
            add(grp.lower(), "product_group", grp, product_campaign, rid)

    plan = {
        "schema_version": 1,
        "generated_at": now(),
        "last_complete_month": last_complete_month(today),
        "regions": regions,
        "windows": windows,
        "thresholds": thresholds,
        "seed_requests": seeds,
        "notes": [
            "Сид не детализировать без достижения лимита/partial, шумной выдачи или отдельной группы.",
            "При partial=true или достижении max_phrases_per_mask — детализация топ-фраз вглубь; каждый ответ сохранять.",
            "Ошибка API / таймаут → status=not_done, count пустой, никогда 0.",
        ],
    }
    save_json(root / "data/wordstat-plan.json", plan)
    print(
        f"plan: {len(seeds)} seed requests, {len(windows)} windows (≤12 мес), {len(regions)} regions"
    )
    return 0


def extract_payload(raw):
    """Достать полезную нагрузку из конверта MCP или голого ответа."""
    if isinstance(raw, dict):
        res = raw.get("result")
        if isinstance(res, dict) and "structuredContent" in res:
            sc = res["structuredContent"] or {}
            return sc.get("result", sc), sc.get("evidence")
        if isinstance(res, dict) and "result" in res:
            return res["result"], res.get("evidence")
        if "structuredContent" in raw:
            sc = raw["structuredContent"] or {}
            return sc.get("result", sc), sc.get("evidence")
        if "rows" in raw or "associations" in raw or "partial" in raw:
            return raw, raw.get("evidence")
    return raw, None


def extract_rows(payload):
    """Вернуть список (phrase, count, type). count=None при отсутствии/ошибке."""
    rows = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("rows") or payload.get("items") or payload.get("data") or []
    else:
        items = []
    for it in items:
        if not isinstance(it, dict):
            continue
        phrase = it.get("phrase") or it.get("query") or it.get("keyword")
        if not phrase:
            continue
        cnt = it.get("count", it.get("value"))
        try:
            cnt = int(cnt) if cnt is not None else None
        except (TypeError, ValueError):
            cnt = None
        rows.append((str(phrase), cnt, str(it.get("type") or "top")))
    return rows


def cmd_ingest(args):
    root = Path(args.root).resolve()
    raw_path = Path(args.raw).resolve()
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    payload, evidence = extract_payload(raw)
    qid = args.query_id or qid("raw", raw_path.name)

    status = args.status or "ok"
    if args.error or (isinstance(payload, dict) and payload.get("error")):
        status = "not_done"
    elif isinstance(payload, dict) and payload.get("partial") is True:
        status = "partial"

    meta = {
        "query_id": qid,
        "action": args.action
        or (payload.get("action") if isinstance(payload, dict) else None),
        "fetched_at": now(),
        "status": status,
        "region_id": args.region_id,
        "device": args.device,
        "from_date": args.from_date,
        "to_date": args.to_date,
        "error": args.error
        or (payload.get("error") if isinstance(payload, dict) else None),
        "http_status": args.http_status,
        "params": args.params and json.loads(args.params) or {},
        "evidence": evidence,
        "payload": payload,
        "source_file": str(raw_path),
    }
    raw_dir = root / "data/raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / f"{qid}.json"
    if target.exists():
        existing = json.loads(target.read_text(encoding="utf-8"))
        if existing.get("payload") == payload:
            print(f"raw already exists (identical): {target.name}")
        else:
            target = (
                raw_dir / f"{qid}_{dt.datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
            )
            save_json(target, meta)
            print(f"raw differs, appended new file: {target.name}")
    else:
        save_json(target, meta)
        print(f"raw saved: {target.name}")

    csv_path = root / "data/wordstat.csv"
    existing_rows = []
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            existing_rows = list(csv.DictReader(f))
    key = (qid, str(meta["region_id"] or ""), status)
    existing_rows = [r for r in existing_rows if r["query_id"] != qid]
    rows = extract_rows(payload) if status in ("ok", "partial") else []
    if not rows and status == "not_done":
        # Явная запись об отсутствии данных, без числа
        existing_rows.append(
            {c: "" for c in CSV_COLS}
            | {
                "query_id": qid,
                "action": meta["action"] or "",
                "status": "not_done",
                "region_id": ""
                if meta["region_id"] is None
                else str(meta["region_id"]),
                "fetched_at": meta["fetched_at"],
                "source_raw_file": target.name,
            }
        )
    for phrase, cnt, rtype in rows:
        existing_rows.append(
            {c: "" for c in CSV_COLS}
            | {
                "query_id": qid,
                "action": meta["action"] or "",
                "seed": phrase.split()[0],
                "type": rtype,
                "phrase": phrase,
                "count": "" if cnt is None else str(cnt),
                "region_id": ""
                if meta["region_id"] is None
                else str(meta["region_id"]),
                "device": meta["device"] or "",
                "period": "monthly" if meta["from_date"] else "",
                "from_date": meta["from_date"] or "",
                "to_date": meta["to_date"] or "",
                "fetched_at": meta["fetched_at"],
                "source_raw_file": target.name,
                "status": status,
            }
        )
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS)
        w.writeheader()
        w.writerows(existing_rows)
    print(f"csv rows: {len(existing_rows)} (added {len(rows)}, status={status})")
    return 0


def cmd_validate(args):
    root = Path(args.root).resolve()
    raw_dir = root / "data/raw"
    csv_path = root / "data/wordstat.csv"
    plan_path = root / "data/wordstat-plan.json"
    errors, warnings = [], []
    raw_files = sorted(raw_dir.glob("*.json")) if raw_dir.exists() else []
    raw_index = {}
    for f in raw_files:
        d = load_json(f)
        if isinstance(d, dict):
            raw_index[d.get("query_id", f.stem)] = d

    ok_files = [
        f for f in raw_files
        if str(load_json(f).get("status", "ok")) in ("ok", "partial")
    ]
    if not ok_files:
        warnings.append(
            "Нет ни одного успешного ответа Wordstat → blocked_no_wordstat, н/д во всех частотах"
        )
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        for i, r in enumerate(rows, 2):
            qid = r["query_id"]
            raw = raw_index.get(qid)
            if raw is None:
                errors.append(f"csv:{i} нет raw для query_id={qid}")
                continue
            if r["count"] != "" and raw["status"] == "not_done":
                errors.append(f"csv:{i} число при status=not_done (query_id={qid})")
            if raw["status"] == "not_done" and r["count"] == "0":
                errors.append(f"csv:{i} ноль вместо not_done (query_id={qid})")
    if plan_path.exists():
        plan = load_json(plan_path)
        for w in plan.get("windows", []):
            if w.get("months", 0) > 12:
                errors.append(f"окно динамики >12 мес: {w['query_id']}")

    dyn = load_json(root / "data/dynamics.json")
    if dyn:
        inc = set(dyn.get("incomplete_months", []))
        for p in dyn.get("phrases", []):
            for v in p.get("values", []):
                if v["month"] in inc and v["status"] != "incomplete_month":
                    errors.append(
                        f"неполный месяц {v['month']} не помечен: {p['phrase']}"
                    )
                if (
                    v["status"] in ("missing", "not_done", "incomplete_month")
                    and v["value"] == 0
                ):
                    errors.append(
                        f"ноль при статусе {v['status']}: {p['phrase']} {v['month']}"
                    )

    state_path = root / "state.yaml"
    state = load_yaml(state_path) or {
        "schema_version": 1,
        "mode": "new",
        "run_status": "in_progress",
        "gates": {f"G{i}": "not_done" for i in range(11)},
        "decision_log": [],
        "evidence": [],
    }
    state.setdefault("gates", {})
    state["gates"].setdefault("G3", "not_done")
    state["gates"].setdefault("G7", "not_done")
    state["gates"]["G3"] = (
        "failed" if errors else ("passed" if ok_files else "not_done")
    )
    state["gates"]["G7"] = (
        "failed"
        if any("неполный месяц" in e or "ноль при статусе" in e for e in errors)
        else ("passed" if dyn else "not_done")
    )
    if not ok_files:
        state["run_status"] = "blocked_no_wordstat"
    save_yaml(state_path, state)

    for e in errors:
        print("ERROR:", e)
    for w in warnings:
        print("WARN:", w)
    print(f"G3: {state['gates']['G3']} | G7: {state['gates']['G7']}")
    return 1 if errors else 0



def cmd_dynamics(args):
    """Собрать data/dynamics.json из сырых ответов wordstat.dynamics.get."""
    root = Path(args.root).resolve()
    raw_dir = root / "data/raw"
    files = sorted(raw_dir.glob("*.json")) if raw_dir.exists() else []
    by_key = {}
    months = set()
    for f in files:
        meta = load_json(f)
        if not isinstance(meta, dict):
            continue
        action = str(meta.get("action") or "")
        if "dynamics" not in action and not args.include_all:
            continue
        payload, _ = extract_payload(meta.get("payload") if meta.get("payload") is not None else meta)
        status = meta.get("status", "ok")
        rid = meta.get("region_id")
        inc_months = set(args.incomplete_month.split(",")) if args.incomplete_month else set()
        if args.incomplete_month:
            inc_months = {m.strip() for m in args.incomplete_month.split(",") if m.strip()}
        items = payload if isinstance(payload, list) else (
            payload.get("rows") or payload.get("values") or payload.get("items") or []
            if isinstance(payload, dict) else []
        )
        if isinstance(items, dict):
            items = [{"phrase": items.get("phrase") or meta.get("params", {}).get("phrase"), "values": items.get("values")}]
        for it in items:
            if not isinstance(it, dict):
                continue
            phrase = it.get("phrase") or it.get("query") or meta.get("params", {}).get("phrase")
            if not phrase:
                continue
            vals = it.get("values") or it.get("dynamics") or []
            if isinstance(vals, dict):
                vals = [{"month": k, "value": v} for k, v in vals.items()]
            key = (str(phrase), rid)
            rec = by_key.setdefault(key, {"phrase": str(phrase), "region_id": rid, "values": {}})
            if status == "not_done":
                for m in (it.get("months") or []):
                    rec["values"][m] = {"month": m, "value": None, "status": "not_done", "raw_query_id": meta["query_id"]}
                    months.add(m)
                continue
            for v in vals:
                if isinstance(v, dict):
                    m = str(v.get("month") or v.get("date") or "")[:7]
                    raw_val = v.get("value", v.get("count"))
                else:
                    m, raw_val = str(v[0])[:7], v[1]
                if not m:
                    continue
                months.add(m)
                try:
                    val = int(raw_val) if raw_val is not None and str(raw_val).strip() != "" else None
                except (TypeError, ValueError):
                    val = None
                st = "incomplete_month" if m in inc_months else ("ok" if status in ("ok", "partial") and val is not None else "missing")
                if status == "not_done":
                    st, val = "not_done", None
                rec["values"][m] = {"month": m, "value": val if st == "ok" else None,
                                    "status": st, "raw_query_id": meta["query_id"]}
    phrases = []
    for (_, _), rec in sorted(by_key.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        phrases.append({"phrase": rec["phrase"], "region_id": rec["region_id"],
                        "values": [rec["values"][m] for m in sorted(rec["values"])]})
    doc = {"schema_version": 1, "generated_at": now(),
           "source": "data/raw/*.json", "months": sorted(months),
           "incomplete_months": sorted(set(args.incomplete_month.split(",")) if args.incomplete_month else []),
           "phrases": phrases}
    save_json(root / "data/dynamics.json", doc)
    print(f"dynamics: {len(phrases)} phrases, {len(months)} months, incomplete={len(doc['incomplete_months'])}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--root", default=".")
    p.add_argument("--today")
    p = sub.add_parser("ingest")
    p.add_argument("--root", default=".")
    p.add_argument("--raw", required=True)
    p.add_argument("--query-id")
    p.add_argument("--action")
    p.add_argument("--status")
    p.add_argument("--error")
    p.add_argument("--region-id", type=int)
    p.add_argument("--device")
    p.add_argument("--from-date")
    p.add_argument("--to-date")
    p.add_argument("--http-status", type=int)
    p.add_argument("--params")
    p = sub.add_parser("validate")
    p.add_argument("--root", default=".")
    args = ap.parse_args()
    return {"plan": cmd_plan, "ingest": cmd_ingest, "validate": cmd_validate}[args.cmd](
        args
    )


if __name__ == "__main__":
    sys.exit(main())
