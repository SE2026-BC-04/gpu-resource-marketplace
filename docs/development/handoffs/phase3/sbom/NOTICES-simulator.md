# NOTICES draft: simulator artifact (linux/amd64)

Agent-assisted TV3 note, not a human review. Draft assembled from the lock-derived SBOM and from license file names read inside the lock-hash-checked amd64 wheels. It is a draft list for review. It is not a legal notice, not legal advice and not a compliance statement.

Status: DRAFT. Release target per TV1 D2: linux/amd64 only. Image content is not verified (no Docker here); section 'TV5 check list' says what to confirm on the real image.

## 1. Runtime Python packages (from the lock, Linux, no dev group)

Count: 23. License ids are the base-note values (TV3_C_ACC_SBOM_LICENSE_PACKET.md section 3). `NOASSERTION` means the package metadata has no usable SPDX value (flags U-1..U-4); the license file name is still listed.

License files are expected at `/app/.venv/lib/python3.12/site-packages/<dist>-<version>.dist-info/` (the `licenses/` subfolder for newer wheels), copied from the wheels; whether `uv sync --no-editable` keeps them is a TV5 check.

| Component | Version | License id | License file(s) inside the wheel (dist-info) |
|---|---|---|---|
| annotated-doc | 0.0.5 | MIT | `licenses/LICENSE` |
| annotated-types | 0.8.0 | MIT | `licenses/LICENSE` |
| anyio | 4.15.1 | MIT | `licenses/LICENSE` |
| certifi | 2026.10.19 | MPL-2.0 | `licenses/LICENSE` |
| cffi | 2.1.1 | MIT-0 | `licenses/LICENSE` |
| click | 8.5.0 | BSD-3-Clause | `licenses/LICENSE.txt` |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | `licenses/LICENSE`, `licenses/LICENSE.APACHE`, `licenses/LICENSE.BSD` |
| fastapi | 0.156.4 | MIT | `licenses/LICENSE` |
| h11 | 0.16.0 | MIT | `licenses/LICENSE.txt` |
| httpcore | 1.0.9 | BSD-3-Clause | `licenses/LICENSE.md` |
| httpx | 0.28.1 | BSD-3-Clause | `licenses/LICENSE.md` |
| idna | 3.20 | BSD-3-Clause | `licenses/LICENSE.md` |
| opentelemetry-api | 1.45.2 | Apache-2.0 | `licenses/LICENSE` |
| pycparser | 3.12 | BSD-3-Clause | `licenses/LICENSE` |
| pydantic | 2.14.1 | MIT | `licenses/LICENSE` |
| pydantic-core | 2.50.1 | MIT | `licenses/LICENSE` |
| pydantic-settings | 2.16.1 | MIT | `licenses/LICENSE` |
| python-dotenv | 1.2.4 | BSD-3-Clause | `licenses/LICENSE` |
| rfc8785 | 0.1.4 | NOASSERTION | `LICENSE` |
| starlette | 1.9.0 | BSD-3-Clause | `licenses/LICENSE.md` |
| typing-extensions | 4.16.0 | PSF-2.0 | `licenses/LICENSE` |
| typing-inspection | 0.4.4 | MIT | `licenses/LICENSE` |
| uvicorn | 0.54.0 | BSD-3-Clause | `licenses/LICENSE.md` |

Flags: `psycopg` and `psycopg-binary` LGPL-3.0-only (see section 3); `certifi` MPL-2.0 (runtime, unmodified data file; TV1 decides notice need). First-party package `gpu-marketplace-simulator` has no root repository `LICENSE` (G-LIC-3).

## 2. Native code and bundled libraries inside runtime wheels (linux/amd64 wheels opened and hash-checked against the lock)

See `TV3_C_ACC_SBOM_LICENSE_PACKET.md` sections 12 and 13 for the evidence per library. Summary for this artifact:

| Component | Native content | License text in the wheel |
|---|---|---|
| cffi 2.1.1 | own C extension `_cffi_backend`; links only libc, libpthread | MIT-0 (`LICENSE`) |
| cryptography 50.0.2 | Rust extension `_rust.abi3.so` with OpenSSL 4.0.3 statically linked (string `OpenSSL 4.0.3 29 Sep 2026`) plus Rust crates (wheel SBOM `cryptography-rust.cyclonedx.json`, 39 entries; `sbom.json`: openssl 4.0.3) | Apache-2.0 OR BSD-3-Clause (`LICENSE`, `LICENSE.APACHE`, `LICENSE.BSD`); OpenSSL 4.0.x is Apache-2.0 per upstream, its own LICENSE text is NOT in the wheel |
| pydantic-core 2.50.1 | Rust extension; 26 crates seen in the binary, 99 entries in the wheel SBOM (includes build-time crates); wheel SBOM `pydantic-core.cyclonedx.json` | MIT (`LICENSE`); crate licenses MIT, Apache-2.0, Unicode-3.0, Zlib, BSD-2-Clause, Unlicense and others as listed in the wheel SBOM; crate license texts are NOT in the wheel |

The simulator closure contains no `psycopg`, no `psycopg-binary`, no LGPL package and no database library.

## 3. LGPL-3.0 reference

Not applicable: no LGPL component in this artifact's lock closure.

## 4. Base image content

Python base `python:3.12.15-slim-bookworm@sha256:34386ef0...07258`: Debian packages, CPython, pip and setuptools; licenses live inside the base image (TV5, gap G-SBOM-6; not read here).

## TV5 check list (real image; this draft proves nothing about the image)

1. C12: image architecture is linux/amd64.
2. C7: list the dist-info license files in the image and compare with the 'License file(s)' column above (do they survive `uv sync --no-editable` and the `COPY --from=builder`?).
3. C2/C3: package list equals this list (23 packages); no dev, build or AGPL tool packages.
4. C8: `certifi` present; confirm its license file path.
5. Native check: for each wheel in section 2, `find site-packages -name '*.so*'` and compare with packet section 13 (counts and names).
6. C10: CycloneDX JSON image SBOM from the real image; reconcile with this draft.
