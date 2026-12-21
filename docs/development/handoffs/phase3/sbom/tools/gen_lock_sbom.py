#!/usr/bin/env python3
"""Deterministic LOCK-DERIVED CycloneDX 1.5 generator (not an image SBOM).

Usage (from the repository root, Python >= 3.11, standard library only):
  python gen_lock_sbom.py python <uv.lock> <artifact-name> <out.json>
  python gen_lock_sbom.py npm    <package-lock.json> <inlined.json> <artifact-name> <out.json>

python: walks the runtime dependency closure of the root package of a uv.lock
(dependencies only, never dev-dependencies), evaluating the few markers used in
the locks for Linux / CPython 3.12. Hashes are the lock's sdist or wheel SHA-256
values. Licenses come from license-map.json beside this file.
npm: emits the packages listed in <inlined.json> (the measured contents of dist/),
with version, integrity and license read from package-lock.json.
No timestamps or random identifiers are written, so equal inputs give equal bytes.
"""

import json
import re
import sys
import tomllib
from pathlib import Path

ENV = {"sys_platform": "linux", "platform_python_implementation": "CPython", "implementation_name": "cpython"}


def marker_ok(marker):
    if not marker:
        return True
    for alt in marker.split(" or "):
        if all(atom_ok(a.strip()) for a in alt.split(" and ")):
            return True
    return False


def atom_ok(atom):
    m = re.fullmatch(r"(\w+) (==|!=) '([^']*)'", atom)
    if not m:
        raise SystemExit(f"unsupported marker atom: {atom!r}")
    key, op, val = m.groups()
    cur = ENV[key]
    if key in ("platform_python_implementation", "implementation_name"):
        cur, val = cur.lower(), val.lower()
    return (cur == val) if op == "==" else (cur != val)


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def lic_entry(expr):
    if expr == "NOASSERTION":
        return []
    return [{"expression": expr}]


def python_sbom(lock_path, artifact, licenses):
    data = tomllib.loads(Path(lock_path).read_text(encoding="utf-8"))
    pkgs = {norm(p["name"]): p for p in data["package"]}
    root = next(p for p in data["package"] if p["source"].get("editable") == "." or p["source"].get("virtual") == ".")
    seen, stack = set(), [(norm(root["name"]), ())]
    done = set()
    while stack:
        n, extras = stack.pop()
        if (n, extras) in done:
            continue
        done.add((n, extras))
        seen.add(n)
        deps = list(pkgs[n].get("dependencies", []))
        for ex in extras:
            deps += pkgs[n].get("optional-dependencies", {}).get(ex, [])
        for d in deps:
            if marker_ok(d.get("marker")):
                stack.append((norm(d["name"]), tuple(sorted(d.get("extra", [])))))
    comps = []
    for n in sorted(seen - {norm(root["name"])}):
        p = pkgs[n]
        h = (p.get("sdist") or {}).get("hash")
        c = {
            "type": "library",
            "bom-ref": f"pkg:pypi/{n}@{p['version']}",
            "name": p["name"],
            "version": p["version"],
            "purl": f"pkg:pypi/{n}@{p['version']}",
            "licenses": lic_entry(licenses.get(n, "NOASSERTION")),
        }
        if h and h.startswith("sha256:"):
            c["hashes"] = [{"alg": "SHA-256", "content": h[7:]}]
        c["properties"] = [{"name": "tv3:lock-source", "value": Path(lock_path).as_posix()}]
        if not c["licenses"]:
            del c["licenses"]
        comps.append(c)
    return bom(
        artifact,
        comps,
        root["name"],
        root["version"],
        f"closure of {root['name']} runtime dependencies in {Path(lock_path).as_posix()} (no dev group; Linux CPython markers)",
    )


def npm_sbom(lock_path, inlined_path, artifact):
    lock = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    inl = json.loads(Path(inlined_path).read_text(encoding="utf-8"))
    comps = []
    for name in sorted(inl["inlined_packages"]):
        e = lock["packages"][f"node_modules/{name}"]
        c = {
            "type": "library",
            "bom-ref": f"pkg:npm/{name}@{e['version']}",
            "name": name,
            "version": e["version"],
            "purl": f"pkg:npm/{name}@{e['version']}",
            "licenses": lic_entry(e.get("license", "NOASSERTION")),
        }
        integ = e.get("integrity", "")
        if integ.startswith("sha512-"):
            import base64

            c["hashes"] = [{"alg": "SHA-512", "content": base64.b64decode(integ[7:]).hex()}]
        c["properties"] = [
            {"name": "tv3:lock-source", "value": Path(lock_path).as_posix()},
            {"name": "tv3:evidence", "value": "listed in the sourcemap of a build of frontend/dist (see README)"},
        ]
        if not c["licenses"]:
            del c["licenses"]
        comps.append(c)
    return bom(
        artifact,
        comps,
        "gpu-marketplace-frontend",
        lock.get("version", "0.1.0"),
        "packages inlined in frontend dist/ (measured by sourcemap) with versions from package-lock.json",
    )


def bom(artifact, comps, root_name, root_version, basis):
    root_ref = f"app:{root_name}@{root_version}"
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {"type": "application", "bom-ref": root_ref, "name": root_name, "version": root_version},
            "properties": [
                {"name": "tv3:kind", "value": "LOCK-DERIVED SBOM, not an image SBOM"},
                {"name": "tv3:artifact", "value": artifact},
                {"name": "tv3:basis", "value": basis},
                {"name": "tv3:target", "value": "linux/amd64"},
            ],
        },
        "components": comps,
        "dependencies": [{"ref": root_ref, "dependsOn": [c["bom-ref"] for c in comps]}],
    }


def main(argv):
    here = Path(__file__).parent
    if argv[1] == "python":
        out = python_sbom(argv[2], argv[3], json.loads((here / "license-map.json").read_text(encoding="utf-8")))
        dest = argv[4]
    elif argv[1] == "npm":
        out = npm_sbom(argv[2], argv[3], argv[4])
        dest = argv[5]
    else:
        raise SystemExit(__doc__)
    Path(dest).write_bytes((json.dumps(out, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    print(dest, len(out["components"]), "components")


if __name__ == "__main__":
    main(sys.argv)
