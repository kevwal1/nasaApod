"""NASA APOD WordPress API adapter and validation."""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlparse

import requests

SOURCE = "nasa-wordpress-apod-basic"
DEFAULT_ENDPOINT = "https://science.nasa.gov/wp-json/wp/v2/apod-basic"
LOGO_URL = "https://science.nasa.gov/wp-content/themes/nasa-child/assets/images/nasa-logo@2x.png"
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_MEDIA_BYTES = 25 * 1024 * 1024
TIMEOUT = 10


class AcquisitionError(Exception):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category
        self.safe_message = message


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    parser = _TextParser()
    parser.feed(value)
    return re.sub(r"\s+", " ", html.unescape("".join(parser.parts))).strip()


def _safe_url(value: object, *, allow_article: bool = True) -> str:
    if not isinstance(value, str):
        raise AcquisitionError("invalid_url", "APOD URL is not text")
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise AcquisitionError("invalid_url", "APOD URL must be an absolute HTTPS URL")
    host = parsed.hostname
    if not host:
        raise AcquisitionError("invalid_url", "APOD URL has no host")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise AcquisitionError("unsafe_url", "APOD URL resolves to a non-public address")
    except socket.gaierror as exc:
        raise AcquisitionError("unsafe_url", "APOD URL host could not be resolved") from exc
    return value


def _validate_date(value: object, requested: date | None = None) -> date:
    if not isinstance(value, str):
        raise AcquisitionError("invalid_metadata", "APOD date is missing")
    try:
        result = date.fromisoformat(value)
    except ValueError as exc:
        raise AcquisitionError("invalid_metadata", "APOD date is invalid") from exc
    today = datetime.now(timezone.utc).date()
    if result > today + timedelta(days=1) or result < date(1995, 6, 16):
        raise AcquisitionError("invalid_metadata", "APOD date is outside the supported range")
    if requested and result != requested:
        raise AcquisitionError("wrong_date", "NASA returned a different APOD date")
    return result


def normalize(raw: object, requested: date | None = None) -> dict:
    if isinstance(raw, list):
        records = [item for item in raw if isinstance(item, dict)]
        if not records:
            raise AcquisitionError("invalid_response", "NASA returned an unexpected APOD list")
        if requested:
            records = [item for item in records if item.get("date") == requested.isoformat()]
            if not records:
                raise AcquisitionError("wrong_date", "NASA returned no matching APOD date")
        raw = records[0]
    if not isinstance(raw, dict):
        raise AcquisitionError("invalid_response", "NASA returned an unexpected APOD object")

    published = _validate_date(raw.get("date"), requested)
    title = html_to_text(raw.get("title"))
    explanation = html_to_text(raw.get("explanation"))
    media_type = raw.get("media_type")
    if not title or not explanation or media_type not in {"image", "video"}:
        raise AcquisitionError("invalid_metadata", "NASA APOD metadata is incomplete")
    url = raw.get("hdurl") if media_type == "image" else raw.get("url")
    if url == LOGO_URL or raw.get("hdurl") == LOGO_URL or title == "NASA Science":
        raise AcquisitionError("invalid_upstream", "NASA returned a generic site asset")
    basic_html = raw.get("basic_html") if isinstance(raw.get("basic_html"), str) else ""
    video_url = None
    if media_type == "video":
        match = re.search(r"<source[^>]+src=[\"'](https://[^\"']+)", basic_html, re.I)
        if match:
            video_url = _safe_url(match.group(1))
    normalized = {
        "date": published.isoformat(),
        "title": title,
        "media_type": media_type,
        "url": _safe_url(url),
        "hdurl": _safe_url(raw.get("hdurl"), allow_article=False) if raw.get("hdurl") else None,
        "permalink": _safe_url(raw.get("permalink") or raw.get("url")),
        "explanation": explanation,
        "copyright": html_to_text(raw.get("copyright")),
        "credit": html_to_text(raw.get("credit")),
        "source": SOURCE,
        "retrieved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "video_url": video_url,
        "basic_html": basic_html,
    }
    return normalized


@dataclass
class NasaApodClient:
    endpoint: str = DEFAULT_ENDPOINT
    session: requests.Session | None = None

    def _get_json(self, url: str) -> object:
        session = self.session or requests
        try:
            response = session.get(url, timeout=TIMEOUT, allow_redirects=False)
            if response.is_redirect or response.is_permanent_redirect:
                location = response.headers.get("Location")
                if not location:
                    raise AcquisitionError("upstream_http", "NASA returned an invalid redirect")
                response = session.get(_safe_url(location), timeout=TIMEOUT, allow_redirects=False)
            response.raise_for_status()
            if len(response.content) > MAX_JSON_BYTES:
                raise AcquisitionError("response_too_large", "NASA response exceeded the size limit")
            return response.json()
        except AcquisitionError:
            raise
        except requests.Timeout as exc:
            raise AcquisitionError("timeout", "NASA APOD request timed out") from exc
        except requests.RequestException as exc:
            raise AcquisitionError("upstream_http", "NASA APOD request failed") from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise AcquisitionError("invalid_json", "NASA returned invalid JSON") from exc

    def latest(self) -> dict:
        return normalize(self._get_json(self.endpoint))

    def for_date(self, requested: date) -> dict:
        return normalize(self._get_json(f"{self.endpoint.rstrip('/')}/{requested.strftime('%y%m%d')}"), requested)

