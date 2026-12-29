#!/usr/bin/env python3
"""T4: normalize brief/brands into canonical schema + normalization-log.yaml."""
from __future__ import annotations
import argparse
from pathlib import Path
import yaml

def load(p: Path):
    return yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}

def save(p: Path, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

def normalize_brands(data: dict) -> tuple[dict, list]:
    log = []
    out = dict(data)
    # own_brands[] -> primary (alias only, never overwrite existing)
    if "own_brands" in out and not out.get("primary"):
        own = out.get("own_brands") or []
        if own and isinstance(own[0], dict) and own[0].get("name"):
            out["primary"] = own[0]["name"]
            log.append({"field":"brands.primary","from":"own_brands[0].name","to":out["primary"]})
    # ensure list fields exist only when completely absent (do not clobber structured data)
    for k in ("cyrillic","latin","legal","typos","homonyms"):
        if k not in out:
            out[k] = []
            log.append({"field":f"brands.{k}","from":"<missing>","to":[]})
    if "confirmed" not in out:
        # if there is existing rich structure, don't force False; leave unknown as not_done marker
        out["confirmed"] = None
        log.append({"field":"brands.confirmed","from":"<missing>","to":None})
    return out, log

def normalize_brief(data: dict) -> tuple[dict, list]:
    log = []
    out = dict(data)
    # brand/client alias (non-destructive)
    brand = out.get("brand") or (out.get("project") or {}).get("brand")
    client = out.get("client") or (out.get("project") or {}).get("name")
    if brand and not out.get("brand"):
        out["brand"] = brand
        log.append({"field":"brief.brand","from":"project.brand","to":brand})
    if client and not out.get("client"):
        out["client"] = client
        log.append({"field":"brief.client","from":"project.name","to":client})
    # geo: only add if absent; never destroy existing geo/region data
    if "geo" not in out:
        geo = None
        proj = out.get("project") or {}
        geog = out.get("geography") or {}
        if isinstance(proj.get("geo"), list):
            geo = proj["geo"]
        elif isinstance(geog.get("regions_served"), list):
            # preserve as reference; do not fabricate region_id
            geo = geog.get("regions_served")
        if geo is None:
            geo = []
        out["geo"] = geo
        log.append({"field":"brief.geo","from":"<missing>","to":"<lifted>" if geo else []})
    return out, log

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    log = []
    bpath = root/"data/brands.yaml"
    if bpath.exists():
        b, bl = normalize_brands(load(bpath))
        save(bpath, b); log.extend(bl)
    brpath = root/"data/brief.resolved.yaml"
    if brpath.exists():
        br, bl = normalize_brief(load(brpath))
        save(brpath, br); log.extend(bl)
    save(root/"data/normalization-log.yaml", {"schema_version":1, "changes": log})
    print(f"normalize_inputs: {len(log)} changes")
    for e in log:
        print(f" - {e['field']}: {e['from']} -> {e['to']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
