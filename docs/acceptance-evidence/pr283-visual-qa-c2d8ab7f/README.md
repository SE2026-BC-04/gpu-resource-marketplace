# PR #283 final-candidate browser and visual evidence

- PR: [#283](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/283)
- Candidate: `c2d8ab7f36249858bcc339b246f21f0db99855ec`
- Candidate tree: `32a451827c7d401b11a0f640f5aac8a652fba3ef`
- Merged latest main: `82d1e8a768db3bad495005583e779b5ae983661e` (tree `39c6be145cd07817f50a73d77ef05d676628221d`)
- Full CI: [#50293313982 SUCCESS](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/50293313982)
- Tested source SHA/tree: candidate SHA/tree above. Source-context artifact: [17224187720](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/50293313982/artifacts/17224187720).
- Browser: Ubuntu 24.04.3, Playwright 1.64.1, headless Chromium 156.0.8078.4.
- Data provenance: deterministic synthetic Client/Worker/listing/Job/dispute data through browser route mocks. No live customer data, production records, provider, wallet, funding, or settlement was used.

## Rendered surfaces and viewports

Client Dashboard, My Jobs, Job Details, and Job History were rendered at 1440x900, 1280x800, 768x1024, 390x844, 360x800, 681x900, and 700x900. There are 28 surface/viewport captures, plus loading/empty/error, owner isolation, and dispute interaction states. The four Worker funded-price captures are supplemental synthetic UI checks, not funded-runtime evidence.

| Surface/state | Screenshot |
|---|---|
| client dashboard 1280x800 | [PNG](screenshots/client-dashboard-1280x800.png) |
| client dashboard 1440x900 | [PNG](screenshots/client-dashboard-1440x900.png) |
| client dashboard 360x800 | [PNG](screenshots/client-dashboard-360x800.png) |
| client dashboard 390x844 | [PNG](screenshots/client-dashboard-390x844.png) |
| client dashboard 681x900 | [PNG](screenshots/client-dashboard-681x900.png) |
| client dashboard 700x900 | [PNG](screenshots/client-dashboard-700x900.png) |
| client dashboard 768x1024 | [PNG](screenshots/client-dashboard-768x1024.png) |
| client dashboard empty 1440x900 | [PNG](screenshots/client-dashboard-empty-1440x900.png) |
| client dashboard error 1440x900 | [PNG](screenshots/client-dashboard-error-1440x900.png) |
| client dashboard loading 1440x900 | [PNG](screenshots/client-dashboard-loading-1440x900.png) |
| funded price editor 1440x900 | [PNG](screenshots/funded-price-editor-1440x900.png) |
| funded price editor 390x844 | [PNG](screenshots/funded-price-editor-390x844.png) |
| funded price uncertain 1440x900 | [PNG](screenshots/funded-price-uncertain-1440x900.png) |
| funded price uncertain 390x844 | [PNG](screenshots/funded-price-uncertain-390x844.png) |
| job details 1280x800 | [PNG](screenshots/job-details-1280x800.png) |
| job details 1440x900 | [PNG](screenshots/job-details-1440x900.png) |
| job details 360x800 | [PNG](screenshots/job-details-360x800.png) |
| job details 390x844 | [PNG](screenshots/job-details-390x844.png) |
| job details 681x900 | [PNG](screenshots/job-details-681x900.png) |
| job details 700x900 | [PNG](screenshots/job-details-700x900.png) |
| job details 768x1024 | [PNG](screenshots/job-details-768x1024.png) |
| job history 1280x800 | [PNG](screenshots/job-history-1280x800.png) |
| job history 1440x900 | [PNG](screenshots/job-history-1440x900.png) |
| job history 360x800 | [PNG](screenshots/job-history-360x800.png) |
| job history 390x844 | [PNG](screenshots/job-history-390x844.png) |
| job history 681x900 | [PNG](screenshots/job-history-681x900.png) |
| job history 700x900 | [PNG](screenshots/job-history-700x900.png) |
| job history 768x1024 | [PNG](screenshots/job-history-768x1024.png) |
| job history client two not found 1440x900 | [PNG](screenshots/job-history-client-two-not-found-1440x900.png) |
| job history dispute expanded 1280x800 | [PNG](screenshots/job-history-dispute-expanded-1280x800.png) |
| job history dispute expanded 1440x900 | [PNG](screenshots/job-history-dispute-expanded-1440x900.png) |
| job history dispute expanded 360x800 | [PNG](screenshots/job-history-dispute-expanded-360x800.png) |
| job history dispute expanded 390x844 | [PNG](screenshots/job-history-dispute-expanded-390x844.png) |
| job history dispute expanded 681x900 | [PNG](screenshots/job-history-dispute-expanded-681x900.png) |
| job history dispute expanded 700x900 | [PNG](screenshots/job-history-dispute-expanded-700x900.png) |
| job history dispute expanded 768x1024 | [PNG](screenshots/job-history-dispute-expanded-768x1024.png) |
| job history dispute open 1440x900 | [PNG](screenshots/job-history-dispute-open-1440x900.png) |
| job history dispute refreshed 1440x900 | [PNG](screenshots/job-history-dispute-refreshed-1440x900.png) |
| my jobs 1280x800 | [PNG](screenshots/my-jobs-1280x800.png) |
| my jobs 1440x900 | [PNG](screenshots/my-jobs-1440x900.png) |
| my jobs 360x800 | [PNG](screenshots/my-jobs-360x800.png) |
| my jobs 390x844 | [PNG](screenshots/my-jobs-390x844.png) |
| my jobs 681x900 | [PNG](screenshots/my-jobs-681x900.png) |
| my jobs 700x900 | [PNG](screenshots/my-jobs-700x900.png) |
| my jobs 768x1024 | [PNG](screenshots/my-jobs-768x1024.png) |

## Observed checks

- No document/body horizontal overflow across the 28 Client surface/viewport combinations.
- No browser page errors. One `net::ERR_ABORTED` was observed for a pending dispute read intentionally invalidated by collapse/reopen; the stale result did not replace the current state.
- Thirteen keyboard focus stops showed visible focus styling. Dispute collapse/reopen and refresh were exercised with the keyboard; the expanded panel exposed `aria-expanded=true`, its panel was visible, and exactly one `role=status` announcement was present.
- Switching to a second Client session hid the previous Client Job rows.
- Supplemental Worker funded-price screens at 1440x900 and 390x844 had no document/body overflow; all inspected interactive controls were 44px high. A mocked PATCH 503 followed by readback displayed an uncertain-write message, not a success state.
- Loading, empty and error presentation was captured for the Dashboard. Detailed measurements and interaction/session observations are in [`manifest.json`](manifest.json) and [`funded-manifest.json`](funded-manifest.json).

## Automated verification on this candidate

- Local focused frontend suite: 179 tests passed; typecheck and production build passed.
- Exact-head Full CI #50293313982: required technical quality gate, all four Backend/PostgreSQL shards, Simulator, Frontend tests/typecheck/build, Compose smoke/image build, image restore/provenance, real SeaweedFS S3 compatibility, Foundry/disposable Anvil, PowerShell, and source/lock/Compose validation passed. Repository policy skipped publication/deployment jobs and the Fast-only jobs under Full routing.
- Backend JUnit: 10,638 testcases, 0 failures, 0 errors, 125 skips across four shards. Artifacts: [shard 0](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/50293313982/artifacts/17226668049), [shard 1](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/50293313982/artifacts/17226454538), [shard 2](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/50293313982/artifacts/17225194768), [shard 3](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/50293313982/artifacts/17228660659).
- Frontend JUnit: 289 tests, 0 failures/errors/skips; [artifact 17223344157](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/50293313982/artifacts/17223344157).
- Regression #297 ran in PostgreSQL shard 2 and passed: `tests.test_phase1_runtime_http_postgres_e2e::test_worker_client_job_lifecycle_over_http_browser_and_native_runtime_role`. The JUnit entry has no failure/error/skip. This verifies the inert funded-price PATCH and authoritative readback path; it does not claim funded API or financial acceptance.

No production/source files were changed for this visual evidence update. This packet is rendered UI evidence using deterministic mocks, not native API, provider, funding, or settlement acceptance.
