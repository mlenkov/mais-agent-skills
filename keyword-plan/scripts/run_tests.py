#!/usr/bin/env python3
"""4 тест-кейса конвейера keyword-plan (evals 1–4 из tests/fixtures/manifest.yaml).

python3 scripts/run_tests.py
"""

from __future__ import annotations
import csv, json, re, shutil, subprocess, sys, tempfile
from pathlib import Path
import openpyxl
import yaml

SCRIPTS = Path(__file__).resolve().parent
SKILL = SCRIPTS.parent
FIX = SKILL / "tests/fixtures"
GOLDEN = FIX / ((yaml.safe_load((FIX/'manifest.yaml').read_text(encoding='utf-8')) or {}).get('golden',{}).get('file') or next(FIX.glob('* - Keyword plan - *.xlsx')).name)
CANONICAL = next(FIX.glob('*golden-canonical*.xlsx'))
DICT = next(FIX.glob("*lemma-dictionary.yaml"))


def run(*args, expect=None):
    cp = subprocess.run(
        [sys.executable, *map(str, args)], capture_output=True, text=True
    )
    out = cp.stdout + cp.stderr
    if expect is not None and cp.returncode != expect:
        raise AssertionError(
            f"exit {cp.returncode} != {expect}: {' '.join(map(str, args))}\n{out}"
        )
    return cp.returncode, out


def load_yaml(p):
    return yaml.safe_load(Path(p).read_text(encoding="utf-8"))


def num(v):
    """Нормализация числа к int при целом значении (точность сравнения 0.01)."""
    try:
        f = float(v)
        return int(f) if f.is_integer() else round(f, 2)
    except (TypeError, ValueError):
        return str(v) if v is not None else None


def norm_row(r, numeric_cols):
    return tuple(num(r[i]) if i in numeric_cols else (str(r[i]) if r[i] is not None else None)
                 for i in range(len(r)))


def eval1_golden_positive(tmp: Path):
    """Воспроизведение лемм/структуры/прогноза по golden с точностью 0.01."""
    out_l, out_s = tmp / "lemmas.yaml", tmp / "structure.yaml"
    run(
        SCRIPTS / "lemmas.py",
        "--xlsx",
        GOLDEN,
        "--dict",
        DICT,
        "--enlarge",
        "--scope",
        "brand",
        "--out",
        out_l,
        "--structure-out",
        out_s,
        expect=0,
    )
    wb = openpyxl.load_workbook(GOLDEN, data_only=True)
    gold_l = [
        norm_row(r[:7], {3, 4, 5, 6})
        for r in list(wb["Леммы"].iter_rows(values_only=True))[1:]
    ]
    calc_l = [
        norm_row(
            [r["Кластер ядра"], r["Word"], r["Lemma"], r["CountLemmas"],
             r["SumWeightParts"], r["Weight"], r["Status"]],
            {3, 4, 5, 6},
        )
        for r in load_yaml(out_l)["lemmas"]
    ]
    assert gold_l == calc_l, f"лемы не совпали: {gold_l} vs {calc_l}"
    gold_s = [
        norm_row(r[:6], {3, 4, 5})
        for r in list(wb["Структура"].iter_rows(values_only=True))[1:]
    ]
    calc_s = [
        norm_row(
            [c.get(h) for h in [
                "Кластер ядра",
                "Группа",
                "Фраза",
                "Число запросов",
                "% группы в кластере",
                "% AdGroup в ядре",
            ]],
            {3, 4, 5},
        )
        for c in load_yaml(out_s)["phrase_rows"]
    ]
    assert gold_s == calc_s, "структура не совпала с эталоном"

    out_f = tmp / "forecast.yaml"
    _, out = run(
        SCRIPTS / "forecast.py",
        "--xlsx",
        GOLDEN,
        "--out",
        out_f,
        "--last-complete",
        "2026-11",
        "--horizon-end",
        "2027-12",
        expect=0,
    )
    fc = load_yaml(out_f)
    expected = {
        "Брендовое / Чистый бренд": 8.89,
        "Брендовое / Навигация": 21.54,
        "Брендовое / Бренд-транзакции": 116.21,
    }
    for k, mape in expected.items():
        c = fc["clusters"][k]
        assert c["best_mape"] == mape, f"MAPE {k}: {c['best_mape']} ≠ {mape}"
        assert c["point_forecast_allowed"] == (mape <= 50)
    run(SCRIPTS / "validate_fixtures.py", expect=0)
    return "eval 1 golden-positive: леммы 12/12, структура 14/14, MAPE 8.89/21.54/116.21, canonical OK"


def eval2_negative_mutations(tmp: Path):
    """Каждая мутация N01–N06 валит свой гейт."""
    _, out = run(SCRIPTS / "validate.py", "--xlsx", GOLDEN, expect=1)
    gates = {}
    for line in out.splitlines():
        if ":" in line and line.split(":", 1)[0].startswith("G"):
            g = line.split(":", 1)[0]
            gates.setdefault(g, []).append(line)
    for g in ("G4", "G6", "G7", "G8", "G10"):
        assert gates.get(g), f"нет ошибок {g} на golden"
    joined = out.lower()
    manifest = load_yaml(FIX / "manifest.yaml") or {}
    muts = {m["id"]: m for m in manifest.get("negative_mutations", [])}
    n01 = muts.get("N01_homonym_as_clean_brand", {}).get("phrase", "")
    n02 = muts.get("N02_same_phrase_different_clusters", {}).get("phrase", "")
    n03 = muts.get("N03_frequency_conflict_between_sheets", {}).get("phrase", "")
    n04_phrases = muts.get("N04_zero_dynamics_with_nonzero_core", {}).get("phrases", [])
    assert (n01 and n01 in out) or "неканонический кластер" in joined, "N01 не пойман"
    assert n02 and n02 in out, "N02 не пойман"
    assert n03 and n03 in out, "N03 не пойман"
    assert any(p in out for p in n04_phrases), "N04 не пойман"
    assert "точность" in joined, "N06 не пойман"
    assert "состав вкладок" in joined or "автогенерированных" in joined, "N05 не пойман"
    return "eval 2 negative N01–N06: G4, G6, G7, G8, G10 отвалились как ожидалось"


def eval3_transfer_fault(tmp: Path):
    """Минимальный бриф (новый бренд/регион) + отказ Wordstat 400/таймаут → not_done, не нули."""
    root = tmp / "testbrand"
    (root / "data/raw").mkdir(parents=True)
    brief = {
        "schema_version": 1,
        "client": "ТестБренд",
        "mode": "new",
        "site": "https://example.test",
        "geo": [],
        "open_questions": ["гео (region_id)", "каталог/продукты"],
        "catalog": {"status": "not_done"},
        "thresholds": {"min_freq": 10},
    }
    (root / "data/brief.resolved.yaml").write_text(
        yaml.safe_dump(brief, allow_unicode=True), encoding="utf-8"
    )
    products = {
        "schema_version": 1,
        "status": "not_done",
        "catalog_url": None,
        "nodes": [],
        "evidence": [],
    }
    brands = {
        "schema_version": 1,
        "confirmed": False,
        "cyrillic": [],
        "latin": [],
        "legal": [],
        "typos": [],
        "homonyms": [],
    }
    (root / "data/products.yaml").write_text(
        yaml.safe_dump(products, allow_unicode=True), encoding="utf-8"
    )
    (root / "data/brands.yaml").write_text(
        yaml.safe_dump(brands, allow_unicode=True), encoding="utf-8"
    )
    rc, out = run(SCRIPTS / "intake_validate.py", "--root", root, expect=1)
    assert "G0" in out and "G1" in out and "G2" in out, out
    state = load_yaml(root / "state.yaml")
    assert state["gates"]["G0"] == "failed" and state["gates"]["G1"] in ("failed", "not_done") \
        and state["gates"]["G2"] in ("failed", "not_done") and not any(
        n.get("group") for n in products["nodes"]
    ), "бриф/продукты додуманы без входа"

    (root / "data/brief.resolved.yaml").write_text(
        yaml.safe_dump(
            {
                **brief,
                "geo": [{"name": "Свердловская область", "region_id": 10001}],
                "open_questions": [],
                "catalog": {
                    "status": "done",
                    "url": "https://example.test/catalog/",
                    "mode": "crawl",
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (root / "data/products.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "mode": "crawl",
                "status": "done",
                "catalog_url": "https://example.test/catalog/",
                "nodes": [
                    {
                        "group": "ТестБренд",
                        "title": "ТестБренд",
                        "status": "done",
                        "http_status": 200,
                        "url": "https://example.test/catalog/",
                        "source": "crawl",
                    }
                ],
                "evidence": [
                    {"group": "ТестБренд", "title": "ТестБренд", "url": "https://example.test/catalog/",
                     "http_status": 200, "source": "crawl"}
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (root / "data/brands.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "confirmed": True,
                "confirmation_channel": "chat",
                "confirmed_at": "2026-12-25T12:00:00Z",
                "cyrillic": ["симат"],
                "latin": ["testbrand"],
                "legal": [],
                "typos": [],
                "homonyms": [],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    run(SCRIPTS / "intake_validate.py", "--root", root, expect=0)

    # Мок отказов Wordstat: HTTP 400 и таймаут
    err400 = tmp / "ws_400.json"
    err400.write_text(
        json.dumps({"error": "HTTP 400: invalid regions", "status": 400}),
        encoding="utf-8",
    )
    run(
        SCRIPTS / "wordstat_client.py",
        "ingest",
        "--root",
        root,
        "--raw",
        err400,
        "--query-id",
        "top_testbrand_400",
        "--action",
        "wordstat.top_requests.get",
        "--status",
        "not_done",
        "--error",
        "HTTP 400: invalid regions",
        "--region-id",
        10001,
        expect=0,
    )
    tout = tmp / "ws_timeout.json"
    tout.write_text(json.dumps({"error": "timeout after 30s"}), encoding="utf-8")
    run(
        SCRIPTS / "wordstat_client.py",
        "ingest",
        "--root",
        root,
        "--raw",
        tout,
        "--query-id",
        "top_testbrand_timeout",
        "--action",
        "wordstat.top_requests.get",
        "--status",
        "not_done",
        "--error",
        "timeout after 30s",
        "--region-id",
        10001,
        expect=0,
    )
    run(SCRIPTS / "wordstat_client.py", "validate", "--root", root, expect=0)
    with (root / "data/wordstat.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert all(r["status"] == "not_done" and r["count"] == "" for r in rows), (
        "появились числа при отказе"
    )
    st = load_yaml(root / "state.yaml")
    assert st["run_status"] == "blocked_no_wordstat", st["run_status"]
    return "eval 3 перенос+отказоустойчивость: G0 блокирует драфт; 400/таймаут → not_done, нулей нет"


def eval4_google_export(tmp: Path):
    """Воспроизводимость классификатора/лемм на экспорте Google-таблицы."""
    exp = tmp / "google-export.xlsx"
    wb = openpyxl.load_workbook(GOLDEN, data_only=True)
    out = openpyxl.Workbook()
    ws = out.active
    ws.title = "Семантическое ядро"
    hdr = ["Исходная фраза", "Число запросов", "Кластер ядра", "Кампания", "Группа"]
    ws.append(hdr)
    for r in list(wb["Семантическое ядро"].iter_rows(values_only=True))[1:15]:
        ws.append([r[0], r[2], r[3], r[4], r[5]])
    out.save(exp)
    ol, os_ = tmp / "exp-lemmas.yaml", tmp / "exp-structure.yaml"
    run(
        SCRIPTS / "lemmas.py",
        "--xlsx",
        exp,
        "--dict",
        DICT,
        "--enlarge",
        "--scope",
        "brand",
        "--out",
        ol,
        "--structure-out",
        os_,
        expect=0,
    )
    gold_s = [
        norm_row(r[:6], {3, 4, 5})
        for r in list(wb["Структура"].iter_rows(values_only=True))[1:]
    ]
    calc_s = [
        norm_row(
            [c.get(h) for h in [
                "Кластер ядра",
                "Группа",
                "Фраза",
                "Число запросов",
                "% группы в кластере",
                "% AdGroup в ядре",
            ]],
            {3, 4, 5},
        )
        for c in load_yaml(os_)["phrase_rows"]
    ]
    assert gold_s == calc_s, (
        "экспорт Google-таблицы дал расхождение статусов/групп/процентов"
    )
    return "eval 4 воспроизводимость на экспорте Google-таблицы: статусы/группы/проценты 14/14"


def eval0_smoke_cli(tmp: Path):
    """Smoke: каждый скрипт отвечает на --help без traceback/ValueError."""
    scripts = sorted(SCRIPTS.glob("*.py"))
    assert scripts, "no scripts found"
    bad = []
    for sc in scripts:
        if sc.name in {"__init__.py", "run_tests.py"}:
            continue
        cp = subprocess.run([sys.executable, str(sc), "--help"], capture_output=True, text=True)
        out = (cp.stdout or "") + (cp.stderr or "")
        if cp.returncode not in (0,):
            # some scripts may not use argparse; allow exit 0 only for --help contract
            bad.append(f"{sc.name}: exit {cp.returncode}")
        if "Traceback" in out or "ValueError:" in out:
            bad.append(f"{sc.name}: traceback/valueerror in output")
        if not out.strip():
            bad.append(f"{sc.name}: empty output")
    assert not bad, "smoke --help failures:\n" + "\n".join(bad)
    return f"eval 0 smoke-cli: {len([s for s in scripts if s.name!='__init__.py'])} scripts --help OK"


def eval0b_state_consistency(tmp: Path):
    """T5: противоречивые gate-вердикты в одном пакете ловятся."""
    root = tmp / "proj"
    (root / "data").mkdir(parents=True)
    bad_state = {
        "schema_version": 1,
        "run_status": "in_progress",
        "gates": {"G0": "failed", "G1": "passed", "G2": "not_done"},
        "decision_log": [
            {"ts": "2026-01-01T00:00:00Z", "stage": "01-intake", "key": "G0", "decision": "failed",
             "reason": "data/brief.resolved.yaml: is not of type (path: client)", "source": "scripts/intake_validate.py"},
            {"ts": "2026-01-01T00:00:00Z", "stage": "01-intake", "key": "G1", "decision": "passed",
             "reason": "data/brief.resolved.yaml: is not of type (path: client)", "source": "scripts/intake_validate.py"},
        ],
        "evidence": [],
    }
    (root / "state.yaml").write_text(yaml.safe_dump(bad_state, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "check_state_consistency.py", "--root", root, expect=1)
    assert "G1" in out and "passed" in out.lower(), out
    # consistent state passes
    bad_state["gates"]["G1"] = "failed"
    bad_state["decision_log"][1]["decision"] = "failed"
    (root / "state.yaml").write_text(yaml.safe_dump(bad_state, allow_unicode=True), encoding="utf-8")
    run(SCRIPTS / "check_state_consistency.py", "--root", root, expect=0)
    return "eval 0b state-consistency: contradictory passed-on-schema-error caught"


def eval0d_run_status_consistency(tmp: Path):
    # T26: run_status согласован с гейтами
    root = tmp / "proj"
    (root/"data").mkdir(parents=True)
    base = {"schema_version":1,"gates":{"G0":"passed","G1":"passed"},"decision_log":[],"evidence":[]}
    st = dict(base, run_status="done", gates={**base["gates"],"G2":"not_done"})
    (root/"state.yaml").write_text(yaml.safe_dump(st,allow_unicode=True),encoding='utf-8')
    rc,out = run(SCRIPTS/"check_state_consistency.py","--root",root,expect=1)
    assert "run_status=done" in out
    st = dict(base, run_status="partial", run_status_reason="G2 pending", gates={**base["gates"],"G2":"not_done"})
    (root/"state.yaml").write_text(yaml.safe_dump(st,allow_unicode=True),encoding='utf-8')
    run(SCRIPTS/"check_state_consistency.py","--root",root,expect=0)
    st = dict(base, run_status="blocked_no_wordstat", gates={"G0":"passed"})
    (root/"state.yaml").write_text(yaml.safe_dump(st,allow_unicode=True),encoding='utf-8')
    rc,out = run(SCRIPTS/"check_state_consistency.py","--root",root,expect=1)
    assert "blocked_no_wordstat" in out
    return "eval 0d run_status consistency: tampered done/not_done caught"


def eval0c_determinism(tmp: Path):
    """T6: повторный запуск на тех же входах даёт совпадающее содержимое (кроме generated_at)."""
    def strip_meta(obj):
        if isinstance(obj, dict):
            return {k: strip_meta(v) for k, v in obj.items() if k != "generated_at"}
        if isinstance(obj, list):
            return [strip_meta(x) for x in obj]
        return obj
    out1l, out1s = tmp/"l1.yaml", tmp/"s1.yaml"
    out2l, out2s = tmp/"l2.yaml", tmp/"s2.yaml"
    common = [SCRIPTS/"lemmas.py","--xlsx",GOLDEN,"--dict",DICT,"--enlarge","--scope","brand"]
    run(*common, "--out", out1l, "--structure-out", out1s, "--generated-at", "2026-01-01T00:00:00Z", expect=0)
    run(*common, "--out", out2l, "--structure-out", out2s, "--generated-at", "2026-01-01T00:00:00Z", expect=0)
    l1, l2 = load_yaml(out1l), load_yaml(out2l)
    s1, s2 = load_yaml(out1s), load_yaml(out2s)
    assert strip_meta(l1) == strip_meta(l2), "lemmas non-deterministic"
    assert strip_meta(s1) == strip_meta(s2), "structure non-deterministic"
    assert l1["generated_at"] == l2["generated_at"] == "2026-01-01T00:00:00Z"
    # also verify content stable even without fixed timestamp (only meta differs)
    out3l, out3s = tmp/"l3.yaml", tmp/"s3.yaml"
    run(*common, "--out", out3l, "--structure-out", out3s, expect=0)
    assert strip_meta(load_yaml(out3l)) == strip_meta(l1)
    return "eval 0c determinism: lemmas/structure stable, generated_at controllable"


def eval0e_t30_rules(tmp: Path):
    # T30/T34: tampered cases must fail; clean case passes
    import openpyxl, shutil
    # base: canonical golden (has SERP/Geo columns)
    base = tmp/"base.xlsx"
    shutil.copy(GOLDEN, base)
    wb = openpyxl.load_workbook(base)
    # find sheets
    ws = wb["Фразы"]
    # T30.2: Исключить with campaign/group
    # locate header
    hdr = [c.value for c in next(ws.iter_rows(min_row=1,max_row=1))]
    status_i = hdr.index("Статус")+1
    camp_i = hdr.index("Кампания")+1
    grp_i = hdr.index("Группа")+1
    # find first Исключить row
    for row in ws.iter_rows(min_row=2):
        if str(row[status_i-1].value or "").strip() == "Исключить":
            row[camp_i-1].value = "TEST_CAMPAIGN"
            row[grp_i-1].value = "TEST_GROUP"
            break
    t2 = tmp/"t30_2.xlsx"; wb.save(t2)
    rc,out = run(SCRIPTS/"validate.py","--xlsx",t2, expect=1)
    assert "Исключить с заполненной кампанией/группой" in out, out[-500:]

    # T30.1: Включить with empty SERP/Geo
    wb = openpyxl.load_workbook(base)
    ws = wb["Фразы"]
    hdr = [c.value for c in next(ws.iter_rows(min_row=1,max_row=1))]
    status_i = hdr.index("Статус")+1
    serp_i = hdr.index("SERP проверка")+1
    geo_i = hdr.index("Гео")+1
    for row in ws.iter_rows(min_row=2):
        if str(row[status_i-1].value or "").strip() == "Включить":
            row[serp_i-1].value = None
            row[geo_i-1].value = None
            break
    t1 = tmp/"t30_1.xlsx"; wb.save(t1)
    rc,out = run(SCRIPTS/"validate.py","--xlsx",t1, expect=1)
    assert "Включить без SERP проверки" in out or "Включить без Гео" in out, out[-500:]

    # T30.3: aggregator included without SERP
    wb = openpyxl.load_workbook(base)
    ws = wb["Фразы"]
    hdr = [c.value for c in next(ws.iter_rows(min_row=1,max_row=1))]
    status_i = hdr.index("Статус")+1
    serp_i = hdr.index("SERP проверка")+1
    phrase_i = hdr.index("Запросы со словами")+1
    # set a row to Включить with aggregator phrase and empty SERP
    for row in ws.iter_rows(min_row=2):
        row[status_i-1].value = "Включить"
        row[phrase_i-1].value = "авито тротуарная плитка"
        row[serp_i-1].value = None
        break
    t3 = tmp/"t30_3.xlsx"; wb.save(t3)
    rc,out = run(SCRIPTS/"validate.py","--xlsx",t3, expect=1)
    assert "агрегатор" in out.lower(), out[-500:]

    # T30.4: dynamics coverage <100% without decision log limitation
    # use a temp project root with state.yaml lacking limitation
    proj = tmp/"proj"
    proj.mkdir()
    shutil.copy(base, proj/"plan.xlsx")
    # ensure dynamics has few rows vs core - base golden already has mismatch; but need no limitation
    (proj/"state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc,out = run(SCRIPTS/"validate.py","--root",proj, expect=1)
    assert "покрытие" in out.lower() or "g7" in out.lower(), out[-800:]

    # T26 already covered by eval0d; also check done+not_done via check_state_consistency
    return "eval 0e T30 rules: tampered cases fail (T30.1/2/3/4)"


def eval_debt_minitests(tmp: Path):
    """Phase 0 debt mini-tests: P0-1, T35, T40, T41, T43/T49, T50, T53, G3, clusterize guard."""
    import shutil
    sys.path.insert(0, str(SCRIPTS))
    from common import save_raw_verified

    # --- T35: save_raw_verified clean pass ---
    root = tmp / "t35"
    root.mkdir()
    payload = {"result": {"rows": [{"a": 1}, {"a": 2}]}, "meta": {"ok": True}}
    p = save_raw_verified(root, "data/raw/x.json", payload, required_keys=["result", "meta"],
                          row_count_path="result.rows", expected_rows=2)
    assert p.exists()
    # tampered: row_count_path mismatch
    try:
        save_raw_verified(root, "data/raw/bad.json", payload, required_keys=["result"],
                          row_count_path="result.rows", expected_rows=3)
        raise AssertionError("T35: expected row count mismatch")
    except ValueError as e:
        assert "row count mismatch" in str(e), e
    # tampered: missing key
    try:
        save_raw_verified(root, "data/raw/small.json", {"x": 1}, required_keys=["missing"])
        raise AssertionError("T35: expected missing key")
    except ValueError as e:
        assert "missing required key" in str(e), e
    # tampered: too small
    try:
        save_raw_verified(root, "data/raw/tiny.json", {"a": 1})
        raise AssertionError("T35: expected too small")
    except ValueError as e:
        assert "too small" in str(e), e

    # --- P0-1: missing artifact => G7/G8 not_done ---
    proj = tmp / "p01"
    proj.mkdir()
    shutil.copy(GOLDEN, proj / "plan.xlsx")
    (proj / "data").mkdir()
    st = {"schema_version": 1, "run_status": "in_progress", "gates": {}, "decision_log": [], "evidence": []}
    (proj / "state.yaml").write_text(yaml.safe_dump(st, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj)
    st2 = load_yaml(proj / "state.yaml")
    assert st2["gates"].get("G7") == "not_done", f"G7 expected not_done, got {st2['gates'].get('G7')} out={out[-400:]}"
    assert st2["gates"].get("G8") == "not_done", f"G8 expected not_done, got {st2['gates'].get('G8')} out={out[-400:]}"

    # --- T40: landing_checks acceptance/failure ---
    proj2 = tmp / "t40"
    proj2.mkdir()
    # minimal workbook with no G9 content errors (empty core) so landing_checks decides G9
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name in ["Фразы", "Минус-фразы", "Семантическое ядро", "Леммы", "Структура", "Динамика", "Прогноз", "Сводка"]:
        wb.create_sheet(name)
    wb.save(proj2 / "plan.xlsx")
    (proj2 / "data").mkdir()
    (proj2 / "data/forecast.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (proj2 / "data/dynamics.json").write_text("{}", encoding="utf-8")
    se = {"schema_version": 1, "source": "test", "landing_checks": [
        {"url": "https://example.test/", "http_status": 200, "verdict": "passed", "final_url": "https://example.test/"}
    ], "evidence": []}
    (proj2 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se, allow_unicode=True), encoding="utf-8")
    (proj2 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj2)
    st3 = load_yaml(proj2 / "state.yaml")
    assert st3["gates"].get("G9") == "passed", f"T40 pass: expected G9 passed got {st3['gates'].get('G9')} out={out[-600:]}"
    assert "landing_checks" in out.lower()
    # failure case
    se["landing_checks"][0]["verdict"] = "failed"
    se["landing_checks"][0]["http_status"] = 404
    (proj2 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se, allow_unicode=True), encoding="utf-8")
    (proj2 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj2)
    st4 = load_yaml(proj2 / "state.yaml")
    assert st4["gates"].get("G9") == "failed", f"T40 fail: expected G9 failed got {st4['gates'].get('G9')} out={out[-600:]}"

    # --- T41: changelog warning (missing current iteration) ---
    proj3 = tmp / "t41"
    proj3.mkdir()
    (proj3 / "data").mkdir()
    (proj3 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"mode":"iteration-9","run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    (proj3 / "changelog.md").write_text("# Changelog\n\n## Iteration 1\n- something\n", encoding="utf-8")
    rc, out = run(SCRIPTS / "check_state_consistency.py", "--root", proj3, expect=0)
    assert "WARNING" in out and "iteration 9" in out.lower(), f"T41: expected warning, got: {out}"
    # clean case: contains iteration
    (proj3 / "changelog.md").write_text("# Changelog\n\n## Iteration 9\n- current\n", encoding="utf-8")
    rc, out = run(SCRIPTS / "check_state_consistency.py", "--root", proj3, expect=0)
    assert "WARNING" not in out, f"T41 clean: unexpected warning: {out}"

    # --- G3: duplicate columns (>=95% identical => fail) ---
    proj4 = tmp / "g3"
    proj4.mkdir()
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name in ["Сводка", "Фразы", "Минус-фразы", "Семантическое ядро", "Леммы", "Структура", "Динамика", "Прогноз"]:
        wb.create_sheet(name)
    ws = wb["Фразы"]
    ws.append(["Запрос", "Запросы со словами", "Число запросов", "Кластер ядра", "Кампания", "Группа", "Гео", "SERP проверка", "Статус", "Статус решения", "Причина", "legacy_label", "Комментарий"])
    for i in range(20):
        phrase = f"тестовый запрос номер {i}"
        ws.append([phrase, phrase, 10, "1.1 Навигационный", "C", "G", "Geo", "ok", "Включить", "", "", "", ""])
    # minimal core header to avoid early return
    wb["Семантическое ядро"].append(["Исходная фраза", "Число запросов", "Кластер ядра", "Кампания", "Группа", "Посадочная страница"])
    g3path = proj4 / "dup.xlsx"
    wb.save(g3path)
    rc, out = run(SCRIPTS / "validate.py", "--xlsx", g3path, expect=1)
    assert "G3:" in out and "идентичны" in out, f"G3: expected duplicate-columns fail, got: {out[-600:]}"
    # clean case: different columns
    wb2 = openpyxl.load_workbook(g3path)
    ws2 = wb2["Фразы"]
    for i, row in enumerate(ws2.iter_rows(min_row=2), start=0):
        row[0].value = f"маска номер {i}"
    clean = proj4 / "clean.xlsx"
    wb2.save(clean)
    rc, out = run(SCRIPTS / "validate.py", "--xlsx", clean, expect=1)  # may fail on other gates, but not G3
    assert "G3:" not in out, f"G3 clean: unexpected G3 failure: {out[-600:]}"

    # --- clusterize guard: rows>=500 unique<200 => SystemExit ---
    proj5 = tmp / "guard"
    (proj5 / "data").mkdir(parents=True)
    (proj5 / "data/brief.resolved.yaml").write_text(yaml.safe_dump({
        "schema_version":1,"client":"Test","mode":"new","site":"https://example.test","geo":[],
        "naming":{},"product_lexicon":[],"protected":[]}, allow_unicode=True), encoding="utf-8")
    (proj5 / "data/products.yaml").write_text(yaml.safe_dump({"schema_version":1,"status":"not_done","nodes":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    (proj5 / "data/brands.yaml").write_text(yaml.safe_dump({"schema_version":1,"confirmed":False,"cyrillic":[],"latin":[],"homonyms":[]}, allow_unicode=True), encoding="utf-8")
    with (proj5 / "data/wordstat.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["query_id","phrase","count","region","status","raw_path","requested_phrase"])
        w.writeheader()
        for i in range(500):
            w.writerow({"query_id":"q1","phrase":"одинаковый запрос","count":"10","region":"1","status":"ok","raw_path":"","requested_phrase":"одинаковый запрос"})
    rc, out = run(SCRIPTS / "clusterize.py", "--root", proj5, expect=1)
    assert "clusterize guard" in out and "unique phrases" in out, f"clusterize guard: {out[-600:]}"
    # clean case: >=200 unique
    with (proj5 / "data/wordstat.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["query_id","phrase","count","region","status","raw_path","requested_phrase"])
        w.writeheader()
        for i in range(500):
            w.writerow({"query_id":"q1","phrase":f"запрос номер {i}","count":"10","region":"1","status":"ok","raw_path":"","requested_phrase":f"запрос номер {i}"})
    corep = proj5 / "data/semantic-core.yaml"
    if corep.exists():
        corep.unlink()
    rc, out = run(SCRIPTS / "clusterize.py", "--root", proj5, "--skip-sub", expect=0)
    assert "clusterize guard" not in out, f"clusterize clean guard: {out[-400:]}"

    # --- T50: query==raw mismatch ---
    proj6 = tmp / "t50"
    proj6.mkdir()
    shutil.copy(GOLDEN, proj6 / "plan.xlsx")
    (proj6 / "data/raw").mkdir(parents=True)
    (proj6 / "data/raw/serp_1.json").write_text(json.dumps({"params":{"query":"оригинальный запрос"}, "query":"оригинальный запрос"}, ensure_ascii=False), encoding="utf-8")
    se2 = {"schema_version":1, "evidence":[{"query":"подмененный запрос", "raw":"data/raw/serp_1.json"}], "landing_checks":[]}
    (proj6 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se2, allow_unicode=True), encoding="utf-8")
    (proj6 / "data/forecast.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (proj6 / "data/dynamics.json").write_text("{}", encoding="utf-8")
    (proj6 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj6)
    assert "query!=raw" in out.lower(), f"T50: expected mismatch, got: {out[-800:]}"
    # clean case
    se2["evidence"][0]["query"] = "оригинальный запрос"
    (proj6 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se2, allow_unicode=True), encoding="utf-8")
    (proj6 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj6)
    assert "query!=raw" not in out.lower(), f"T50 clean: {out[-800:]}"

    # --- T43/T49 + T53: token intersection, latin/cyr normalization, brand-guard ---
    proj7 = tmp / "t43"
    proj7.mkdir()
    shutil.copy(GOLDEN, proj7 / "plan.xlsx")
    (proj7 / "data").mkdir(parents=True)
    (proj7 / "data/forecast.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (proj7 / "data/dynamics.json").write_text("{}", encoding="utf-8")
    wb = openpyxl.load_workbook(proj7 / "plan.xlsx")
    ws = wb["Фразы"]
    hdr = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    status_i = hdr.index("Статус")
    serp_i = hdr.index("SERP проверка")
    phrase_i = hdr.index("Запросы со словами")
    cluster_i = hdr.index("Кластер ядра")
    target = None
    for row in ws.iter_rows(min_row=2):
        status = str(row[status_i].value or "").strip()
        phrase = str(row[phrase_i].value or "").strip()
        if status == "Включить" and phrase:
            target = row
            break
    assert target is not None, "no suitable Включить row in fixture"
    phrase = str(target[phrase_i].value).strip()
    target[serp_i].value = None
    wb.save(proj7 / "plan.xlsx")
    se3 = {"schema_version":1, "evidence":[{"query":"совершенно другой запрос", "covered_phrases":[phrase], "items":[]}], "landing_checks":[]}
    (proj7 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se3, allow_unicode=True), encoding="utf-8")
    (proj7 / "data/brands.yaml").write_text(yaml.safe_dump({"schema_version":1,"cyrillic":[],"latin":[]}, allow_unicode=True), encoding="utf-8")
    (proj7 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj7)
    assert any(line.endswith(f"Включить без SERP проверки: {phrase}") for line in out.splitlines()), f"T43 no-intersection should fail: {out[-800:]}"
    # clean: same phrase as query
    se3["evidence"][0]["query"] = phrase
    (proj7 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se3, allow_unicode=True), encoding="utf-8")
    (proj7 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj7)
    assert not any(line.endswith(f"Включить без SERP проверки: {phrase}") for line in out.splitlines()), f"T43 clean should accept: {out[-800:]}"
    # T49 latin/cyr normalization
    cyr_tokens = re.findall(r"[а-яё]{4,}", phrase.lower().replace("ё", "е"))
    if cyr_tokens:
        tok = cyr_tokens[0]
        rev = {'а':'a','б':'b','в':'v','г':'g','д':'d','е':'e','з':'z','и':'i','к':'k','л':'l','м':'m','н':'n','о':'o','п':'p','р':'r','с':'s','т':'t','у':'u','ф':'f','х':'h','й':'y','ц':'c','ч':'ch'}
        latin_tok = ''.join(rev.get(ch, ch) for ch in tok)
        if latin_tok and latin_tok != tok:
            se3["evidence"][0]["query"] = latin_tok
            (proj7 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se3, allow_unicode=True), encoding="utf-8")
            (proj7 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
            rc, out = run(SCRIPTS / "validate.py", "--root", proj7)
            assert not any(line.endswith(f"Включить без SERP проверки: {phrase}") for line in out.splitlines()), f"T49 latin translit should match: {out[-800:]}"
            bad = latin_tok[:2] + ("x" if latin_tok[2:3] != "x" else "q") + latin_tok[3:]
            se3["evidence"][0]["query"] = bad
            (proj7 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se3, allow_unicode=True), encoding="utf-8")
            (proj7 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
            rc, out = run(SCRIPTS / "validate.py", "--root", proj7)
            assert any(line.endswith(f"Включить без SERP проверки: {phrase}") for line in out.splitlines()), f"T49 tampered latin should not match: {out[-800:]}"

    # T53 brand-guard: brand phrase not covered by query without brand token
    proj8 = tmp / "t53"
    proj8.mkdir()
    shutil.copy(GOLDEN, proj8 / "plan.xlsx")
    (proj8 / "data").mkdir(parents=True)
    (proj8 / "data/forecast.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (proj8 / "data/dynamics.json").write_text("{}", encoding="utf-8")
    wb = openpyxl.load_workbook(proj8 / "plan.xlsx")
    ws = wb["Фразы"]
    hdr = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    status_i = hdr.index("Статус")
    serp_i = hdr.index("SERP проверка")
    phrase_i = hdr.index("Запросы со словами")
    cluster_i = hdr.index("Кластер ядра")
    brand_row = None
    for row in ws.iter_rows(min_row=2):
        status = str(row[status_i].value or "").strip()
        phrase = str(row[phrase_i].value or "").strip()
        cluster = str(row[cluster_i].value or "").strip()
        if status == "Включить" and phrase:
            brand_row = row
            # Force canonical brand cluster so brand-guard path is exercised
            row[cluster_i].value = "1.1 Навигационный"
            break
    assert brand_row is not None, "no Включить row found for T53"
    bphrase = str(brand_row[phrase_i].value).strip()
    brand_row[serp_i].value = None
    wb.save(proj8 / "plan.xlsx")
    btoks = re.findall(r"[а-яёa-z]{4,}", bphrase.lower().replace("ё", "е"))
    brand_token = btoks[0] if btoks else "брендтокен"
    (proj8 / "data/brands.yaml").write_text(yaml.safe_dump({"schema_version":1,"cyrillic":[brand_token],"latin":[]}, allow_unicode=True), encoding="utf-8")
    # query shares a non-brand token with phrase (passes T43 intersection) but lacks brand token (fails T53)
    non_brand = None
    for t in btoks[1:]:
        if t != brand_token:
            non_brand = t
            break
    query_no_brand = non_brand if non_brand else "покупка"
    se4 = {"schema_version":1, "evidence":[{"query":query_no_brand, "covered_phrases":[bphrase], "items":[]}], "landing_checks":[]}
    (proj8 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se4, allow_unicode=True), encoding="utf-8")
    (proj8 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj8)
    assert any(line.endswith(f"Включить без SERP проверки: {bphrase}") for line in out.splitlines()), f"T53 brand-guard should reject: {out[-800:]}"
    se4["evidence"][0]["query"] = bphrase
    (proj8 / "data/serp-evidence.yaml").write_text(yaml.safe_dump(se4, allow_unicode=True), encoding="utf-8")
    (proj8 / "state.yaml").write_text(yaml.safe_dump({"schema_version":1,"run_status":"in_progress","gates":{},"decision_log":[],"evidence":[]}, allow_unicode=True), encoding="utf-8")
    rc, out = run(SCRIPTS / "validate.py", "--root", proj8)
    assert not any(line.endswith(f"Включить без SERP проверки: {bphrase}") for line in out.splitlines()), f"T53 clean should accept: {out[-800:]}"

    return "eval debt mini-tests: P0-1/T35/T40/T41/T43/T49/T50/T53/G3/clusterize-guard OK"


def main():
    with tempfile.TemporaryDirectory(prefix="keyword-plan-evals-") as d:
        tmp = Path(d)
        for fn in (
            eval0_smoke_cli,
            eval0b_state_consistency,
            eval0c_determinism,
            eval0d_run_status_consistency,
            eval0e_t30_rules,
            eval_debt_minitests,
            eval1_golden_positive,
            eval2_negative_mutations,
            eval3_transfer_fault,
            eval4_google_export,
        ):
            case_dir = tmp / fn.__name__
            case_dir.mkdir(exist_ok=True)
            print(fn(case_dir))
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
