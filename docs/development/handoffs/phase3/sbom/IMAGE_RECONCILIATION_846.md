# Exact-image reconciliation — #338 HEAD 846b713

Status: PARTIAL. This record binds the available image evidence to source HEAD
`846b713cf31d6f63650cb8d7d1720f731974a03a`, tree
`95ff78abdc824c272b4df99c04e06b88036d45de`, and tested merge
`d4711857d3ce259fa4259ef166888cb31d58e230`. It does not claim complete
component-level reconciliation, release acceptance, or a green Full CI run.

## Image and SBOM identity

| Image | OCI manifest digest | Syft CycloneDX component count | Reported JSON SHA-256 |
|---|---|---:|---|
| backend | `c3d7b06c8ad7977c58a20601f5842a5efd9543d5f7d26fd1c34ee09d3f3112b7` | 3,502 | `473b2968ed5b406e56d2ebbb8ced7ad44bdfa63282e03b5956ee920deaf9b412` |
| frontend | `a91748aa75b8c202eebbeea405a17cadd99e0f97c508e134b9889492a308c5a3` | 3,371 | `ca26911830cb1e4be5429055070a99fc92456a789c1455fac3834020e5969d40` |
| simulator | `e9d092757bc07ae23380d010eb2878cc568fa368fea5162cc615d272a90753e6` | 3,429 | `c52eae5e8e30e4382343236430d90523453de19fd8d899d0002f275df8181746` |

Evidence source: TV5 comment [7924522833](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7924522833), which reports the images restored and scanned in Full CI run `50877034399`. The source-lock SBOM JSON SHA-256 reported there is `33171450…` (full value/raw file not included in accessible evidence). Secret scan reported 0 findings. A later live check and TV5 correction [7924955146](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7924955146) confirm Full CI `50877034399` completed SUCCESS at this exact source HEAD/tree. CI success does not replace the missing raw component and source-map inputs listed below.

## Frontend bundle and notices

The reported built asset is `index-CxOEHTZF.js`, 309,374 bytes, SHA-256
`1e22d6f8…49e8bb`. Its source-map summary reports 29 first-party modules and
10 React/DOM/Scheduler modules. The raw source map and full mapping entries
were not available, so package-to-bundle module attribution cannot be fully
reproduced here.

This worktree now contains `frontend/public/THIRD_PARTY_NOTICES.txt`, with MIT
copyright and permission text for React 19.3.1, React DOM 19.3.1 and Scheduler
0.28.0. Vite copies `public` files into `dist`; the frontend Dockerfile copies
`dist` into the runtime image. The focused frontend build produced
`frontend/dist/THIRD_PARTY_NOTICES.txt` (1,286 bytes); source notice SHA-256 is
`77DBA6567C357165005199C3905E2922B6CF14A1991205A902B2AA529641FB39`.
Docker image rebuild and inspection were NOT_RUN because Docker is unavailable
in this environment. Exact candidate image inclusion is therefore not yet
verified.

## Missing inputs and limits

To finish reproducible C10/C11 reconciliation, attach the three raw CycloneDX
JSON files with the hashes above, the full source-lock SBOM JSON and its complete
hash, and the raw C11 source map (or its complete module mapping list). The
historical b295 snapshot is preserved verbatim in
`IMAGE_RECONCILIATION_338_B295.md`. Its exact blob is unchanged from artifact
commit `2c1afe51`; it records b295 image digests, bundle hashes, five then-open
native-library materials and evidence limits. It is not current-image evidence. Later local O2 work matched four auditwheel-SBOM
source NVRs for the lock-matching psycopg_binary 3.3.6 Linux/x86_64 wheel to
source RPMs and extracted license materials: e2fsprogs/libcom_err, keyutils,
libselinux and pcre. The source-delivery manifest and materials are kept outside
Git because they include RPM archives. Exact binary-to-source build equivalence
is not attested by the wheel SBOM alone. `libcrypt` remains open: the wheel ELF
does not match the tested glibc RPM binary and the wheel SBOM does not provide
the exact provider NVR/build. O2 is therefore PARTIAL, not closed. Package
presence in an image does not by itself establish runtime reachability. The
vulnerability disposition is in `TV3_VULNERABILITY_TRIAGE_846.csv` and is
preliminary/non-waiver.
