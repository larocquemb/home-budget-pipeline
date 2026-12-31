"""Stateless image-to-OCR client for the private Arsene Paddle service."""
import io
import json
import math
import os
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_BYTES = 16 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def validate_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Paddle URL must be an HTTP(S) service URL without credentials or query")
    return url.rstrip("/")


def decode_result(payload, *, dpi):
    from .ingest import OCRCandidate, OCRLine
    runtime = payload["runtime"]
    if (payload.get("schema_version") != 1 or runtime.get("device") != "gpu:0"
            or runtime.get("tensor_place") != "Place(gpu:0)"
            or runtime.get("enable_mkldnn") is not False):
        raise ValueError("Remote Paddle result did not verify GPU execution")
    lines = []
    for item in payload["lines"]:
        text = item["text"]
        if not isinstance(text, str):
            raise ValueError("Invalid OCR text")
        confidence = float(item["confidence"])
        geometry = [item.get(key) for key in ("x", "y", "width", "height")]
        if not math.isfinite(confidence) or not 0 <= confidence <= 100:
            raise ValueError("Invalid OCR confidence")
        if any(v is not None and (not isinstance(v, (int, float)) or not math.isfinite(v))
               for v in geometry):
            raise ValueError("Invalid OCR geometry")
        lines.append(OCRLine(text, confidence, *geometry))
    return OCRCandidate("\n".join(line.text for line in lines), tuple(lines), dpi,
                        "paddle", "paddle", runtime={**runtime, "transport": "http",
                                                       "shared_cache_hit": payload.get('cache_hit', False)})


def recognize(image, *, dpi):
    url = validate_url(os.environ["HOME_BUDGET_PADDLE_URL"])
    token = os.environ.get("HOME_BUDGET_PADDLE_TOKEN", "")
    if not token:
        raise ValueError("Remote Paddle requires HOME_BUDGET_PADDLE_TOKEN")
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    if buffer.tell() > MAX_BYTES:
        raise ValueError("OCR image exceeds service request limit")
    request = Request(url + "/v1/ocr", data=buffer.getvalue(), headers={
        "Authorization": "Bearer " + token, "Content-Type": "image/png"})
    # Private LAN traffic must not inherit an unrelated outbound HTTP proxy.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    timeout = float(os.getenv("HOME_BUDGET_PADDLE_TIMEOUT", "120"))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Paddle timeout must be positive")
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("OCR response exceeds limit")
    return decode_result(json.loads(raw), dpi=dpi)
