#!/usr/bin/env python3
"""Валидация артефактов стадии 01-intake и обновление статусов G0–G2 в state.yaml.

Использование: python3 scripts/intake_validate.py --root <project_dir>
Нижестоящие гейты (G3–G10) и существующие записи decision_log/evidence не перезаписываются.
"""

from __future__ import annotations
import argparse, datetime as dt, sys
from pathlib import Path
import yaml

try:
    import jsonschema
except ImportError:
    jsonschema = None

SKILL_DIR = Path(__file__).resolve().parents[1]
CONTRACTS = SKILL_DIR / "contracts"

ARTIFACTS = {
    "brief": ("data/brief.resolved.yaml", "brief.resolved.schema.yaml"),
    "products": ("data/products.yaml", "products.schema.yaml"),
    "brands": ("data/brands.yaml", "brands.schema.yaml"),
}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(path: Path):
    if not path.exists():
        return None
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def save(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def validate_schemas(root: Path, artifacts: dict) -> list[str]:
    errors = []
    if jsonschema is None:
        return errors
    for key, (rel, schema_name) in ARTIFACTS.items():
        data = artifacts.get(key)
        if data is None:
            continue
        schema = load(CONTRACTS / schema_name)
        if schema is None:
            errors.append(f"missing schema {schema_name}")
            continue
        try:
            jsonschema.validate(data, schema)
        except jsonschema.ValidationError as exc:
            errors.append(
                f"{rel}: {exc.message} (path: {'.'.join(map(str, exc.path)) or '<root>'})"
            )
    return errors


def check_gates(artifacts: dict, schema_errors: list[str]) -> dict:
    brief = artifacts.get("brief") or {}
    products = artifacts.get("products") or {}
    brands = artifacts.get("brands") or {}

    gates = {"G0": "not_done", "G1": "not_done", "G2": "not_done"}

    # G0: сайт + гео с region_id
    if brief:
        site = str(brief.get("site") or "")
        geo = brief.get("geo") or []
        ok_geo = (
            isinstance(geo, list)
            and len(geo) > 0
            and all(
                isinstance(g, dict)
                and g.get("name")
                and isinstance(g.get("region_id"), int)
                and g["region_id"] > 0
                for g in geo
            )
        )
        if site.startswith(("http://", "https://")) and ok_geo and brief.get("client"):
            gates["G0"] = "passed"
        else:
            gates["G0"] = "failed"

    # G1: дерево продуктов только из evidence; not_done != «отсутствует»
    p_status = products.get("status")
    nodes = products.get("nodes") or []
    evidence = products.get("evidence") or []
    bad_chain = [
        n
        for n in nodes
        if not all(n.get(k) for k in ("url", "title", "group", "source"))
    ]
    if (
        p_status == "not_done"
        or products.get("catalog", {}).get("status") == "not_done"
    ):
        gates["G1"] = "not_done"
    elif p_status == "done" and nodes and not bad_chain and evidence:
        gates["G1"] = "passed"
    elif p_status == "done" and not nodes:
        # пустой каталог допустим только при подтверждённом HTTP 200 без товаров
        has_empty_proof = any(e.get("http_status") == 200 for e in evidence)
        gates["G1"] = "passed" if has_empty_proof else "not_done"
    else:
        gates["G1"] = "failed"

    # G2: бренды/алиасы согласованы вопросом в чате
    if (
        brands.get("confirmed") is True
        and brands.get("confirmation_channel") == "chat"
        and brands.get("confirmed_at")
    ):
        gates["G2"] = "passed"
    elif (
        brands.get("confirmed") is False
        or brands.get("confirmation_channel") == "not_asked"
    ):
        gates["G2"] = "not_done"
    else:
        gates["G2"] = "not_done"

    # Consistency (T5): schema-invalid artifact => every gate depending on it failed.
    gate_artifacts = {
        "G0": "data/brief.resolved.yaml",
        "G1": "data/products.yaml",
        "G2": "data/brands.yaml",
    }
    for g, art in gate_artifacts.items():
        if any(e.startswith(art) for e in schema_errors):
            gates[g] = "failed"
    return gates


def append_unique(log: list, entry: dict):
    if not log or log[-1] != entry:
        log.append(entry)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".", help="Каталог проекта клиента")
    args = ap.parse_args()
    root = Path(args.root).resolve()

    artifacts = {}
    for key, (rel, _) in ARTIFACTS.items():
        artifacts[key] = load(root / rel)

    schema_errors = validate_schemas(root, artifacts)
    gates = check_gates(artifacts, schema_errors)

    state_path = root / "state.yaml"
    state = load(state_path) or {
        "schema_version": 1,
        "mode": (artifacts.get("brief") or {}).get("mode", "new"),
        "previous_file": (artifacts.get("brief") or {}).get("previous_file"),
        "run_status": "in_progress",
        "gates": {f"G{i}": "not_done" for i in range(11)},
        "decision_log": [],
        "evidence": [],
    }
    state.setdefault("gates", {})
    for g in range(11):
        state["gates"].setdefault(f"G{g}", "not_done")
    state["gates"].update(gates)
    state.setdefault("decision_log", [])
    state.setdefault("evidence", [])
    state.setdefault("mode", (artifacts.get("brief") or {}).get("mode", "new"))

    ts = now()
    for key, status in gates.items():
        append_unique(
            state["decision_log"],
            {
                "ts": ts,
                "stage": "01-intake",
                "key": key,
                "decision": status,
                "reason": "Схемы артефактов проверены; см. проверки G0–G2"
                if not schema_errors
                else "; ".join(schema_errors),
                "source": "scripts/intake_validate.py",
            },
        )
    append_unique(
        state["evidence"],
        {
            "ts": ts,
            "stage": "01-intake",
            "action": "validate",
            "ref": "data/brief.resolved.yaml, data/products.yaml, data/brands.yaml",
            "status": "passed" if not schema_errors else "failed",
            "note": "; ".join(schema_errors) if schema_errors else None,
        },
    )
    state["run_status"] = "blocked_no_inputs" if gates["G0"] == "failed" or schema_errors else (
        "in_progress" if all(v == "passed" for v in gates.values()) else "in_progress"
    )
    save(state_path, state)
    state_schema = load(CONTRACTS / "state.schema.yaml")
    if state_schema and jsonschema is not None:
        try:
            jsonschema.validate(state, state_schema)
        except jsonschema.ValidationError as exc:
            print("STATE SCHEMA ERROR:", exc.message)
            return 1

    for g, s in gates.items():
        print(f"{g}: {s}")
    for err in schema_errors:
        print("SCHEMA ERROR:", err)
    return 1 if any(s == "failed" for s in gates.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
