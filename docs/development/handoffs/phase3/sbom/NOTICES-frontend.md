# NOTICES draft: frontend artifact (linux/amd64)

Agent-assisted TV3 note, not a human review. Draft assembled from the lock-derived SBOM and from license file names read inside the lock-hash-checked amd64 wheels. It is a draft list for review. It is not a legal notice, not legal advice and not a compliance statement.

Status: DRAFT. Release target per TV1 D2: linux/amd64 only. Image content is not verified (no Docker here); section 'TV5 check list' says what to confirm on the real image.

## 1. Runtime components

The runtime image holds the Node base image, `/app/dist` and `server.mjs`. No `node_modules` is copied (frontend/Dockerfile lines 18-19). The only third-party code that reaches the image from this project is what Vite inlined into `dist/assets/*.js` (measured by sourcemap, see README section 4).

| Component | Version | License id | License text in source package | License text in the image |
|---|---|---|---|---|
| react (npm) | 19.3.1 | MIT | `node_modules/react/LICENSE` (build stage only) | NOT PRESENT in `dist/` by measurement: the built bundle contains no license banner or copyright text (grep for `@license`, `MIT License`, `Copyright (c)`, `Meta Platforms`: 0 matches) |
| react-dom (npm) | 19.3.1 | MIT | `node_modules/react-dom/LICENSE` (build stage only) | NOT PRESENT in `dist/` by measurement: the built bundle contains no license banner or copyright text (grep for `@license`, `MIT License`, `Copyright (c)`, `Meta Platforms`: 0 matches) |
| scheduler (npm) | 0.28.0 | MIT | `node_modules/scheduler/LICENSE` (build stage only) | NOT PRESENT in `dist/` by measurement: the built bundle contains no license banner or copyright text (grep for `@license`, `MIT License`, `Copyright (c)`, `Meta Platforms`: 0 matches) |

Consequence for the notice bundle: the MIT copyright and permission text of react, react-dom and scheduler (Copyright (c) Meta Platforms, Inc. and affiliates, per the first lines of their LICENSE files) does not travel in `dist/`. A notice file has to be added to the image or shipped beside it by an owner decision; this draft does not add it.

## 2. Other content in the runtime image

| Item | License | Where the text is |
|---|---|---|
| Node.js runtime and bundled npm (base image `node:24.22.0-bookworm-slim@sha256:a5f4366e...daee5`) | MIT and bundled third-party licenses | inside the base image (TV5 reads; not read here) |
| Debian bookworm-slim packages | per package | `/usr/share/doc/*/copyright` in the base image (TV5 reads; not read here) |
| `server.mjs`, first-party `dist/` code | first party; the repository has no root `LICENSE` file (base note P-1, G-LIC-3) | n/a |

Build-only and not in the runtime image (stated, not inventoried): vite 8.3.7, @vitejs/plugin-react 6.1.2, lightningcss 1.33.0 and 11 platform packages (MPL-2.0, build stage only), typescript, test tooling.

## TV5 check list (real image; this draft proves nothing about the image)

1. C12: image architecture is linux/amd64.
2. C4: `/app` holds only `dist` and `server.mjs`; no `node_modules`, no `lightningcss*` anywhere.
3. Confirm whether any file in the image carries the MIT text of react, react-dom, scheduler (expected: none; this draft found none in `dist/`).
4. Read the Node and npm license files in the base layer (`/usr/local/LICENSE` or `/usr/local/lib/node_modules/npm/LICENSE`, if present) and `/usr/share/doc/*/copyright`.
5. C10: CycloneDX JSON image SBOM; compare its npm components with the 3 listed here.
