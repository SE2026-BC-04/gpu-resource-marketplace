# TV3 C-ACC: artifact-specific SBOM and license packet

Agent-assisted TV3 note, not a human review. It is not an approval, a waiver, a legal sign-off or a landing decision. It states no compliance conclusion. There is no public image release until TV1 resolves the open items in section 8.

| Field | Value |
|---|---|
| Delivery | C-ACC (legacy C05C), extension of `TV3_C_ACC_DEPENDENCY_LICENSE_SECRET.md` (the "base note") |
| Candidate | branch `wip/tv3-w50-sbom`, base `250170ad` |
| Run date | 2026-12-21 (W58 update: sections 12 to 16, branch `wip/tv3-w58-sbom`, base `a49fad0b`) |
| Decision it serves | TV1 DEC-P3-CACC-DISPOSITION-03 D2 (PR 338 comment 7905572099): locked `psycopg` / `psycopg-binary` stay for MVP development and testing; for release or distribution TV3 owns an artifact-specific SBOM and license packet; TV5 later checks the real image contents |
| Scope | docs only. No lock file, Dockerfile, compose file, workflow, `src` file or the crosswalk was changed |

Method limits, stated once. Python package versions come from `py -3.13 -m uv export --frozen --no-dev --no-emit-project --no-hashes --offline` on the committed locks (so they equal the lock). License values come from the base note, section 2, which read lock-exact installed metadata. The only network use was one download of the public file `psycopg_binary-3.3.6-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` from `files.pythonhosted.org` (public URL taken from `backend/uv.lock`; nothing about the project or user was sent). Its SHA-256 `1679a1cb...85de` equals the lock hash. It was unpacked in a scratch directory outside the repository and read statically; no code in it was run. No Docker daemon exists on this machine, so no image was built or inspected (section 9).

## 1. Shipped artifacts defined in the repository

`git ls-files | grep -i dockerfile` returns three Dockerfiles. The compose files add two more base images that are used as-is.

| ID | Artifact | Defined by | Built or pulled |
|---|---|---|---|
| A1 | Backend image (one image, used for the API and Manager services) | `backend/Dockerfile`; `compose.yaml` lines 27-30 (build context `./backend`), 49; `compose.deploy.yaml` lines 42 and 58 (`GPM_DEPLOY_BACKEND_IMAGE`) | built from the Dockerfile |
| A2 | Simulator image | `simulator/Dockerfile`; `compose.yaml` lines 68-71 (context `./simulator`); `compose.deploy.yaml` line 79 | built from the Dockerfile |
| A3 | Frontend image | `frontend/Dockerfile`; `compose.yaml` lines 5-8 (context `./frontend`); `compose.deploy.yaml` line 29 | built from the Dockerfile |
| A4 | PostgreSQL image | `compose.yaml` line 80, `compose.deploy.yaml` line 90: `postgres:16.15-bookworm@sha256:0ea6700a...` | pulled, not built here; third-party content, only named below |
| A5 | SeaweedFS image | `storage/s3-compat/compose.yaml` line 10: `chrislusf/seaweedfs:4.57@sha256:ac75168c...` | pulled; test and compatibility gate only, not in `compose.deploy.yaml` |

The test compose files (`compose.test.yaml`, `compose.manager-test.yaml`, `compose.r11-*.yaml`, `compose.simulator-*.yaml`) reuse the same three application images by tag. `ci-cd.yml` builds and archives exactly three images with a provenance JSON (`image-provenance.json`, lines 1060-1375); it produces no SBOM, no license report and no notice file. A4 and A5 are listed so TV5 can scope them; this packet does not inventory them.

## 2. Per-artifact build facts

Digests are copied as written in the Dockerfiles.

| Item | A1 Backend | A2 Simulator | A3 Frontend |
|---|---|---|---|
| Base image, both stages | `python:3.12.15-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258` (lines 1 and 15) | same digest (lines 1 and 10) | `node:24.22.0-bookworm-slim@sha256:a5f4366e834695d5f363b920c104953a535d3a9864d1bdf74566a0ebe01daee5` (lines 3 and 14) |
| Tool installed in the build stage | `python -m pip install --no-cache-dir "uv==0.13.4"` (line 8), no hash check | same (line 5) | none beyond `npm` in the base |
| Install step | `uv sync --frozen --no-dev --no-editable` (line 13) | same (line 8) | `npm ci` (line 8, full install including dev), then `npm run build` (line 12) |
| Lock file feeding it | `backend/uv.lock` (copied line 9 with `pyproject.toml`) | `simulator/uv.lock` (line 6) | `frontend/package-lock.json` (line 7) |
| Runtime-only filtering | `--no-dev` drops the dev group (`pytest`, `pyyaml` and their closure; `httpx` is also a runtime dependency so it stays). `--frozen` forbids re-resolving. Marker filtering: `tzdata` is win32-only and absent on Linux | `--no-dev` drops `pytest` and its closure | the filter is by copy, not by install: the runtime stage copies only `/app/dist` and `server.mjs` (lines 18-19); no `node_modules` reaches the runtime stage |
| What the runtime stage receives from the build stage | `/app/.venv`, `/app/migrations`, `/app/alembic.ini` (lines 22-24). `uv`, `pip` caches and the `setuptools` build environment are not copied | `/app/.venv` only (line 13) | `/app/dist` only (line 18) |
| Context exclusions | `backend/.dockerignore` excludes `tests`, `.venv`, `.env*` | `simulator/.dockerignore` excludes `.venv`, `.env*` | `frontend/.dockerignore` excludes `node_modules`, `dist`, `.env*` |
| Run user and entry | `10001:10001`, `python -m gpu_marketplace.api` | `10001:10001`, `python -m gpu_marketplace_simulator` | `node`, `node server.mjs` |
| OS packages added by the Dockerfile | none (no `apt-get`) | none | none |

Consequence for scope: the OS-level content of each runtime image is exactly the content of the pinned base digest plus the files above. Debian packages in the base (for example `libc6`, `libssl3`, `zlib`) carry their own licenses in `/usr/share/doc/*/copyright` inside the base image; they are not listed here (NOT_RUN, section 9).

## 3. A1 Backend runtime package list

Source: `backend/uv.lock`, runtime closure after `--no-dev` (44 entries, 43 on Linux because `tzdata` carries marker `sys_platform == 'win32'`). Licenses are the base-note values; flags refer to base note section 2.1.

| License | Packages (version) |
|---|---|
| MIT (20) | alembic 1.20.0, annotated-doc 0.0.5, annotated-types 0.8.0, anyio 4.15.1, attrs 26.1.0, fastapi 0.156.4, h11 0.16.0, jmespath 1.1.0, jsonschema 4.26.0, jsonschema-specifications 2025.9.1, mako 1.4.3, pydantic 2.14.1, pydantic-core 2.50.1, pydantic-settings 2.16.1, referencing 0.37.0, rpds-py 2026.9.1, six 1.17.0, sqlalchemy 2.1.5, typing-inspection 0.4.4, urllib3 2.8.0 |
| BSD-3-Clause (9) | click 8.5.0, httpcore 1.0.9, httpx 0.28.1, idna 3.20, markupsafe 3.0.4, pycparser 3.12, python-dotenv 1.2.4, starlette 1.9.0, uvicorn 0.54.0 |
| Apache-2.0 (4) | boto3 1.44.21, botocore 1.44.21, opentelemetry-api 1.45.2, tzdata 2026.5 (win32 only, not on Linux) |
| Apache-2.0 OR BSD-3-Clause (1) | cryptography 50.0.2 |
| MIT OR Apache-2.0 (1) | coincurve 21.0.0 |
| MIT-0 (1) | cffi 2.1.1 |
| PSF-2.0 (1) | typing-extensions 4.16.0 |
| LGPL-3.0-only (2, flag L-1) | psycopg 3.3.6, psycopg-binary 3.3.6 |
| MPL-2.0 (1, flag L-2) | certifi 2026.10.19 |
| non-SPDX or missing (4, flags U-1..U-4) | rfc8785 0.1.4, python-dateutil 2.9.0.post0, pycryptodome 3.24.1, s3transfer 0.19.3 |

Plus the first-party package `gpu-marketplace-backend` 0.1.0, installed non-editable, and the copied `migrations/` and `alembic.ini` (first-party; the repository has no root `LICENSE`, base note P-1 and G-LIC-3).

Wheels that contain native code and may bundle their own libraries (not opened here, NOT_RUN): `cryptography` (statically linked OpenSSL in its wheel), `coincurve` (bundled libsecp256k1), `cffi`, `pycryptodome`, `pydantic-core` and `rpds-py` (Rust crates compiled in), `markupsafe`, `sqlalchemy` (optional C extensions). Their bundled-component licenses are a TV3 gap (G-SBOM-4).

## 4. A2 Simulator runtime package list

Source: `simulator/uv.lock`, runtime closure after `--no-dev` (23 packages, same versions as A1 where shared): MIT 9 (annotated-doc, annotated-types, anyio, fastapi, h11, pydantic, pydantic-core, pydantic-settings, typing-inspection); BSD-3-Clause 8 (click, httpcore, httpx, idna, pycparser, python-dotenv, starlette, uvicorn); Apache-2.0 1 (opentelemetry-api); Apache-2.0 OR BSD-3-Clause 1 (cryptography 50.0.2); MIT-0 1 (cffi); PSF-2.0 1 (typing-extensions); MPL-2.0 1 (certifi 2026.10.19, flag L-2); missing field 1 (rfc8785 0.1.4, flag U-1). The simulator closure contains no `psycopg`, no `psycopg-binary`, no LGPL package, no database library and no chain library.

## 5. A3 Frontend: what is shipped versus build-only

The runtime stage holds the Node base, `dist/` and `server.mjs` (a first-party server importing only `node:http`, `node:fs`, `node:path`, `node:url`). It has no `node_modules`, so no npm package is installed in the runtime image as a package.

| Group | Packages | In the runtime image |
|---|---|---|
| Code compiled into `dist/` by Vite | `react` 19.3.1 and `react-dom` 19.3.1 (MIT) and whatever of their closure the bundler inlines, plus first-party sources | yes, as bundled text inside `dist/*.js`. Which npm packages are actually inlined is NOT_RUN (needs the built bundle or a bundler license plugin) |
| Build tooling | `vite` 8.3.7, `@vitejs/plugin-react` 6.1.2 (MIT), `typescript` 5.9.3, `@types/*`, test tooling (`@playwright/test` 1.64.1 and others) | no |
| `lightningcss` 1.33.0 and 11 platform binaries (12 packages, MPL-2.0, flag L-3) | `frontend/package-lock.json` entry `node_modules/lightningcss` (line 1229), reached from `vite` (line 1937 lists it as a dependency) | build stage only. Not copied: the runtime stage copies `/app/dist` and `server.mjs` only (`frontend/Dockerfile` lines 18-19). That the CSS output in `dist/` embeds no lightningcss code is expected (it is a compiler) but not measured (NOT_RUN) |
| Node base-image content | the `node` binary and the npm tool under `/usr/local/lib/node_modules/npm` | yes (part of the base digest). Node and npm license files are inside the base image; TV5 reads them |

The base note flags 53 npm packages as non-dev in the lock; that is a lock-flag count, not an image content count. For this image the Dockerfile, not the lock flag, decides, and it copies none of them.

## 6. Build-only and tool-only components, with evidence

### 6.1 AGPL tool lock is not in any runtime image

`slither-analyzer` 0.11.6 (AGPL-3.0), `crytic-compile` 0.4.2 (AGPL-3.0-only) and `solc-select` 1.2.0 (AGPL text, no SPDX field) are in exactly one lock: `contracts/tools/static-analysis/requirements.lock`, at lines 637 (`crytic-compile==0.4.2`), 1721 (`slither-analyzer==0.11.6`) and 1725 (`solc-select==1.2.0`). They are tool-lock only.

Evidence that no runtime image takes them:

| Check | Result |
|---|---|
| `grep -i -E "slither|crytic|solc"` on `backend/uv.lock`, `simulator/uv.lock`, `frontend/package-lock.json`, `backend/pyproject.toml`, `simulator/pyproject.toml`, the three Dockerfiles and all `compose*.yaml` | 0 matches |
| `git grep -n -i -E "slither|crytic|solc" -- '*Dockerfile*' 'compose*'` | 0 matches |
| Build contexts | `./backend`, `./simulator`, `./frontend` (`compose.yaml` lines 8, 30, 71). `contracts/` is outside every build context, and the Dockerfiles `COPY` only paths inside their own context |
| Install commands | `backend/Dockerfile` line 13 and `simulator/Dockerfile` line 8 install from their own `uv.lock` only; no `pip install -r` and no `--with` appears in any Dockerfile |

This shows the repository inputs. It does not inspect a built image; TV5 must run the commands in section 10 (C1 to C3) on the real image.

### 6.2 Other build-only or tool-only items

| Item | Where | Why not in the runtime image |
|---|---|---|
| `uv` 0.13.4 (license not read here) | builder stage, `pip install` | the runtime stage copies only `/app/.venv` and migrations; `uv` lives in the builder's site-packages |
| `setuptools>=75,<81` | build backend named in `pyproject.toml`, used in an isolated build environment during `uv sync --no-editable` | not part of the lock and not copied. The base image's own `pip` and `setuptools` remain in the Python base layer (part of the pinned digest) |
| `pytest`, `pyyaml`, `colorama` and the dev closure | dev groups | removed by `--no-dev` |
| `lightningcss` (MPL-2.0), `vite`, `typescript`, Playwright | frontend build stage | not copied (section 5) |
| `storage/s3-compat/uv.lock` | S3 compatibility gate | not in any Dockerfile; separate lock. `boto3` and `botocore` 1.44.21 are also runtime dependencies of A1 through `backend/uv.lock` |

### 6.3 Runtime certifi (MPL-2.0) versus build-only lightningcss

| | `certifi` 2026.10.19 | `lightningcss` 1.33.0 (12 packages) |
|---|---|---|
| License | MPL-2.0 | MPL-2.0 |
| In A1 runtime | yes (via the HTTP client and AWS client stack) | no |
| In A2 runtime | yes (via `httpx`) | no |
| In A3 runtime | no | no (build stage only) |
| What is shipped | a CA certificate bundle data file and Python glue, used unmodified | nothing, if section 10 C4 confirms it is absent from the final filesystem |
| Packet consequence | the license text is inside the installed distribution's `dist-info`; whether an extra notice is needed is a TV1 question | none for the image, subject to C4 |

TV5 checks the two separately, as the decision says. This packet does not decide either.

## 7. psycopg and psycopg-binary

### 7.1 What the image really installs

`backend/pyproject.toml` line 14 requires `psycopg[binary]>=3.2,<4`. `backend/uv.lock` locks both `psycopg` 3.3.6 (pure Python wheel `py3-none-any`, lock lines 431-442) and `psycopg-binary` 3.3.6 (line 450 onward), and the `binary` extra pulls the second one with marker `implementation_name != 'pypy'` (lock lines 444-447). `uv sync --frozen --no-dev` installs the project's locked runtime closure, so the Backend image (A1) installs **both** `psycopg` and `psycopg-binary`. It does not install pure `psycopg` alone.

The Python base image is Debian bookworm slim and the Dockerfile adds no OS package, so the Dockerfile installs no system `libpq`; the wheel's bundled `libpq` is what `psycopg` is expected to load (inferred from the Dockerfile content, not confirmed on an image: NOT_RUN, command C5). A2 (Simulator) and A3 (Frontend) install neither package.

For a Linux amd64 image the lock offers wheel `cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64`; for arm64 it offers `manylinux_2_27_aarch64.manylinux_2_28_aarch64`. Only the amd64 wheel was read here. The arm64 wheel's contents are NOT_RUN. CI runs on `ubuntu-24.04` runners, so amd64 is the expected target; that is an assumption to confirm (G-SBOM-3).

### 7.2 What the amd64 wheel bundles (read from the wheel)

Wheel `psycopg_binary-3.3.6-...manylinux_2_17_x86_64.whl`, 5,235,723 bytes, SHA-256 `1679a1cb93fbe5a6d1fd58d82cbddcc6fcb8c61446ba7cae6eb2a7b19bc585de` (equals the lock). Metadata: `License-Expression: LGPL-3.0-only`, `License-File: LICENSE.txt` (the LGPL-3.0 text, 7,652 bytes, at `psycopg_binary-3.3.6.dist-info/licenses/LICENSE.txt`).

Own code: `_psycopg.cpython-312-x86_64-linux-gnu.so` (812,681 bytes), `pq.cpython-312-x86_64-linux-gnu.so` (353,985 bytes), and the Cython-produced C sources `_psycopg.c`, `pq.c`, `types/numutils.c` shipped inside the wheel, plus `__init__.py`, `_uuid.py`, `version.py`, `_psycopg.pyi`.

Bundled shared libraries in `psycopg_binary.libs/` (15 files, names carry the auditwheel hash suffix):

| File | Size (bytes) | Component | Version evidence | Upstream license (taken from general knowledge of the upstream project, not from the wheel) |
|---|---|---|---|---|
| `libpq-e9b5c9ac.so.5.18` | 420,153 | PostgreSQL client library | soname file name `5.18`; no version string extracted | PostgreSQL License (permissive) |
| `libssl-8bd944e8.so.3` | 1,180,057 | OpenSSL | same build as libcrypto (not separately read) | Apache-2.0 (OpenSSL 3.x) |
| `libcrypto-2d1629ee.so.3` | 6,502,249 | OpenSSL | embedded string `OpenSSL 3.5.8 25 Aug 2026` | Apache-2.0 (OpenSSL 3.x) |
| `libldap-7c3a4b12.so.2.0.200` | 447,321 | OpenLDAP client | embedded string contains `OpenLDAP`; soname `2.0.200` | OpenLDAP Public License |
| `liblber-a44a5afb.so.2.0.200` | 60,977 | OpenLDAP | soname `2.0.200` | OpenLDAP Public License |
| `libsasl2-84219a89.so.3.0.0` | 142,953 | Cyrus SASL | string `2.1.26`; wheel SBOM names `cyrus-sasl-lib 2.1.26-24.el7_9` | BSD-style (Cyrus license) |
| `libgssapi_krb5-497db0c6.so.2.2` | 357,505 | MIT Kerberos | string `krb5-1.15.1`; wheel SBOM names `krb5-libs 1.15.1-55.el7_9` | MIT-style Kerberos license |
| `libkrb5-fcafa220.so.3.3` | 1,039,441 | MIT Kerberos | same | same |
| `libk5crypto-b1f99d5c.so.3.1` | 224,057 | MIT Kerberos | same | same |
| `libkrb5support-d0bcff84.so.0.1` | 80,977 | MIT Kerberos | same | same |
| `libcom_err-2abe824b.so.2.1` | 17,497 | e2fsprogs com_err | wheel SBOM `libcom_err 1.42.9-19.el7` | MIT-style |
| `libkeyutils-dfe70bd6.so.1.5` | 17,913 | keyutils | wheel SBOM `keyutils-libs 1.5.8-3.el7` | LGPL-2.1-or-later (to be read from upstream) |
| `libselinux-0922c95c.so.1` | 186,537 | SELinux library | wheel SBOM `libselinux 2.5-15.el7` | public domain (to be read from upstream) |
| `libpcre-9513aab5.so.1.2.0` | 406,817 | PCRE 1 | wheel SBOM `pcre 8.32-17.el7` | BSD-3-Clause (to be read from upstream) |
| `libcrypt-bc2db45e.so.1` | 221,657 | crypt library | no version string found | LGPL-2.1-or-later in common builds (to be read from upstream) |

The wheel also carries `psycopg_binary-3.3.6.dist-info/sboms/auditwheel.cdx.json` (CycloneDX 1.4, produced by auditwheel 6.7.0). It names only libraries that auditwheel grafted from the build host's RPM database: `cyrus-sasl-lib`, `libselinux`, `krb5-libs`, `pcre`, `keyutils-libs`, `libcom_err`, all CentOS 7 packages. It names no `libpq`, `openssl`, `openldap` or `libcrypt` component and gives no license value for any entry. It is partial evidence, not a complete component list. The license column above must be checked against upstream license files (G-SBOM-2). Two entries (`libkeyutils`, `libcrypt`) may be LGPL themselves, so a weak-copyleft duty may cover more than psycopg's own code; this is unverified.

License files that travel inside the wheel today: the LGPL-3.0 text only. No notice or license file for PostgreSQL, OpenSSL, OpenLDAP, Cyrus SASL, Kerberos or the others is in the wheel (the file list has no `notice`, `copying` or per-library license file).

### 7.3 License texts and notices that would have to travel with an image that contains the wheel

This lists what an owner would need to decide on. It is not advice on what the law requires.

| Item | Source of the text | Present in the wheel | Present in the image today |
|---|---|---|---|
| LGPL-3.0 text (and, because LGPL-3.0 builds on it, the GPL-3.0 text) | `dist-info/licenses/LICENSE.txt` (LGPL-3.0); the GPL-3.0 text is referenced by the LGPL text, not shipped | LGPL-3.0 yes; GPL-3.0 no | LGPL-3.0 inside the image `dist-info` if the files are not stripped (NOT_RUN); GPL-3.0 text not known |
| `psycopg` (pure Python, LGPL-3.0-only) license file | `dist-info/licenses` of the `psycopg` wheel (not downloaded here) | n/a | NOT_RUN |
| Copyright and license notices for each bundled library in 7.2 (PostgreSQL, OpenSSL, OpenLDAP, Cyrus SASL, MIT Kerberos, com_err, keyutils, libselinux, PCRE, libcrypt) | upstream source packages or the build-host RPM sources; not supplied by the wheel | no | no known copy |
| Third-party notice file for the image as a whole (all A1 packages) | assembled from each package's `dist-info/licenses` | n/a | none exists in the repository or in CI output |
| Debian base-layer notices (`/usr/share/doc/*/copyright`) | inside the pinned base digest | n/a | expected in the base layer (NOT_RUN to confirm) |

### 7.4 LGPL source and relinking obligation, and ways it could be supplied

The LGPL-3.0 text (section 4, "Combined Works") asks the distributor of a combined work, among other things, to give notice of use and a copy of the license, and to let the recipient replace the library with a modified version (relinking, or an equivalent such as a swappable shared library), with the corresponding source of the library available. Here the library is used by dynamic import: Python imports the `psycopg_binary` extension modules, which load shared objects from `psycopg_binary.libs/`, and `psycopg` pure Python is itself replaceable text. Whether and how each duty applies to this image is a legal question for the owner. The options below are mechanisms only; none is chosen here.

| Option | What it would mean in practice | Evidence needed |
|---|---|---|
| O1. Keep the wheel replaceable and say so | The image keeps `psycopg_binary` as separate shared objects in the venv (as built); a notice states the library, its license and how to swap it (for example by rebuilding the image from the repository with another wheel) | section 10 commands showing the files are present and unmodified in the image |
| O2. Written offer or published source | Publish or attach the corresponding source: the `psycopg` source distribution (`psycopg-3.3.6.tar.gz`, lock hash `c081f225...07d2`) and the matching `psycopg_binary` source (the wheel already contains the C files), plus upstream sources for the bundled libraries (libpq 5.18 line, OpenSSL 3.5.8, OpenLDAP, Cyrus SASL, Kerberos and others) at the versions in 7.2 | exact source versions for each bundled library (G-SBOM-2) |
| O3. Provide the build recipe | The repository holds the Dockerfile, the hashed `uv.lock` and the build inputs; the image can be rebuilt from them. State that rebuilding with a different `psycopg-binary` version is possible | a rebuild that yields the same package set (NOT_RUN: no Docker here) |
| O4. Use a system `libpq` instead of the bundled copy | Install `psycopg` without the `binary` extra and add Debian `libpq5` in the runtime stage; the LGPL part is then pure `psycopg`, and the C libraries are Debian packages with their own notices. This changes `backend/pyproject.toml`, `backend/uv.lock` and the Dockerfile; it is a design option only and outside this docs-only task | a TV1 change decision and a new lock |
| O5. Use a different build for release only | Keep `psycopg[binary]` for development and testing as TV1 decided (D2) and define a separate release artifact | a TV1 decision |

No option is recommended. TV1 owns the choice.

## 8. Gaps

| ID | Gap | Owner | State |
|---|---|---|---|
| G-SBOM-1 | No machine-readable image SBOM (SPDX or CycloneDX) exists for A1, A2, A3; CI produces provenance only | TV5 (produce on the real image), TV1 (decide format) | OPEN |
| G-SBOM-2 | License and exact version of every library bundled in the `psycopg-binary` wheel are not read from upstream license files; the wheel's own SBOM is partial (6 of 15 libraries named, none with a license; `libpq`, OpenSSL, OpenLDAP, `libcrypt` absent) | TV3 | PARTIAL (W58, section 12.2): versions and source locations recorded for all 15 files; license text read for 10 of 15; 5 not read |
| G-SBOM-3 | The arm64 `psycopg-binary` wheel was not opened; the target architecture of the release image is not recorded | TV3 (read wheel), TV1 (record architecture) | CLOSED by decision D2 (linux/amd64 only; arm64 out of release scope; TV5 verifies C12) |
| G-SBOM-4 | Bundled native components of other runtime wheels (`cryptography`, `coincurve`, `pycryptodome`, `cffi`, `pydantic-core`, `rpds-py`) not inventoried | TV3 | DONE for the listed wheels (W58, section 13) |
| G-SBOM-5 | Which npm packages end up inlined in the built `dist/` is not measured | TV3 (needs a built bundle), TV5 | DONE by measurement (W58, section 14); TV5 re-measures on the image |
| G-SBOM-6 | Base image content: Debian packages and bundled Python or Node tools (`pip`, `setuptools`, `npm`) and their licenses | TV5 | OPEN |
| G-SBOM-7 | No third-party notice file or license bundle is assembled for any image; whether `dist-info` license files survive in the image is not confirmed | TV3 (draft notice list), TV5 (check) | DRAFT notice bundles in `sbom/` (W58, section 16); survival of license files in images NOT confirmed (TV5) |
| G-LGPL-1 | Choice among options O1 to O5, and whether the LGPL source, notice and relinking duties are met, including for libraries that may themselves be LGPL (`libkeyutils`, `libcrypt`) | TV1 (owner; legal review is outside TV3) | OPEN |
| G-REL-1 | No public image release until G-LGPL-1, G-SBOM-1, G-SBOM-2 and the TV5 checks are resolved | TV1 | OPEN, by decision D2 |
| G-AGPL-1 | Confirm on the built images that the AGPL tool-lock packages are absent (inputs show absence; no image was inspected) | TV5 | OPEN |
| G-MPL-1 | `certifi` (runtime) and `lightningcss` (build-only) checked separately on the real images; MPL notice need decided | TV5 (check), TV1 (decide) | OPEN |
| G-DEP-2 | `uv==0.13.4` installed by `pip` without hashes; base images not scanned | TV1, TV5 | OPEN (from the base note) |
| G-LIC-1, G-LIC-2, G-LIC-3 | allowed-license list, MPL acceptance, repository `LICENSE` file | TV1 | OPEN (from the base note) |

## 9. NOT_RUN

| Item | Reason |
|---|---|
| `docker build` of A1, A2, A3 | Docker is not installed on this machine |
| Image layer inspection, file listing of the final filesystem, `docker history` | no Docker |
| Image SBOM tools (for example `syft`, `docker sbom`, `trivy image --format cyclonedx`) | not installed and no image to scan |
| Image vulnerability scan, secret scan and history scan | no image, no scanner (also NOT_RUN in the base note) |
| Reading the arm64 `psycopg-binary` wheel | out of release scope by D2 (amd64 only); not downloaded. The pure `psycopg` wheel was read in W58 (license file `LICENSE.txt`, 7,652 bytes) |
| Upstream license text of each bundled native library | W58: read for PostgreSQL, OpenSSL, OpenLDAP, Cyrus SASL, MIT Kerberos (and libsecp256k1); NOT_RUN for com_err, keyutils, libselinux, PCRE and glibc libcrypt (no source RPM or tarball unpacked) |
| Native components of `cryptography`, `coincurve` and the other native wheels | W58: opened and inventoried (section 13) |
| Built `dist/` bundle inspection | W58: built and measured on the Windows host (section 14); NOT_RUN on the real image (TV5) |
| Base image Debian, Python and Node tool license inventory | needs the pulled base image |
| Tests, ruff, pytest | docs-only change; not applicable |
| O1 replacement trial and rebuild (D2) | W58: NOT_RUN: Windows host, no Docker, no Linux build; steps in section 15 |
| Official CycloneDX 1.5 JSON schema validation of `sbom/*.cdx.json` | PASS on 2026-12-21 for all three lock-derived JSON files; official schema source, pinned revision and SHA-256 are in `sbom/README.md` section 5. This is not image SBOM validation. |
| Source RPMs and tarballs of the bundled libraries | NOT_RUN: only reachability was checked and five license files were read (section 12.2) |

## 10. Commands TV5 can run on the real images

Replace `IMG_BACKEND`, `IMG_SIM`, `IMG_FRONT` with the image references under test (digests for deploy images). All commands are read-only. `--entrypoint` is used so the application does not start.

```
# C1: AGPL tool packages absent from every runtime image (expect no output)
for I in IMG_BACKEND IMG_SIM IMG_FRONT; do
  docker run --rm --entrypoint sh "$I" -c 'find / -xdev \( -iname "*slither*" -o -iname "*crytic*" -o -iname "*solc_select*" -o -iname "*solc-select*" \) 2>/dev/null'
done

# C2: Python package list per Python image; compare with sections 3 and 4 (A1 expects 43, A2 expects 23)
docker run --rm --entrypoint /app/.venv/bin/python IMG_BACKEND -c "import importlib.metadata as m; [print(d.metadata['Name'], d.version, d.metadata.get('License-Expression') or d.metadata.get('License') or '') for d in sorted(m.distributions(), key=lambda d: d.metadata['Name'].lower())]"
docker run --rm --entrypoint /app/.venv/bin/python IMG_SIM -c "import importlib.metadata as m; [print(d.metadata['Name'], d.version) for d in sorted(m.distributions(), key=lambda d: d.metadata['Name'].lower())]"

# C3: no dev, build or tool packages in the runtime venvs (expect [])
docker run --rm --entrypoint /app/.venv/bin/python IMG_BACKEND -c "import importlib.metadata as m; print([d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower() in ('pytest','pyyaml','colorama','uv','slither-analyzer','crytic-compile','solc-select')])"
docker run --rm --entrypoint /app/.venv/bin/python IMG_SIM -c "import importlib.metadata as m; print([d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].lower() in ('pytest','colorama','uv','slither-analyzer','crytic-compile','solc-select')])"

# C4: frontend runtime has no node_modules and no lightningcss (expect: dist and server.mjs only; empty find; ls error)
docker run --rm --entrypoint sh IMG_FRONT -c 'ls -A /app; find / -xdev -iname "lightningcss*" 2>/dev/null; ls /app/node_modules 2>&1'

# C5: which libpq psycopg uses, and the bundled libraries (A1); expect pq impl "binary"
docker run --rm --entrypoint /app/.venv/bin/python IMG_BACKEND -c "import psycopg, psycopg_binary, psycopg.pq as pq; print(psycopg.__version__, psycopg_binary.__version__, pq.__impl__, pq.version())"
docker run --rm --entrypoint sh IMG_BACKEND -c 'ls -l /app/.venv/lib/python3.12/site-packages/psycopg_binary.libs; ldd /app/.venv/lib/python3.12/site-packages/psycopg_binary/pq.cpython-312-x86_64-linux-gnu.so; ls /usr/lib/x86_64-linux-gnu | grep -i -E "libpq|libssl|libcrypto|libldap|libsasl|libkrb5|libgssapi"'

# C6: wheel files unmodified in the image (compare with RECORD)
docker run --rm --entrypoint sh IMG_BACKEND -c 'cd /app/.venv/lib/python3.12/site-packages && sha256sum psycopg_binary.libs/* && cat psycopg_binary-3.3.6.dist-info/RECORD'

# C7: license and notice files that survive in the image (expect the LGPL text for psycopg and psycopg-binary)
docker run --rm --entrypoint sh IMG_BACKEND -c 'find /app/.venv/lib/python3.12/site-packages -ipath "*dist-info*" \( -iname "LICENSE*" -o -iname "COPYING*" -o -iname "NOTICE*" \) | sort'

# C8: certifi in the runtime images (A1 and A2 present; A3 has no Python)
docker run --rm --entrypoint /app/.venv/bin/python IMG_BACKEND -c "import certifi; print(certifi.__version__, certifi.where())"
docker run --rm --entrypoint /app/.venv/bin/python IMG_SIM -c "import certifi; print(certifi.__version__, certifi.where())"

# C9: base image OS packages and their notices (A1, A2, A3)
docker run --rm --entrypoint sh IMG_BACKEND -c 'dpkg-query -W -f="${Package} ${Version}\n"; ls /usr/share/doc | wc -l'

# C10: image SBOM (tool installed by TV5, not by this packet); compare each component list with sections 3 to 5
syft IMG_BACKEND -o cyclonedx-json > backend.cdx.json
syft IMG_SIM -o cyclonedx-json > simulator.cdx.json
syft IMG_FRONT -o cyclonedx-json > frontend.cdx.json

# C11: which npm packages are inlined in the built bundle (after npm ci and npm run build in frontend/)
grep -o -E "react(-dom)?@[0-9.]+|Copyright[^*]{0,60}" dist/assets/*.js | sort -u | head

# C12: architecture of the image under test; match it to section 7.1
docker image inspect IMG_BACKEND --format '{{.Architecture}} {{.Os}}'
```

C5 and C6 also settle the open question in 7.1: if `pq.__impl__` prints `binary`, the bundled `libpq` is in use.

## 11. Row text for the crosswalk (not applied; the crosswalk file is not edited here)

Add to section 2 of `TV3_FINAL_ACCEPTANCE_CROSSWALK.md`, directly after the row "Dependency, license, secret disposition":

| Item | Where | Status | Evidence | Not done and owner |
|---|---|---|---|---|
| Artifact-specific SBOM and license packet (TV1 D2) | `docs/development/handoffs/phase3/TV3_C_ACC_SBOM_LICENSE_PACKET.md` | PARTIAL (packet drafted; no image evidence; no compliance or legal conclusion) | W50, author native, 2026-12-21, not independent review: 3 Dockerfiles read (backend, simulator, frontend) with base digests, install commands, lock files and `--no-dev` or copy-based filtering; A1 lists 43 Linux runtime packages and A2 23; A3 ships no `node_modules`; AGPL `slither-analyzer`, `crytic-compile`, `solc-select` appear only in `contracts/tools/static-analysis/requirements.lock` (lines 637, 1721, 1725) and 0 times in any Dockerfile, compose file or application lock; the backend image installs both `psycopg` and `psycopg-binary` (extra `binary`); the amd64 `psycopg-binary` 3.3.6 wheel was downloaded once, its hash equals the lock, and it bundles 15 shared libraries (libpq 5.18, OpenSSL 3.5.8, OpenLDAP, Cyrus SASL, Kerberos and others) with only the LGPL-3.0 text as a license file; five LGPL supply options listed without a choice | NOT_RUN: docker build, image layer inspection, image SBOM tool, arm64 wheel, upstream license texts of bundled libraries, native components of other wheels, built `dist/` bundle. Owners: image checks C1..C12 (TV5), library licenses and notice list (TV3), LGPL option and release decision (TV1) |

Gate wording to keep: this packet is agent-assisted evidence. It does not approve any license, decide any LGPL obligation, waive any finding or accept the delivery. There is no public image release until TV1 resolves the open gaps.

## 12. W58 update: decision D2 and G-SBOM-2 (libraries bundled in the amd64 psycopg-binary wheel)

Update 2026-12-21 (W58, branch `wip/tv3-w58-sbom`, base `a49fad0b`). Agent-assisted, author native, not an independent review. It states no compliance conclusion and no legal sign-off.

### 12.1 Decision D2 recorded (TV1, DEC-P3-TV3-CUSTODY-SBOM-READER-04, PR 338 comment 7915193004, section D2)

| Point | Decision | Effect in this packet |
|---|---|---|
| Dependency | keep the locked `psycopg` / `psycopg-binary`; no dependency swap, no change made only to drop the flag | O4 and O5 are NOT done; section 7.4 table stays as history |
| Options | O1 + O2 + O3: replace/relink path actually tried with a compatible replacement on a disposable rebuild; exact corresponding sources and build inputs plus upstream native-library sources and notices as applicable; reproducible recipe | section 15 (steps, source list, recipe). The replacement trial itself is NOT_RUN here (section 15.1) |
| Legal | a wheel alone, or a source or rebuild link alone, is not claimed to be legal compliance; legal review with the responsible reviewer before public distribution; no blanket waiver; no public release while G-LGPL-1 / G-REL-1 are open | unchanged; G-LGPL-1 and G-REL-1 stay OPEN |
| Architecture | release target linux/amd64 only; TV5 verifies image architecture (C12); do not advertise arm64 | G-SBOM-3 closed by decision (section 16); arm64 wheel stays unread, out of scope |
| SBOM format | CycloneDX JSON for the machine-readable image SBOM | sections 16 and `sbom/README.md` |
| Owners | TV3 closes G-SBOM-2/4/5/7 and prepares the license/source package per exact artifact; TV5 does C1 to C12 on the real images | section 16 states what is closed and what TV5 still owes |

### 12.2 G-SBOM-2: the 15 bundled libraries

Method: the amd64 wheel (SHA-256 `1679a1cb...85de`, equals the lock) was read statically again; versions were taken from embedded strings, from the wheel's own `auditwheel.cdx.json` (CentOS 7 RPM names) and from the public upstream build recipe of psycopg 3.3.6 (`.github/workflows/build-and-cache-libpq.yml`: `LIBPQ_VERSION: "18.6"`, `OPENSSL_VERSION: "3.5.8"`, `CIBW_MANYLINUX_X86_64_IMAGE: manylinux2014`; `tools/ci/build_libpq.sh`: OpenSSL and OpenLDAP 2.6.14 built from source on CentOS-family images, Kerberos from the `krb5-devel` RPM on Linux; fetched from raw.githubusercontent.com at tag 3.3.6; only public package names and versions were sent). Column "Basis" says which evidence gives the version: E = embedded string in the library, W = wheel SBOM, R = upstream recipe at tag 3.3.6, S = soname consistent with the version (inference). Where the exact patch version cannot be proven from the wheel, it says so.

| Wheel file (size) | Upstream project | Exact version | Basis | Upstream license (id as published by upstream) | Upstream source location | License text file |
|---|---|---|---|---|---|---|
| `libpq-e9b5c9ac.so.5.18` (420,153) | PostgreSQL libpq | 18.6 | R; S (soname 5.18 = PostgreSQL 18 line); no version string inside the file | PostgreSQL License | https://ftp.postgresql.org/pub/source/v18.6/postgresql-18.6.tar.gz (HTTP 200); git tag `REL_18_6` | `COPYRIGHT` at the source root; read: raw file at tag REL_18_6, 1,198 bytes, SHA-256 `3d6af92f...fdfd`, first line "PostgreSQL Database Management System ... Portions Copyright (c) 1996-2026, PostgreSQL Global Development Group" |
| `libcrypto-2d1629ee.so.3` (6,502,249) | OpenSSL | 3.5.8 | E (`OpenSSL 3.5.8 25 Aug 2026`); R | Apache-2.0 | https://github.com/openssl/openssl/archive/openssl-3.5.8.tar.gz (HTTP 200) | `LICENSE.txt`; read: 10,175 bytes, SHA-256 `7d5450cb...9e7a`, Apache License 2.0 text |
| `libssl-8bd944e8.so.3` (1,180,057) | OpenSSL | 3.5.8 | R; same build as libcrypto (links `libcrypto-2d1629ee.so.3`) | Apache-2.0 | same source as libcrypto | same file |
| `libldap-7c3a4b12.so.2.0.200` (447,321) | OpenLDAP | 2.6.14 | R; S (soname 2.0.200 is used by 2.5 and 2.6, not 2.4); embedded string `OpenLDAP` only | OpenLDAP Public License 2.8 | https://www.openldap.org/software/download/OpenLDAP/openldap-release/openldap-2.6.14.tgz (HTTP 200); git tag `OPENLDAP_REL_ENG_2_6_14` | `LICENSE`; read: 2,214 bytes, SHA-256 `310fe25c...e569`, "The OpenLDAP Public License Version 2.8, 17 August 2003"; also `COPYRIGHT` at the root (not read) |
| `liblber-a44a5afb.so.2.0.200` (60,977) | OpenLDAP | 2.6.14 | R; S | OpenLDAP Public License 2.8 | same as libldap | same files |
| `libsasl2-84219a89.so.3.0.0` (142,953) | Cyrus SASL | 2.1.26 (RPM 2.1.26-24.el7_9) | E (`2.1.26`, `Cyrus SASL`); W | Cyrus (CMU) BSD-style license with attribution clause | https://github.com/cyrusimap/cyrus-sasl/releases/download/cyrus-sasl-2.1.26/cyrus-sasl-2.1.26.tar.gz (HTTP 200); CentOS 7 source RPM https://vault.centos.org/7.9.2009/updates/Source/SPackages/cyrus-sasl-2.1.26-24.el7_9.src.rpm (listed) | `COPYING`; read: 1,861 bytes, SHA-256 `9d6e5d16...0d4b`, begins "CMU libsasl, Tim Martin, Rob Earhart" |
| `libgssapi_krb5-497db0c6.so.2.2` (357,505) | MIT Kerberos 5 | 1.15.1 (RPM 1.15.1-55.el7_9) | E (`krb5-1.15.1`); W | MIT Kerberos notice (several permissive licenses) | https://kerberos.org/dist/krb5/1.15/krb5-1.15.1.tar.gz (HTTP 200); source RPM https://vault.centos.org/7.9.2009/updates/Source/SPackages/krb5-1.15.1-55.el7_9.src.rpm (listed) | `NOTICE` at the source root; read: raw file at tag `krb5-1.15.1-final`, 61,301 bytes, SHA-256 `f83512c4...9151`, begins "Copyright (C) 1985-2017 by the Massachusetts Institute of Technology"; see note 1 |
| `libkrb5-fcafa220.so.3.3` (1,039,441) | MIT Kerberos 5 | 1.15.1 | E; W | same | same | same |
| `libk5crypto-b1f99d5c.so.3.1` (224,057) | MIT Kerberos 5 | 1.15.1 | W (krb5-libs) | same | same | same |
| `libkrb5support-d0bcff84.so.0.1` (80,977) | MIT Kerberos 5 | 1.15.1 | W | same | same | same |
| `libcom_err-2abe824b.so.2.1` (17,497) | e2fsprogs `com_err` | 1.42.9 (RPM libcom_err 1.42.9-19.el7) | W | MIT-style notice in `lib/et` sources (not read) | https://github.com/tytso/e2fsprogs/archive/refs/tags/v1.42.9.tar.gz (HTTP 200); source RPM https://vault.centos.org/7.9.2009/os/Source/SPackages/e2fsprogs-1.42.9-19.el7.src.rpm (listed) | headers of `lib/et/*.c` and the top-level `COPYING`; NOT read |
| `libkeyutils-dfe70bd6.so.1.5` (17,913) | keyutils | 1.5.8 (RPM keyutils-libs 1.5.8-3.el7) | E (`keyutils-1.5.8`); W | library LGPL-2.1-or-later, tools GPL-2.0-or-later (upstream convention, NOT read) | source RPM https://vault.centos.org/7.9.2009/os/Source/SPackages/keyutils-1.5.8-3.el7.src.rpm (listed) | `LICENCE.LGPL`, `LICENCE.GPL` in the source; NOT read |
| `libselinux-0922c95c.so.1` (186,537) | SELinux userspace libselinux | 2.5 (RPM libselinux 2.5-15.el7) | W | public domain (upstream convention, NOT read) | source RPM https://vault.centos.org/7.9.2009/os/Source/SPackages/libselinux-2.5-15.el7.src.rpm (listed) | `LICENSE` in the source; NOT read |
| `libpcre-9513aab5.so.1.2.0` (406,817) | PCRE (legacy PCRE 1) | 8.32 (RPM pcre 8.32-17.el7) | W | BSD-style (upstream calls it BSD), NOT read | https://sourceforge.net/projects/pcre/files/pcre/8.32/ (HTTP 200); source RPM https://vault.centos.org/7.9.2009/os/Source/SPackages/pcre-8.32-17.el7.src.rpm (listed) | `LICENCE` in the source; NOT read |
| `libcrypt-bc2db45e.so.1` (221,657) | GNU C Library (CentOS 7 glibc `libcrypt.so.1`) | glibc 2.17, exact RPM release NOT determinable from the wheel (the vault lists 2.17-324.el7_9 to 2.17-326.el7_9 among others) | S (soname `libcrypt.so.1`, GLIBC_2.2 to 2.14 symbols, no version string, no wheel SBOM entry) | LGPL-2.1-or-later (glibc convention, NOT read) | https://ftp.gnu.org/gnu/glibc/glibc-2.17.tar.xz (HTTP 200) | `COPYING.LIB` and `COPYING` in the source; NOT read |

Note 1: krb5 `NOTICE` contains many component licenses (MIT, BSD-style and others); the SPDX field is therefore not asserted.

Also the wheel's own code: the C files it ships (`_psycopg.c`, `pq.c`, `types/numutils.c`) are Cython output of psycopg 3.3.6 (`psycopg_c` source). Public source package for it: PyPI `psycopg-c` 3.3.6 sdist `psycopg_c-3.3.6.tar.gz`, SHA-256 `29c56842...9ff8` and 698,245 bytes as published by PyPI metadata (not in `backend/uv.lock`, not downloaded here, so not hash-verified by TV3). `psycopg-binary` itself has no sdist on PyPI (66 files, all wheels).

Reachability: every "HTTP 200" and "listed" was checked on 2026-12-21; only the five files with a size and SHA-256 above were downloaded and read. A source RPM marked "listed" appears in the CentOS vault directory index; it was not downloaded or unpacked. License ids marked NOT read come from the upstream convention and from general knowledge, not from the text, and must be read from the source before use.

Result for G-SBOM-2: PARTIAL. Done: all 15 files named with exact size; upstream project, exact version (or version evidence class) and source location for each; license text read for PostgreSQL (libpq, 1 file), OpenSSL (2 files), OpenLDAP (2), Cyrus SASL (1) and MIT Kerberos (4), which covers 10 of the 15 files. Not done: the license texts of e2fsprogs com_err, keyutils, libselinux, PCRE and glibc libcrypt (5 files) are not read; the exact glibc RPM release of `libcrypt` and the exact OpenLDAP patch release are proven only by the upstream recipe, not by the wheel. Reason for NOT_RUN: no source RPM or tarball was unpacked (token and time scope of this task); TV5 or a later TV3 task can do it with the commands in section 15.4.

## 13. W58 update: G-SBOM-4, native components in the other runtime wheels

Linux amd64 wheels from `backend/uv.lock` and `simulator/uv.lock` were downloaded from the public URLs in the locks (files.pythonhosted.org), SHA-256 compared with the lock (all equal), and read statically (zip listing, ELF names, embedded strings, the wheels' own SBOM files). Nothing was executed. Wheel choice: the lock lists several wheels per package for Linux x86_64; the one that `uv sync` picks on the Debian bookworm base (glibc 2.36) is inferred, so for `cryptography` the three `cp311-abi3` Linux x86_64 files (manylinux2014, 2_28, 2_34) were all opened and give the same component list. pyyaml, colorama and pytest are dev only and not opened.

| Wheel (in lock) | Native files found | Bundled or statically linked components found | License files inside the wheel | Notes |
|---|---|---|---|---|
| cffi 2.1.1 (backend, simulator) | `_cffi_backend.cpython-312-x86_64-linux-gnu.so` (348,856 bytes) | none beyond libc and libpthread (no `.libs` directory) | `LICENSE` (MIT-0) | libffi is not bundled in this wheel (no libffi file; the string search found no libffi shared object) |
| cryptography 50.0.2 (backend, simulator) | `hazmat/bindings/_rust.abi3.so` (about 14.3 to 14.4 MB) | OpenSSL 4.0.3 statically linked (string `OpenSSL 4.0.3 29 Sep 2026`; wheel `sbom.json` names `openssl 4.0.3` without a license); Rust crates: wheel SBOM `cryptography-rust.cyclonedx.json` lists 39 components (for example `openssl` 0.10.81 Apache-2.0, `openssl-sys` 0.9.117 MIT, `pyo3` 0.29.2, `asn1` 0.24.1 BSD-3-Clause, `pem` 4.0.0 MIT, `self_cell` 1.3.0 Apache-2.0 OR GPL-2.0-only); 9 crates seen as source paths in the binary | `LICENSE`, `LICENSE.APACHE`, `LICENSE.BSD` | links libc, libgcc_s (and libdl, libpthread, librt on the older tags); no license text for OpenSSL 4.0.3 or any Rust crate is in the wheel |
| coincurve 21.0.0 (backend only) | `_libsecp256k1.cpython-312-x86_64-linux-gnu.so` (1,353,912), `_cffi_backend...so` (1,114,632) | libsecp256k1 statically built from the vendored upstream ref `1ad5185cd42c0636104129fcc9f6a4bf9c67cc40` (taken from the sdist's `cm_vendored_library/CMakeLists.txt`, default; whether the published wheel used the same ref is not proven); a second copy of cffi's backend | `LICENSE-APACHE`, `LICENSE-MIT`, `LICENSE-cffi`, `NOTICE` | the `NOTICE` names libsecp256k1 (MIT); its own text (`COPYING`, read from upstream at that ref: 1,057 bytes, SHA-256 `a735999c...632f`, MIT, Copyright (c) 2013 Pieter Wuille) is not in the wheel |
| pycryptodome 3.24.1 (backend only) | 42 `.abi3.so` files under `Crypto/` | none: each links libc and libpthread only; the code is the project's own C | `LICENSE.rst` (states BSD and public-domain parts), `AUTHORS.rst`; metadata `License: BSD, Public Domain`, no SPDX | flag U-3 stays: no SPDX value |
| pydantic-core 2.50.1 (backend, simulator) | `_pydantic_core.cpython-312-x86_64-linux-gnu.so` (4,843,520) | Rust crates statically linked: wheel SBOM `pydantic-core.cyclonedx.json` lists 99 components (includes build-time crates); 26 crates seen as source paths in the binary (for example `regex` 1.13.1, `serde_json` 1.0.151, `url` 2.5.8, `icu_normalizer` 1.5.0 Unicode-3.0, `idna` 1.1.0, `jiter` 0.16.0, `speedate` 0.17.0, `uuid` 1.23.4) | `LICENSE` (MIT) | wheel SBOM license ids include MIT, Apache-2.0, Unicode-3.0, Zlib, BSD-2-Clause, Unlicense and one `r-efi` entry `MIT OR Apache-2.0 OR LGPL-2.1-or-later` (a Windows/UEFI crate, build-time; presence in the Linux binary not shown); crate license texts are not in the wheel |
| rpds-py 2026.9.1 (backend only) | `rpds/rpds.cpython-312-x86_64-linux-gnu.so` (1,039,656) | Rust crates: wheel SBOM `rpds-py.cyclonedx.json` lists 17 components (`rpds` 1.2.1 MIT, `archery` 1.2.3 MIT, `triomphe` 0.1.16, `pyo3` 0.29.3 and others); 6 crates seen in the binary | `LICENSE` (MIT) | no crate license text in the wheel |
| markupsafe 3.0.4 (backend only) | `_speedups.cpython-312-x86_64-linux-gnu.so` (44,072) | none | `LICENSE.txt` (BSD-3-Clause) | |
| sqlalchemy 2.1.5 (backend only) | 8 Cython `*_cy` extension files | none | `LICENSE`, `AUTHORS` (MIT) | |
| psycopg-binary 3.3.6 (backend only) | 2 own extensions plus 15 bundled libraries | see section 12.2 | `LICENSE.txt` (LGPL-3.0) only | |

Simulator: only cffi, cryptography and pydantic-core are native (the simulator lock closure has 23 packages). All other runtime packages in both locks are `py3-none-any` pure-Python wheels (checked: of the 43 backend runtime wheels downloaded and hash-verified against the lock, exactly nine contain `.so` files, the nine listed above; for cffi, cryptography and pydantic-core the lock hash of the wheel is identical in the backend and simulator locks).

Result for G-SBOM-4: DONE for the wheels listed (native files, statically linked libraries, wheel-shipped SBOMs and license files). Limits: statically linked Rust crates are taken from the wheels' own SBOMs and from source paths inside the binaries, not from a separate build; only the cryptography and pydantic-core wheels ship an SBOM, and for libsecp256k1 the ref is from the sdist. No crate or OpenSSL license text is in any of these wheels (a notice-bundle point, section 16).

## 14. W58 update: G-SBOM-5, frontend `dist/`

Done in this worktree (not committed): `npm ci --ignore-scripts` (115 packages) then `npm run build` (`tsc -b && vite build`). Result and the sourcemap method are in `sbom/README.md` section 4. Packages inlined in `dist/assets/index-*.js`: `react` 19.3.1, `react-dom` 19.3.1, `scheduler` 0.28.0 (all MIT); the other 29 sourcemap sources are first-party. `lightningcss` does not appear in the sourcemap sources (it is the CSS compiler, build stage only). The bundle has no license banner. Limits: Node 24.21.0 on a Windows host, not the Dockerfile's Node 24.22.0 on Linux; the measurement is deterministic only for the lock, and TV5 re-measures on the real image (C4, C11). Result: G-SBOM-5 DONE (measurement). Open consequence: the MIT notice text of the three packages is not in `dist/` (section 16).

## 15. W58 update: O1, O2, O3 (documentation only)

### 15.1 What was not run, and why

The replacement trial that D2 asks for (a compatible `psycopg-binary` replaced on a disposable rebuild) is NOT_RUN. Reasons: the host is Windows, no Docker daemon exists, and no Linux build environment is available, so no linux/amd64 image or venv can be built or loaded here; the lead cut the trial from this task to save tokens. It is therefore NOT claimed that the replace/relink path works. The steps below are what a Linux run (TV5 or a later TV3 task) has to execute and observe.

### 15.2 O1: replace/relink path (steps)

What can be replaced. In the backend image the LGPL-covered pieces are two separate parts: (a) the pure-Python package `psycopg` 3.3.6 in `/app/.venv/lib/python3.12/site-packages/psycopg/`, which is plain replaceable source text; (b) `psycopg_binary` 3.3.6 in `.../psycopg_binary/` with two extension modules (`_psycopg...so`, `pq...so`, RUNPATH `$ORIGIN/../psycopg_binary.libs`) and 15 shared libraries in `psycopg_binary.libs/`. Python loads them dynamically, so a different compatible `psycopg_binary` wheel or a different `libpq` set can be substituted without relinking the application code. Which duty this satisfies is a legal question for the owner (section 7.4).

Exact steps for a disposable build (all on Linux amd64 with Docker; each step lists what to observe):

1. Build the baseline from the repository: `docker build -t gpm-backend:base backend/` (Dockerfile pins the base digest, `uv==0.13.4`, `uv sync --frozen --no-dev --no-editable`). Observe: image ID, `docker image inspect --format '{{.Architecture}}' gpm-backend:base` prints `amd64`.
2. Record the baseline: commands C5 and C6 of section 10 (`pq.__impl__` must print `binary`; `sha256sum psycopg_binary.libs/*`; `RECORD`).
3. Choose a compatible replacement. Preferred: the same `psycopg-binary` line with a different patch release, for example `psycopg[binary]==3.3.x` available on PyPI at the time of the run, same cp312 manylinux x86_64 tag, pip-hash-checked; alternative: a locally rebuilt `psycopg-c` 3.3.6 from the sdist (`psycopg_c-3.3.6.tar.gz`) against a locally built `libpq` (`tools/ci/build_libpq.sh` of the psycopg repository at tag 3.3.6). Record its SHA-256 and the exact version string.
4. Replace without touching application code or the lock: in a scratch copy of the repository change only the `psycopg-binary` entry (or run `docker run --rm -v ...` with `pip install --no-deps --force-reinstall --target` into a copy of the venv), or build a derived image `FROM gpm-backend:base` that runs `/app/.venv/bin/python -m pip install --no-deps --force-reinstall psycopg-binary==<replacement>` as root. Do NOT commit this change; it must not enter `backend/uv.lock`.
5. Verify the swap took effect: `python -c "import psycopg, psycopg_binary, psycopg.pq as pq; print(psycopg_binary.__version__, pq.__impl__, pq.version())"` prints the replacement version and `binary`; `sha256sum psycopg_binary.libs/*` differs from the baseline; `ldd` on `pq...so` resolves only inside `psycopg_binary.libs` and glibc.
6. Verify function against a disposable PostgreSQL 16: run the repository's DB smoke test (a one-statement `SELECT 1` through psycopg, and the project's native PostgreSQL test group that the lead names). Observe PASS or FAIL.
7. Restore the baseline and compare hashes with step 2 (the replacement must be reversible).
8. Record: baseline and replacement versions, hashes, commands, outputs, PASS/FAIL. Until this exists, G-LGPL-1 cannot be evaluated by evidence.

### 15.3 O2: corresponding source and build inputs (list)

| Input | Exact identity | Source |
|---|---|---|
| `psycopg` 3.3.6 sdist | `psycopg-3.3.6.tar.gz`, SHA-256 `c081f2250df751a943036e42db6df4571c66cd0aabe8291a7a506512b12007d2` (equals `backend/uv.lock`; also equals the SHA-256 of the file downloaded earlier for this task) | the lock URL on files.pythonhosted.org |
| `psycopg-c` 3.3.6 sdist (source of the extension modules) | `psycopg_c-3.3.6.tar.gz`, SHA-256 `29c568426ad61c1b702c7d73505c43ca2c9fc5d97a8431d8d9049e731e319ff8` (PyPI metadata, not in the lock, not downloaded: confirm before use) | PyPI project `psycopg-c` |
| `psycopg-binary` 3.3.6 wheel | `psycopg_binary-3.3.6-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl`, 5,235,723 bytes, SHA-256 `1679a1cb93fbe5a6d1fd58d82cbddcc6fcb8c61446ba7cae6eb2a7b19bc585de` (equals the lock, re-verified in W58); contains the Cython-produced C files | the lock URL |
| psycopg build recipe | repository `psycopg/psycopg`, tag `3.3.6`, files `.github/workflows/build-and-cache-libpq.yml`, `.github/workflows/packages-bin.yml`, `tools/ci/build_libpq.sh` | public repository |
| Bundled library sources | the table of section 12.2: PostgreSQL 18.6, OpenSSL 3.5.8, OpenLDAP 2.6.14 (tarballs listed), and the CentOS 7 source RPMs for Cyrus SASL, krb5, e2fsprogs, keyutils, libselinux, PCRE (vault URLs listed), glibc 2.17 | upstream and CentOS vault |
| Upstream notices | license texts: those read in 12.2, plus the files named as NOT read | upstream source packages |
| Other wheels with native code | `cryptography` 50.0.2 (OpenSSL 4.0.3 source is needed for its corresponding source, not fetched), `coincurve` 21.0.0 sdist SHA-256 `8b37ce4265a82bebf0e796e21a769e56fdbf8420411ccbe3fafee4ed75b6a6e5` and libsecp256k1 ref `1ad5185c...c40`, `cffi` 2.1.1 sdist `dd31f52e...12be`, `pycryptodome` 3.24.1 sdist `3f9e7444...2bb3`; Rust crates by the wheel SBOMs | the lock URLs; this applies "as applicable", TV1 decides scope |

This is a list of inputs. It does not say which of them a distributor must provide; that is the legal review TV1 reserved.

### 15.4 O3: reproducible recipe

| Element | Where / value |
|---|---|
| Dockerfiles | `backend/Dockerfile`, `simulator/Dockerfile`, `frontend/Dockerfile` (paths at base `a49fad0b`) |
| Locks (SHA-256 of the committed LF blobs) | `backend/uv.lock` `c59da3ab...725e`, `simulator/uv.lock` `f56aed4d...9684`, `frontend/package-lock.json` `f960336e...746b` (full values in `sbom/README.md` section 2) |
| Dockerfile hashes (LF blobs) | backend `2fb852e8...9bbd`, simulator `e15aa6e7...1362`, frontend `8e70c75d...f1a1` (full values in `sbom/README.md`) |
| Pinned base digests | Python: `python:3.12.15-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258`; Node: `node:24.22.0-bookworm-slim@sha256:a5f4366e834695d5f363b920c104953a535d3a9864d1bdf74566a0ebe01daee5` |
| Not pinned by hash | `uv==0.13.4` is installed by `pip` without hashes (G-DEP-2); this is a reproducibility gap for the recipe, not changed here |
| Build commands | `docker build backend/`, `docker build simulator/`, `docker build --build-arg VITE_API_BASE_URL=<value> frontend/` (run from the repository root at the recorded commit); platform `linux/amd64` (`--platform linux/amd64` if the builder is not amd64) |
| Source retrieval commands | `curl -LO` of each URL in 12.2 and 15.3, then `sha256sum` and compare with the values recorded there |
| Verify | TV5 C1 to C12 (section 10), image digest recorded with `docker image inspect`, SBOM with `syft <image> -o cyclonedx-json` |
| Result of a rebuild | NOT_RUN: no Docker here; it is not claimed that two builds are bit-identical |

## 16. W58 update: gap states

| ID | New state | Basis |
|---|---|---|
| G-SBOM-2 | PARTIAL (15 of 15 files identified with version and source location; license text read for 10 of 15 files; 5 not read, the exact glibc RPM release and OpenLDAP patch release rest on the upstream recipe) | section 12.2 |
| G-SBOM-3 | CLOSED by decision D2 (linux/amd64 only; arm64 wheel stays unread and out of release scope) | section 12.1 |
| G-SBOM-4 | DONE for the listed wheels | section 13 |
| G-SBOM-5 | DONE (measurement); TV5 re-measures on the real image | section 14 |
| G-SBOM-7 | DRAFT notice bundles assembled per artifact; TV5 check list included; whether license files survive in the images is NOT confirmed | `sbom/NOTICES-backend.md`, `NOTICES-simulator.md`, `NOTICES-frontend.md` |
| G-SBOM-1 | OPEN (TV5: image SBOM, CycloneDX JSON). Lock-derived SBOMs exist in `sbom/` and are not image SBOMs | `sbom/README.md` |
| G-LGPL-1, G-REL-1 | OPEN | D2 forbids a public release while open; the replacement trial is NOT_RUN |
| Other gaps | unchanged | |

Section 11 row text for the crosswalk is updated in the W58 report; the crosswalk file is not edited.

## 17. Follow-up validation on the local #338 candidate (2026-12-21)

The three committed lock-derived CycloneDX 1.5 JSON files pass the official Draft 7 schema at the pinned CycloneDX specification revision and hash recorded in `sbom/README.md` section 5 (zero errors, 43/23/3 components). This checks serialization only. Deterministic regeneration and the local structure check also pass; the three SBOM files themselves remain byte-identical to `83af87ba`.

| Gate | Local result | Remaining evidence |
|---|---|---|
| G-SBOM-2 | OPEN: 15 bundled `psycopg-binary` libraries inventoried, but five upstream license texts and some exact build versions remain unverified | Read and hash the five source license texts, pin exact package/build identity, then compare with the actual linux/amd64 image |
| G-SBOM-4 | PASS for the six specifically enumerated native wheels in section 13; whole image inventory OPEN | TV5 checks installed files and transitive native libraries in the exact image |
| G-SBOM-5 | PASS for the measured Windows lock-based `dist/` (React, React DOM, scheduler); image confirmation NOT_RUN | TV5 checks built linux/amd64 `dist/` and its license/notice contents (C4/C11) |
| G-SBOM-7 | OPEN: three draft NOTICES regenerated consistently, with attribution preserved; image license-file survival NOT_RUN | TV5 verifies each image's license/notice files and third-party obligations |

O1 replacement/relink trial and O3 rebuild are **NOT_RUN**: this host has no Docker executable or Linux image builder. O2 is an input/source location list, not a complete delivered corresponding-source package. The lockfile, an installed Windows environment and a linux/amd64 image are three distinct inventories; no equality is claimed. G-LGPL-1 and G-REL-1 remain OPEN for TV1 and the responsible legal reviewer. This follow-up does not change TV5 C1-C12, authorize a release, or make a compliance conclusion.

## Correction 2026-12-24: `libcrypt` in the wheel is libxcrypt, not glibc

This replaces the `libcrypt` entries above and in `sbom/` that attribute `libcrypt-bc2db45e.so.1` to the CentOS 7 glibc.

- File: `libcrypt-bc2db45e.so.1`, 221657 bytes, byte-identical in the 3.3.6 and 3.3.10 wheels.
- Evidence (author analysis of 2026-12-22, not repeated): its sections match `/usr/local/lib/libcrypt.so.1` of the wheel
  build image, where the recipe `install-libxcrypt.sh` installs libxcrypt 4.5.2.
- Source: `libxcrypt-4.5.2.tar.xz`, SHA-256 `71513a31c01a428bccd5367a32fd95f115d6dac50fb5b60c779d5c7942aec071`, the hash pinned
  by the image configuration.
- License (its `LICENSING` file, read today): LGPL-2.1-or-later overall; single files under BSD, 0BSD or public domain.
- Not proven: exact binary equivalence. No rebuild was run (O3 needs a Linux container host).
- Updated: the `libcrypt` words in `sbom/NOTICES-backend.md` and its generator. Not changed: the CycloneDX files and the
  image reconciliations; they need regeneration together with the image (TV5).

## 2026-12-24 closure evidence limits

Agent-assisted evidence update: see [TV3_FINAL_CLOSURE_PACKET.md](TV3_FINAL_CLOSURE_PACKET.md). O2 archives r2/r3 are preserved and their archive hashes rechecked. D5 remains the separate `0836987d` trial; C7 remains PARTIAL. The received matched scan covers D1-D4/N2 tree `9036f7ce`, not D5 or current #338 images. It contains no image SBOM, license inventory or source-build equivalence proof. No license duty or vulnerability disposition is closed by scanner absence or a version change. Final image SBOM/NOTICES/package and layer evidence remains a TV5 action, with TV1 disposition where applicable.
