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
CURRENT_META_FILE = "current_apod.json"
YESTERDAY_META_FILE = "yesterday_apod.json"
FAVORITES_META_FILE = "favorites.json"
LEGACY_STORE_FILE = "apod_store.json"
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


def _meta_path(filename: str) -> Path:
    return _storage_root() / filename


def _load_json(path: Path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logging.exception("Unable to load JSON file %s", path)
        return None


def _save_json(path: Path, data) -> None:
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(data, ensure_ascii=True, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _load_record(filename: str) -> dict | None:
    data = _load_json(_meta_path(filename))
    return data if isinstance(data, dict) else None


def _save_record(filename: str, record: dict | None) -> None:
    path = _meta_path(filename)
    if record is None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logging.exception("Unable to remove record file %s", path)
        return
    _save_json(path, record)


def _load_favorites() -> dict:
    data = _load_json(_meta_path(FAVORITES_META_FILE))
    return data if isinstance(data, dict) else {}


def _save_favorites(favorites: dict) -> None:
    _save_json(_meta_path(FAVORITES_META_FILE), favorites)


def _migrate_legacy_store_if_needed() -> None:
    current_exists = _meta_path(CURRENT_META_FILE).exists()
    favorites_exists = _meta_path(FAVORITES_META_FILE).exists()
    legacy_path = _meta_path(LEGACY_STORE_FILE)
    if (current_exists or favorites_exists) or not legacy_path.exists():
        return

    legacy = _load_json(legacy_path)
    if not isinstance(legacy, dict):
        return

    daily = legacy.get("daily") if isinstance(legacy.get("daily"), dict) else {}
    sorted_daily = sorted(daily.items(), key=lambda item: item[0], reverse=True)

    current = sorted_daily[0][1] if len(sorted_daily) >= 1 and isinstance(sorted_daily[0][1], dict) else None
    yesterday = sorted_daily[1][1] if len(sorted_daily) >= 2 and isinstance(sorted_daily[1][1], dict) else None

    favorites = legacy.get("favorites") if isinstance(legacy.get("favorites"), dict) else {}
    migrated_favorites = {}
    for key, record in favorites.items():
        if not isinstance(record, dict):
            continue
        item = dict(record)
        item.setdefault("original_date", item.get("date", key))
        item.setdefault("collected_at", datetime.utcnow().replace(microsecond=0).isoformat() + "Z")
        migrated_favorites[item["original_date"]] = item

    _save_record(CURRENT_META_FILE, current)
    _save_record(YESTERDAY_META_FILE, yesterday)
    _save_favorites(migrated_favorites)


def _load_state() -> tuple[dict | None, dict | None, dict]:
    try:
        _migrate_legacy_store_if_needed()
        current = _load_record(CURRENT_META_FILE)
        yesterday = _load_record(YESTERDAY_META_FILE)
        favorites = _load_favorites()
        return current, yesterday, favorites
    except (OSError, RuntimeError):
        logging.exception("Unable to load APOD state, using empty in-memory defaults")
        return None, None, {}


def _save_state(current: dict | None, yesterday: dict | None, favorites: dict) -> None:
    try:
        _save_record(CURRENT_META_FILE, current)
        _save_record(YESTERDAY_META_FILE, yesterday)
        _save_favorites(favorites)
    except (OSError, RuntimeError):
        logging.exception("Unable to persist APOD state")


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

    record["retrieved_at"] = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    return record


def _image_extension(image_url: str) -> str:
    path = urlparse(image_url).path
    suffix = Path(path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        return suffix
    return ".jpg"


def _remove_slot_images(slot_name: str) -> None:
    for image_path in (_storage_root() / "images").glob(f"{slot_name}.*"):
        try:
            image_path.unlink(missing_ok=True)
        except OSError:
            logging.exception("Unable to remove cached slot image %s", image_path)


def _write_slot_image(record: dict, slot_name: str) -> None:
    _remove_slot_images(slot_name)
    record.pop("local_image", None)

    if record.get("media_type") != "image":
        return

    image_url = record.get("url")
    if not image_url:
        return

    ext = _image_extension(image_url)
    relative_path = f"images/{slot_name}{ext}"
    target_path = _storage_root() / relative_path

    try:
        resp = requests.get(image_url, timeout=IMAGE_TIMEOUT_SECONDS)
        resp.raise_for_status()
        content = resp.content
        if not isinstance(content, (bytes, bytearray)):
            return
        target_path.write_bytes(content)
        record["local_image"] = relative_path
    except (requests.RequestException, OSError):
        logging.exception("Unable to cache APOD image for slot %s", slot_name)


def _promote_current_to_yesterday(current: dict) -> dict:
    promoted = dict(current)

    current_local = promoted.get("local_image")
    if not current_local:
        _remove_slot_images("yesterday")
        return promoted

    source = _storage_root() / current_local
    if not source.exists():
        _remove_slot_images("yesterday")
        promoted.pop("local_image", None)
        return promoted

    ext = Path(current_local).suffix.lower() or ".jpg"
    dest_relative = f"images/yesterday{ext}"
    dest_path = _storage_root() / dest_relative

    _remove_slot_images("yesterday")
    try:
        dest_path.write_bytes(source.read_bytes())
        promoted["local_image"] = dest_relative
    except OSError:
        logging.exception("Unable to promote current APOD image to yesterday slot")
        promoted.pop("local_image", None)

    return promoted


def _persist_favorite_image(record: dict) -> None:
    if record.get("media_type") != "image":
        record.pop("local_image", None)
        return

    original_date = record.get("original_date") or record.get("date")
    if not original_date:
        return

    ext = ".jpg"
    if record.get("url"):
        ext = _image_extension(record["url"])

    relative_path = f"images/favorite-{original_date}{ext}"
    target_path = _storage_root() / relative_path

    # Prefer copying local slot media to avoid an extra network fetch.
    source_relative = record.get("local_image")
    if source_relative:
        source_path = _storage_root() / source_relative
        if source_path.exists():
            try:
                target_path.write_bytes(source_path.read_bytes())
                record["local_image"] = relative_path
                return
            except OSError:
                logging.exception("Unable to copy favorite image from local slot for %s", original_date)

    image_url = record.get("url")
    if not image_url:
        record.pop("local_image", None)
        return

    try:
        resp = requests.get(image_url, timeout=IMAGE_TIMEOUT_SECONDS)
        resp.raise_for_status()
        content = resp.content
        if isinstance(content, (bytes, bytearray)):
            target_path.write_bytes(content)
            record["local_image"] = relative_path
    except (requests.RequestException, OSError):
        logging.exception("Unable to persist favorite image for %s", original_date)


def _sort_date_items(data: dict) -> list:
    return sorted(data.items(), key=lambda item: item[0], reverse=True)


def _resolve_media_url(record: dict, apod_prefix: str) -> str | None:
    local_image = record.get("local_image")
    if local_image:
        return f"{apod_prefix}/storage/{local_image}" if apod_prefix else f"/storage/{local_image}"
    return record.get("url")


def _fetch_live_apod() -> tuple[dict | None, str | None]:
    params = {
        "api_key": API_KEY,
    }

    try:
        resp = requests.get(API_URL, params=params, timeout=HTTP_TIMEOUT_SECONDS)
        resp.raise_for_status()
        record = _sanitize_apod(resp.json())
        return record, None
    except (requests.RequestException, ValueError):
        logging.exception("Unable to retrieve NASA Astronomy Picture of the Day")
        return None, "NASA's Astronomy Picture of the Day is temporarily unavailable."


def _update_daily_records(
    current: dict | None,
    yesterday: dict | None,
    live_record: dict | None,
) -> tuple[dict | None, dict | None, str | None]:
    if live_record is None:
        fallback = current or yesterday
        if fallback:
            return current, yesterday, "Live NASA data is temporarily unavailable. Showing saved APOD data."
        return current, yesterday, "NASA's Astronomy Picture of the Day is temporarily unavailable."

    if current and current.get("date") == live_record.get("date"):
        updated_current = dict(live_record)
        _write_slot_image(updated_current, "current")
        return updated_current, yesterday, None

    updated_yesterday = _promote_current_to_yesterday(current) if current else yesterday
    updated_current = dict(live_record)
    _write_slot_image(updated_current, "current")
    return updated_current, updated_yesterday, None


def _decorate_record(record: dict | None, apod_prefix: str) -> dict | None:
    if not record:
        return None
    item = dict(record)
    item["display_url"] = _resolve_media_url(item, apod_prefix)
    return item


def _apod_prefix(path: str) -> str:
    if path.startswith("/apod"):
        return "/apod"
    return ""


def _redirect_back() -> str:
    target = request.form.get("next") or request.referrer or url_for("apod")
    return target


def _favorites_list(favorites: dict) -> list:
    return [record for _, record in _sort_date_items(favorites)]


def _decorate_favorites(records: list, apod_prefix: str) -> list:
    decorated = []
    for record in records:
        item = dict(record)
        item["display_url"] = _resolve_media_url(item, apod_prefix)
        decorated.append(item)
    return decorated


def _render_apod_page(active_tab: str, selected_favorite_date: str | None = None):
    apod_prefix = _apod_prefix(request.path)
    apod_home = f"{apod_prefix}/" if apod_prefix else "/"

    with store_lock:
        current, yesterday, favorites = _load_state()
        live_record, fetch_error = _fetch_live_apod()
        current, yesterday, state_error = _update_daily_records(current, yesterday, live_record)
        _save_state(current, yesterday, favorites)

    error = state_error or fetch_error
    display_current = _decorate_record(current, apod_prefix)
    display_yesterday = _decorate_record(yesterday, apod_prefix)

    favorites_items = _decorate_favorites(_favorites_list(favorites), apod_prefix)
    selected_favorite = None
    if favorites_items:
        if selected_favorite_date:
            selected_favorite = next(
                (item for item in favorites_items if item.get("original_date") == selected_favorite_date),
                None,
            )
        if not selected_favorite:
            selected_favorite = favorites_items[0]

    is_favorite = bool(
        display_current
        and display_current.get("date")
        and display_current.get("date") in favorites
    )

    return render_template(
        "index.html",
        error=error,
        data=display_current,
        previous=display_yesterday,
        favorites=favorites_items,
        favorites_count=len(favorites_items),
        selected_favorite=selected_favorite,
        is_favorite=is_favorite,
        apod_prefix=apod_prefix,
        apod_home=apod_home,
        active_tab=active_tab,
    )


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
        current, yesterday, favorites = _load_state()
        candidates = [current, yesterday]
        record = next(
            (item for item in candidates if item and item.get("date") == date_value),
            None,
        )
        if record:
            favorite_item = dict(record)
            favorite_item["original_date"] = record.get("date")
            favorite_item["collected_at"] = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
            _persist_favorite_image(favorite_item)
            favorites[favorite_item["original_date"]] = favorite_item
            _save_state(current, yesterday, favorites)
    return redirect(_redirect_back())


@app.post("/favorites/<date_value>/delete")
@app.post("/apod/favorites/<date_value>/delete")
def remove_favorite(date_value: str):
    with store_lock:
        current, yesterday, favorites = _load_state()
        if date_value in favorites:
            del favorites[date_value]
            _save_state(current, yesterday, favorites)
    return redirect(_redirect_back())


@app.get("/favorites")
@app.get("/apod/favorites")
def favorites_page():
    selected_favorite = request.args.get("favorite")
    return _render_apod_page(active_tab="favorites", selected_favorite_date=selected_favorite)


@app.get("/")
@app.get("/apod/")
def apod():
    active_tab = request.args.get("tab", "today")
    if active_tab not in {"today", "yesterday", "favorites"}:
        active_tab = "today"
    selected_favorite = request.args.get("favorite")
    return _render_apod_page(active_tab=active_tab, selected_favorite_date=selected_favorite)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
