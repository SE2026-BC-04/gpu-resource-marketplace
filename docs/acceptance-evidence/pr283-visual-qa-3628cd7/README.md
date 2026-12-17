# TV5 PR #283 rendered visual QA

- Revision: `3628cd7ea1a7520aa862bc1d0a31e15a750978b5`
- Tree: `c6a05955f8a35299f8e5f5b987278d1576284294`
- Base main: `7bc13cc8c97a98d628be963cacaf6650329d5a4d`
- Browser: Playwright 1.64.1, HeadlessChrome 156.0.8078.80 in Docker.
- Data: deterministic synthetic Client accounts, Jobs and dispute responses through Playwright route mocks. This is rendered mock visual QA, not live API or native backend acceptance.
- Evidence: 41 PNGs; 28 screen/viewport combinations plus expanded History and state variants. See `artifact/manifest.json` for measurements and interaction records.
