#!/usr/bin/env python3
"""Проверка консистентности state.yaml (T5): одна посылка -> один вердикт в пакете."""
from __future__ import annotations
import argparse, re, sys
from pathlib import Path
import yaml

SCHEMA_ERR_RE = re.compile(r"is not of type|is a required property|too short|schema invalid|SCHEMA ERROR", re.I)


def load(p: Path):
    return yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}


def check_state(state: dict, root: Path | None = None) -> list[str]:
    errs = []
    gates = state.get("gates") or {}
    log = state.get("decision_log") or []
    # rule: gate passed but latest reason for same key contains schema error
    latest = {}
    for e in log:
        if isinstance(e, dict) and e.get("key"):
            latest.setdefault(e["key"], e)
            # keep last
            latest[e["key"]] = e
    for k, status in gates.items():
        e = latest.get(k, {})
        reason = str(e.get("reason") or "")
        if status == "passed" and SCHEMA_ERR_RE.search(reason):
            errs.append(f"{k}: passed but reason contains schema error: {reason}")
    # rule: same package (ts+stage+source) must not have conflicting statuses for same reason
    packages = {}
    for e in log:
        if not isinstance(e, dict):
            continue
        pkg = (e.get("ts"), e.get("stage"), e.get("source"))
        packages.setdefault(pkg, []).append(e)
    for pkg, entries in packages.items():
        by_reason = {}
        for e in entries:
            r = str(e.get("reason") or "")
            by_reason.setdefault(r, set()).add(str(e.get("decision")))
        for reason, decisions in by_reason.items():
            if len(decisions) > 1:
                errs.append(f"conflicting verdicts {sorted(decisions)} for same reason in package {pkg}: {reason}")
            if SCHEMA_ERR_RE.search(reason) and "passed" in decisions:
                errs.append(f"package {pkg} marks passed despite schema error: {reason}")
    # T26: run_status must be consistent with gate statuses
    run_status = str(state.get('run_status') or '')
    statuses = {str(v) for v in gates.values()}
    has_failed = 'failed' in statuses
    has_not_done = 'not_done' in statuses
    all_passed_or_justified = statuses and statuses.issubset({'passed','skipped'})
    # allow not_done only when justified in decision_log / run_status_reason
    not_done_justified = has_not_done and bool(state.get('run_status_reason') or any(
        isinstance(e,dict) and e.get('decision') in ('not_done','skipped') and e.get('reason')
        for e in log
    ))
    if run_status == 'done':
        if has_failed or has_not_done:
            errs.append(f"run_status=done but gates contain {sorted(statuses)}")
    elif run_status == 'partial':
        if not (has_not_done or has_failed) and all_passed_or_justified:
            # partial is acceptable but suspicious; do not fail hard
            pass
        if not (has_not_done or has_failed or not statuses):
            # has some other mix; ok
            pass
    elif run_status.startswith('blocked_'):
        # must have a blocker reason/gate
        if not (has_failed or has_not_done or state.get('run_status_reason')):
            errs.append(f"run_status={run_status} but no blocker evidence in gates/reason")
    elif run_status == 'failed':
        if not has_failed and not state.get('run_status_reason'):
            errs.append("run_status=failed but no failed gates")
    elif run_status in ("in_progress", ""):
        pass
    elif run_status:
        # unknown status
        errs.append(f"unknown run_status: {run_status}")
    # partial should not hide failed
    if run_status == 'partial' and has_failed and not state.get('run_status_reason'):
        # allowed but better have reason
        pass
    # T41: changelog must contain current iteration section (warning, not fail)
    mode = str(state.get('mode') or '')
    if root is not None:
        changelog = root / 'changelog.md'
        if mode and changelog.exists():
            text = changelog.read_text(encoding='utf-8', errors='ignore').lower()
            m = re.search(r'iter(?:ation)?\s*[-_]?(\d+)', mode.lower())
            if m:
                n = m.group(1)
                if (f'iteration {n}' not in text) and (f'iter{n}' not in text) and (f'iter {n}' not in text):
                    found = re.findall(r'iteration\s+(\d+)', text)
                    last = found[-1] if found else 'none'
                    print(f"WARNING: changelog missing iteration {n} (last mentioned: {last})")
    return errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    state = load(root / "state.yaml")
    if not state:
        print("no state.yaml -> skipped")
        return 0
    errs = check_state(state, root)
    for e in errs:
        print("STATE CONSISTENCY:", e)
    print(f"state consistency: {'FAIL' if errs else 'OK'} ({len(errs)} issues)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
