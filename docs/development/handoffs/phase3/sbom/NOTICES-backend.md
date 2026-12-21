# NOTICES draft: backend artifact (linux/amd64)

Agent-assisted TV3 note, not a human review. Draft assembled from the lock-derived SBOM and from license file names read inside the lock-hash-checked amd64 wheels. It is a draft list for review. It is not a legal notice, not legal advice and not a compliance statement.

Status: DRAFT. Release target per TV1 D2: linux/amd64 only. Image content is not verified (no Docker here); section 'TV5 check list' says what to confirm on the real image.

## 1. Runtime Python packages (from the lock, Linux, no dev group)

Count: 43. License ids are the base-note values (TV3_C_ACC_SBOM_LICENSE_PACKET.md section 3). `NOASSERTION` means the package metadata has no usable SPDX value (flags U-1..U-4); the license file name is still listed.

License files are expected at `/app/.venv/lib/python3.12/site-packages/<dist>-<version>.dist-info/` (the `licenses/` subfolder for newer wheels), copied from the wheels; whether `uv sync --no-editable` keeps them is a TV5 check.

| Component | Version | License id | License file(s) inside the wheel (dist-info) |
|---|---|---|---|
| alembic | 1.20.0 | MIT | `licenses/LICENSE` |
| annotated-doc | 0.0.5 | MIT | `licenses/LICENSE` |
| annotated-types | 0.8.0 | MIT | `licenses/LICENSE` |
| anyio | 4.15.1 | MIT | `licenses/LICENSE` |
| attrs | 26.1.0 | MIT | `licenses/LICENSE` |
| boto3 | 1.44.21 | Apache-2.0 | `LICENSE`, `NOTICE` |
| botocore | 1.44.21 | Apache-2.0 | `LICENSE.txt`, `NOTICE` |
| certifi | 2026.10.19 | MPL-2.0 | `licenses/LICENSE` |
| cffi | 2.1.1 | MIT-0 | `licenses/LICENSE` |
| click | 8.5.0 | BSD-3-Clause | `licenses/LICENSE.txt` |
| coincurve | 21.0.0 | MIT OR Apache-2.0 | `licenses/LICENSE-APACHE`, `licenses/LICENSE-MIT`, `licenses/LICENSE-cffi`, `licenses/NOTICE` |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | `licenses/LICENSE`, `licenses/LICENSE.APACHE`, `licenses/LICENSE.BSD` |
| fastapi | 0.156.4 | MIT | `licenses/LICENSE` |
| h11 | 0.16.0 | MIT | `licenses/LICENSE.txt` |
| httpcore | 1.0.9 | BSD-3-Clause | `licenses/LICENSE.md` |
| httpx | 0.28.1 | BSD-3-Clause | `licenses/LICENSE.md` |
| idna | 3.20 | BSD-3-Clause | `licenses/LICENSE.md` |
| jmespath | 1.1.0 | MIT | `LICENSE` |
| jsonschema | 4.26.0 | MIT | `licenses/COPYING` |
| jsonschema-specifications | 2025.9.1 | MIT | `licenses/COPYING` |
| mako | 1.4.3 | MIT | `licenses/LICENSE` |
| markupsafe | 3.0.4 | BSD-3-Clause | `licenses/LICENSE.txt` |
| opentelemetry-api | 1.45.2 | Apache-2.0 | `licenses/LICENSE` |
| psycopg | 3.3.6 | LGPL-3.0-only | `licenses/LICENSE.txt` |
| psycopg-binary | 3.3.6 | LGPL-3.0-only | `licenses/LICENSE.txt` |
| pycparser | 3.12 | BSD-3-Clause | `licenses/LICENSE` |
| pycryptodome | 3.24.1 | NOASSERTION | `LICENSE.rst` |
| pydantic | 2.14.1 | MIT | `licenses/LICENSE` |
| pydantic-core | 2.50.1 | MIT | `licenses/LICENSE` |
| pydantic-settings | 2.16.1 | MIT | `licenses/LICENSE` |
| python-dateutil | 2.9.0.post0 | NOASSERTION | `LICENSE` |
| python-dotenv | 1.2.4 | BSD-3-Clause | `licenses/LICENSE` |
| referencing | 0.37.0 | MIT | `licenses/COPYING` |
| rfc8785 | 0.1.4 | NOASSERTION | `LICENSE` |
| rpds-py | 2026.9.1 | MIT | `licenses/LICENSE` |
| s3transfer | 0.19.3 | NOASSERTION | `LICENSE.txt`, `NOTICE.txt` |
| six | 1.17.0 | MIT | `LICENSE` |
| sqlalchemy | 2.1.5 | MIT | `licenses/LICENSE` |
| starlette | 1.9.0 | BSD-3-Clause | `licenses/LICENSE.md` |
| typing-extensions | 4.16.0 | PSF-2.0 | `licenses/LICENSE` |
| typing-inspection | 0.4.4 | MIT | `licenses/LICENSE` |
| urllib3 | 2.8.0 | MIT | `licenses/LICENSE.txt` |
| uvicorn | 0.54.0 | BSD-3-Clause | `licenses/LICENSE.md` |

Flags: `psycopg` and `psycopg-binary` LGPL-3.0-only (see section 3); `certifi` MPL-2.0 (runtime, unmodified data file; TV1 decides notice need). First-party package `gpu-marketplace-backend` has no root repository `LICENSE` (G-LIC-3).

## 2. Native code and bundled libraries inside runtime wheels (linux/amd64 wheels opened and hash-checked against the lock)

See `TV3_C_ACC_SBOM_LICENSE_PACKET.md` sections 12 and 13 for the evidence per library. Summary for this artifact:

| Component | Native content | License text in the wheel |
|---|---|---|
| cffi 2.1.1 | own C extension `_cffi_backend`; links only libc, libpthread | MIT-0 (`LICENSE`) |
| cryptography 50.0.2 | Rust extension `_rust.abi3.so` with OpenSSL 4.0.3 statically linked (string `OpenSSL 4.0.3 29 Sep 2026`) plus Rust crates (wheel SBOM `cryptography-rust.cyclonedx.json`, 39 entries; `sbom.json`: openssl 4.0.3) | Apache-2.0 OR BSD-3-Clause (`LICENSE`, `LICENSE.APACHE`, `LICENSE.BSD`); OpenSSL 4.0.x is Apache-2.0 per upstream, its own LICENSE text is NOT in the wheel |
| pydantic-core 2.50.1 | Rust extension; 26 crates seen in the binary, 99 entries in the wheel SBOM (includes build-time crates); wheel SBOM `pydantic-core.cyclonedx.json` | MIT (`LICENSE`); crate licenses MIT, Apache-2.0, Unicode-3.0, Zlib, BSD-2-Clause, Unlicense and others as listed in the wheel SBOM; crate license texts are NOT in the wheel |
| coincurve 21.0.0 | `_libsecp256k1` (libsecp256k1 from bitcoin-core/secp256k1, vendored, sdist default ref 1ad5185cd42c0636104129fcc9f6a4bf9c67cc40) and its own `_cffi_backend` | MIT OR Apache-2.0 (`LICENSE-MIT`, `LICENSE-APACHE`, `NOTICE`, `LICENSE-cffi`); libsecp256k1 MIT (its own COPYING not in the wheel) |
| pycryptodome 3.24.1 | 42 own C extensions (`Crypto/**/*.abi3.so`); links only libc, libpthread | BSD, Public Domain (`LICENSE.rst`, `AUTHORS.rst`) |
| rpds-py 2026.9.1 | Rust extension; 6 crates seen in the binary, 17 entries in the wheel SBOM `rpds-py.cyclonedx.json` | MIT (`LICENSE`); crate licenses MIT / Apache-2.0 / Unicode-3.0 per wheel SBOM |
| markupsafe 3.0.4 | own C speedups `_speedups` | BSD-3-Clause (`LICENSE.txt`) |
| sqlalchemy 2.1.5 | own Cython extensions `sqlalchemy/**/_*_cy.*.so` | MIT (`LICENSE`, `AUTHORS`) |
| psycopg-binary 3.3.6 (with psycopg 3.3.6) | own extensions `_psycopg`, `pq` plus 15 bundled shared libraries in `psycopg_binary.libs/`: libpq (PostgreSQL 18.6 per upstream 3.3.6 build recipe), OpenSSL 3.5.8, OpenLDAP 2.6.14 (libldap, liblber), Cyrus SASL 2.1.26, MIT Kerberos 1.15.1 (4 libs), com_err 1.42.9, keyutils 1.5.8, libselinux 2.5, PCRE 8.32, libcrypt (glibc) | LGPL-3.0-only for psycopg and psycopg-binary (`licenses/LICENSE.txt`, full LGPL-3.0 text; it refers to the GNU GPL-3.0 text, https://www.gnu.org/licenses/gpl-3.0.txt, which is not shipped). The 15 bundled libraries have NO license or notice file in the wheel; per-library license and source location: packet section 12 |

## 3. LGPL-3.0 reference (backend only)

Full LGPL-3.0 text: `psycopg_binary-3.3.6.dist-info/licenses/LICENSE.txt` and `psycopg-3.3.6.dist-info/licenses/LICENSE.txt` (read from the lock-hash-checked wheels; canonical text https://www.gnu.org/licenses/lgpl-3.0.txt). GNU GPL-3.0 text, referenced by LGPL-3.0: https://www.gnu.org/licenses/gpl-3.0.txt (not in any wheel). Corresponding source and relink path: packet section 15. This draft states no conclusion on what the LGPL requires.

## 4. Base image content

Python base `python:3.12.15-slim-bookworm@sha256:34386ef0...07258`: Debian packages, CPython, pip and setuptools; licenses live inside the base image (TV5, gap G-SBOM-6; not read here).

## TV5 check list (real image; this draft proves nothing about the image)

1. C12: image architecture is linux/amd64.
2. C7: list the dist-info license files in the image and compare with the 'License file(s)' column above (do they survive `uv sync --no-editable` and the `COPY --from=builder`?).
3. C2/C3: package list equals this list (43 packages); no dev, build or AGPL tool packages.
4. C8: `certifi` present; confirm its license file path.
5. Native check: for each wheel in section 2, `find site-packages -name '*.so*'` and compare with packet section 13 (counts and names).
6. C5/C6: `psycopg.pq.__impl__` is `binary`; `psycopg_binary.libs/` has the 15 files with the sizes in packet section 12; RECORD hashes match.
7. Source/notice survival: confirm whether any third-party notice or source offer for the 15 bundled libraries exists in the image (expected: none from the wheel).
8. Run the replace/relink steps of packet section 15 on a disposable linux/amd64 build (NOT_RUN here).
9. C10: CycloneDX JSON image SBOM from the real image; reconcile with this draft.
