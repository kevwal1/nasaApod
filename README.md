# NASA Astronomy Picture of the Day

Flask application that displays NASA's Astronomy Picture of the Day at the
canonical appServer URL `/apod/`.

## Configuration

- `PORT` defaults to `8080`.
- `NASA_API_KEY` optionally supplies a NASA API key. If unset, the application
  uses NASA's rate-limited public `DEMO_KEY`; no credential is required.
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
- The APOD landing page uses three cards:
  1. Main APOD card with picture/video and explanation text.
  2. Yesterday card with the previous-day APOD thumbnail.
  3. Favorites card that links to the dedicated favorites page.
- The portal return button must stay outside the main APOD content card.
- On each page load, the app fetches the latest APOD and stores metadata.
- If NASA times out or is unavailable, the app falls back to the most recently
  cached APOD.
- Image APOD media is cached to local storage when available.
- The UI shows a thumbnail card for the previous saved day in the second card.
- Users can mark APOD entries as favorites; favorites persist until deleted.
- The favorites page shows saved thumbnails and loads the selected item at
  full size.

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

To reduce APOD API rate-limit failures from `DEMO_KEY`, create a Kubernetes
Secret with a real NASA API key and apply it before deployment updates:

```bash
kubectl -n apps create secret generic nasa-apod-api \
  --from-literal=NASA_API_KEY='YOUR_REAL_NASA_API_KEY' \
  --dry-run=client -o yaml | kubectl apply -f -
```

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
