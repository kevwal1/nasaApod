# nasaApod Codex Instructions

## Project

`nasaApod` is a Python web application for NASA Astronomy Picture of the Day.

The project normally lives at:

    /home/kevwal/appLearning/nasaApod

Before modifying it, inspect:

- `app.py`
- `requirements.txt`
- `Dockerfile`
- `templates/`
- `k8s/`
- current Git state

This repository currently lacks a README. Do not infer undocumented operational
details when they can be verified from the code or deployment files.

## Runtime

The Kubernetes/container application listens on:

    8080

The Kubernetes deployment and service currently use port:

    8080

The production container uses Gunicorn and numeric non-root UID `10001`.

## Kubernetes

This application is intended to run on the home Kubernetes cluster.

Deployment manifests live under:

    k8s/

They define an `apps`-namespace Deployment, ClusterIP Service, and standard
Ingress using `ingressClassName: traefik`. `/apod/` is preserved end to end.

The application is exposed through appServer nginx at:

    /apod/

Do not assume the Kubernetes node address or externally exposed NodePort is
permanent. Inspect:

    /home/kevwal/appLearning/appserver-config/nginx/sites-available/app-portal

before changing external routing.

Before applying Kubernetes changes:

1. Inspect the active kubectl context.
2. Review the manifests.
3. Prefer `kubectl diff`.
4. Do not expose Kubernetes secrets in Git.

## Shared UI

Where appropriate, use:

    /shared-style/portal-theme.css

Source:

    /home/kevwal/appLearning/app-style

Navigation controls in the APOD page must follow the Day In History pattern:

- one portal return button only (no additional top navigation links)
- button text: `Return to Main Index`
- style: shared `portal-theme-button` treatment
- location: bottom-right action row with mobile center alignment

APOD landing layout requirements:

- use a three-tab layout on the main APOD page
- tab 1: main APOD media and explanation
- tab 2: previous-day APOD thumbnail
- tab 3: favorites thumbnails and selected full-size view
- keep the return button outside the tab content card

Favorites gallery requirements:

- persist favorites separately from daily APOD state
- store original APOD date and collected timestamp per favorite
- clicking a thumbnail loads the selected favorite at full size

Daily APOD retention requirements:

- keep only two rotating daily APOD slots in storage
- maintain one current APOD slot and one yesterday APOD slot
- when a new day is retrieved, move/replace current into yesterday

## API Credentials

NASA/API credentials must be provided through runtime configuration or secrets.

Never hard-code or commit API credentials.

## Git

Preserve the existing `main` branch convention.

Before committing, inspect status/diff and verify container and Kubernetes
configuration if changed.

Do not push or merge unless explicitly requested.

## Shared UX standard

Before modifying user-facing functionality, review and follow:

    /home/kevwal/appLearning/app-style/docs/UX_STANDARD.md

Use shared loading, skeleton, status, accessibility, and interaction patterns
where appropriate. Keep APOD acquisition, cache and persistence policy,
favorites, locking, throttling, current/yesterday semantics, and domain
specific error recovery in this application. Existing functionality may adopt
the standard incrementally; do not redesign unrelated features solely for
immediate compliance.
