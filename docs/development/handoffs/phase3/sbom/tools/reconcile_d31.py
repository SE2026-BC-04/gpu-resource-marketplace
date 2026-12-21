"""Component-level reconciliation of three exact-image CycloneDX SBOMs against the three committed lock SBOMs (C10), the C11
frontend module mapping check, and the vulnerability delta against the 846 triage (136 records).

Inputs are TV5's raw artifacts (kept outside Git): <artifacts>/evidence-manifest.json, *.image.cdx.json,
frontend-module-to-package-d31.json, trivy-vulnerability-inventory-d31.csv. The raw files are not rewritten and not copied.
Lock SBOM hashes are the committed Git blob bytes (HEAD), not the working copy; the lock files must be committed.
Usage: python -I reconcile_d31.py <artifacts_dir> <sbom_dir> <out_dir>
Outputs (LF, UTF-8, sorted, deterministic): IMAGE_RECONCILIATION_D31.json, TV3_VULNERABILITY_DELTA_D31.csv.
Nothing here is a legal, license, exploitability, waiver or release conclusion.
"""
import csv
import hashlib
import io
import json
import re
import sys
import urllib.parse
from collections import Counter, defaultdict
from pathlib import Path

ART, SBOM, OUT = (Path(a) for a in sys.argv[1:4])
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blobhash import committed_blob_sha256  # noqa: E402
IMAGES = ("backend", "frontend", "simulator")


def sha(path):
    """Raw bytes of an external artifact or of a file this script just wrote; never normalized."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def norm(name):
    return re.sub(r"[-_.]+", "-", urllib.parse.unquote(name)).lower()


def loc(comp):
    for p in comp.get("properties", []):
        if p["name"] == "syft:location:0:path":
            return p["value"]
    return ""


manifest = json.loads((ART / "evidence-manifest.json").read_text(encoding="utf-8"))
verified = {}
for f in manifest["files"]:
    data = (ART / f["name"]).read_bytes()
    verified[f["name"]] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                           "manifest_bytes": f["bytes"], "manifest_sha256": f["sha256"],
                           "ok": len(data) == f["bytes"] and hashlib.sha256(data).hexdigest() == f["sha256"]}

# ---- C11: module mapping -----------------------------------------------------------------------------------------------
mapping = json.loads((ART / "frontend-module-to-package-d31.json").read_text(encoding="utf-8"))
mods = mapping["modules"]
third = [m for m in mods if m["module"].startswith("node_modules/")]
first = [m for m in mods if not m["module"].startswith("node_modules/")]
lock_fe = {norm(c["name"]): c["version"] for c in json.loads((SBOM / "frontend.lock.cdx.json").read_text(encoding="utf-8"))["components"]}
third_pkgs = sorted({(norm(m["package"]), m["version"]) for m in third})
c11 = {
    "modules_total": len(mods), "first_party_modules": len(first), "third_party_modules": len(third),
    "third_party_packages": [f"{n}@{v}" for n, v in third_pkgs],
    "third_party_versions_equal_frontend_lock": all(lock_fe.get(n) == v for n, v in third_pkgs),
    "third_party_package_set_equals_frontend_lock": {n for n, _ in third_pkgs} == set(lock_fe),
    "mapping_bundle_sha256_without_sourcemap_trailer": mapping["bundle_sha256_without_sourcemap_trailer"],
    "mapping_source_revision": mapping["source_revision"], "mapping_source_tree": mapping["source_tree"],
    "mapping_includes_source_contents": mapping["source_content_included_in_this_mapping"],
    "manifest_bundle_exact_match": manifest["frontend_c11"]["bundle_exact_match"],
    "manifest_exact_ci_image_bundle_sha256": manifest["frontend_c11"]["exact_ci_image_bundle_sha256"],
    "manifest_notice_sha256": manifest["frontend_c11"]["notice_sha256"],
    "manifest_notice_path_in_image": manifest["frontend_c11"]["notice_path_in_image"],
}
bundled_fe = {n for n, _ in third_pkgs}

# ---- C10: image CycloneDX vs lock SBOM ---------------------------------------------------------------------------------
result = {}
for img in IMAGES:
    comps = json.loads((ART / f"{img}.image.cdx.json").read_text(encoding="utf-8"))["components"]
    lock = {norm(c["name"]): c for c in json.loads((SBOM / f"{img}.lock.cdx.json").read_text(encoding="utf-8"))["components"]}
    eco = "pkg:npm" if img == "frontend" else "pkg:pypi"
    image_lang = defaultdict(list)
    classified = []
    counts = Counter()
    for c in comps:
        if c["type"] == "file":
            counts["file_entries_not_components"] += 1
            continue
        purl, name, ver, path = c.get("purl", ""), c["name"], c.get("version", ""), loc(c)
        entry = {"name": name, "version": ver, "purl": purl or None, "type": c["type"], "path": path or None}
        if purl.startswith("pkg:deb/") or c["type"] == "operating-system":
            entry["class"] = "BASE_OS"
        elif purl.startswith(eco):
            image_lang[norm(name)].append(entry)
            continue
        elif purl.startswith("pkg:generic/"):
            entry["class"] = "BASE_RUNTIME"          # interpreter binary of the pinned base image (python / node)
        elif name == "Simple Launcher" and "/pip/_vendor/distlib/" in path:
            entry["class"] = "BUNDLED_IN_BASE_PACKAGE"   # launcher stubs vendored inside pip's distlib
        else:
            entry["class"] = "UNRESOLVED"
        classified.append(entry)
    lock_rows = []
    for key, lc in sorted(lock.items()):
        row = {"name": lc["name"], "version": lc["version"], "purl": lc["purl"], "lock_source": lc["properties"][0]["value"]}
        hits = image_lang.get(key, [])
        if hits and any(h["version"] == lc["version"] for h in hits):
            row["class"] = "MATCHED"
            row["image_path"] = sorted(h["path"] for h in hits if h["version"] == lc["version"])[0]
        elif hits:
            row["class"] = "VERSION_MISMATCH"
            row["image_versions"] = sorted(h["version"] for h in hits)
        elif img == "frontend" and key in bundled_fe and lock_fe.get(key) == lc["version"]:
            row["class"] = "BUNDLED_INLINED"
            row["evidence"] = "C11 module-to-package mapping (39 modules) and exact JS bundle hash"
        else:
            row["class"] = "MISSING_FROM_IMAGE"
        lock_rows.append(row)
        counts["lock_" + row["class"]] += 1
    matched_keys = {norm(r["name"]) for r in lock_rows if r["class"] == "MATCHED"}
    for key, hits in sorted(image_lang.items()):
        for h in hits:
            if key in matched_keys and any(r["version"] == h["version"] and norm(r["name"]) == key for r in lock_rows if r["class"] == "MATCHED"):
                h["class"] = "MATCHED_LOCK"
            elif h["name"] == f"gpu-marketplace-{img}":
                h["class"] = "FIRST_PARTY"           # the application itself, installed from the repository, not a lock dependency
            elif img != "frontend" and h["path"].startswith("/usr/local/lib/python3.12/site-packages/"):
                h["class"] = "BASE_RUNTIME"          # packages of the pinned python base image (pip)
            elif img == "frontend" and (h["path"].startswith("/usr/local/lib/node_modules/") or h["path"].startswith("/opt/yarn-")):
                h["class"] = "BASE_RUNTIME"          # npm/corepack/yarn trees of the pinned node base image
            else:
                h["class"] = "UNRESOLVED"
            classified.append(h)
    for e in classified:
        counts["image_" + e["class"]] += 1
    classified.sort(key=lambda e: (e["class"], e["name"], e["version"], e["path"] or ""))
    result[img] = {
        "image_cdx_sha256": verified[f"{img}.image.cdx.json"]["sha256"],
        "image_config_digest_per_manifest": manifest["image_transport"]["images"][img]["ci_config_digest"],
        "lock_sbom_git_blob_sha256": committed_blob_sha256(SBOM / f"{img}.lock.cdx.json"),
        "counts": dict(sorted(counts.items())),
        "lock_components": lock_rows,
        "image_components": classified,
    }

# ---- vulnerability delta vs the 846 triage -----------------------------------------------------------------------------------
old = list(csv.DictReader(open(SBOM / "TV3_VULNERABILITY_TRIAGE_846.csv", encoding="utf-8-sig", newline="")))
new = list(csv.DictReader(open(ART / "trivy-vulnerability-inventory-d31.csv", encoding="utf-8-sig", newline="")))
cfg = {}
for r in new:
    cfg.setdefault(r["image"].split("/")[-1].split(":")[0], r["ci_config_digest"])
grp = defaultdict(lambda: {"images": [], "inst": {}, "fix": {}, "status": {}})
for r in new:
    if r["severity"] not in ("CRITICAL", "HIGH"):
        continue
    img = r["image"].split("/")[-1].split(":")[0]
    g = grp[(r["vulnerability_id"], r["package"], r["severity"])]
    g["images"].append(img)
    g["inst"][img] = r["installed_version"]
    g["fix"][img] = r["fixed_version"] or "NO_FIX_LISTED"
    g["status"][img] = r["scanner_status"]
old_by = {(r["vulnerability_id"], r["package"], r["scanner_severity"]): r for r in old}


def fmt(d, order):
    return "; ".join(f"{i}={d[i]}" for i in order)


rows, tally = [], Counter()
for key in sorted(set(grp) | set(old_by)):
    o, g = old_by.get(key), grp.get(key)
    if o and g:
        order = [i for i in IMAGES if i in g["images"]]
        same = (",".join(order) == o["images"] and fmt(g["inst"], order) == o["installed_versions"] and fmt(g["fix"], order) == o["scanner_fixed_versions"])
        status = "EQUIVALENT" if same else "CHANGED"
    elif o:
        status = "REMOVED_IN_D31"
    else:
        status = "NEW_IN_D31"
    tally[status] += 1
    order = [i for i in IMAGES if g and i in g["images"]]
    rows.append({
        "vulnerability_id": key[0], "package": key[1], "scanner_severity": key[2], "delta_status": status,
        "images_d31": ",".join(order), "installed_d31": fmt(g["inst"], order) if g else "", "fixed_d31": fmt(g["fix"], order) if g else "",
        "images_846": o["images"] if o else "", "installed_846": o["installed_versions"] if o else "", "fixed_846": o["scanner_fixed_versions"] if o else "",
        "triage_status_846": o["triage_status"] if o else "", "vendor_disposition_846": o["vendor_disposition"] if o else "",
        "carried_disposition": ("CARRIED_FROM_846_UNCHANGED" if status == "EQUIVALENT" else ("NEEDS_REVIEW" if status in ("CHANGED", "NEW_IN_D31") else "NOT_APPLICABLE")),
    })
buf = io.StringIO(newline="")
w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()), lineterminator="\n")
w.writeheader()
w.writerows(rows)
(OUT / "TV3_VULNERABILITY_DELTA_D31.csv").write_text(buf.getvalue(), encoding="utf-8", newline="")

raw_rows = Counter(r["image"].split("/")[-1].split(":")[0] for r in new)
doc = {
    "schema": "tv3-image-reconciliation-d31-v2",
    "hash_kinds": {"raw_external_artifact": "SHA-256 of the bytes as received, never normalized (raw_artifacts_verified_against_manifest, evidence_manifest_sha256, image_cdx_sha256)", "git_blob": "SHA-256 of the committed Git blob at HEAD, independent of checkout line endings (lock_sbom_git_blob_sha256)"},
    "scope": "component and package inventory reconciliation only; not a legal, license, exploitability, waiver or release conclusion",
    "binding": {k: manifest["candidate"][k] for k in ("source_head", "source_tree", "ci_run", "tested_synthetic_merge", "tested_tree", "base", "ci_status_at_capture")},
    "tools": manifest["tools"]["scanners"] and {"syft": manifest["tools"]["syft"], "trivy": manifest["tools"]["trivy"]},
    "raw_artifacts_verified_against_manifest": verified,
    "evidence_manifest_sha256": sha(ART / "evidence-manifest.json"),
    "image_config_digests_per_manifest": {i: manifest["image_transport"]["images"][i]["ci_config_digest"] for i in IMAGES},
    "image_config_digests_in_trivy_csv": cfg,
    "c11": c11,
    "images": result,
    "vulnerability_delta": {
        "old_records_846": len(old), "new_pairs_d31": len(grp), "status_counts": dict(sorted(tally.items())),
        "d31_raw_rows_per_image": dict(sorted(raw_rows.items())),
        "csv": "TV3_VULNERABILITY_DELTA_D31.csv", "csv_sha256": sha(OUT / "TV3_VULNERABILITY_DELTA_D31.csv"),
    },
}
(OUT / "IMAGE_RECONCILIATION_D31.json").write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="")
print(json.dumps({"files_ok": {k: v["ok"] for k, v in verified.items()}, "c11": {k: c11[k] for k in ("modules_total", "first_party_modules", "third_party_modules", "third_party_packages", "third_party_versions_equal_frontend_lock", "third_party_package_set_equals_frontend_lock")},
                  "counts": {i: result[i]["counts"] for i in IMAGES}, "delta": doc["vulnerability_delta"], "cfg_csv": cfg}, indent=1))
