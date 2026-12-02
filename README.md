# NASA Astronomy Picture of the Day

Flask application that displays NASA's Astronomy Picture of the Day at the
canonical appServer URL `/apod/`.

## Configuration

- `PORT` defaults to `8080`.
- APOD acquisition uses NASA's supported WordPress endpoint:
  `https://science.nasa.gov/wp-json/wp/v2/apod-basic`. It does not send an API
  key. `NASA_API_KEY` remains accepted by the deployment for compatibility but
  is not used by the adapter.
- `NASA_APOD_API_URL` optionally overrides the APOD endpoint for testing.
- `NASA_APOD_STORAGE_DIR` sets local storage for cached images/metadata and
  favorites. Default is `/data/apod`.

Do not commit API credentials or `.env` files.

## Development and tests

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -m unittest discover -s tests -v
python3 app.py
```

The development routes are `/` and `/apod/`. Health checks are available at
`/healthz` and `/apod/healthz`.

## Behavior

- The page includes one portal return action only: a single "Return to Main Index"
  button styled and positioned to match the Day In History application
  (bottom-right, `portal-theme-button` style).
- The APOD landing page is tabbed with three sections:
  1. Picture Of The Day tab (main media + explanation).
  2. Yesterday tab (previous-day APOD thumbnail).
  3. Favorites tab (saved thumbnails and full-size selection).
- The portal return button stays outside the tabbed content card.
- The app checks for a refreshed latest APOD using shared storage coordination.
- If NASA times out or is unavailable, the app falls back to the most recently
  cached APOD.
- Image APOD media is cached to local storage when available.
- WordPress `hdurl` is normalized as image media while the article permalink is
  preserved separately. Upstream HTML is converted to plain text before render.
- Metadata and media are validated before publication; `/apod/status` exposes
  sanitized cache freshness and refresh state without contacting NASA.
- Newly saved favorite images use the same staged download, size, content-type,
  and Pillow validation as daily APOD media. Existing favorite files are reused
  without migration.
- Daily APOD storage keeps only two rotating slots on disk:
  current APOD and yesterday APOD.
- When a new day is retrieved, prior current APOD is moved into the yesterday
  slot and replaced.
- Favorites are persisted separately and include both the original APOD date
  and collected timestamp.

## Container

```bash
docker build -t nasa-apod:dev .
docker run --rm -p 8080:8080 nasa-apod:dev
```

The production container runs Gunicorn as numeric UID `10001` on port `8080`.

## Kubernetes

Manifests under `k8s/` define an `apps`-namespace Deployment with two replicas,
a ClusterIP Service, a `ReadWriteMany` PVC (`k8s/pvc.yaml`) for APOD/favorites
storage on `nfs-csi`, and a standard Kubernetes Ingress for `/apod/` using the
`traefik` IngressClass. Private GHCR images use the existing `ghcr-pull` Secret.
The supported WordPress endpoint does not require the legacy NASA API Secret.

`k8s/secret.example.yaml` is a placeholder template only. Do not commit real
secret values.

Apply the manifests in this order when creating resources:

```bash
kubectl apply -f k8s/pvc.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl apply -f k8s/ingress.yaml
```

Production image references must use an immutable Git SHA tag and registry
digest. The Ingress preserves the `/apod/` prefix; no strip middleware is used.

## UX standard

Before modifying user-facing functionality, review:

    /home/kevwal/appLearning/app-style/docs/UX_STANDARD.md

NASA APOD is the planned reference implementation: cache-first rendering,
visible stale content during background refresh, application-local skeletons
for missing content, and non-blocking NASA acquisition while preserving
validation, locking, throttling, favorites, current/yesterday semantics, and
persistent storage. These are documented design requirements; the progressive
refresh lifecycle is not yet deployed.
