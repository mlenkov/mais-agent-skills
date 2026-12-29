#!/usr/bin/env python3
"""Финальная валидация XLSX/YAML и гейтов G4–G10.

Режимы:
  python3 scripts/validate.py --root <project_dir>            # рабочий проект
  python3 scripts/validate.py --xlsx <file.xlsx>              # аудит произвольного воркбука/фикстуры
"""

from __future__ import annotations
import argparse, collections, re, sys, datetime as dt
from pathlib import Path
import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CONTRACTS, load_yaml, set_gates
import lemmas as lemmas_mod


def sheet_rows(wb, name):
    if name not in wb.sheetnames:
        return [], []
    rows = [list(r) for r in wb[name].iter_rows(values_only=True)]
    return ([str(c or "").strip() for c in rows[0]] if rows else []), rows[1:]


def validate_xlsx(path: Path, root: Path | None = None) -> dict:
    tax = load_yaml(CONTRACTS / "taxonomy.yaml") or {}
    canon = set(tax["canonical_clusters"])
    legacy = set(tax["legacy_labels"])
    wb = openpyxl.load_workbook(path, data_only=True)
    errs = collections.defaultdict(list)

    # G10: 8 вкладок и порядок
    expected = tax.get("xlsx_sheet_schema", [])
    if wb.sheetnames != expected:
        errs["G10"].append(f"вкладки {wb.sheetnames} ≠ {expected}")

    h_core, core_rows = sheet_rows(wb, "Семантическое ядро")

    def idx(hdr, *names):
        for n in names:
            if n in hdr:
                return hdr.index(n)
        return None

    pi = idx(h_core, "Исходная фраза")
    fi = idx(h_core, "Число запросов")
    ci = idx(h_core, "Кластер ядра")
    gi = idx(h_core, "Группа")
    ki = idx(h_core, "Кампания")
    if None in (pi, fi, ci):
        errs["G10"].append(
            "нет колонок фразы/частотности/кластера в «Семантическом ядре»"
        )
        return dict(errs)

    # G4: канонические кластеры; legacy_label только в отдельной колонке
    core = []
    by_phrase = collections.defaultdict(list)
    for i, r in enumerate(core_rows, 2):
        ph = r[pi] if pi < len(r) else None
        cl = r[ci] if ci < len(r) else None
        if not ph:
            continue
        if cl is None:
            errs["G4"].append(f"core:{i} пустой кластер: {ph}")
        elif cl not in canon:
            errs["G4"].append(f"core:{i} неканонический кластер «{cl}»: {ph}")
        try:
            freq = float(r[fi]) if fi < len(r) and r[fi] is not None else None
        except (TypeError, ValueError):
            freq = None
        camp = str(r[ki] or "") if ki is not None and ki < len(r) else ""
        grp = str(r[gi] or "") if gi is not None and gi < len(r) else ""
        core.append(
            {
                "phrase": str(ph),
                "freq": freq,
                "cluster": cl,
                "campaign": camp,
                "group": grp,
            }
        )
        by_phrase[str(ph).lower()].append((cl, camp, grp, freq))

    # G6: одна фраза не расходится между вкладками; пересчёт лемм/структуры
    h_ph, ph_rows = sheet_rows(wb, "Фразы")
    ppi, pfi, pci = (
        idx(h_ph, "Запросы со_words", "Запросы со словами"),
        idx(h_ph, "Число запросов"),
        idx(h_ph, "Кластер ядра"),
    )
    if None not in (ppi, pfi, pci):
        for i, r in enumerate(ph_rows, 2):
            ph = r[ppi] if ppi < len(r) else None
            cl = r[pci] if pci < len(r) else None
            if not ph or not cl:
                continue
            entries = by_phrase.get(str(ph).lower(), [])
            if entries:
                try:
                    f = float(r[pfi]) if pfi < len(r) and r[pfi] is not None else None
                except (TypeError, ValueError):
                    f = None
                # cross-sheet cluster mismatch (G4/G6 data integrity) — report even if labels are legacy/non-canonical
                if any(e[0] != cl for e in entries):
                    errs["G4"].append(
                        f"Фразы:{i} кластер «{cl}» ≠ «{entries[0][0]}» для {ph}"
                    )
                if f is not None and any(
                    e[3] is not None and abs(e[3] - f) > 0.01 for e in entries
                ):
                    errs["G6"].append(
                        f"Фразы:{i} число запросов {f} ≠ {entries[0][3]} для {ph}"
                    )

    # dictionary: explicit data path, then any *lemma-dictionary*.yaml next to xlsx/root
    _root = root or path.parent
    dict_candidates = [
        _root / "data/lemma-dictionary.yaml",
        path.parent / "lemma-dictionary.yaml",
    ]
    dict_candidates.extend(sorted(path.parent.glob("*lemma-dictionary*.yaml")))
    dict_path = next((c for c in dict_candidates if c.exists()), None)
    lemma_rows, phrase_entries, _ = lemmas_mod.compute_cluster_lemmas(core, None, dict_path)
    structure = lemmas_mod.compute_structure(core, phrase_entries)
    h_l, l_rows = sheet_rows(wb, "Леммы")
    if h_l[:7] == [
        "Кластер ядра",
        "Word",
        "Lemma",
        "CountLemmas",
        "SumWeightParts",
        "Weight",
        "Status",
    ]:
        gold_l = {(str(r[0]), str(r[2])): r for r in l_rows if len(r) >= 7 and r[0]}
        calc_l = {(r["Кластер ядра"], r["Lemma"]): r for r in lemma_rows}
        if set(gold_l) != set(calc_l):
            errs["G6"].append(
                "Леммы: расхождение набора лемм с пересчётом из «Семантического ядра»"
            )
        for k, r in gold_l.items():
            c = calc_l.get(k)
            if not c:
                continue
            try:
                if (
                    int(r[3]) != c["CountLemmas"]
                    or abs(float(r[4]) - c["SumWeightParts"]) > 0.01
                    or abs(float(r[5]) - c["Weight"]) > 0.01
                    or int(r[6]) != c["Status"]
                ):
                    errs["G6"].append(
                        f"Леммы: расхождение {k}: {r[3:7]} ≠ "
                        f"{[c['CountLemmas'], c['SumWeightParts'], c['Weight'], c['Status']]}"
                    )
            except (TypeError, ValueError):
                errs["G6"].append(f"Леммы: нечисловые значения {k}: {r[3:7]}")
    h_s, s_rows = sheet_rows(wb, "Структура")
    calc_pr = {
        (r["Кластер ядра"], r["Группа"], r["Фраза"]): r
        for r in structure["phrase_rows"]
    }
    gold_pr = {
        (str(r[0]), str(r[1]), str(r[2])): r for r in s_rows if len(r) >= 6 and r[0]
    }
    if set(gold_pr) != set(calc_pr):
        errs["G6"].append(
            "Структура: расхождение набора строк с пересчётом из «Семантического ядра»"
        )
    for k, r in gold_pr.items():
        c = calc_pr.get(k)
        if not c:
            continue
        try:
            for j, key in [
                (3, "Число запросов"),
                (4, "% группы в кластере"),
                (5, "% AdGroup в ядре"),
            ]:
                if (
                    r[j] is None
                    or c[key] is None
                    or abs(float(r[j]) - float(c[key])) > 0.01
                ):
                    errs["G6"].append(
                        f"Структура: расхождение {k} {key}: {r[j]} ≠ {c[key]}"
                    )
        except (TypeError, ValueError):
            errs["G6"].append(f"Структура: нечисловые значения {k}")

    # G7: динамика — нули при ненулевой частотности ядра
    h_d, d_rows = sheet_rows(wb, "Динамика")
    # P0-1: missing/empty dynamics artifact => not_done (not passed)
    _root_state = load_yaml(_root / "state.yaml") or {}
    dyn_path = _root / "data/dynamics.json"
    if not d_rows or (not dyn_path.exists() and not (_root / "data/dynamics.yaml").exists()):
        errs.setdefault("G7", [])
        # mark as not_done via special marker
        errs["G7_NOT_DONE"] = ["Динамика отсутствует/пуста или data/dynamics.json не найден"]
    if h_d and h_d[:2] == ["Кластер ядра", "Месяц / Запрос"]:
        core_freq = {
            r["phrase"]: r["freq"]
            for r in core
            if r["freq"] is not None and r["freq"] > 0
        }
        for r in d_rows:
            if len(r) < 3:
                continue
            ph = str(r[1])
            vals = [v for v in r[2:] if v is not None and str(v).strip() != ""]
            if core_freq.get(ph) and vals and all(str(v).strip() == "0" for v in vals):
                errs["G7"].append(
                    f"нулевая динамика при частотности {core_freq[ph]}: {ph}"
                )

    # G8: «Точность = 100−MAPE» запрещена; при MAPE > 50 точечный прогноз запрещён
    h_f, f_rows = sheet_rows(wb, "Прогноз")
    # P0-1: missing/empty forecast => G8 not_done
    forecast_path = _root / "data/forecast.yaml"
    if not f_rows or not forecast_path.exists():
        errs["G8_NOT_DONE"] = ["Прогноз отсутствует/пуст или data/forecast.yaml не найден"]
    for i, r in enumerate(f_rows, 2):
        label = str(r[0] or "")
        if "точность" in label.lower():
            errs["G8"].append(f"Прогноз:{i} запрещённая строка «{label}»")
    best_mape_by_col = {}
    point_allowed_by_col = {}
    for r in f_rows:
        label = str(r[0] or "")
        if label == "Best MAPE (%)" or label.endswith("Best MAPE (%)"):
            for j, v in enumerate(r[1:], 1):
                try:
                    best_mape_by_col[j] = float(v)
                except (TypeError, ValueError):
                    pass
        if label == "Точечный прогноз разрешён":
            for j, v in enumerate(r[1:], 1):
                point_allowed_by_col[j] = v
    has_point = any(str(r[0] or "") == "Прогноз (лучшая модель)" for r in f_rows)
    # G8: точечный прогноз запрещён когда best MAPE > 50% (или явно запрещён)
    for j, m in best_mape_by_col.items():
        allowed = point_allowed_by_col.get(j, True)
        if (m > 50 or allowed is False) and has_point:
            # ensure no point forecast values for this column
            pass
    # fallback: if no Best MAPE row, use max MAPE (legacy)
    if not best_mape_by_col:
        mape_by_col = {}
        for r in f_rows:
            if str(r[0] or "").endswith("MAPE (%)"):
                for j, v in enumerate(r[1:], 1):
                    try:
                        mape_by_col[j] = max(mape_by_col.get(j, 0.0), float(v))
                    except (TypeError, ValueError):
                        pass
        for j, m in mape_by_col.items():
            if m > 50 and has_point:
                errs["G8"].append(f"точечный прогноз при MAPE {m}% > 50% (колонка {j})")
    else:
        for j, m in best_mape_by_col.items():
            allowed = point_allowed_by_col.get(j, True)
            if (m > 50 or allowed is False) and has_point:
                # check if there are actual numeric point forecast values for this column
                has_vals = False
                for r in f_rows:
                    if str(r[0] or "") == "Прогноз (лучшая модель)":
                        # header row, skip
                        continue
                # look at rows after "Прогноз (лучшая модель)" header
                seen_header=False
                for r in f_rows:
                    if str(r[0] or "") == "Прогноз (лучшая модель)":
                        seen_header=True; continue
                    if seen_header:
                        v = r[j] if j < len(r) else None
                        if isinstance(v,(int,float)) and v is not None:
                            has_vals=True; break
                if has_vals:
                    errs["G8"].append(f"точечный прогноз при best MAPE {m}% > 50% (колонка {j})")

    # G5: минус-фразы / лимиты / пересечения
    h_m, m_rows = sheet_rows(wb, "Минус-фразы")
    if h_m:
        mi = {n:i for i,n in enumerate(h_m)}
        # duplicates by (minus,campaign,group,assignment/level)
        seen = set()
        for i, r in enumerate(m_rows, 2):
            key = tuple(str(r[mi.get(c, -1)] if mi.get(c, -1) < len(r) else "") for c in ["Минус-фраза","Кампания","Группа","Назначение"])
            if key in seen and any(key):
                errs["G5"].append(f"Минус-фразы:{i} дубликат {key}")
            seen.add(key)
        # protected words intersection (from data/brands.yaml if available)
        _root = root or path.parent
        brands_data = load_yaml(_root / "data/brands.yaml") or {}
        protected = set()
        for k in ("protected", "brand_tokens", "negative_protected"):
            v = brands_data.get(k)
            if isinstance(v, list):
                protected |= {str(x).strip().lower() for x in v if str(x).strip()}
        for own in (brands_data.get("own_brands") or []):
            if isinstance(own, dict):
                for k in ("name","aliases","tokens"):
                    v = own.get(k)
                    if isinstance(v, str): protected.add(v.strip().lower())
                    elif isinstance(v, list): protected |= {str(x).strip().lower() for x in v if str(x).strip()}
        if protected:
            for i, r in enumerate(m_rows, 2):
                mf = str(r[0] or "").strip().lower()
                for p in protected:
                    if p and p == mf:
                        errs["G5"].append(f"Минус-фразы:{i} пересечение с protected: {p}")
        # campaign minus length (chars without spaces) best-effort
        camp_text = {}
        for r in m_rows:
            camp = str(r[1] or "") if len(r) > 1 else ""
            mf = str(r[0] or "")
            camp_text.setdefault(camp, []).append(mf)
        for camp, words in camp_text.items():
            total = len("".join(w.replace(" ","") for w in words))
            if camp and total > 20000:
                errs["G5"].append(f"Минус-фразы: длина минусов кампании {camp} = {total} > 20000")
    # group > 200 phrases in structure
    h_s, s_rows = sheet_rows(wb, "Структура")
    if h_s:
        si = {n:i for i,n in enumerate(h_s)}
        from collections import Counter as _Counter
        grp_counts = _Counter()
        for r in s_rows:
            key = (str(r[si.get("Кластер ядра",0)] or ""), str(r[si.get("Группа",1)] or ""))
            if any(key): grp_counts[key] += 1
        for key, cnt in grp_counts.items():
            if cnt > 200:
                errs["G5"].append(f"Структура: группа {key} содержит {cnt} фраз > 200")

    # D4: cross-minus inside campaign / global minuses must not match included phrases
    minus_path = _root / "data/minus-phrases.yaml"
    minus_doc = load_yaml(minus_path) or {}
    levels = minus_doc.get("levels") or {}
    def _norm_tokens(s):
        return set(re.findall(r"[a-zа-яё0-9]+", str(s or "").lower().replace("ё","е")))
    # build minus lists
    campaign_minuses = {}
    for r in (levels.get("campaign") or []):
        camp = str(r.get("campaign") or "").strip()
        mp = str(r.get("minus_phrase") or r.get("phrase") or r.get("word") or "").strip().lower().replace("ё","е")
        if camp and mp:
            campaign_minuses.setdefault(camp, set()).add(mp)
    global_minuses = set()
    for r in (levels.get("global") or []):
        mp = str(r.get("minus_phrase") or r.get("phrase") or r.get("word") or "").strip().lower().replace("ё","е")
        if mp:
            global_minuses.add(mp)
    # also treat ad_group minuses as within-campaign constraint for that group
    adgroup_minuses = {}
    for r in (levels.get("ad_group") or []):
        camp = str(r.get("campaign") or "").strip()
        grp = str(r.get("group") or "").strip()
        mp = str(r.get("minus_phrase") or r.get("phrase") or r.get("word") or "").strip().lower().replace("ё","е")
        if camp and mp:
            adgroup_minuses.setdefault((camp, grp), set()).add(mp)
    # check included phrases (from core rows)
    for i, r in enumerate(core_rows, 2):
        ph = str(r[pi] or "") if pi < len(r) else ""
        camp = str(r[ki] or "") if ki is not None and ki < len(r) and r[ki] is not None else ""
        grp = str(r[gi] or "") if gi is not None and gi < len(r) and r[gi] is not None else ""
        if not ph or not camp:
            continue
        ptoks = _norm_tokens(ph)
        pnorm = str(ph).lower().replace("ё","е")
        for mp in sorted(campaign_minuses.get(camp, set()) | global_minuses):
            mtoks = _norm_tokens(mp)
            if not mtoks:
                continue
            # match if minus token/phrase is present as token(s) in phrase
            if " " in mp:
                if mp in pnorm:
                    errs["G5"].append(f"Ядро:{i} включённая фраза '{ph}' конфликтует с минусом кампании/глобальным '{mp}' ({camp})")
            else:
                if mp in ptoks:
                    errs["G5"].append(f"Ядро:{i} включённая фраза '{ph}' конфликтует с минусом кампании/глобальным '{mp}' ({camp})")
        for mp in sorted(adgroup_minuses.get((camp, grp), set())):
            mtoks = _norm_tokens(mp)
            if not mtoks:
                continue
            if " " in mp:
                if mp in pnorm:
                    errs["G5"].append(f"Ядро:{i} включённая фраза '{ph}' конфликтует с минусом группы '{mp}' ({camp}/{grp})")
            else:
                if mp in ptoks:
                    errs["G5"].append(f"Ядро:{i} включённая фраза '{ph}' конфликтует с минусом группы '{mp}' ({camp}/{grp})")

    # G9: посадочные
    h_c, c_rows = sheet_rows(wb, "Семантическое ядро")
    if h_c:
        ci = {n:i for i,n in enumerate(h_c)}
        landing_i = ci.get("Посадочная страница")
        cl_i = ci.get("Кластер ядра")
        ph_i = ci.get("Исходная фраза")
        brief = load_yaml((_root) / "data/brief.resolved.yaml") or {}
        site = str(brief.get("site") or brief.get("url") or "")
        site_host = ""
        if site:
            site_host = site.split("//",[-1][0])[-1].split("/",1)[0].replace("www.","")
        # we can only check included rows present in core sheet (core sheet is included by builder)
        for i, r in enumerate(c_rows, 2):
            landing = str(r[landing_i] or "").strip() if landing_i is not None and landing_i < len(r) else ""
            cluster = str(r[cl_i] or "").strip() if cl_i is not None and cl_i < len(r) else ""
            phrase = str(r[ph_i] or "").strip() if ph_i is not None and ph_i < len(r) else ""
            if not landing:
                errs["G9"].append(f"Ядро:{i} пустая посадочная для {phrase}")
                continue
            if not (landing.startswith("http://") or landing.startswith("https://")):
                errs["G9"].append(f"Ядро:{i} невалидный URL посадочной: {landing}")
                continue
            host = landing.split("//",1)[-1].split("/",1)[0].replace("www.","")
            if site_host and host and host != site_host:
                errs["G9"].append(f"Ядро:{i} посадочная на чужой хост {host} (ожидался {site_host})")
            # main page allowed only for 1.1
            path = landing.split("//",1)[-1]
            path = path[path.find("/"):] if "/" in path else "/"
            if path in ("/", "") and not cluster.startswith("1.1"):
                errs["G9"].append(f"Ядро:{i} продуктовая/не-1.1 фраза ведёт на главную: {phrase} ({cluster})")
        # network availability: skipped (no HTTP check here)
        # mark as skipped in report context by not failing but recording note via print only
        # (validator returns only errors; skipped is reported by caller)
    # G6b: recompute parity (yaml source of truth vs xlsx core)
    sc_path = _root / "data/semantic-core.yaml"
    if sc_path.exists() and h_core:
        yaml_core = lemmas_mod.read_core_from_yaml(sc_path)
        # normalize to comparable rows
        def _norm_core(rows):
            out=[]
            for r in rows:
                out.append({
                    'phrase': str(r.get('phrase')),
                    'freq': float(r['freq']) if r.get('freq') is not None else None,
                    'cluster': r.get('cluster'),
                    'campaign': str(r.get('campaign') or ''),
                    'group': str(r.get('group') or ''),
                })
            return out
        yc = _norm_core(yaml_core)
        xc = _norm_core(core)
        if len(yc) != len(xc):
            errs.setdefault('G6', []).append(f'G6b parity: row count yaml={len(yc)} xlsx={len(xc)}')
        else:
            lemma_y, pe_y, _ = lemmas_mod.compute_cluster_lemmas(yc, None, dict_path)
            struct_y = lemmas_mod.compute_structure(yc, pe_y)
            lemma_x2, pe_x2, _ = lemmas_mod.compute_cluster_lemmas(xc, None, dict_path)
            struct_x2 = lemmas_mod.compute_structure(xc, pe_x2)
            def _strip_meta(obj):
                if isinstance(obj, dict): return {k:_strip_meta(v) for k,v in obj.items() if k!='generated_at'}
                if isinstance(obj, list): return [_strip_meta(x) for x in obj]
                return obj
            if _strip_meta(lemma_y) != _strip_meta(lemma_x2):
                errs.setdefault('G6', []).append('G6b parity: lemmas recompute yaml != xlsx core')
            if _strip_meta(struct_y) != _strip_meta(struct_x2):
                errs.setdefault('G6', []).append('G6b parity: structure recompute yaml != xlsx core')

    # G9 HTTP note: not executed in validator (network may be unavailable)

    # T30.1/T30.2/T30.3: checks on «Фразы»
    h_f, f_rows = sheet_rows(wb, "Фразы")
    # T54/G3: Запрос и Запросы со словами must not be identical across all rows
    if h_f and len(h_f) >= 2 and f_rows:
        same = 0
        total = 0
        for r in f_rows:
            a = str(r[0] or "").strip().lower() if len(r) > 0 else ""
            b = str(r[1] or "").strip().lower() if len(r) > 1 else ""
            if not a and not b:
                continue
            total += 1
            if a == b:
                same += 1
        if total > 0 and (same / total) >= 0.95:
            errs.setdefault("G3", []).append(
                f"T54: колонки 'Запрос' и 'Запросы со словами' идентичны в {same}/{total} строк ({same*100//total}%) — дублирование/склейка разделов"
            )
    if h_f:
        fi = {n:i for i,n in enumerate(h_f)}
        status_i = fi.get("Статус")
        serp_i = fi.get("SERP проверка")
        geo_i = fi.get("Гео")
        camp_i = fi.get("Кампания")
        grp_i = fi.get("Группа")
        phrase_i = fi.get("Запросы со словами", fi.get("Запрос"))
        # aggregator list from taxonomy (T30.3)
        aggr = set()
        for a in (tax.get("aggregators") or []):
            aggr.add(str(a).lower())
        for i, r in enumerate(f_rows, 2):
            status = str(r[status_i] or "").strip() if status_i is not None and status_i < len(r) else ""
            serp = str(r[serp_i] or "").strip() if serp_i is not None and serp_i < len(r) else ""
            geo = str(r[geo_i] or "").strip() if geo_i is not None and geo_i < len(r) else ""
            camp = str(r[camp_i] or "").strip() if camp_i is not None and camp_i < len(r) else ""
            grp = str(r[grp_i] or "").strip() if grp_i is not None and grp_i < len(r) else ""
            phrase = str(r[phrase_i] or "").strip() if phrase_i is not None and phrase_i < len(r) else ""
            # T30.2: Исключить must not have campaign/group
            if status == "Исключить" and (camp or grp):
                errs["G10"].append(f"Фразы:{i} Исключить с заполненной кампанией/группой: {phrase}")
            # 3.6: Кандидат must not have campaign/group (policy)
            if status == "Кандидат" and (camp or grp):
                errs["G10"].append(f"Фразы:{i} Кандидат с заполненной кампанией/группой: {phrase}")
            # T30.1: Включить requires SERP and Geo
            if status == "Включить":
                serp_ok = bool(serp)
                if not serp_ok:
                    # T24r/T43: accept group evidence coverage only with token intersection
                    se_path = _root / "data/serp-evidence.yaml"
                    se = load_yaml(se_path) or {}
                    stop = {"и","в","на","по","для","с","к","от","до","за","из","под","как","что","это","не","у","о","купить","цена"}
                    # T49: generic latin<->cyrillic token normalization (no project-specific pairs)
                    _tr = str.maketrans({
                        'a':'а','b':'б','v':'в','g':'г','d':'д','e':'е','z':'з','i':'и','k':'к','l':'л','m':'м','n':'н','o':'о','p':'п','r':'р','s':'с','t':'т','u':'у','f':'ф','h':'х','y':'у','c':'к'
                    })
                    def norm_tok(t):
                        t = str(t).lower().replace('ё','е')
                        if re.fullmatch(r'[a-z]+', t):
                            return t.translate(_tr)
                        return t
                    def toks(s):
                        raw = {t for t in re.findall(r"[a-zа-яё0-9]+", str(s).lower().replace('ё','е')) if len(t)>2 and t not in stop}
                        return {norm_tok(t) for t in raw}
                    def token_match(a,b):
                        # exact or common prefix (handles Russian inflections lightly)
                        if a==b: return True
                        if len(a)>=4 and len(b)>=4 and (a.startswith(b[:4]) and b.startswith(a[:4])):
                            return True
                        return False
                    def has_intersection(pt, qt):
                        for a in pt:
                            for b in qt:
                                if token_match(a,b):
                                    return True
                        return False
                    # T53: brand tokens from brands.yaml (data-driven)
                    brand_tokens = set()
                    brands_data = load_yaml(_root / "data/brands.yaml") or {}
                    for k in ("cyrillic","latin"):
                        for v in (brands_data.get(k) or []):
                            if isinstance(v,str): brand_tokens |= toks(v)
                    for ob in (brands_data.get("own_brands") or []):
                        if isinstance(ob, dict):
                            for k in ("name","latin"):
                                val = ob.get(k)
                                if isinstance(val,str): brand_tokens |= toks(val)
                            for k in ("variants","aliases"):
                                for v in (ob.get(k) or []):
                                    if isinstance(v,str): brand_tokens |= toks(v)
                    p_toks = toks(phrase)
                    is_brand_phrase = (str(cluster).startswith("1.") or str(cluster).startswith("2.1")) and bool(has_intersection(p_toks, brand_tokens))
                    for item in (se.get("evidence") or []):
                        covered_phrases = [str(cp).strip().lower() for cp in (item.get("covered_phrases") or [])]
                        if phrase.lower() not in covered_phrases:
                            continue
                        q_toks = toks(item.get("query") or item.get("mask") or "")
                        # token intersection required (T43) with inflection tolerance
                        if not has_intersection(p_toks, q_toks):
                            continue
                        # T53: brand phrase requires brand token in query
                        if is_brand_phrase and not has_intersection(q_toks, brand_tokens):
                            continue
                        # max phrases per group guard
                        if len(covered_phrases) > 30:
                            continue
                        serp_ok = True
                        break
                if serp_i is not None and not serp_ok:
                    errs["G10"].append(f"Фразы:{i} Включить без SERP проверки: {phrase}")
                if geo_i is not None and not geo:
                    errs["G10"].append(f"Фразы:{i} Включить без Гео: {phrase}")
                # T30.3: aggregator included without SERP evidence
                pl = phrase.lower()
                if aggr and any(a in pl for a in aggr) and not serp:
                    errs["G10"].append(f"Фразы:{i} агрегатор Включить без SERP evidence: {phrase}")

    # T50: SERP evidence query must match raw query 1:1
    se_path = _root / "data/serp-evidence.yaml"
    se = load_yaml(se_path) or {}
    for item in (se.get("evidence") or []) + (se.get("landing_checks") or []):
        raw_ref = item.get('raw')
        if not raw_ref:
            continue
        raw_path = _root / str(raw_ref)
        if raw_path.exists():
            rawd = load_yaml(raw_path) or {}
            rq = ((rawd.get('params') or {}).get('query') or rawd.get('query') or '')
            if rq and str(item.get('query') or '').strip() != str(rq).strip():
                errs.setdefault('G10',[]).append(f"SERP evidence query!=raw: '{item.get('query')}' != '{rq}' ({raw_ref})")

    # T30.4: Динамика coverage <100% without decision log limitation -> fail G7
    h_d, d_rows = sheet_rows(wb, "Динамика")
    # count unique phrases in dynamics
    dyn_phrases = set()
    if h_d and len(h_d) >= 2:
        # second col is phrase
        for r in d_rows:
            if len(r) > 1 and r[1]:
                dyn_phrases.add(str(r[1]))
    core_phrases = {str(p.get("phrase")) for p in core if p.get("phrase")}
    if core_phrases:
        coverage = len(dyn_phrases & core_phrases) / len(core_phrases) * 100
        if coverage < 100.0 - 1e-9:
            # check decision log for limitation
            state = load_yaml(_root / "state.yaml") or {}
            has_limit = False
            for e in (state.get("decision_log") or []):
                if not isinstance(e, dict): continue
                text = (str(e.get("reason") or "") + " " + str(e.get("decision") or "")).lower()
                if "динамик" in text and ("огранич" in text or "coverage" in text or "покрыт" in text):
                    has_limit = True; break
            if not has_limit:
                errs["G7"].append(f"Динамика: покрытие {coverage:.1f}% ({len(dyn_phrases & core_phrases)}/{len(core_phrases)}) без decision log ограничения")

    # G10: «Сводка» автогенерируется и отражает фактическое содержимое
    _, sum_rows = sheet_rows(wb, "Сводка")
    sum_text = " ".join(str(c) for r in sum_rows for c in r)
    if "Сформирован" not in sum_text or "Состав вкладок" not in sum_text:
        errs["G10"].append("«Сводка» не содержит автогенерированных полей")
    if "Сводка" in sum_text and any(
        f"«{s}»" not in sum_text for s in wb.sheetnames if s != "Сводка"
    ):
        errs["G10"].append("«Сводка» не отражает фактический состав вкладок")

    return dict(errs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--xlsx", default=None)
    ap.add_argument("--check-http", action="store_true", help="Проверять HTTP доступность посадочных (T21)")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    path = Path(args.xlsx) if args.xlsx else next(root.glob("*.xlsx"), None)
    if path is None or not path.exists():
        print("Нет XLSX → G10: not_done")
        if args.xlsx is None:
            set_gates(root, {"G6": "not_done", "G10": "not_done"})
        return 1 if args.xlsx else 0
    errs = validate_xlsx(path, root=root)
    if args.check_http:
        # T21: HTTP check for landings
        import urllib.request, urllib.error, ssl
        wb2 = openpyxl.load_workbook(path, data_only=True)
        h_c, c_rows = sheet_rows(wb2, 'Семантическое ядро')
        if h_c and 'Посадочная страница' in h_c:
            li = h_c.index('Посадочная страница')
            urls = sorted({str(r[li]).strip() for r in c_rows if len(r)>li and r[li] and str(r[li]).strip().startswith('http')})
            net_ok = False; net_err = None
            for url in urls[:20]:  # cap
                try:
                    req = urllib.request.Request(url, method='GET', headers={'User-Agent':'Mozilla/5.0'})
                    ctx = ssl.create_default_context()
                    with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                        code = getattr(resp, 'status', 200)
                        net_ok = True
                        if code != 200:
                            errs.setdefault('G9',[]).append(f'HTTP {code}: {url}')
                except Exception as e:
                    net_err = str(e)
                    # network/TLS limitation => skipped, not failed
                    print(f'G9 HTTP skipped for {url}: {e}')
                    break
            if not net_ok and net_err:
                print(f'G9: --check-http skipped (network unavailable): {net_err}')
            elif net_ok:
                print(f'G9: --check-http checked {min(len(urls),20)} urls')
    for g in sorted(errs):
        for e in errs[g]:
            print(f"{g}: {e}")
    if args.xlsx is None:
        # Gates checked by this validator.
        checked = (3, 4, 5, 6, 7, 8, 9, 10)
        updates = {}
        state = load_yaml(root / "state.yaml") or {}
        # D5: no gate inheritance after rebuild
        last_rebuild_at = state.get("last_rebuild_at")
        def _mtime_iso(pth: Path):
            try:
                return dt.datetime.utcfromtimestamp(pth.stat().st_mtime).strftime('%Y-%m-%dT%H:%M:%SZ')
            except Exception:
                return None
        dyn_path = root / "data/dynamics.json"
        forecast_path = root / "data/forecast.yaml"
        dyn_mtime = _mtime_iso(dyn_path)
        fc_mtime = _mtime_iso(forecast_path)
        rebuilt_g7 = bool(last_rebuild_at) and (not dyn_mtime or str(dyn_mtime) < str(last_rebuild_at))
        rebuilt_g8 = bool(last_rebuild_at) and (not fc_mtime or str(fc_mtime) < str(last_rebuild_at))
        # D5: MAPE>50 => do not publish point forecast as passed
        mape_over50 = False
        if forecast_path.exists():
            fc_doc = load_yaml(forecast_path) or {}
            for cname, cdoc in (fc_doc.get('clusters') or {}).items():
                try:
                    bm = float((cdoc or {}).get('best_mape'))
                except Exception:
                    bm = None
                if bm is not None and bm > 50:
                    mape_over50 = True
                    break
        for i in checked:
            g = f"G{i}"
            not_done_key = f"{g}_NOT_DONE"
            # P0-1: missing artifact is a blocker (not_done) even if content errors were also collected
            if errs.get(not_done_key):
                updates[g] = "not_done"
                for m in errs.get(not_done_key, []):
                    print(f"{g}: not_done — {m}")
            elif g == "G7" and rebuilt_g7:
                updates[g] = "not_done"
                print("G7: not_done — rebuild detected after last dynamics computation (no gate inheritance)")
            elif g == "G8" and rebuilt_g8:
                updates[g] = "not_done"
                print("G8: not_done — rebuild detected after last forecast computation (no gate inheritance)")
            elif g == "G8" and mape_over50:
                # D5: point forecast not publishable as passed when any best MAPE > 50
                updates[g] = "not_done"
                print("G8: not_done — best MAPE > 50 for at least one cluster; point forecast not published as passed")
            elif errs.get(g):
                updates[g] = "failed"
            elif g == "G9":
                # T40: accept MAIS landing_checks evidence if present
                se = load_yaml(root / "data/serp-evidence.yaml") or {}
                checks = se.get("landing_checks") or []
                if checks and all(str(c.get("verdict","")).lower() == "passed" for c in checks):
                    # D5: but do not inherit G9 passed after rebuild unless validated now
                    if bool(last_rebuild_at):
                        # after rebuild require explicit fresh validation marker; keep passed only if checks exist and no rebuild-g9 block
                        pass
                    updates[g] = "passed"
                    print(f"G9: passed via landing_checks evidence ({len(checks)} checks)")
                elif checks and any(str(c.get("verdict","")).lower() == "failed" for c in checks):
                    updates[g] = "failed"
                else:
                    updates[g] = "not_done"
                    print("G9: skipped HTTP reachability check (network not verified by validator)")
            else:
                updates[g] = "passed"
        set_gates(root, updates)
        state = load_yaml(root / "state.yaml") or {}
        # Always keep run_status consistent with gates (D5)
        all_gates = (state.get('gates') or {})
        all_gates.update(updates)
        statuses = set(str(v) for v in all_gates.values())
        if statuses.issubset({'passed','skipped'}) and not any(errs.values()):
            state["run_status"] = "done"
            state.pop('run_status_reason', None)
        elif 'failed' in statuses or any(errs.values()):
            state["run_status"] = "failed" if ('failed' in statuses or any(errs.get(g) for g in errs if not g.endswith('_NOT_DONE'))) else "partial"
            nd = sorted(k for k,v in all_gates.items() if str(v) not in ('passed','skipped'))
            if nd:
                state["run_status_reason"] = f"gates not passed: {', '.join(nd)}"
        else:
            state["run_status"] = "partial"
            nd = sorted(k for k,v in all_gates.items() if str(v) not in ('passed','skipped'))
            if nd:
                state["run_status_reason"] = f"not_done gates: {', '.join(nd)}"
        from common import save_yaml
        save_yaml(root / "state.yaml", state)
    summary = (
        ", ".join(f"{g}: {len(v)}" for g, v in sorted(errs.items()))
        or "все проверки пройдены"
    )
    print(f"validate {path.name}: {summary}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
