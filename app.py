import logging
import os
from datetime import datetime
from datetime import date, timedelta, timezone
import hashlib
import fcntl
import tempfile
import json
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse

from flask import Flask, redirect, render_template, request, send_from_directory, url_for
import requests
from nasa_api import AcquisitionError, NasaApodClient, MAX_MEDIA_BYTES

API_URL = os.getenv("NASA_APOD_API_URL", "https://science.nasa.gov/wp-json/wp/v2/apod-basic")
STORAGE_DIR_ENV = "NASA_APOD_STORAGE_DIR"
DEFAULT_STORAGE_DIR = "/data/apod"
FALLBACK_STORAGE_DIR = "/tmp/apod"
CURRENT_META_FILE = "current_apod.json"
YESTERDAY_META_FILE = "yesterday_apod.json"
FAVORITES_META_FILE = "favorites.json"
REFRESH_STATE_FILE = "refresh_state.json"
LEGACY_STORE_FILE = "apod_store.json"
HTTP_TIMEOUT_SECONDS = 5
IMAGE_TIMEOUT_SECONDS = 10
REFRESH_CURRENT_SECONDS = int(os.getenv("NASA_APOD_REFRESH_CURRENT_SECONDS", "3600"))
REFRESH_STALE_SECONDS = int(os.getenv("NASA_APOD_REFRESH_STALE_SECONDS", "900"))
REFRESH_FAILURE_SECONDS = int(os.getenv("NASA_APOD_REFRESH_FAILURE_SECONDS", "900"))
LOCK_TIMEOUT_SECONDS = int(os.getenv("NASA_APOD_LOCK_TIMEOUT_SECONDS", "15"))

app = Flask(__name__)
store_lock = Lock()
_storage_warning_emitted = False
_last_refresh_attempt: str | None = None
_last_successful_refresh: str | None = None
_last_refresh_error: str | None = None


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


def _shared_refresh_lock():
    lock_path = _storage_root() / ".refresh.lock"
    handle = lock_path.open("a+")
    deadline = datetime.now().timestamp() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if datetime.now().timestamp() >= deadline:
                handle.close()
                raise TimeoutError("APOD refresh lock acquisition timed out")
            import time
            time.sleep(0.05)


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


def _refresh_state() -> dict:
    value = _load_json(_meta_path(REFRESH_STATE_FILE))
    return value if isinstance(value, dict) else {}


def _save_refresh_state(state: dict) -> None:
    _save_json(_meta_path(REFRESH_STATE_FILE), state)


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


def _save_state_coordinated(current, yesterday, favorites) -> None:
    try:
        lock = _shared_refresh_lock()
    except TimeoutError:
        logging.warning("APOD state publication skipped because the shared lock is busy")
        return
    try:
        _save_state(current, yesterday, favorites)
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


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


def _download_validated_image(record: dict, filename_prefix: str) -> str | None:
    record.pop("local_image", None)

    if record.get("media_type") != "image":
        return None

    image_url = record.get("url")
    if not image_url:
        return None

    ext = _image_extension(image_url)
    staged = None

    try:
        resp = requests.get(image_url, timeout=IMAGE_TIMEOUT_SECONDS, stream=True)
        resp.raise_for_status()
        content_type = (resp.headers.get("Content-Type") or "").split(";", 1)[0].lower()
        if not content_type.startswith("image/"):
            raise ValueError("APOD media is not an image")
        with tempfile.NamedTemporaryFile(dir=_storage_root() / "images", prefix=".stage-", delete=False) as output:
            staged = Path(output.name)
            size = 0
            digest = hashlib.sha256()
            for chunk in resp.iter_content(64 * 1024):
                size += len(chunk)
                if size > MAX_MEDIA_BYTES:
                    raise ValueError("APOD image exceeded size limit")
                digest.update(chunk)
                output.write(chunk)
        try:
            from PIL import Image
            with Image.open(staged) as image:
                image.verify()
                if image.width > 10000 or image.height > 10000:
                    raise ValueError("APOD image dimensions are excessive")
        except ImportError as exc:
            raise RuntimeError("Pillow is required for APOD image validation") from exc
        relative_path = f"images/{filename_prefix}-{digest.hexdigest()[:12]}{ext}"
        target_path = _storage_root() / relative_path
        staged.replace(target_path)
        return relative_path
    except (requests.RequestException, OSError):
        logging.exception("Unable to cache validated image %s", filename_prefix)
    except (ValueError, RuntimeError):
        logging.exception("Unable to validate image %s", filename_prefix)
    finally:
        if staged and staged.exists():
            staged.unlink(missing_ok=True)
    return None


def _write_slot_image(record: dict, slot_name: str) -> None:
    relative_path = _download_validated_image(record, f"apod-{record['date']}")
    if relative_path:
        record["local_image"] = relative_path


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

    # Prefer copying local slot media to avoid an extra network fetch.
    source_relative = record.get("local_image")
    if source_relative:
        source_path = _storage_root() / source_relative
        if source_path.exists():
            record["local_image"] = source_relative
            return

    relative_path = _download_validated_image(record, f"favorite-{original_date}")
    if relative_path:
        record["local_image"] = relative_path


def _sort_date_items(data: dict) -> list:
    return sorted(data.items(), key=lambda item: item[0], reverse=True)


def _resolve_media_url(record: dict, apod_prefix: str) -> str | None:
    if record.get("media_type") == "video" and record.get("video_url"):
        return record["video_url"]
    local_image = record.get("local_image")
    if local_image:
        return f"{apod_prefix}/storage/{local_image}" if apod_prefix else f"/storage/{local_image}"
    return record.get("url")


def _fetch_live_apod() -> tuple[dict | None, str | None]:
    try:
        record = NasaApodClient(endpoint=API_URL).latest()
        return record, None
    except AcquisitionError as exc:
        logging.warning("APOD acquisition failed category=%s", exc.category)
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


def _cached_record_valid(record: dict | None) -> bool:
    if not isinstance(record, dict):
        return False
    if record.get("title") == "NASA Science" or "nasa-logo@2x.png" in str(record.get("url", "")):
        return False
    if record.get("media_type") not in {"image", "video"} or not record.get("date"):
        return False
    if record.get("media_type") == "image":
        local = record.get("local_image")
        if not local or not (_storage_root() / local).is_file():
            return False
    return True


def _refresh_due(record: dict | None) -> bool:
    if not _cached_record_valid(record):
        return True
    try:
        retrieved = datetime.fromisoformat(record["retrieved_at"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return True
    age = (datetime.now(timezone.utc) - retrieved).total_seconds()
    refresh_state = _refresh_state()
    last_attempt = refresh_state.get("last_attempt")
    if refresh_state.get("last_error") and isinstance(last_attempt, str):
        try:
            failure_age = (datetime.now(timezone.utc) - datetime.fromisoformat(last_attempt)).total_seconds()
            if failure_age < REFRESH_FAILURE_SECONDS:
                return False
        except ValueError:
            pass
    try:
        record_date = date.fromisoformat(record["date"])
    except (KeyError, TypeError, ValueError):
        return True
    interval = REFRESH_CURRENT_SECONDS if record_date >= datetime.now(timezone.utc).date() else REFRESH_STALE_SECONDS
    return age >= interval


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

    global _last_refresh_attempt, _last_successful_refresh, _last_refresh_error
    with store_lock:
        current, yesterday, favorites = _load_state()
        did_refresh = False
        state_changed = False
        if not _refresh_due(current):
            live_record, fetch_error, state_error = current, None, None
        else:
            try:
                shared_lock = _shared_refresh_lock()
            except TimeoutError:
                shared_lock = None
            if shared_lock is None:
                live_record, fetch_error = None, "Another APOD refresh is in progress. Showing saved APOD data."
                state_error = None
            else:
                try:
                    # Another replica may have refreshed while this request
                    # waited. Re-read the shared state before contacting NASA.
                    current, yesterday, favorites = _load_state()
                    if not _refresh_due(current):
                        live_record, fetch_error, state_error = current, None, None
                    else:
                        did_refresh = True
                        state_changed = True
                        _last_refresh_attempt = datetime.now(timezone.utc).isoformat()
                        refresh_state = {"last_attempt": _last_refresh_attempt}
                        _save_refresh_state(refresh_state)
                        live_record, fetch_error = _fetch_live_apod()
                        current, yesterday, state_error = _update_daily_records(current, yesterday, live_record)
                        if did_refresh and live_record and current and _cached_record_valid(current):
                            expected = date.fromisoformat(current["date"]) - timedelta(days=1)
                            try:
                                yesterday = NasaApodClient(endpoint=API_URL).for_date(expected)
                                _write_slot_image(yesterday, "yesterday")
                            except AcquisitionError:
                                logging.warning("APOD yesterday acquisition unavailable date=%s", expected)
                            _last_successful_refresh = datetime.now(timezone.utc).isoformat()
                            _last_refresh_error = None
                            refresh_state.update({"last_success": _last_successful_refresh, "last_error": None})
                        elif live_record is None:
                            _last_refresh_error = fetch_error
                            refresh_state["last_error"] = "upstream_unavailable"
                        _save_refresh_state(refresh_state)
                finally:
                    fcntl.flock(shared_lock.fileno(), fcntl.LOCK_UN)
                    shared_lock.close()

    if not _cached_record_valid(current):
        current = None
        if not fetch_error:
            fetch_error = "No validated APOD is currently available."
    if yesterday and not _cached_record_valid(yesterday):
        yesterday = None
    if current and current.get("date") and yesterday and yesterday.get("date"):
        expected = date.fromisoformat(current["date"]) - timedelta(days=1)
        if yesterday["date"] != expected.isoformat():
            yesterday = None
    if state_changed:
        _save_state_coordinated(current, yesterday, favorites)

    error = state_error or fetch_error
    display_current = _decorate_record(current, apod_prefix)
    display_yesterday = _decorate_record(yesterday, apod_prefix)
    stale = bool(current and _refresh_due(current))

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
        stale=stale,
    )


@app.get("/storage/<path:filename>")
@app.get("/apod/storage/<path:filename>")
def storage_file(filename: str):
    return send_from_directory(_storage_root(), filename)


@app.get("/healthz")
@app.get("/apod/healthz")
def healthz():
    return {"status": "ok"}, 200


@app.get("/status")
@app.get("/apod/status")
def status():
    current, yesterday, _ = _load_state()
    refresh_state = _refresh_state()
    current_valid = _cached_record_valid(current)
    yesterday_valid = _cached_record_valid(yesterday)
    return {
        "current_date": current.get("date") if current_valid else None,
        "yesterday_date": yesterday.get("date") if yesterday_valid else None,
        "source": current.get("source") if current_valid else None,
        "last_refresh_attempt": refresh_state.get("last_attempt") or _last_refresh_attempt,
        "last_successful_refresh": refresh_state.get("last_success") or _last_successful_refresh,
        "cache_valid": current_valid,
        "freshness": (
            "unavailable" if not current_valid else
            "stale" if _refresh_due(current) else "fresh"
        ),
        "failure_category": refresh_state.get("last_error") or _last_refresh_error,
    }, 200


@app.post("/favorites")
@app.post("/apod/favorites")
def add_favorite():
    date_value = request.form.get("date", "")
    with store_lock:
        try:
            shared_lock = _shared_refresh_lock()
        except TimeoutError:
            return redirect(_redirect_back())
        try:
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
                if favorite_item.get("media_type") != "image" or favorite_item.get("local_image"):
                    favorites[favorite_item["original_date"]] = favorite_item
                    _save_state(current, yesterday, favorites)
        finally:
            fcntl.flock(shared_lock.fileno(), fcntl.LOCK_UN)
            shared_lock.close()
    return redirect(_redirect_back())


@app.post("/favorites/<date_value>/delete")
@app.post("/apod/favorites/<date_value>/delete")
def remove_favorite(date_value: str):
    with store_lock:
        try:
            shared_lock = _shared_refresh_lock()
        except TimeoutError:
            return redirect(_redirect_back())
        try:
            current, yesterday, favorites = _load_state()
            if date_value in favorites:
                del favorites[date_value]
                _save_state(current, yesterday, favorites)
        finally:
            fcntl.flock(shared_lock.fileno(), fcntl.LOCK_UN)
            shared_lock.close()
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
