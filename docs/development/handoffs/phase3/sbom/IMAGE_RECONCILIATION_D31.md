# D31 exact-image reconciliation (C10, C11, vulnerability delta)

Scope: #338 source `d31c7dcc08097475a0c069978ebcfc855a1fab19`, tree `2b86996d3768ae2fe6bbc4cbfc0f1ae8263b06d4`, tested merge `e5bd9279785b8e6e4dd1dc898c3a67d46b26b76d`, Full CI run `50897241982` (IN_PROGRESS at TV5 capture; shard 2 pending at last check, so the required technical gate is not treated as passed). Input is TV5 comment [7927257186](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7927257186) and its unlisted raw artifacts, which are kept outside Git and are not published here. This is technical inventory evidence only, not a legal, license, security, waiver or release decision.

## Raw artifact verification

All five files named in TV5's `evidence-manifest.json` were downloaded and matched the manifest in size and SHA-256 (5/5). The manifest itself hashes to `c289d0dbde38d859336e6ed43ffcbe4b844f281e34ebc3f5d7c73b506679c3d9`. The three image config digests in the manifest equal those in the Trivy CSV: backend `sha256:d68274a5...628dbe`, frontend `sha256:6af25bdf...014e68`, simulator `sha256:07b0eb44...d1ce53`. These are TV5's recorded digests; TV3 did not rebuild or re-scan the images.

| Raw file | SHA-256 |
|---|---|
| backend.image.cdx.json | `9cd606bd1ddbfe3a6685d4dd9574d3f6ee1243dbdf5f1d87891e07cf6d884736` |
| frontend.image.cdx.json | `a27bae34ecc1f83d4456596c259363912fda9ef75140d6ada3cf57929cafb9e9` |
| simulator.image.cdx.json | `3086c5800766c5c5744f2b1867fc397ae7fd53b6fa9b4cbcdbdc5d6e312b1f22` |
| frontend-module-to-package-d31.json | `5450f65a1519d05ac1cd5e023678021a55c700943c48c13690e2ac2fcca26c7a` |
| trivy-vulnerability-inventory-d31.csv | `7c99d1e02fdf5a88fc1ade43e9258e102dec301ad398d8d899827b354ed7e5fa` |

## C10 component reconciliation

Machine-readable result: `IMAGE_RECONCILIATION_D31.json` (SHA-256 `acc161b619356598ae5c47a7b13419220c1bd90adaad32da30a1f7080e4b0508`), produced by `tools/reconcile_d31.py` (SHA-256 `ba79dcef35bfba6a993a8a6670722695213f96c5054c820265b1aac59ccf64b5`) with `tools/blobhash.py` (SHA-256 `eb9338573e9b4125b5b72a6dbdb101ce9d0dd7b9732e93bf434599681e88b87c`). Lock SBOM hashes in the JSON (`lock_sbom_git_blob_sha256`) are SHA-256 of the committed Git blob bytes at HEAD, so a CRLF checkout does not change them; raw external artifact hashes are of the bytes as received and are never normalized (a first version hashed the CRLF working copy and was corrected; regression `backend/tests/test_sbom_blob_hash.py`). Lock blob hashes: backend `a70c1bb30c21877fbb095588792ace08a9b11abc0fef41d399c294d9092be261`, frontend `33171450d70df7d1a7640c4d5c8b5393114554322854099164d3124bfd93db2d`, simulator `b64a56465940ba8552bf0d1f4d42cb631161ba4e2047c26fd01d7dace8838561`. Matching is by normalized package name plus exact version against the committed `*.lock.cdx.json`; image file entries (3,344 / 3,135 / 3,291) are not components.

| Image | Lock components | Matched (name+version, PURL ecosystem) | Version mismatch | Missing from image | Bundled/inlined | Base OS (deb + os) | Base runtime | Bundled in base package | First-party | Unresolved |
|---|---|---|---|---|---|---|---|---|---|---|
| backend | 43 | 43 | 0 | 0 | 0 | 106 | 2 (pip, python) | 6 (pip distlib launcher stubs) | 1 | 0 |
| simulator | 23 | 23 | 0 | 0 | 0 | 106 | 2 (pip, python) | 6 | 1 | 0 |
| frontend | 3 | 0 | 0 | 0 | 3 (react 19.3.1, react-dom 19.3.1, scheduler 0.28.0) | 89 | 147 (146 npm of the Node base, node) | 0 | 0 | 0 |

The three frontend lock components are not installed packages in the image (no `/app/node_modules`); they are classified BUNDLED_INLINED only because the C11 module-to-package mapping places all 10 third-party modules in exactly those three packages and versions, and the exact JS hash matches. Classification rules are in the script; base-runtime means a package found under the pinned base image's Python site-packages or npm/yarn trees and not in the lock. No component is unresolved. Native libraries bundled inside wheels (libcom_err, keyutils, libselinux, pcre, libcrypt) are not in these image CycloneDX files; that remains the O2 gap.

## C11 frontend bundle and notice

VERIFIED for the exact d31 image, as inventory evidence: the module mapping lists 39 source-map modules, 29 first-party and 10 third-party; the third-party set is react 19.3.1, react-dom 19.3.1 and scheduler 0.28.0 and equals the committed frontend lock set and versions. The rebuilt JS (309,374 bytes, source-map trailer removed) has SHA-256 `f795901c97aef6cab9fc69f88569ee0631c9062267a3e48263ff2bb72e832549`, which TV5 reports as identical to the asset extracted from the exact CI frontend image. `/app/dist/THIRD_PARTY_NOTICES.txt` in that image has SHA-256 `77dba6567c357165005199c3905e2922b6cf14a1991205a902b2aa529641fb39`, equal to the committed `frontend/public/THIRD_PARTY_NOTICES.txt` at this HEAD (hash checked locally). Limits: the JS-to-image equality is TV5's observation; TV3 verified the mapping, the committed notice hash and the lock equality, and did not rerun the Docker build. The mapping has no source contents. The notice covers three MIT packages and is not a legal acceptance. The older `NOTICES-*.md` files remain generated lock-derived drafts and were not edited.

## Vulnerability delta against the 846 triage

`TV3_VULNERABILITY_DELTA_D31.csv` (SHA-256 `820b2345a3f554519130a169786ae4c1d26a8ab43a925a31ef1a8de1044b6ba6`) compares the 136 Critical/High package-vulnerability-severity pairs of `TV3_VULNERABILITY_TRIAGE_846.csv` with the current d31 inventory (468 backend, 329 frontend, 468 simulator rows; Critical/High 2/99, 4/61, 2/99; secret findings 0). Result: 136 EQUIVALENT, 0 CHANGED, 0 NEW_IN_D31, 0 REMOVED_IN_D31. Equivalent means identical image set, installed versions and scanner fixed versions per pair. The image config digests differ from the 846 set because the image was rebuilt for the new HEAD; the package versions did not change. The 846 triage statuses and dispositions therefore carry over unchanged (`carried_disposition = CARRIED_FROM_846_UNCHANGED`, column in the CSV): 56 FIX_AVAILABLE, 2 NOT_AFFECTED, 78 UNKNOWN as in the 846 README. No waiver, no mass upgrade, no remediation scope was approved; owner triage stays open.
