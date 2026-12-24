# D2 exact-image reconciliation checkpoint

Scope: #338 source `b295958f37b1e73a6debe6ac5e324adbb2276129`, tree
`be6e3f9bbbec79f329627388e7b5503ba2b292af`, linux/amd64 images in
CI run `50856794214`. This records TV5's exact-image observations at
https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7922415367
against the committed lock-derived inventories and section 12.2 of
`TV3_C_ACC_SBOM_LICENSE_PACKET.md`. It is agent-assisted technical evidence,
not a release, security or legal disposition.

## C10: package inventories

| Surface | Lock-derived inventory | Exact-image observation | Result |
| --- | --- | --- | --- |
| Backend Python | 43 third-party components | 43 installed locked third-party packages; first-party package and pip are additional | Package-list reconciliation reported by TV5; image CycloneDX component-by-component mapping still open |
| Simulator Python | 23 third-party components | 23 installed locked third-party packages; first-party package and pip are additional | Same limit |
| Frontend application | React 19.3.1, React DOM 19.3.1, Scheduler 0.28.0 expected in bundle | `dist` is shipped without `/app/node_modules`; image SBOM does not identify inlined packages as PURLs | PARTIAL |
| Frontend Node base/tooling | Not an application lock closure | Syft reports 146 npm components from bundled npm in the Node base | Keep separate from the three application dependencies |

Exact-image CycloneDX JSON SHA-256: backend
`8035a202d82e707a9a441f02f543b8cd3c2f0bcee980bd437f68c63732a2afc8`,
simulator `b1b9437cef901e09a926367f742caaabfe8f373e1a40a8cc9429a7e1465404c2`,
frontend `dc71790dc5194768707736bf3e5ef4a37a5fb54e6d3edd9845b26fbe893755f3`.
These are hashes reported by TV5, not locally rehashed JSON. The raw JSON is
needed for package/PURL/version reconciliation and vulnerability triage.

## C11: exact frontend bundle

The in-image `app/dist/assets/index-CbLp_8OJ.js` SHA-256 is
`5bcf0a0ec68adfbcc09dad5caa73cd7c29def49d162e2d23fbfcbdb3d8bc5706`.
TV5's local source build produced
`aa743cf7ce89b1bcde19e03f4866f4f28817f078834bc8c1ba75d6351655956c`.
The source build's map identifies React, React DOM and Scheduler but does not
prove the exact image's inlined closure. C11 remains NOT_VERIFIED until the
image bundle's own build inputs, output and provenance are tied together.

## Five bundled-library material gaps

The five files below are the section 12.2 entries whose upstream license text
has not been read. Their file names and sizes come from the lock-matching
`psycopg-binary` 3.3.6 linux/amd64 wheel inventory; the package version
evidence and source candidates come from that packet. No source RPM or
matching license file is bundled here.

| Wheel file | Component / version evidence | Matching source candidate | Remaining verification |
| --- | --- | --- | --- |
| `libcom_err-2abe824b.so.2.1` | e2fsprogs com_err; wheel SBOM `1.42.9-19.el7` | CentOS 7 `e2fsprogs-1.42.9-19.el7.src.rpm` | Read `lib/et` notices and source RPM patches |
| `libkeyutils-dfe70bd6.so.1.5` | keyutils; embedded `1.5.8`, wheel SBOM `1.5.8-3.el7` | CentOS 7 `keyutils-1.5.8-3.el7.src.rpm` | Read `LICENCE.LGPL`/`LICENCE.GPL` and source RPM patches |
| `libselinux-0922c95c.so.1` | libselinux; wheel SBOM `2.5-15.el7` | CentOS 7 `libselinux-2.5-15.el7.src.rpm` | Read `LICENSE` and source RPM patches |
| `libpcre-9513aab5.so.1.2.0` | PCRE 1; wheel SBOM `8.32-17.el7` | CentOS 7 `pcre-8.32-17.el7.src.rpm` | Read `LICENCE` and source RPM patches |
| `libcrypt-bc2db45e.so.1` | glibc `libcrypt.so.1`; glibc 2.17 symbol evidence, exact RPM release unknown | GNU glibc 2.17 source plus matching CentOS build still to identify | Identify exact build and read `COPYING.LIB`/`COPYING` |

G-SBOM-2 and O2 remain PARTIAL. O1 replacement and O3 rebuild remain NOT_RUN.
The reported Trivy counts (backend 2 Critical/99 High, simulator 2/99,
frontend 4/61) are not a CVE inventory or waiver; raw checksummed JSON is
required before deduplication and owner triage.
