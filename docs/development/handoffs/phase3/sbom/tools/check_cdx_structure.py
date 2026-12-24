#!/usr/bin/env python3
"""Minimal structural check of the CycloneDX 1.5 JSON files (NOT the official JSON schema, which is not available offline).
Usage: python check_cdx_structure.py file.json [...]"""

import json
import sys

bad = 0
for f in sys.argv[1:]:
    with open(f, encoding="utf-8") as fh:
        d = json.load(fh)
    err = []
    if d.get("bomFormat") != "CycloneDX":
        err.append("bomFormat")
    if d.get("specVersion") != "1.5":
        err.append("specVersion")
    if not isinstance(d.get("version"), int):
        err.append("version")
    refs = set()
    for c in d.get("components", []):
        for k in ("type", "bom-ref", "name", "version", "purl"):
            if not isinstance(c.get(k), str) or not c[k]:
                err.append(f"component {c.get('name')} missing {k}")
        if c.get("bom-ref") in refs:
            err.append("duplicate bom-ref " + str(c.get("bom-ref")))
        refs.add(c.get("bom-ref"))
        for h in c.get("hashes", []):
            if h["alg"] not in ("SHA-256", "SHA-512") or any(ch not in "0123456789abcdef" for ch in h["content"]):
                err.append("hash " + c["name"])
        for l in c.get("licenses", []):
            if not (("expression" in l) or ("license" in l)):
                err.append("license " + c["name"])
    root = d["metadata"]["component"]["bom-ref"]
    for dep in d.get("dependencies", []):
        for r in [dep["ref"]] + dep.get("dependsOn", []):
            if r != root and r not in refs:
                err.append("dangling ref " + r)
    print(f, "OK" if not err else "FAIL " + "; ".join(err), len(refs), "components")
    bad += bool(err)
sys.exit(bad)
