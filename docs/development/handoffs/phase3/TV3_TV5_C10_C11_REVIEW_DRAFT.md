# Superseded draft: C10/C11 evidence review request for TV5 (not posted)

Superseded: the `lock_sbom_sha256` limit (item 1) was fixed in `b2fe8ddc` (the JSON now records `lock_sbom_git_blob_sha256`, with a regression), the parse5 lock change was merged in `db82218a`, and TV5 reviewed C10/C11 in #338 comment 7928530542. Kept only as a record.

@NguyenDucThang-tb, please review the d31 reconciliation now on #338 (head `04d4b522`). Files are under `sbom/`: `IMAGE_RECONCILIATION_D31.md`, `.json`, `TV3_VULNERABILITY_DELTA_D31.csv`, `tools/reconcile_d31.py`. This is inventory evidence only, not a legal, license, security, waiver or release conclusion.

**Binding.** Source `d31c7dcc08097475a0c069978ebcfc855a1fab19`, tree `2b86996d3768ae2fe6bbc4cbfc0f1ae8263b06d4`. The JSON records Full CI run `50897241982` as in progress at capture; it has since completed with success for that head.

**Results.** C10: backend 43/43 and simulator 23/23 lock components matched by name and version; frontend's 3 lock components are bundled inline; no unresolved component. C11: 39 modules (29 first-party, 10 third-party) in react, react-dom and scheduler, equal to the frontend lock. Delta: 136 equivalent, 0 changed, new or removed.

**Reproduced.** A rerun on the same Windows checkout gave byte-identical outputs: JSON `a6f37500...` (equal to the committed blob), CSV `820b2345...`; script blob `7bdcd9b3...`.

**Limits to check.**
1. `lock_sbom_sha256` in the JSON hashes the CRLF working copy, not the committed LF blob. A LF checkout would produce a different JSON.

| Image | In JSON (CRLF) | Committed blob (LF) |
|---|---|---|
| backend | `0fc700b846ed8cbc9771da2cb07a49516a306c858afe8ae6c58c4ddfd2bb5a56` | `a70c1bb30c21877fbb095588792ace08a9b11abc0fef41d399c294d9092be261` |
| frontend | `82aaa52ae21f524c17164f78e2deb043d29963e33e9f5d7a961052a117f5899f` | `33171450d70df7d1a7640c4d5c8b5393114554322854099164d3124bfd93db2d` |
| simulator | `e84484498e5f0197cfa8aceb130a07899139abf1586a9a3122b527330f4fe0d4` | `b64a56465940ba8552bf0d1f4d42cb631161ba4e2047c26fd01d7dace8838561` |

2. The script keys lock entries by package name and vulnerability rows by image, so duplicates would collapse silently. The current inputs have none.
3. A raw-file manifest mismatch is recorded as `ok: false` but does not stop the run. All five were `ok: true`.
4. Native libraries inside wheels are not in the image CycloneDX files (O2 stays open). The JS-to-image equality is TV5's observation.

**CI on `04d4b522` (run `50907513169`).** The frontend job fails at `npm audit`: parse5 `8.0.1` (dev-only, through jsdom), GHSA-wp8c-jm64-5g84, high. Frontend tests, typecheck and build were skipped. No pin was changed by TV3; who owns the lock update?
