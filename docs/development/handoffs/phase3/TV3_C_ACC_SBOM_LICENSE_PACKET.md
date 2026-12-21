# TV3 C-ACC: artifact-specific SBOM and license packet

Agent-assisted TV3 note, not a human review. It is not an approval, a waiver, a legal sign-off or a landing decision. It states no compliance conclusion. There is no public image release until TV1 resolves the open items in section 8.

| Field | Value |
|---|---|
| Delivery | C-ACC (legacy C05C), extension of `TV3_C_ACC_DEPENDENCY_LICENSE_SECRET.md` (the "base note") |
| Candidate | branch `wip/tv3-w50-sbom`, base `250170ad` |
| Run date | 2026-12-21 |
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
| G-SBOM-2 | License and exact version of every library bundled in the `psycopg-binary` wheel are not read from upstream license files; the wheel's own SBOM is partial (6 of 15 libraries named, none with a license; `libpq`, OpenSSL, OpenLDAP, `libcrypt` absent) | TV3 | OPEN |
| G-SBOM-3 | The arm64 `psycopg-binary` wheel was not opened; the target architecture of the release image is not recorded | TV3 (read wheel), TV1 (record architecture) | OPEN |
| G-SBOM-4 | Bundled native components of other runtime wheels (`cryptography`, `coincurve`, `pycryptodome`, `cffi`, `pydantic-core`, `rpds-py`) not inventoried | TV3 | OPEN |
| G-SBOM-5 | Which npm packages end up inlined in the built `dist/` is not measured | TV3 (needs a built bundle), TV5 | OPEN |
| G-SBOM-6 | Base image content: Debian packages and bundled Python or Node tools (`pip`, `setuptools`, `npm`) and their licenses | TV5 | OPEN |
| G-SBOM-7 | No third-party notice file or license bundle is assembled for any image; whether `dist-info` license files survive in the image is not confirmed | TV3 (draft notice list), TV5 (check) | OPEN |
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
| Reading the arm64 `psycopg-binary` wheel and the pure `psycopg` wheel | only the amd64 `psycopg-binary` wheel was downloaded, to keep network use to one public file |
| Upstream license text of each bundled native library | would need source tarballs or distribution packages; not downloaded |
| Native components of `cryptography`, `coincurve` and the other native wheels | not downloaded or opened |
| Built `dist/` bundle inspection | no frontend build was run (docs-only task) |
| Base image Debian, Python and Node tool license inventory | needs the pulled base image |
| Tests, ruff, pytest | docs-only change; not applicable |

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
