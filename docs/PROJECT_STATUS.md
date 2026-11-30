# NASA APOD Project Status

## Purpose and objectives

NASA APOD is a Flask application that displays NASA's Astronomy Picture of the
Day at `/apod/`. Its objectives are to provide the current APOD, the immediately
preceding APOD, and a persistent favorites gallery while preserving provenance,
safe caching, and reliable operation across two Kubernetes replicas.

## Repository and versions

- Repository: `/home/kevwal/appLearning/nasaApod`
- Branch: `dev`
- Last known commit before the current uncommitted Phase 4/5 work:
  `336d37d` (`Add project status document`)
- Development version: Phase 4 migration plus Phase 5 regression hardening,
  implemented locally and uncommitted.
- Production version at the last verified operational inspection:
  `ghcr.io/kevwal1/nasa-apod:f15c2b9-tabslots2@sha256:39655f...`
- Production deployment was not changed by the current work.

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
actions below are now complete. Deployment remains separately authorized and
has not occurred.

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
- Production invalid current/yesterday records remain untouched and require a
  controlled recovery operation.
- The current working tree is uncommitted.
- `ruff` validation remains unavailable because the tool is not installed.
- Pillow 13.0.0 is pinned, compatible with Python 3.12, and was used for the
  validation run. It replaces 11.1.0 in accordance with current Pillow release
  guidance favoring the latest stable line.

## Production deployment status

The Phase 4/5 implementation is not deployed. Production remains on the last
verified immutable image listed above. No Kubernetes resources, production PVC
files, or Secrets were changed.

Technical pre-production validation after the final corrective actions is
**GO**. This is not deployment authorization. Image build/publication,
controlled cache recovery, and rollout remain separate authorized operations.

Before deployment, verify:

1. actual PVC-mounted NFS advisory locking across both pods;
2. image build and immutable registry digest;
3. Kubernetes rollout and pod logs;
4. direct Ingress and nginx `/apod/` routes;
5. `/apod/healthz` and `/apod/status`;
6. controlled recovery of invalid current/yesterday records;
7. dependency installation and lint validation in the production build
   environment.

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
- Install/run `ruff check .`.
- Build and validate the container locally; do not publish yet.
- Review the uncommitted diff and authorize deployment separately.
- Perform controlled production cache recovery.
- Deploy only after the above checks pass.

## Last updated

2026-11-30
