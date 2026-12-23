# TV3 C-ACC (C05C): dependency, license, vulnerability and secret inventory

Agent-assisted TV3 note, not a human review. It is not an approval, a waiver or a landing decision.

| Field | Value |
|---|---|
| Delivery | C-ACC (legacy C05C), crosswalk row "Dependency, license, secret disposition" |
| Candidate | branch `wip/tv3-w41-depinv`, base `aa0321ff` (aggregate of #338 work; `origin/main` in this clone is `6f16290d`, not re-fetched) |
| Run date | 2026-12-20 (UTC, tool runs about 15:13Z) |
| Replaces | the lockfile-only disposition in section 2 of `TV3_FINAL_ACCEPTANCE_CROSSWALK.md` (commit `f9aa11b5`), which stays as written; this note adds the measured data and lists what is still OPEN |
| Scope | read-only. No file under `backend/`, `frontend/`, `contracts/`, `simulator/`, `.github/` was changed. Installs went into a scratch directory outside the repository |

Method limits, stated once: the Python and npm metadata below come from the exact lock (`uv sync --frozen --offline`
from the local uv cache; `npm ci --ignore-scripts --offline` from the local npm cache), so versions equal the lock.
Only the two audit tools (`npm audit`, `uv audit`) sent anything to a network, and only public package names and
versions. No project, user or e-mail data left the machine. Nothing here is a statement about any date other than the
run date.

## 1. Dependency inventory (lockfiles and pins only)

### 1.1 Language ecosystems

| Ecosystem | Lock file | Packages (third party) | Direct | Transitive | Pin and hash status | Unpinned or floating |
|---|---|---|---|---|---|---|
| Backend Python | `backend/uv.lock` (uv revision 3, `requires-python >=3.12,<3.13`) | 51 (plus the editable project) | 14 runtime (+ `psycopg-binary` through the `binary` extra) and 3 dev (`httpx`, `pytest`, `pyyaml`) | 44 runtime = 15 direct + 29 transitive; 7 dev-only = 2 direct + 5 transitive | all 51 registry packages have sdist or wheel hashes; none from git, path or URL; `uv lock --check`, `uv sync --locked` in CI | `pyproject.toml` uses ranges (for example `fastapi>=0.115,<1`); only `boto3`, `botocore`, `coincurve` are `==`. The lock resolves them. Build backend `setuptools>=75,<81` is outside the lock |
| Simulator Python | `simulator/uv.lock` (revision 5) | 29 (plus the project) | 6 runtime, 1 dev (`pytest`) | 23 runtime = 6 direct + 17 transitive; 6 dev-only = 1 direct + 5 transitive | all 29 hashed; none non-registry | ranges in `pyproject.toml`, resolved by the lock; no database or chain library in the closure |
| S3 compat gate | `storage/s3-compat/uv.lock` (revision 3) | 13 (plus the project) | 0 runtime, 2 dev (`boto3`, `pytest`) | 11 | all 13 hashed | `boto3>=1.40,<2`; the gate is "not imported by any runtime" per its `pyproject.toml`; not audited by CI |
| Frontend npm | `frontend/package-lock.json` (lockfileVersion 3) | 147 | 13 (4 runtime: `@vitejs/plugin-react`, `react`, `react-dom`, `vite`; 9 dev) | 134 (53 packages are flagged non-dev, of which 34 are optional platform binaries; 94 are dev) | every entry has `integrity`; 0 entries resolve outside `registry.npmjs.org`; only install script is `fsevents` (macOS optional); Docker and CI use `npm ci` | `package.json` uses carets (`^`) and `~5.9.3`; only `@playwright/test` is exact. The lock resolves them |
| Contracts npm | `contracts/package-lock.json` (lockfileVersion 3) | 2 | 2 (`@openzeppelin/contracts` 5.6.1 runtime, `@noble/hashes` 2.5.0 dev) | 0 | both `integrity` pinned; `package.json` versions are exact | none |
| Contracts static analysis (Python) | `contracts/tools/static-analysis/requirements.lock` (`uv pip compile --universal --generate-hashes`, Python 3.13) | 48 (`slither-analyzer` 0.11.6 and its closure) | 1 (`requirements.in`) | 47 | all 48 entries carry `--hash=` lines (1850 hash lines); 3 environment markers (`cytoolz`, `toolz`, `pywin32`) | `solc-select` 1.2.0 downloads Solidity compiler binaries at run time; `foundry.toml` sets `solc = "0.8.34"` with `auto_detect_solc = false`. The Slither gate is not in `.github/workflows` yet |
| Foundry toolchain | `contracts/foundry-toolchain.txt` (a record, "no tool reads it") | 1 tool, v1.10.1, commit `7c15a1dd` | n/a | n/a | SHA-256 recorded for the win32 and linux archives; CI downloads the Linux archive and checks the hash | `foundryup` install path in the file is not hash-checked by itself |
| `contracts/lib/` | does not exist; no `.gitmodules` | 0 | n/a | n/a | `forge-std` is not a dependency (`contracts/README.md` line 70; `test/utils/Vm.sol` is a hand-written cheatcode interface). OpenZeppelin is not vendored: it is read from `node_modules` through the remapping in `foundry.toml` | none |

Ad hoc install outside any lock: CI step "Run the explicitly offline Relay signer regression" runs
`uv run --project backend --locked --group dev --with eth-account==0.14.0 pytest ...` (`ci-cd.yml` line 332). The
version is exact, but the `--with` closure is not hash-locked in `backend/uv.lock`. The same `eth-account` 0.14.0 and its
closure are hash-locked in `contracts/tools/static-analysis/requirements.lock`, but that file is not what this CI step
installs.

### 1.2 Container images, base images and tools

| Item | Where | Status |
|---|---|---|
| `python:3.12.15-slim-bookworm@sha256:34386ef0...` | `backend/Dockerfile` (2 stages), `simulator/Dockerfile` (2 stages) | digest pinned (4 FROM lines) |
| `node:24.22.0-bookworm-slim@sha256:a5f4366e...` | `frontend/Dockerfile` (2 stages) | digest pinned |
| `postgres:16.15-bookworm@sha256:0ea6700a...` | `compose.yaml`, `compose.deploy.yaml` | digest pinned; CI step for S3 compat derives the image from `compose.yaml` by `sed` |
| `chrislusf/seaweedfs:4.57@sha256:ac75168c...` | `storage/s3-compat/compose.yaml` | digest pinned |
| `registry:2.8.3@sha256:46faa9a1...` | `ci-cd.yml` line 1045 (`REGISTRY_IMAGE`) | digest pinned |
| Application images (`${GPM_IMAGE_NAMESPACE}/backend:${GPM_IMAGE_TAG:-local}`, frontend, simulator) | `compose.yaml`, `compose.r11-process-recovery-test.yaml` | local build tag `local` by default (floating tag, own build); `compose.deploy.yaml` requires a verified image digest through `GPM_DEPLOY_*_IMAGE` |
| `uv==0.13.4` | `pip install` in both Python Dockerfiles; `setup-uv` `version: 0.13.4` in CI | exact version, not hash-checked (`pip install` without `--require-hashes`) |
| Docker Compose `v2.39.4` | `setup-compose-action` `version:` input | exact version |
| actionlint 1.7.12 | `ci-cd.yml` lines 180-190 | archive SHA-256 checked |
| Foundry v1.10.1 | `ci-cd.yml` lines 729-750 | archive SHA-256 checked |
| Playwright Chromium | `npx playwright install --with-deps chromium` (`ci-cd.yml` line 327) | browser build follows `@playwright/test` 1.64.1; the `--with-deps` OS packages come from the runner's `apt` and are floating |
| OS packages in the base images | no `apt-get` or `apk` line in any Dockerfile | whatever the pinned digests contain; no image scan exists |
| Runner images | `ubuntu-24.04` (15 jobs plus one `vars.GPM_DEPLOY_RUNNER_LABEL` override), `windows-2022` (1 job) | floating runner image revisions (GitHub updates them), by design of hosted runners |

### 1.3 GitHub Actions

65 `uses:` lines in `.github/workflows/ci-cd.yml` (60) and `test-concurrency.yml` (5): **65 of 65 pinned to a full
40-character commit SHA, 0 unpinned, 0 floating tags** (checked by pattern, `@[0-9a-f]{40}`).

| Action | Pin (SHA) | Comment tag | Uses |
|---|---|---|---|
| `actions/checkout` | `3d3c42e5...` | v7.0.1 | 17 |
| `actions/upload-artifact` | `cf430e03...` | v7.0.2 (one line, `ci-cd.yml` 779, has no tag comment) | 17 |
| `astral-sh/setup-uv` | `1db35dd8...` | v10.4.0 | 9 |
| `actions/setup-python` | `6d4fd22b...` | v7.1.0 | 8 |
| `docker/setup-compose-action` | `54042514...` | v2.4.0 | 7 |
| `actions/download-artifact` | `9000827c...` | v8.0.2 | 4 |
| `actions/setup-node` | `949feb24...` | v7.1.0 | 3 |

No `.github/dependabot.yml` exists, so nothing proposes pin updates automatically. The CI job `validate` runs
`tools.cd.workflow_policy` (recorded in the crosswalk); this note did not run it.

## 2. License inventory

Source of each value: `License-Expression`, then `License`, then trove `Classifier` in the installed wheel metadata
(Python) or the `license` field of the lock entry (npm). A value that is not a valid SPDX expression is flagged
"non-SPDX". Counts are the packages in the runtime closure unless a row says dev.

### 2.1 Flags (copyleft, unknown, missing, non-SPDX)

| ID | Package (version) | Where | Value found | Class | Note |
|---|---|---|---|---|---|
| L-1 | `psycopg` 3.3.6, `psycopg-binary` 3.3.6 | backend runtime (direct, via `psycopg[binary]`) | `LGPL-3.0-only` | copyleft (weak, library) | `psycopg-binary` bundles native libraries inside the wheel; the images ship it unmodified. Needs an owner disposition on LGPL use by dynamic import and on the notice and source-offer duty for the image |
| L-2 | `certifi` 2026.10.19 | backend and simulator runtime (transitive, HTTP client stack) | `MPL-2.0` (classifier agrees) | copyleft (weak, file level) | data file (CA bundle), used unmodified |
| L-3 | `lightningcss` 1.33.0 and 11 platform binaries (12 packages) | frontend, flagged non-dev (build dependency of `vite`) | `MPL-2.0` | copyleft (weak, file level) | 11 of the 12 are optional platform binaries; build time only, not shipped in the browser bundle |
| L-4 | `slither-analyzer` 0.11.6 | contracts static analysis tool lock | `AGPL-3.0` | copyleft (strong, network) | developer tool, run as a separate CLI, not linked into the product and not in any image |
| L-5 | `crytic-compile` 0.4.2 | same lock | `AGPL-3.0-only` | copyleft (strong, network) | same |
| L-6 | `solc-select` 1.2.0 | same lock | license text of the GNU Affero GPL (no SPDX field) | copyleft (strong, network), non-SPDX | same |
| U-1 | `rfc8785` 0.1.4 | backend and simulator runtime (direct) | no `License` and no `License-Expression`; classifier `Apache Software License` only | missing SPDX | the only runtime package without a license field; the ADR-004 JCS library. Needs the license file read from the project source |
| U-2 | `python-dateutil` 2.9.0.post0 | backend runtime (transitive) | `License: Dual License`; classifiers `BSD License`, `Apache Software License` | non-SPDX | upstream publishes it as BSD-3-Clause or Apache-2.0 |
| U-3 | `pycryptodome` 3.24.1 | backend runtime (direct); static-analysis lock | `License: BSD, Public Domain` | non-SPDX | signing relevant (ADR-004 stack) |
| U-4 | `s3transfer` 0.19.3 | backend runtime (transitive) | `License: Apache License 2.0` | non-SPDX spelling | maps to `Apache-2.0` |
| U-5 | `aiosignal` 1.4.0 | static-analysis lock | `Apache 2.0` | non-SPDX spelling | maps to `Apache-2.0` |
| U-6 | `pywin32` 312 | static-analysis lock (win32 marker only) | `PSF` | non-SPDX | Windows only |
| U-7 | `eth-hash`, `eth-typing`, `eth-utils`, `wcwidth` | static-analysis lock | no field; classifier `MIT License` | missing SPDX | tool lock only |
| U-8 | `colorama` 0.4.6 | backend and simulator dev closure only | no field; classifier `BSD License` | missing SPDX | dev only |
| P-1 | `gpu-marketplace-contracts` (our package) and 23 first-party `.sol` files | `contracts/package.json`, `contracts/src`, `contracts/test` | `UNLICENSED` (23 of 23 files carry `SPDX-License-Identifier: UNLICENSED`) | not an open-source license by intent | no repository-level `LICENSE` file at the repository root (`ls` shows none). Owner decision G-LIC-3 stands |

No production npm package is unlicensed or has a missing license; every one of the 149 lock entries (147 frontend, 2
contracts) has an SPDX identifier. `Apache-2.0 OR BSD-3-Clause` (`cryptography`), `MIT OR Apache-2.0` (`coincurve`) and
`Apache-2.0 AND MIT` (`aiohttp`, tool lock) are valid SPDX expressions and are not flags.

### 2.2 Backend runtime closure (44 packages, `backend/uv.lock`)

| License | Count | Packages |
|---|---|---|
| MIT | 20 | alembic 1.20.0, annotated-doc 0.0.5, annotated-types 0.8.0, anyio 4.15.1, attrs 26.1.0, fastapi 0.156.4, h11 0.16.0, jmespath 1.1.0, jsonschema 4.26.0, jsonschema-specifications 2025.9.1, mako 1.4.3, pydantic 2.14.1, pydantic-core 2.50.1, pydantic-settings 2.16.1, referencing 0.37.0, rpds-py 2026.9.1, six 1.17.0, sqlalchemy 2.1.5, typing-inspection 0.4.4, urllib3 2.8.0 |
| BSD-3-Clause | 9 | click 8.5.0, httpcore 1.0.9, httpx 0.28.1, idna 3.20, markupsafe 3.0.4, pycparser 3.12, python-dotenv 1.2.4, starlette 1.9.0, uvicorn 0.54.0 |
| Apache-2.0 | 4 | boto3 1.44.21, botocore 1.44.21, opentelemetry-api 1.45.2, tzdata 2026.5 |
| Apache-2.0 OR BSD-3-Clause | 1 | cryptography 50.0.2 |
| MIT OR Apache-2.0 | 1 | coincurve 21.0.0 |
| MIT-0 | 1 | cffi 2.1.1 |
| PSF-2.0 | 1 | typing-extensions 4.16.0 |
| LGPL-3.0-only (flag L-1) | 2 | psycopg 3.3.6, psycopg-binary 3.3.6 |
| MPL-2.0 (flag L-2) | 1 | certifi 2026.10.19 |
| non-SPDX or missing (flags U-1..U-4) | 4 | rfc8785 0.1.4, python-dateutil 2.9.0.post0, pycryptodome 3.24.1, s3transfer 0.19.3 |

Dev-only (7, not shipped): pytest 9.1.1, pluggy 1.7.0, iniconfig 2.3.1, packaging 26.3, pygments 2.21.0 (MIT,
MIT, MIT, Apache-2.0 OR BSD-2-Clause, BSD-2-Clause), pyyaml 6.0.3 (MIT), colorama 0.4.6 (flag U-8).

### 2.3 Simulator runtime closure (23 packages, `simulator/uv.lock`)

Subset of the backend closure; same versions. MIT 9 (annotated-doc, annotated-types, anyio, fastapi, h11, pydantic,
pydantic-core, pydantic-settings, typing-inspection); BSD-3-Clause 8 (click, httpcore, httpx, idna, pycparser,
python-dotenv, starlette, uvicorn); Apache-2.0 1 (opentelemetry-api); `Apache-2.0 OR BSD-3-Clause` 1 (cryptography);
MIT-0 1 (cffi); PSF-2.0 1 (typing-extensions); MPL-2.0 1 (certifi, flag L-2); missing field 1 (`rfc8785`, flag U-1).
The simulator closure has no LGPL and no database or chain library.

### 2.4 Frontend (npm)

Runtime-flagged (non-dev) 53 packages: MIT 37, MPL-2.0 12 (flag L-3), Apache-2.0 1, ISC 1, BSD-3-Clause 1, 0BSD 1.
Dev 94: MIT 79, Apache-2.0 7, BSD-2-Clause 2, MIT-0 2, BlueOak-1.0.0 1, CC0-1.0 1, ISC 1, BSD-3-Clause 1.
Direct: `react` 19.3.1, `react-dom` 19.3.1, `vite` 8.3.7, `@vitejs/plugin-react` 6.1.2 (all MIT); dev `@playwright/test`
1.64.1 and `typescript` 5.9.3 (Apache-2.0), others MIT. Correction to the crosswalk section 2.1: `@types/node` 24.19.2 is a
**devDependency** in `frontend/package.json`, not a runtime dependency.

### 2.5 Contracts, OpenZeppelin and forge-std

| Item | Result |
|---|---|
| `@openzeppelin/contracts` 5.6.1 | `package.json` `license` is `MIT`; all 226 `.sol` files in the installed package carry `SPDX-License-Identifier: MIT`. The npm package has **no `LICENSE` file** at its root (the installed directory holds `README.md`, `package.json` and source folders), so the license text is not shipped with the dependency; the lock and package metadata are the only evidence |
| OpenZeppelin vendoring | not vendored. `contracts/lib/` does not exist and no source is copied into the tree; `npm ci` installs it. An MIT notice duty applies if the compiled artifacts are distributed |
| `forge-std` | not a dependency (no `lib/`, no remapping, no import); `contracts/test/utils/Vm.sol` is a first-party minimal interface with `SPDX-License-Identifier: UNLICENSED`. There is no forge-std license to record |
| `@noble/hashes` 2.5.0 | `MIT`, dev tooling for `tools/check_digests.mjs` |

### 2.6 Static-analysis tool lock (48 packages, not shipped)

AGPL-3.0 family 3 (flags L-4..L-6); MIT 19 (+4 with MIT classifier only); Apache-2.0 7 (+1 spelled `Apache 2.0`);
BSD-3-Clause 5; PSF-2.0 3 (+ `PSF` for `pywin32`); `Apache-2.0 AND MIT` 1; `Apache-2.0 AND CNRI-Python` 1 (`regex`);
`Apache-2.0 OR BSD-2-Clause` 1; `BSD, Public Domain` 1; MPL-2.0 1 (`certifi` 2026.11.20).

## 3. Vulnerability audit

Tools: npm 11.19.0 on Node v24.21.0; uv 0.13.4 (`UV_PREVIEW=1`, as in CI). `pip-audit` is not installed, and no
tool was installed into the repository. Severity counts are the tool's own summary. No advisory text was read.

| Scope | Tool and command | Date (UTC) | Exit | Findings (info / low / moderate / high / critical) | Result |
|---|---|---|---|---|---|
| `frontend/package-lock.json` | `npm audit --omit=dev --json` (scratch copy of `package.json` and the lock, after `npm ci --ignore-scripts --offline`) | 2026-12-20 | 0 | 0 / 0 / 0 / 0 / 0 | no findings |
| `frontend/package-lock.json`, with dev | `npm audit --json` (same copy) | 2026-12-20 | 0 | 0 / 0 / 0 / 0 / 0 | no findings |
| `contracts/package-lock.json` | `npm audit --omit=dev --json` and `npm audit --json` | 2026-12-20 | 0 and 0 | 0 in every class | no findings |
| `backend/uv.lock` | `uv audit --project backend --frozen` | 2026-12-20 | 0 | "no known vulnerabilities and no adverse project statuses in 51 packages" | no findings |
| `simulator/uv.lock` | `uv audit --project simulator --frozen` | 2026-12-20 | 0 | same text, 29 packages | no findings |
| `storage/s3-compat/uv.lock` | `uv audit --project storage/s3-compat --frozen` | 2026-12-20 | 0 | same text, 13 packages | no findings (this lock is not audited in CI) |
| `contracts/tools/static-analysis/requirements.lock` | `uv audit` accepts a project or a script, not a hashed requirements file | not run | n/a | n/a | **NOT_RUN** (resolving it would send an unlocked closure to the network) |
| `eth-account` ad hoc `--with` closure in CI | none | not run | n/a | n/a | **NOT_RUN** (the closure is not in a lock; the 0.14.0 pin also exists in the tool lock above, which was not audited) |
| Container images and OS packages (5 digests in 1.2) | no image scanner installed | not run | n/a | n/a | **NOT_RUN** |
| GitHub Actions pins (65), Foundry binary, Solidity compiler, Playwright browser | no tool | not run | n/a | n/a | **NOT_RUN** |
| Solidity code | Slither 0.11.6 gate | not run here | n/a | n/a | not part of this note; state is BLOCKED per `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md` (11 unresolved High or Medium) |

A zero result means "the advisory database queried today lists nothing for these exact names and versions". It does
not cover malicious-package detection, unmaintained packages that carry no advisory, or the NOT_RUN rows. The CI
audit steps (`uv audit` backend and simulator, `npm audit --package-lock-only` frontend and contracts) are unchanged
and were not re-read.

## 4. Secret scan (local, `git grep`, no external service)

Scanned: the tracked tree of this branch (1199 files; `package-lock.json`, `uv.lock` and
`requirements.lock` excluded from the hex patterns because they hold registry hashes) and the added lines of
`git diff origin/main HEAD` (59 commits, 64 files, 23153 added lines, lock files excluded). Binary files skipped
(`-I`). Git history before this branch, the image layers and GitHub settings were **not** scanned.

### 4.1 Patterns and hit counts

| ID | Pattern (extended regex, abridged) | Tracked tree hits (files) | `origin/main..HEAD` added lines |
|---|---|---|---|
| S1 | `-----BEGIN [A-Z ]*PRIVATE KEY-----` | 0 | 0 |
| S2 | key, secret, private, seed or mnemonic word, then `[:=(,]`, then optional `0x`, then 64 hex | 14 (7) | 0 |
| S3 | JWT shape `eyJ...\.eyJ...\.sig` | 3 (3) | 0 |
| S4 | `AKIA`/`ASIA` keys, `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`, `github_pat_`, `xox[baprs]-`, `sk-`, `AIza` | 0 | 0 |
| S5 | `Bearer` followed by 20 or more token characters | 8 (4) | 0 |
| S6 | URL with `user:password@host` | 112 (35) | 1 |
| S7 | any `0x` + 64 hex | 1336 (40) | 95 added lines in 5 files |
| S8 | key word, `=`/`:`, then 64 hex on a line without hash, digest, root, fingerprint or public-key words | 1 | 0 |
| S9 | quoted 16+ character value after `password`, `api_key`, `secret_key`, `access_key`, `auth_token` | 14 (10) | not separately counted |
| S10 | tracked file names `.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa`, `credentials`, `secrets.*` | 3 names: `.env.example`, `backend/tests/role_credentials.py`, `backend/tests/test_role_credentials_restore.py` | n/a |

### 4.2 Classification of every hit group

Classes: TV = test vector, PUB = public value (hash, digest, public key, curve constant, signature), PH =
placeholder or test-word value, REAL = a usable secret. No value is printed.

| Hits | Location (file:line) | Class | Basis |
|---|---|---|---|
| S2: 9 `privateKey` fields | `contracts/test/fixtures/c-abi/quote.json:27,31,35`; `docs/architecture/phases/phase3-mvp/c-abi/vectors/quote.json:27,31,35`; `.../vectors/siwe.json:25,29,33` | TV | each equals a well-known public Anvil/Hardhat default test key (compared by value, not printed); the vector files declare "public test addresses" |
| S2: 3 `PK` entries (not caught by S2 as shaped, found by S7) | `docs/architecture/phases/phase3-mvp/c-abi/vectors/tools/generate_vectors.py:30-32` | TV | same three Anvil default keys |
| S2: 1 `seedHex` | `docs/architecture/phases/phase3-mvp/c-abi/vectors/anchor.json:28` | TV | low-entropy repeating pattern, an invented seed |
| S2: 2 function hashes | `backend/migrations/versions/0014_gate_b_recovery.py:85`; `backend/src/gpu_marketplace/common/rollout_readiness.py:241` | PUB | SHA-256 of a trigger function body (the word "key" comes from `worker_public_keys`) |
| S2: 2 public keys | `tests/fixtures/g1_signer_proof_v1.json:7,8` | PUB | `public_key_raw_hex` and its fingerprint |
| S3: 3 JWT shapes | `backend/tests/test_callback_service_token.py:26`; `simulator/tests/test_dispatch.py:27`; `simulator/tests/test_signer_proof_http.py:39` | TV | HS256 header, payload `{"sub":"x"}` or `{"sub":"test"}`, signature text is the word "signature" or a dummy; not verifiable by any real secret |
| S5: 8 Bearer lines | `backend/tests/test_perf736_server_timing.py:114`; `backend/tests/test_r11_process_recovery_support.py:1218,1498,1696,1723,1746`; `frontend/src/ui/listings/SessionListingsPage.test.tsx:51`; `simulator/tests/test_dispatch.py:171` | PH | literal words ("sensitive-invalid-test-token", "r11-test-control-token", "test-only-first-token", "wrong-manager-secret") |
| S6: 112 credentialed URLs | 35 files (examples: `backend/tests/test_secret_diagnostics.py:286`, DSN tests under `backend/tests/`, `tools/`, `compose` helper scripts) | PH | passwords are test words or 8 characters or fewer in 111 URLs; the one longer value (`test_secret_diagnostics.py:286`, percent-encoded) is the input of a test that asserts the secret does not leak. Hosts are `localhost`, `127.0.0.1`, `example.test`, `.invalid`, `postgres` (compose service) |
| S6 (diff): 1 | `http://user:<pw>@reader.test` in the added reader-client test (diff line 5560) | PH | `.test` host, test input of a URL-credential refusal test |
| S7: 1336 other 0x-64-hex | c-abi vectors (`action_digest.json` 154, `quote.json` 137, `anchor.json` 125, `siwe.json` 29, `manifest_*.json`), signed-tx fixtures (`positive_cases.json` 80 in each of two copies, `negative_cases.json` 20), `abi/signatures.json` (56 in three copies), `provider_actions.json` 17, `contracts/README.md` 15, `cacc-slither-v1.json` 12 | PUB / TV | selector, type-hash, digest, commitment, business-id, address-derived and transaction-hash vectors. The signed-tx fixture file states "no key material and no signature appears in this file" |
| S7: curve order `N` | `generate_vectors.py:22`; `backend/src/gpu_marketplace/chain_relay/transaction_validation.py:64`; `backend/src/gpu_marketplace/chain_accounts/siwe_v1.py:24`; `contracts/test/JobEscrowQuoteSignature.t.sol:33` (also S8) | PUB | the secp256k1 group order, a public constant |
| S7: typehash and domain constants | `backend/src/gpu_marketplace/common/a_rpc_manifest.py:144,145,273`; `backend/tests/test_a_rpc_chain_verifier.py:141,142`; `docs/.../c-abi/SIGNING.md:37,38,211` | PUB | EIP-712 type hashes and role hashes |
| S7: arithmetic constants | `contracts/test/OzMathMulDivDifferential.t.sol:297,298`; `contracts/test/JobEscrow.t.sol:175`; `backend/tests/test_quote_signing.py:55` | TV | test inputs |
| S7 (diff): 65-hex-pair signature string | `frontend/src/api/wallet.test.ts:18` | TV | 130 hex characters (65 bytes, a signature), not a key, in a front-end unit test |
| S9: 14 quoted password-like values | `backend/tests/test_config_and_imports.py:69`; `test_manager_config.py:432`; `test_perf736_actor_token_inventory.py:72,129,184,228`; `test_perf736_fixture_provisioner.py:427`; `test_phase1_runtime_http_postgres_e2e.py:36`; `test_unit_of_work_report_admission_postgres.py:284`; `test_unit_of_work_report_postgres.py:512`; `test_worker_security_hold_writer_postgres.py:900`; `frontend/e2e/auth-session.spec.ts:340`; `tools/compose_smoke.py:858,981` | PH | every value contains a test word (test, only, smoke, wrong, sensitive and similar) |
| S10: `.env.example` | `.env.example` | PH | `GPU_MARKETPLACE_JWT_SECRET`, `GPU_MARKETPLACE_LISTING_CURSOR_SECRET`, `GPU_MARKETPLACE_JOBS_CURSOR_SECRET` are empty; `POSTGRES_PASSWORD` has a 24-character local-development value with a placeholder word; the file header says "Local development only". `.env` itself is git-ignored |
| S10: `backend/tests/role_credentials.py`, `test_role_credentials_restore.py` | whole files | PH | code that snapshots and restores password verifiers on the disposable test cluster; the module states verifiers are never logged |

**REAL secrets found: 0** by these patterns. This is a pattern scan, not proof of absence: a key written without a
key word near it, split over lines, base64 or hex of other lengths, or a 32-byte value passed through a variable is
outside S1..S9. The CI step that masks created secrets and the report sanitiser are not re-examined here.

## 5. What stays OPEN

| ID | Status after this note | Why it is still open | Owner |
|---|---|---|---|
| G-LIC-1 | PARTIAL: metadata now read for 100 percent of the 44 + 23 + 48 Python runtime and tool packages and the frontend; no allowed-license list exists | the reading is evidence, not a decision; L-1 (LGPL psycopg), L-2, L-3, L-4..L-6 and U-1..U-8 need an owner disposition; U-1 (`rfc8785`) needs the upstream license file read | TV1 (allowed-license list), TV3 (disposition text) |
| G-LIC-2 | OPEN | MPL-2.0 `lightningcss` (L-3) and `certifi` (L-2) have no recorded owner acceptance | TV1 |
| G-LIC-3 | OPEN | `UNLICENSED` in package metadata and 23 `.sol` headers, and no repository `LICENSE` file; OpenZeppelin ships no `LICENSE` file in its npm package, so the notice text for the MIT duty has no file to copy | TV1 |
| G-DEP-1 | PARTIAL | `eth-account` 0.14.0 is hash-locked in the static-analysis lock but the CI step installs it by `--with` without hashes and outside `uv audit` | TV1 (CI owner), TV5 |
| G-DEP-2 | OPEN | no image or OS-package scan; five digest-pinned images; `uv==0.13.4` installed without hashes; Playwright browser and `apt` deps floating | TV1, TV5 |
| G-DEP-3 | OPEN | Slither 11 High or Medium findings unresolved; the tool lock and the 48-package audit are NOT_RUN; Slither is not a CI step | TV5, TV1 |
| G-DEP-4 (new) | OPEN | no `dependabot.yml`: nobody is told when a pinned action, image or lock goes stale; audit results age | TV1 |
| G-SEC-1 | PARTIAL | local pattern scan of the tree and the branch diff done (0 REAL); no scanner tool, no history scan, no image scan, no GitHub secret-scanning or push-protection setting read | TV1 (repository admin) |
| G-SEC-2 | OPEN | production key custody and rotation (D1, D3) | TV1 |
| G-ACC-1 | OPEN | CI job logs of the exact final candidate not read; this note's audits are local and today only | TV3 |
| New correction | closed by this note | crosswalk section 2.1 wrongly lists `@types/node` as a runtime dependency; it is a devDependency | TV3 |

### 5.1 Addendum 2026-12-24, on `#338` `cc8051a6` (tree `5bbeaf30`)

This adds evidence and replaces nothing above. No waiver.

| Item | What was run | Result |
|---|---|---|
| G-ACC-1, CI job logs of the candidate | patterns S1 to S6 of section 4.1 over the downloaded logs of runs 51314508639 (28 files, 13598 lines) and 51314508532 (2 files, 1240 lines) | S1 to S5: 0 hits. S6: 16 hits, all `postgres` URLs on `127.0.0.1` for the disposable CI database; no value is recorded here. **Closed for these two logs.** Build artifacts, image layers and runs of a later head are not covered |
| Static-analysis tool lock (48 packages, blob SHA-256 prefix `7db33555a219931d`) | `pip-audit --disable-pip --require-hashes -r contracts/tools/static-analysis/requirements.lock` | no known vulnerabilities on 2026-12-24; advisory data ages. This replaces the NOT_RUN of that row in section 3, not the Slither finding disposition (G-DEP-3) |

## 6. Row text for the crosswalk (row "Dependency, license, secret disposition")

Replace the row "Dependency, license, secret disposition | section 2 of this document | partial; gaps OPEN | not a test"
with:

| Item | Where | Status | Evidence | Not done and owner |
|---|---|---|---|---|
| Dependency, license, vulnerability and secret inventory | `docs/development/handoffs/phase3/TV3_C_ACC_DEPENDENCY_LICENSE_SECRET.md`; section 2 of this document keeps the earlier lockfile-only view | PARTIAL (inventory IMPLEMENTED; license PARTIAL; audit PARTIAL; secret scan PARTIAL; static-analysis lock and images NOT_RUN) | W41, author native, 2026-12-20, not independent review: 6 lock files read (backend 51, simulator 29, s3-compat 13, frontend 147, contracts 2, tool lock 48 packages), all hashed or integrity-pinned, 0 non-registry sources; 65 of 65 Actions SHA-pinned; 5 base images digest-pinned. Licenses read from lock-exact metadata for 100 percent of Python runtime packages: copyleft LGPL-3.0 (`psycopg`, `psycopg-binary`), MPL-2.0 (`certifi`, 12 `lightningcss`), AGPL-3.0 (tool lock only: `slither-analyzer`, `crytic-compile`, `solc-select`); `rfc8785` has no license field; 6 non-SPDX spellings; first-party contracts `UNLICENSED`. `npm audit` (frontend, contracts, with and without dev) 0 findings, exit 0; `uv audit` (backend 51, simulator 29, s3-compat 13) 0 findings, exit 0. Secret scan of 1199 tracked files and the 64-file branch diff: 0 REAL, every hit classified as test vector, public value or placeholder | NOT_RUN: audit of the tool lock and the `eth-account` closure, image and OS scan, history scan, secret-scanning settings. Owner decisions: allowed-license list and L-1..L-6 (TV1), `LICENSE` file (TV1), dependabot (TV1), Slither CI step (TV5) |

Gate wording to keep: this note is agent-assisted evidence. It does not approve any license, waive any finding or
accept the delivery.

### 5.2 Addendum 2026-12-24, local candidate on `cc8051a6`

Author checks. They do not accept a license, waive a finding or close the vulnerability register.

| Item | Evidence | Result |
|---|---|---|
| Slither gate, replaces the statements in sections 3 and 5 that it is not a CI step and has 11 unresolved findings | `cacc-slither-v1-linux` artifact of run 51314508639 (`cc8051a6`), report SHA-256 `0cb213a0177f222e4338a84e3bcf1730cfeb96938e3fcfe415ffa5830ba8346c`; Slither 0.11.6, 102 detectors | gate passed, no unresolved High or Medium; 1 High and 10 Medium exist and are covered by the TV1-approved rows of `dispositions.json` |
| `eth-account==0.14.0`, the `--with` closure of G-DEP-1 | resolved today for Linux, Python 3.13: 23 hashed packages (lock SHA-256 `072548bfed942acaba777cf3eb6c537bfa9d22813d68899b87a6e96505cba8e9`), `pip-audit` | no known vulnerabilities. A fresh resolution is not proof of what a past CI run installed |
| Secret scan of history, part of G-SEC-1 | patterns S1 to S6 of section 4.1 over the added lines of every commit in `origin/main..996abb24` | S1 to S5: 0. S6: 4 lines, all a reserved `.test` host |
| Repository settings, part of G-SEC-1 | read through the API | the repository is **public**; secret scanning and push protection are **disabled**. Owner: TV1 |
| Libraries bundled in the `psycopg-binary` 3.3.6 wheel | NVD CVE API, all CVEs of each product, filtered by the affected version ranges; see the table below | version match only |

| Bundled library | Version | CVE ranges that match (Critical and High named) |
|---|---|---|
| OpenSSL | 3.5.8 | 13; High: CVE-2026-54873, -72897, -84782, -84784 |
| PostgreSQL (libpq) | 18.6 | 9; High: CVE-2026-14661, -116304, -116306, -116309, -116317, -116319, -116328, -116335 |
| MIT Kerberos | 1.15.1 (CentOS 7 RPM) | 11; Critical: CVE-2024-37371, CVE-2017-15088, CVE-2017-11462; High: CVE-2024-37370, CVE-2022-42898, CVE-2021-36222, CVE-2020-28196 |
| Cyrus SASL | 2.1.26 (CentOS 7 RPM) | 2; High: CVE-2022-24407, CVE-2019-19906 |
| PCRE | 8.32 (CentOS 7 RPM) | 11; Critical: CVE-2016-3191, CVE-2015-8391, CVE-2015-5073; High: CVE-2019-20838, CVE-2017-6004, CVE-2015-3217, CVE-2015-2328, CVE-2015-2325 |
| e2fsprogs com_err | 1.42.9 | 2, both Medium |
| OpenLDAP, keyutils, libselinux, libxcrypt | 2.6.14, 1.5.8, 2.5, 4.5.2 | none matched |

Limits. A match is not a finding of reachability: a CentOS 7 RPM may carry a backported fix that the upstream range does
not show, a PostgreSQL entry may concern the server while this wheel ships the client library, and a product-wide CVE may
concern a tool or plugin that is not bundled. NVD entries without a version range and advisories outside NVD are not
counted. These libraries are not rows of the current register unless a scanner saw them. Triage and disposition: TV1, TV5.

Red Hat security data for RHEL 7 (`access.redhat.com/hydra/rest/securitydata`, read today), for the Critical and High ids
of the three CentOS 7 RPM libraries, compared with the RPM release the wheel SBOM names:

| RPM in the wheel | Fix present in that release | No RHEL 7 fix or entry returned |
|---|---|---|
| `krb5-libs` 1.15.1-55.el7_9 | CVE-2022-42898 | CVE-2017-11462, -15088, CVE-2020-28196, CVE-2021-36222, CVE-2024-37370, -37371 |
| `cyrus-sasl-lib` 2.1.26-24.el7_9 | CVE-2022-24407 | CVE-2019-19906 |
| `pcre` 8.32-17.el7 | CVE-2015-2328, -3217, -5073, -8391, CVE-2016-3191 | CVE-2015-2325, CVE-2017-6004, CVE-2019-20838 |

"No fix or entry" is not proof of exposure and not proof of safety; CentOS 7 receives no further public updates.
