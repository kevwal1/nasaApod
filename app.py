import logging
import os
from datetime import datetime
import json
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse

from flask import Flask, redirect, render_template, request, send_from_directory, url_for
import requests

API_URL = os.getenv("NASA_APOD_API_URL", "https://api.nasa.gov/planetary/apod")
API_KEY = os.getenv("NASA_API_KEY", "DEMO_KEY")
STORAGE_DIR_ENV = "NASA_APOD_STORAGE_DIR"
DEFAULT_STORAGE_DIR = "/data/apod"
FALLBACK_STORAGE_DIR = "/tmp/apod"
STORE_FILENAME = "apod_store.json"
HTTP_TIMEOUT_SECONDS = 5
IMAGE_TIMEOUT_SECONDS = 10

app = Flask(__name__)
store_lock = Lock()
_storage_warning_emitted = False


def _storage_root() -> Path:
    global _storage_warning_emitted

    configured_root = Path(os.getenv(STORAGE_DIR_ENV, DEFAULT_STORAGE_DIR)).resolve()
    candidates = [configured_root, Path(FALLBACK_STORAGE_DIR), Path("/tmp")]

    for storage_root in candidates:
        try:
            storage_root.mkdir(parents=True, exist_ok=True)
            (storage_root / "images").mkdir(parents=True, exist_ok=True)
            if storage_root != configured_root and not _storage_warning_emitted:
                logging.warning(
                    "Configured APOD storage path %s is not writable; using fallback path %s",
                    configured_root,
                    storage_root,
                )
                _storage_warning_emitted = True
            return storage_root
        except OSError:
            continue

    raise RuntimeError("No writable storage path available for APOD cache")


def _store_path() -> Path:
    return _storage_root() / STORE_FILENAME


def _empty_store() -> dict:
    return {
        "daily": {},
        "favorites": {},
    }


def _load_store() -> dict:
    try:
        store_path = _store_path()
    except (OSError, RuntimeError):
        logging.exception("Unable to initialize APOD storage path, using in-memory defaults")
        return _empty_store()

    if not store_path.exists():
        return _empty_store()

    try:
        data = json.loads(store_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logging.exception("Unable to load APOD store, starting with an empty store")
        return _empty_store()

    daily = data.get("daily") if isinstance(data, dict) else None
    favorites = data.get("favorites") if isinstance(data, dict) else None
    return {
        "daily": daily if isinstance(daily, dict) else {},
        "favorites": favorites if isinstance(favorites, dict) else {},
    }


def _save_store(data: dict) -> None:
    try:
        store_path = _store_path()
        tmp_path = store_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=True, indent=2), encoding="utf-8")
        tmp_path.replace(store_path)
    except (OSError, RuntimeError):
        logging.exception("Unable to persist APOD store")


def _sanitize_apod(raw: dict) -> dict:
    record = {
        "date": raw.get("date"),
        "title": raw.get("title"),
        "media_type": raw.get("media_type"),
        "url": raw.get("url"),
        "hdurl": raw.get("hdurl"),
        "explanation": raw.get("explanation"),
    }

    if not record["date"]:
        record["date"] = datetime.utcnow().date().isoformat()
    return record


def _image_extension(image_url: str) -> str:
    path = urlparse(image_url).path
    suffix = Path(path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        return suffix
    return ".jpg"


def _cache_image(record: dict) -> None:
    if record.get("media_type") != "image":
        return

    image_url = record.get("url")
    date_value = record.get("date")
    if not image_url or not date_value:
        return

    images_dir = _storage_root() / "images"
    filename = f"{date_value}{_image_extension(image_url)}"
    image_path = images_dir / filename

    if image_path.exists():
        record["local_image"] = f"images/{filename}"
        return

    try:
        resp = requests.get(image_url, timeout=IMAGE_TIMEOUT_SECONDS)
        resp.raise_for_status()
        content = resp.content
        if not isinstance(content, (bytes, bytearray)):
            return
        image_path.write_bytes(content)
        record["local_image"] = f"images/{filename}"
    except (requests.RequestException, OSError):
        logging.exception("Unable to cache APOD image for %s", date_value)


def _sort_date_items(data: dict) -> list:
    return sorted(data.items(), key=lambda item: item[0], reverse=True)


def _latest_cached(daily: dict) -> dict | None:
    if not daily:
        return None
    return _sort_date_items(daily)[0][1]


def _previous_record(daily: dict, current_date: str | None) -> dict | None:
    if not current_date:
        return None

    for date_key, record in _sort_date_items(daily):
        if date_key < current_date:
            return record
    return None


def _resolve_media_url(record: dict, apod_prefix: str) -> str | None:
    local_image = record.get("local_image")
    if local_image:
        return f"{apod_prefix}/storage/{local_image}" if apod_prefix else f"/storage/{local_image}"
    return record.get("url")


def _fetch_and_cache_today(store: dict) -> tuple[dict | None, str | None]:
    params = {
        "api_key": API_KEY,
    }

    try:
        resp = requests.get(API_URL, params=params, timeout=HTTP_TIMEOUT_SECONDS)
        resp.raise_for_status()
        current = _sanitize_apod(resp.json())
        _cache_image(current)
        store["daily"][current["date"]] = current
        return current, None
    except (requests.RequestException, ValueError):
        logging.exception("Unable to retrieve NASA Astronomy Picture of the Day")
        cached = _latest_cached(store["daily"])
        if cached:
            return cached, "Live NASA data is temporarily unavailable. Showing saved APOD data."
        return None, "NASA's Astronomy Picture of the Day is temporarily unavailable."


def _apod_prefix(path: str) -> str:
    if path.startswith("/apod"):
        return "/apod"
    return ""


def _redirect_back() -> str:
    target = request.form.get("next") or request.referrer or url_for("apod")
    return target


def _favorites_list(store: dict) -> list:
    return [record for _, record in _sort_date_items(store["favorites"])]


def _decorate_favorites(records: list, apod_prefix: str) -> list:
    decorated = []
    for record in records:
        item = dict(record)
        item["display_url"] = _resolve_media_url(item, apod_prefix)
        decorated.append(item)
    return decorated


@app.get("/storage/<path:filename>")
@app.get("/apod/storage/<path:filename>")
def storage_file(filename: str):
    return send_from_directory(_storage_root(), filename)


@app.get("/healthz")
@app.get("/apod/healthz")
def healthz():
    return {"status": "ok"}, 200


@app.post("/favorites")
@app.post("/apod/favorites")
def add_favorite():
    date_value = request.form.get("date", "")
    with store_lock:
        store = _load_store()
        record = store["daily"].get(date_value)
        if record:
            store["favorites"][date_value] = record
            _save_store(store)
    return redirect(_redirect_back())


@app.post("/favorites/<date_value>/delete")
@app.post("/apod/favorites/<date_value>/delete")
def remove_favorite(date_value: str):
    with store_lock:
        store = _load_store()
        if date_value in store["favorites"]:
            del store["favorites"][date_value]
            _save_store(store)
    return redirect(_redirect_back())


@app.get("/favorites")
@app.get("/apod/favorites")
def favorites_page():
    apod_prefix = _apod_prefix(request.path)
    requested_date = request.args.get("date")

    with store_lock:
        store = _load_store()

    favorites = _decorate_favorites(_favorites_list(store), apod_prefix)

    selected = None
    if favorites:
        if requested_date:
            selected = next((item for item in favorites if item.get("date") == requested_date), None)
        if not selected:
            selected = favorites[0]

    return render_template(
        "favorites.html",
        favorites=favorites,
        selected=selected,
        apod_prefix=apod_prefix,
    )


@app.get("/")
@app.get("/apod/")
def apod():
    with store_lock:
        store = _load_store()
        current, error = _fetch_and_cache_today(store)
        _save_store(store)

    apod_prefix = _apod_prefix(request.path)

    previous = _previous_record(store["daily"], current.get("date") if current else None)
    favorites = _favorites_list(store)
    is_favorite = bool(current and current.get("date") in store["favorites"])

    if current:
        current = dict(current)
        current["display_url"] = _resolve_media_url(current, apod_prefix)

    if previous:
        previous = dict(previous)
        previous["display_url"] = _resolve_media_url(previous, apod_prefix)

    favorites_count = len(favorites)
    favorites_url = f"{apod_prefix}/favorites" if apod_prefix else "/favorites"

    return render_template(
        "index.html",
        error=error,
        data=current,
        previous=previous,
        favorites_count=favorites_count,
        favorites_url=favorites_url,
        is_favorite=is_favorite,
        apod_prefix=apod_prefix,
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
