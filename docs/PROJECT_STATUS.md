# NASA APOD Project Status

## Purpose and objectives

NASA APOD is a Flask application that displays NASA's Astronomy Picture of the
Day at `/apod/`. Its objectives are to provide the current APOD, the immediately
preceding APOD, and a persistent favorites gallery while preserving provenance,
safe caching, and reliable operation across two Kubernetes replicas.

## Repository and versions

- Repository: `/home/kevwal/appLearning/nasaApod`
- Branch: `dev`
- Development commits: `11841ef` (`Migrate APOD to supported NASA API and
  harden cache`) and `31865ac` (`Pin APOD deployment to validated image`),
  pushed to branch `dev`.
- Production image: `ghcr.io/kevwal1/nasa-apod:11841ef@sha256:dfc182db4210c493c16a1cf8dcc0c1e6b96d02ba5eea1ee1bc9e4b1e868d68a6`.
- Production is running the Phase 7 release. The branch has not been merged
  to `main`.

## Architecture

The application runs Flask under Gunicorn on port 8080 as non-root UID 10001.
Kubernetes runs two replicas in namespace `apps` behind:

```text
appServer nginx /apod/
  -> shared Traefik edge
  -> nasa-apod-app Ingress
  -> ClusterIP Service
  -> two Flask/Gunicorn pods
```

The application keeps the existing three-tab UI:

1. current APOD media and explanation;
2. yesterday's APOD;
3. favorites thumbnails and selected full-size content.

The shared stylesheet is loaded from `/shared-style/portal-theme.css`.

The authoritative shared application UX standard is
`/home/kevwal/appLearning/app-style/docs/UX_STANDARD.md`. It is a mandatory
review requirement before user-facing changes. APOD remains responsible for
its application shell, data acquisition, cache and persistence policy,
application-specific states, and domain error recovery.

## Completed development phases

### Phase 1 — production failure investigation

Confirmed that Kubernetes, Service, Ingress, nginx, and Flask were serving
content successfully while NASA's legacy API supplied a generic NASA logo.

### Phase 2 — causal investigation

Confirmed that the production API credential was present and the legacy API
returned HTTP 200 with semantically invalid fields: title `NASA Science` and a
generic NASA logo URL. The application accepted the response and cached it.

### Phase 3 — migration design

Verified NASA's supported WordPress APOD Basic endpoint and designed an adapter
to preserve the existing internal record and favorites model.

### Phase 4 — implementation

Implemented locally, but not deployed:

- WordPress APOD adapter in `nasa_api.py`;
- latest and exact-date retrieval;
- `hdurl` image mapping and permalink preservation;
- HTML-to-text normalization;
- metadata and URL validation;
- NASA logo rejection;
- staged Pillow image validation;
- immutable content-hash media filenames;
- shared refresh locking;
- persisted refresh state and throttling;
- exact current/yesterday semantics;
- safe video-source extraction;
- `/apod/status` diagnostics;
- documentation and regression coverage.

### Phase 5 — implementation review and hardening

Implemented locally, uncommitted, and not deployed:

- corrected list-response handling;
- coordinated publication for refresh and favorites writes;
- persisted retry state;
- stale-content indication;
- active route/cache regression tests;
- adapter security and semantic-validation tests.

### Phase 6 — final pre-production validation

Validation completed locally and against the existing cluster without deploying:

- cross-pod lock verification on the actual shared PVC passed; one pod held a
  unique temporary lock while the other pod was blocked;
- the temporary lock file was removed after verification;
- local multi-process `flock` contention passed;
- failure injection proved invalid API data and corrupt media do not replace
  known-good records;
- favorites remained unchanged during failure injection;
- full test suite, syntax compilation, and diff checks passed.

Phase 6 deployment recommendation was initially **NO-GO**. The final corrective
actions below were completed, then Phase 7 deployment was separately authorized
and completed.

### Phase 6 final corrective actions

- Favorite image downloads now reuse the staged validated media path.
- Invalid favorite media is rejected before favorite metadata is written.
- Existing favorite media is reused without rewriting or migration.
- Favorite writes remain inside the shared filesystem coordination lock.
- PVC lock-release, process-termination, atomic-replacement, and concurrent
  temporary-write checks all passed.
- Pillow was upgraded from 11.1.0 to 13.0.0.

## NASA API and external dependencies

The active endpoint is:

```text
https://science.nasa.gov/wp-json/wp/v2/apod-basic
```

The application does not send an API key to this endpoint. `NASA_API_KEY` may
remain present in the Kubernetes manifest for compatibility but is not used by
the new adapter. The legacy endpoint is no longer in the active acquisition
path.

The adapter uses:

- `requests` for bounded HTTPS requests;
- Python standard-library HTML parsing and URL/network validation;
- Pillow for image decoding and format validation.

RSS acquisition and public website scraping are intentionally not implemented.

## Persistent storage

Production uses PVC `nasa-apod-storage` in namespace `apps`, backed by the
`nfs-csi` StorageClass with ReadWriteMany access and mounted at `/data/apod`.
Local development uses `NASA_APOD_STORAGE_DIR`, defaulting to `/data/apod`.

Persistent files include:

- `current_apod.json`;
- `yesterday_apod.json`;
- `favorites.json`;
- legacy `apod_store.json`;
- `images/` media files;
- shared refresh lock and refresh-state files.

New daily media uses immutable names containing publication date and content
hash. Existing fixed-name media and favorites remain readable. No destructive
storage migration or broad cleanup is implemented.

## Configuration requirements

- `PORT`: defaults to `8080`.
- `NASA_APOD_API_URL`: optional endpoint override for tests.
- `NASA_APOD_STORAGE_DIR`: cache and favorites directory.
- `NASA_APOD_REFRESH_CURRENT_SECONDS`: default 3600 seconds.
- `NASA_APOD_REFRESH_STALE_SECONDS`: default 900 seconds.
- `NASA_APOD_REFRESH_FAILURE_SECONDS`: default 900 seconds.
- `NASA_APOD_LOCK_TIMEOUT_SECONDS`: default 15 seconds.

No credentials belong in source control, images, manifests, logs, or status
responses.

## Testing and validation

Baseline testing could not run initially because the host lacked Python
dependencies. After installing requirements into an isolated temporary
environment:

```text
15 tests run
15 passing
5 skipped
0 failing
```

The passing tests cover API normalization, exact-date behavior, logo rejection,
unsafe destinations, video extraction, status/route behavior, and invalid
yesterday suppression. The five skipped tests are the original legacy-API
fixture tests; their applicable behavior has been replaced by current adapter
and route tests.

Also verified:

- Python syntax compilation passed;
- `git diff --check` passed;
- live supported-API smoke test returned correct current and previous APODs;
- isolated application smoke test rendered the correct current APOD and did not
  render `NASA Science`.

`ruff` was unavailable in the local environment. Full real multi-process tests
against an NFS mount were completed during Phase 6 using uniquely named
temporary paths on the actual shared PVC. No APOD or favorites files were
touched.

Phase 6 failure-injection checks passed for invalid metadata, corrupt image
downloads, fallback preservation, and favorites preservation.

The five skipped tests are individually classified as follows:

1. `test_api_error_is_safe_for_browser`: obsolete legacy API fixture; current
   acquisition failure handling is covered by adapter and cache tests.
2. `test_apod_routes_render_image`: obsolete legacy response/image fixture;
   current route rendering is covered by `test_routes_phase5.py` and smoke
   testing.
3. `test_fallback_uses_cached_record`: obsolete legacy fixture; current
   fallback and invalid-cache behavior is covered by failure-injection tests.
4. `test_favorites_add_and_remove`: obsolete legacy fixture; current favorites
   persistence and protected media are covered by route and favorite tests.
5. `test_health_routes`: applicable health behavior is covered by active route
   regression tests; the skipped copy remains only in the obsolete fixture
   class.

## Known issues, risks, and limitations

- `fcntl.flock()` cross-pod behavior passed on the current NFS CSI PVC, but this
  should be rechecked after any storage or CSI changes.
- DNS destination validation and the later HTTP connection are separate
  operations, leaving a theoretical DNS rebinding risk. A trusted-origin-only
  restriction would reject legitimate APOD media hosted outside NASA, so the
  current bounded HTTPS/public-address checks are retained. Risk acceptance is
  reasonable for this low-volume outbound client; pinned egress is the next
  mitigation if threat requirements increase.
- Video-source behavior has deterministic fixture coverage, but the live
  October 16 video record was not rechecked during Phase 5.
- `ruff` validation remains unavailable because the tool is not installed.
- Pillow 13.0.0 is pinned, compatible with Python 3.12, and was used for the
  validation run. It replaces 11.1.0 in accordance with current Pillow release
  guidance favoring the latest stable line.

## Phase 7 production deployment and recovery

Implemented, built, published, deployed, and verified:

- The validated image was built and pushed under tag `11841ef`; Kubernetes is
  pinned to the immutable digest shown above.
- The old Deployment was scaled to zero before the controlled storage backup.
- Backup archive: `/home/kevwal/backups/nasa-apod/nasa-apod-20261130T2237Z.tar.gz`
  on `ansible1`; size 548K; SHA-256
  `ea3ded880532676bf7744d479fedab3f3e0c10726b4cd329cf5d94706b597a09`.
  It contains the APOD records, favorites metadata, legacy record, and all
  existing image files. The archive is outside the PVC.
- Deployment rollout completed with two Ready replicas on worker1 and worker2,
  zero restarts, and both containers reporting the expected image digest.
- Controlled recovery occurred through the application on first production
  request. Current is `2026-11-30 — Supermoon Before Star Cluster`; yesterday
  is `2026-11-29 — Barnard 68: Dark Molecular Cloud`. Both are image records
  with validated immutable local media paths.
- `/apod/healthz` returned `{"status":"ok"}` and `/apod/status` reported a
  fresh valid cache from `nasa-wordpress-apod-basic`.
- The public nginx `/apod/` route rendered both APOD records and `Saved
  favorites: 2`; no `NASA Science` logo content was present.
- Existing favorites were preserved without rewrite or migration. Their
  metadata SHA-256 remained `2833d69bb0a14080b7fa1a2a1638d3b402be8e42c761c6fe039a76aa89d10618`;
  the two image hashes remained `3dce21f15a55757c014930674f5ea84be1aa1a3692c1358b9148529543607771`
  and `ec68514dc1b910f769f29b4fbe7f01d007c377d109920e382955de5a3c896951`.
- No application errors or unexpected restarts appeared in the post-rollout
  log review. The temporary maintenance pod was removed.

Rollback: scale the Deployment to zero, verify the PVC remains intact, restore
the backup only if required, and apply the previous immutable image
`ghcr.io/kevwal1/nasa-apod:f15c2b9-tabslots2@sha256:39655f...` (the complete
reference is retained in the deployment history and backup/change record).
Roll back the application image before considering any data restoration; do
not recreate or delete the PVC.

Production deployment status is **GO / successfully deployed**. The release is
implemented, tested, deployed, and verified. Remaining operational work is
normal monitoring and separately authorized future promotion from `dev` to
`main`; no deployment blocker remains from the intentionally deferred Phase 6
build, cache-recovery, or deployment activities.

## Outstanding tasks and recommended next steps

- Monitor the first normal refresh cycle and retain the external backup until
  the release is accepted.
- If required by release policy, separately review and merge `dev` to `main`.
- Keep the DNS/HTTP time-of-check/time-of-use risk accepted for this low-volume
  client, or add narrowly scoped egress controls later if threat requirements
  change. Do not introduce a proxy solely for this release.

## Portal launch and APOD performance investigation

The portal owns the `Open app` controls. Before this change, they were plain
same-tab anchors with no duplicate-activation protection; rapid activation
could queue multiple navigation requests, although a single normal click did
not open a new tab. Launch protection was implemented in `appPortal`, not in
the APOD application.

The deployed APOD route was measured read-only before the local correction:

- `/apod/`: 1.50–1.82 seconds to first byte across three requests.
- `/apod/healthz`: 5–9 milliseconds.
- `/apod/status`: 24–38 milliseconds.
- Portal `/`: approximately 1 millisecond.

Inspection confirmed a backend performance defect: every fresh APOD page request
acquired the shared NFS refresh lock and rewrote state files, despite the cache
being fresh. Fresh reads now bypass the shared lock and coordinated write; the
lock and synchronous NASA/current-plus-yesterday acquisition remain in place
when refresh is actually due. Refresh eligibility is rechecked after lock
acquisition so a waiting replica does not perform a duplicate upstream refresh.
No background worker, data migration, or production storage change was
introduced.

The performance correction and regression test are implemented locally in
`app.py` and `tests/test_routes_phase5.py`; they are not deployed. The complete
suite ran 16 tests: 16 passed, 5 skipped, and 0 failed. Python and JavaScript
syntax checks and `git diff --check` passed; Ruff was unavailable. Browser media
uses immutable content-hash filenames, so unchanged media remains browser
cacheable. Live image-render timing was not measured with a browser profiler.

Last updated: 2026-12-01

## Shared UX standard and reference implementation

The documentation-only UX-1A phase established the shared application UX
standard and repository responsibilities. The approved APOD design is planned,
not deployed:

- render fresh validated cached content immediately;
- preserve stale but usable content during refresh;
- use local skeletons only for missing regions;
- keep NASA acquisition out of the initial response path where practical;
- preserve favorites and existing validation, locking, throttling, storage, and
  current/yesterday semantics.

Outstanding UX implementation work includes separating fast page rendering
from refresh acquisition, adding progressive region updates where useful, and
adopting shared loading/status primitives after they are implemented in
`app-style`. No application functionality was changed in the documentation
phase.

## Deployment and rollback procedures

Deployment should follow the existing Kubernetes-first process:

1. validate the image and manifests locally;
2. verify the target Kubernetes context and current resources;
3. use `kubectl diff` before applying changes;
4. apply the Deployment/Service/Ingress changes only with authorization;
5. wait for rollout completion and inspect logs;
6. verify direct Traefik and nginx-facing routes.

Use an immutable image tag and digest. Rollback should select the previously
verified immutable Deployment image, wait for rollout completion, and recheck
the application routes and persistent data. Do not delete the PVC during
rollback.

Production cache recovery must first create a backup, retrieve current and
exact previous-day records through the supported API, validate metadata/media,
publish atomically under the shared lock, and preserve favorites and legacy
records.

## Outstanding tasks and recommended next steps

- Preserve the recorded successful NFS lock verification and repeat it after
  any PVC/CSI change.
- Install/run `ruff check .` when the tool is available; its absence was not a
  release blocker.
- Monitor the deployed release and retain the verified backup through release
  acceptance.
- Review and merge `dev` to `main` only if separately authorized.

## Last updated

2026-12-02
