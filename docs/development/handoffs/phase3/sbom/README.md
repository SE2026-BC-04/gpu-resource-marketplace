# TV3 C-ACC: lock-derived SBOMs and draft notice bundles

No legal sign-off, no compliance statement, no public release.

## 1. What these files are

These are LOCK-DERIVED SBOMs. They are computed from `uv.lock` and `package-lock.json` on 2026-12-21 (base `a49fad0b`). They are NOT image SBOMs. TV5 produces the image SBOM (gap G-SBOM-1) from the real linux/amd64 images with a CycloneDX JSON tool (TV1 D2). A lock-derived list can differ from an image (base layers, OS packages, files the Dockerfile copies or drops).

| File | Artifact | Basis | Components |
|---|---|---|---|
| `backend.lock.cdx.json` | A1 backend | `backend/uv.lock` runtime closure, no dev group, Linux CPython markers (`tzdata` is win32-only and excluded) | 43 |
| `simulator.lock.cdx.json` | A2 simulator | `simulator/uv.lock` runtime closure, same rules | 23 |
| `frontend.lock.cdx.json` | A3 frontend | the npm packages measured as inlined in `dist/` (section 4), versions from `package-lock.json` | 3 |
| `NOTICES-backend.md`, `NOTICES-simulator.md`, `NOTICES-frontend.md` | per artifact | draft third-party notice list plus a TV5 check list | n/a |

The backend count 43 equals `py -3.13 -m uv export --frozen --no-dev --no-emit-project --no-hashes --offline` (44 lines) minus `tzdata` (win32 marker). The simulator count 23 equals its export. The check was a set comparison of `name==version`; difference: `tzdata==2026.5` only.

## 2. SHA-256 of the committed bytes (LF)

```
a70c1bb30c21877fbb095588792ace08a9b11abc0fef41d399c294d9092be261  backend.lock.cdx.json
b64a56465940ba8552bf0d1f4d42cb631161ba4e2047c26fd01d7dace8838561  simulator.lock.cdx.json
33171450d70df7d1a7640c4d5c8b5393114554322854099164d3124bfd93db2d  frontend.lock.cdx.json
```

Inputs at base `a49fad0b` (SHA-256 of the LF blobs, `git show HEAD:<path> | sha256sum`):

```
c59da3ab2878528d08827e7e1afe8606032df14deb6503a712bf87ae6c6b725e  backend/uv.lock
f56aed4da70c1cc081e579eb4261441f689429f14aa9aa082f914904c9b89684  simulator/uv.lock
f960336ed1aa2d70a95fb51cbac908ea8ff40b3fa46901ad0a47627af69d746b  frontend/package-lock.json
2fb852e8f5631d73cb095b911aeba7a7571652241e23ad5bac7a0ade92729bbd  backend/Dockerfile
e15aa6e71683ff895fb0edccbcfb98ee2b6dddd6c07a3b02fe0fbb030d241362  simulator/Dockerfile
8e70c75dc22c11dcc00acfefa869f84229febbc1e920dd25f791644f3dfcf1a1  frontend/Dockerfile
```

The Windows working copy has CRLF (core.autocrlf=true), so `sha256sum` on a checked-out file can differ from the values above; hash the blob (`git show <rev>:<path> | sha256sum`).

## 3. How to regenerate (standard library only, Python 3.11 or newer, run from the repository root)

```
S=docs/development/handoffs/phase3/sbom
python $S/tools/gen_lock_sbom.py python backend/uv.lock backend $S/backend.lock.cdx.json
python $S/tools/gen_lock_sbom.py python simulator/uv.lock simulator $S/simulator.lock.cdx.json
python $S/tools/gen_lock_sbom.py npm frontend/package-lock.json $S/tools/frontend-inlined-packages.json frontend $S/frontend.lock.cdx.json
python $S/tools/gen_notices.py backend $S/backend.lock.cdx.json $S/NOTICES-backend.md      # likewise simulator, frontend
python $S/tools/check_cdx_structure.py $S/*.cdx.json
```

The output has no timestamp or random id, so equal inputs give equal bytes. License ids come from `tools/license-map.json` (copied from the base-note values in the packet); `NOASSERTION` marks packages whose metadata has no usable SPDX value.

## 4. Frontend: measured contents of `dist/` (G-SBOM-5)

Run in this worktree on a Windows host (Node 24.21.0, npm 11.19.0; the Dockerfile uses Node 24.22.0, so the measurement is of the lock, not of the image): `npm ci --ignore-scripts` (115 packages), `npm run build` (`tsc -b && vite build`, vite 8.3.7, 53 modules). Output (not committed): `dist/index.html`, `dist/assets/index-d1c8JaXR.css` (SHA-256 `42201e3b...00d5`), `dist/assets/index-Cr6vSQ4V.js` (SHA-256 `aa743cf7...5956c`). A second build of the same sources with `vite build --sourcemap --outDir <scratch>` lists 39 sources: 29 first-party and 10 under `node_modules`: `react` (4 files), `react-dom` (4), `scheduler` (2). Versions from the lock: react 19.3.1, react-dom 19.3.1, scheduler 0.28.0, all MIT. `frontend/dist` and `frontend/node_modules` are git-ignored and were not committed. The built bundle has no license banner (0 matches for `@license`, `MIT License`, `Copyright (c)`, `Meta Platforms`).

## 5. Validation

| Check | Result |
|---|---|
| `tools/check_cdx_structure.py` (own minimal check: bomFormat, specVersion 1.5, version, required component fields, unique `bom-ref`, hash format, license objects, no dangling dependency refs) | PASS for the three files |
| Official CycloneDX 1.5 JSON schema validation | PASS for all three lock-derived JSON files on 2026-12-21: `jsonschema` 4.26.0, `Draft7Validator.check_schema` then `iter_errors` (zero errors each). Official `CycloneDX/specification` tag `1.5.1`, commit `87bf83aa73cb3b1755ddd3d89f144353ab7beaf6`, `schema/bom-1.5.schema.json`, SHA-256 `2d956c1d05c092695457a91f3b5c57c749793c013ec224a0935807cfc8ae4480`, `$id` `http://cyclonedx.org/schema/bom-1.5.schema.json`; fetched read-only via GitHub API. This validates schema shape, not package inventory, license compliance or image contents. |
| Deterministic regeneration | rebuilt into a scratch directory and compared with `cmp`: byte-identical for all three |
| Image build, image SBOM | NOT_RUN: no Docker on this machine (TV5, G-SBOM-1) |

## 6. Limits

License ids are metadata values, not legal determinations. The lock-derived JSON lists Python and npm packages only; it does not list the native libraries bundled inside wheels (those are in `TV3_C_ACC_SBOM_LICENSE_PACKET.md` sections 12 and 13 and in the NOTICES drafts), the Debian base layers, the Node runtime or first-party code.


## Matched scan scope, 2026-12-24

The private matched scan is reconciled in the [final closure packet](../TV3_FINAL_CLOSURE_PACKET.md). It covers reconstructed image tree `9036f7ce`; current #338 uses different Docker base inputs. These historical lock/image SBOMs and NOTICES remain unchanged. Current image SBOM, bundled-library/license inventory and distributed-layer N2 checks must bind to final image IDs. The vulnerability CSV alone cannot regenerate or verify these artifacts.
