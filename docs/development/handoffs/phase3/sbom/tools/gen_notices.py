#!/usr/bin/env python3
"""Draft NOTICES-<artifact>.md generator (docs only). Reads the lock-derived CycloneDX file, license-map data and
wheel-license-files.json (names of license files seen inside the lock-hash-checked wheels).
Usage: python gen_notices.py <artifact> <sbom.json> <out.md>      artifact = backend | simulator | frontend
Text written with LF line endings. No timestamps."""

import json
import re
import sys
from pathlib import Path

here = Path(__file__).parent
art, sbom_p, out_p = sys.argv[1:4]
sbom = json.loads(Path(sbom_p).read_text(encoding="utf-8"))
lf = json.loads((here / "wheel-license-files.json").read_text(encoding="utf-8"))
SP = "/app/.venv/lib/python3.12/site-packages"
GEN = "Draft assembled from the lock-derived SBOM and from license file names read inside the lock-hash-checked amd64 wheels. It is a draft list for review. It is not a legal notice, not legal advice and not a compliance statement."


def dist_key(name, version):
    return f"{re.sub(r'[-_.]+', '_', name.lower())}-{version}.dist-info"


def _n(x):
    return re.sub(r"[-_.]+", "_", x.replace(".dist-info", "").lower())


def lic_files(name, version):
    want = _n(f"{name}-{version}")
    for n in lf:
        if _n(n) == want:
            return n, lf[n]
    return None, None


L = []
w = L.append
w(f"# NOTICES draft: {art} artifact (linux/amd64)\n")
w("Agent-assisted TV3 note, not a human review. " + GEN + "\n")
w(
    "Status: DRAFT. Release target per TV1 D2: linux/amd64 only. Image content is not verified (no Docker here); section 'TV5 check list' says what to confirm on the real image.\n"
)
if art == "frontend":
    w("## 1. Runtime components\n")
    w(
        "The runtime image holds the Node base image, `/app/dist` and `server.mjs`. No `node_modules` is copied (frontend/Dockerfile lines 18-19). The only third-party code that reaches the image from this project is what Vite inlined into `dist/assets/*.js` (measured by sourcemap, see README section 4).\n"
    )
    w("| Component | Version | License id | License text in source package | License text in the image |")
    w("|---|---|---|---|---|")
    for c in sbom["components"]:
        lic = c.get("licenses", [{}])[0].get("expression", "NOASSERTION")
        w(
            f"| {c['name']} (npm) | {c['version']} | {lic} | `node_modules/{c['name']}/LICENSE` (build stage only) | NOT PRESENT in `dist/` by measurement: the built bundle contains no license banner or copyright text (grep for `@license`, `MIT License`, `Copyright (c)`, `Meta Platforms`: 0 matches) |"
        )
    w(
        "\nConsequence for the notice bundle: the MIT copyright and permission text of react, react-dom and scheduler (Copyright (c) Meta Platforms, Inc. and affiliates, per the first lines of their LICENSE files) does not travel in `dist/`. A notice file has to be added to the image or shipped beside it by an owner decision; this draft does not add it.\n"
    )
    w("## 2. Other content in the runtime image\n")
    w("| Item | License | Where the text is |\n|---|---|---|")
    w(
        "| Node.js runtime and bundled npm (base image `node:24.22.0-bookworm-slim@sha256:a5f4366e...daee5`) | MIT and bundled third-party licenses | inside the base image (TV5 reads; not read here) |"
    )
    w(
        "| Debian bookworm-slim packages | per package | `/usr/share/doc/*/copyright` in the base image (TV5 reads; not read here) |"
    )
    w(
        "| `server.mjs`, first-party `dist/` code | first party; the repository has no root `LICENSE` file (base note P-1, G-LIC-3) | n/a |\n"
    )
    w(
        "Build-only and not in the runtime image (stated, not inventoried): vite 8.3.7, @vitejs/plugin-react 6.1.2, lightningcss 1.33.0 and 11 platform packages (MPL-2.0, build stage only), typescript, test tooling.\n"
    )
else:
    w("## 1. Runtime Python packages (from the lock, Linux, no dev group)\n")
    w(
        f"Count: {len(sbom['components'])}. License ids are the base-note values (TV3_C_ACC_SBOM_LICENSE_PACKET.md section 3). `NOASSERTION` means the package metadata has no usable SPDX value (flags U-1..U-4); the license file name is still listed.\n"
    )
    w(
        f"License files are expected at `{SP}/<dist>-<version>.dist-info/` (the `licenses/` subfolder for newer wheels), copied from the wheels; whether `uv sync --no-editable` keeps them is a TV5 check.\n"
    )
    w("| Component | Version | License id | License file(s) inside the wheel (dist-info) |\n|---|---|---|---|")
    for c in sbom["components"]:
        lic = c.get("licenses", [{}])[0].get("expression", "NOASSERTION")
        d, files = lic_files(c["name"], c["version"])
        w(
            f"| {c['name']} | {c['version']} | {lic} | {', '.join('`' + f + '`' for f in files) if files else 'not read (wheel not opened)'} |"
        )
    w(
        "\nFlags: `psycopg` and `psycopg-binary` LGPL-3.0-only (see section 3); `certifi` MPL-2.0 (runtime, unmodified data file; TV1 decides notice need). First-party package `gpu-marketplace-"
        + ("backend" if art == "backend" else "simulator")
        + "` has no root repository `LICENSE` (G-LIC-3).\n"
    )
    w(
        "## 2. Native code and bundled libraries inside runtime wheels (linux/amd64 wheels opened and hash-checked against the lock)\n"
    )
    w(
        "See `TV3_C_ACC_SBOM_LICENSE_PACKET.md` sections 12 and 13 for the evidence per library. Summary for this artifact:\n"
    )
    N = [
        ("cffi 2.1.1", "own C extension `_cffi_backend`; links only libc, libpthread", "MIT-0 (`LICENSE`)", True),
        (
            "cryptography 50.0.2",
            "Rust extension `_rust.abi3.so` with OpenSSL 4.0.3 statically linked (string `OpenSSL 4.0.3 29 Sep 2026`) plus Rust crates (wheel SBOM `cryptography-rust.cyclonedx.json`, 39 entries; `sbom.json`: openssl 4.0.3)",
            "Apache-2.0 OR BSD-3-Clause (`LICENSE`, `LICENSE.APACHE`, `LICENSE.BSD`); OpenSSL 4.0.x is Apache-2.0 per upstream, its own LICENSE text is NOT in the wheel",
            True,
        ),
        (
            "pydantic-core 2.50.1",
            "Rust extension; 26 crates seen in the binary, 99 entries in the wheel SBOM (includes build-time crates); wheel SBOM `pydantic-core.cyclonedx.json`",
            "MIT (`LICENSE`); crate licenses MIT, Apache-2.0, Unicode-3.0, Zlib, BSD-2-Clause, Unlicense and others as listed in the wheel SBOM; crate license texts are NOT in the wheel",
            True,
        ),
    ]
    if art == "backend":
        N += [
            (
                "coincurve 21.0.0",
                "`_libsecp256k1` (libsecp256k1 from bitcoin-core/secp256k1, vendored, sdist default ref 1ad5185cd42c0636104129fcc9f6a4bf9c67cc40) and its own `_cffi_backend`",
                "MIT OR Apache-2.0 (`LICENSE-MIT`, `LICENSE-APACHE`, `NOTICE`, `LICENSE-cffi`); libsecp256k1 MIT (its own COPYING not in the wheel)",
                True,
            ),
            (
                "pycryptodome 3.24.1",
                "42 own C extensions (`Crypto/**/*.abi3.so`); links only libc, libpthread",
                "BSD, Public Domain (`LICENSE.rst`, `AUTHORS.rst`)",
                True,
            ),
            (
                "rpds-py 2026.9.1",
                "Rust extension; 6 crates seen in the binary, 17 entries in the wheel SBOM `rpds-py.cyclonedx.json`",
                "MIT (`LICENSE`); crate licenses MIT / Apache-2.0 / Unicode-3.0 per wheel SBOM",
                True,
            ),
            ("markupsafe 3.0.4", "own C speedups `_speedups`", "BSD-3-Clause (`LICENSE.txt`)", True),
            (
                "sqlalchemy 2.1.5",
                "own Cython extensions `sqlalchemy/**/_*_cy.*.so`",
                "MIT (`LICENSE`, `AUTHORS`)",
                True,
            ),
            (
                "psycopg-binary 3.3.6 (with psycopg 3.3.6)",
                "own extensions `_psycopg`, `pq` plus 15 bundled shared libraries in `psycopg_binary.libs/`: libpq (PostgreSQL 18.6 per upstream 3.3.6 build recipe), OpenSSL 3.5.8, OpenLDAP 2.6.14 (libldap, liblber), Cyrus SASL 2.1.26, MIT Kerberos 1.15.1 (4 libs), com_err 1.42.9, keyutils 1.5.8, libselinux 2.5, PCRE 8.32, libcrypt (glibc)",
                "LGPL-3.0-only for psycopg and psycopg-binary (`licenses/LICENSE.txt`, full LGPL-3.0 text; it refers to the GNU GPL-3.0 text, https://www.gnu.org/licenses/gpl-3.0.txt, which is not shipped). The 15 bundled libraries have NO license or notice file in the wheel; per-library license and source location: packet section 12",
                True,
            ),
        ]
    w("| Component | Native content | License text in the wheel |\n|---|---|---|")
    for n, c, l, _ in N:
        w(f"| {n} | {c} | {l} |")
    w("")
    if art == "simulator":
        w(
            "The simulator closure contains no `psycopg`, no `psycopg-binary`, no LGPL package and no database library.\n"
        )
    w("## 3. LGPL-3.0 reference" + (" (backend only)" if art == "backend" else "") + "\n")
    if art == "backend":
        w(
            "Full LGPL-3.0 text: `psycopg_binary-3.3.6.dist-info/licenses/LICENSE.txt` and `psycopg-3.3.6.dist-info/licenses/LICENSE.txt` (read from the lock-hash-checked wheels; canonical text https://www.gnu.org/licenses/lgpl-3.0.txt). GNU GPL-3.0 text, referenced by LGPL-3.0: https://www.gnu.org/licenses/gpl-3.0.txt (not in any wheel). Corresponding source and relink path: packet section 15. This draft states no conclusion on what the LGPL requires.\n"
        )
    else:
        w("Not applicable: no LGPL component in this artifact's lock closure.\n")
    w("## 4. Base image content\n")
    w(
        "Python base `python:3.12.15-slim-bookworm@sha256:34386ef0...07258`: Debian packages, CPython, pip and setuptools; licenses live inside the base image (TV5, gap G-SBOM-6; not read here).\n"
    )
w("## TV5 check list (real image; this draft proves nothing about the image)\n")
if art == "frontend":
    chk = [
        "C12: image architecture is linux/amd64.",
        "C4: `/app` holds only `dist` and `server.mjs`; no `node_modules`, no `lightningcss*` anywhere.",
        "Confirm whether any file in the image carries the MIT text of react, react-dom, scheduler (expected: none; this draft found none in `dist/`).",
        "Read the Node and npm license files in the base layer (`/usr/local/LICENSE` or `/usr/local/lib/node_modules/npm/LICENSE`, if present) and `/usr/share/doc/*/copyright`.",
        "C10: CycloneDX JSON image SBOM; compare its npm components with the 3 listed here.",
    ]
else:
    chk = [
        "C12: image architecture is linux/amd64.",
        "C7: list the dist-info license files in the image and compare with the 'License file(s)' column above (do they survive `uv sync --no-editable` and the `COPY --from=builder`?).",
        "C2/C3: package list equals this list ("
        + str(len(sbom["components"]))
        + " packages); no dev, build or AGPL tool packages.",
        "C8: `certifi` present; confirm its license file path.",
        "Native check: for each wheel in section 2, `find site-packages -name '*.so*'` and compare with packet section 13 (counts and names).",
    ]
    if art == "backend":
        chk += [
            "C5/C6: `psycopg.pq.__impl__` is `binary`; `psycopg_binary.libs/` has the 15 files with the sizes in packet section 12; RECORD hashes match.",
            "Source/notice survival: confirm whether any third-party notice or source offer for the 15 bundled libraries exists in the image (expected: none from the wheel).",
            "Run the replace/relink steps of packet section 15 on a disposable linux/amd64 build (NOT_RUN here).",
        ]
    chk += ["C10: CycloneDX JSON image SBOM from the real image; reconcile with this draft."]
for i, t in enumerate(chk, 1):
    w(f"{i}. {t}")
Path(out_p).write_bytes(("\n".join(L) + "\n").encode("utf-8"))
print(out_p)
