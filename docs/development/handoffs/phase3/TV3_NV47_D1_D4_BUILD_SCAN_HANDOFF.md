# NV47: D1–D4 base image remediation, build/scan handoff (TV5, TV4)

Authority: TV1 comment 7935668337 on #338 (D1, D2, D4 approved; D3 approved with condition). Base `04d4b522`.
**Linux build, scan and compose smoke: `NOT_RUN`** (no Docker on the TV3 host). "56/56 FIX_AVAILABLE resolved" is a hypothesis until TV5 scans.

## Pins (re-verified against the Docker Hub registry, 2026-12-22, read-only)

| Image | Index digest (pinned in Dockerfiles) | linux/amd64 manifest | Created |
|---|---|---|---|
| `python:3.12.16-slim-bookworm` | `sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2` | `sha256:139b4d7d7a59d354cc889099e972f4b3e1652b71ee03209024e74c76660d8ac7` | 2026-12-19 |
| `node:24.24.0-bookworm-slim` | `sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202` | `sha256:1e2a191da7ef812346099744c3eabe9206ad21fdde53e9c2f5d2eaa76aeb60e0` | 2026-12-19 |

Release notes: Python 3.12.16 (2026-10-25) is a security release. Node 24.23.0 is a minor release (npm 11.21.3); 24.24.0 (2026-12-09) is a security release with TLS, HTTP and HTTP/2 behavior changes, OpenSSL 3.5.10 and undici 7.30.4.

## D3 condition evidence (npm/npx removed from the frontend runtime stage only)

- Entrypoint: the base `docker-entrypoint.sh` (read from the pinned image layers) uses `command -v` and `exec`; `CMD ["node", "server.mjs"]`.
- Healthcheck: `node -e fetch(...)` in `frontend/Dockerfile` and `compose.yaml`; `compose.deploy.yaml` does not override it.
- Serving: `frontend/server.mjs` imports only `node:` built-ins; the runtime stage has no `node_modules`.
- Operations: `tools/` and the workflows run no npm or `docker exec` command inside the frontend container; deploy probes use the Python images.
- Build stage: unchanged apart from the digest; it still runs `npm ci` and `npm run build`.
- Notices: `/usr/local/LICENSE` (Node, includes the npm section) and `/app/dist/THIRD_PARTY_NOTICES.txt` stay.
- Limit: `rm` in a later layer hides the files from the final filesystem and from squashed scans, but the bytes remain in the base image layers that are distributed. Removing them would need a different runtime base (not approved).

## Local results (Windows, not a substitute for Linux)

- Node 24.24.0 / npm 11.21.3, lock blob `7e36f3d8` unchanged: `npm ci --engine-strict` OK; Vitest 319/319; typecheck OK; build OK; notice SHA-256 after CR removal `77dba6567c357165005199c3905e2922b6cf14a1991205a902b2aa529641fb39`.
- Python 3.12.15 only (no 3.12.16 interpreter available to uv here): `test_compose_topology.py` + `test_ci_routing.py` 97 passed; `test_cd_delivery.py` 64 passed, 13 failed with the same test names on base `04d4b522`; `tools/cd/workflow_policy.py` PASS.
- **Python 3.12.16 runtime tests: `NOT_RUN`.**

## TV5: exact commands (Linux amd64, Docker; Syft 1.58.0 and Trivy 0.77.0 as in the D31 evidence)

Run from a clean clone containing the candidate commit. Use one Trivy DB for both sides.

```bash
CANDIDATE=$(git rev-parse HEAD)
OUT=$PWD/../nv47-scan; mkdir -p "$OUT"
git worktree add ../nv47-before 04d4b522
trivy image --download-db-only
trivy --version | tee "$OUT/trivy-version.txt"; syft version | tee "$OUT/syft-version.txt"
for side in before:../nv47-before after:.; do
  tag=${side%%:*}; dir=${side#*:}
  for s in backend simulator frontend; do
    docker build --pull --platform linux/amd64 -t gpm/$s:$tag "$dir/$s"
    docker image inspect gpm/$s:$tag --format '{{.Id}}' > "$OUT/$s.$tag.id"
    syft docker:gpm/$s:$tag -o cyclonedx-json="$OUT/$s.$tag.cdx.json"
    trivy image --skip-db-update --format json -o "$OUT/$s.$tag.trivy.json" gpm/$s:$tag
  done
done
docker run --rm gpm/backend:after python -c "import ssl,sys,psycopg,coincurve,cryptography;print(sys.version,ssl.OPENSSL_VERSION,psycopg.pq.__impl__)"
docker run --rm gpm/simulator:after python -c "import sys,ssl,gpu_marketplace_simulator;print(sys.version,ssl.OPENSSL_VERSION)"
docker run --rm gpm/frontend:after sh -c 'node -v; ! command -v npm; ! command -v npx; test -f /usr/local/LICENSE; sha256sum /app/dist/THIRD_PARTY_NOTICES.txt'
# compose smoke, same entry points as CI
uv run --project backend --locked python tools/compose_smoke.py
(cd frontend && npm ci && npx playwright install --with-deps chromium)
uv run --project backend --locked python tools/simulator_runtime_smoke.py
git -C . rev-parse "$CANDIDATE^{tree}" > "$OUT/tree.txt"; echo "$CANDIDATE" > "$OUT/head.txt"
```

Expected: the frontend notice hash equals `77dba656…1fb39`. Report per image: before/after findings by (CVE, package) against `sbom/TV3_VULNERABILITY_DELTA_D31.csv` (136 records), removed, remaining and **new** findings, image IDs, tool versions and DB timestamp. No waivers.

## TV4: frontend check

Run the frontend suite and browser E2E against the Node 24.24.0 image. Confirm the container is healthy, `/`, a client-side route and `/runtime-config.js` respond, and no operational step of yours relies on `npm`/`npx` inside the running container.

## Not done here

SBOMs, notices and the image reconciliation under `sbom/` still describe the old digests; regenerate them from TV5's images. `psycopg-binary` (NV48) and the frontend lock (NV46) are untouched.

## Rollback

One commit per decision (`c489f4da` D1, `c6ba6deb` D2, `7e1a7643` D3, `8737f66d` D4): `git revert` the commit and rebuild. Reverting D2 alone also needs the D4 `node-version` lines reverted.
