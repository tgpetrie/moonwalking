"""Gzip text responses at the origin.

Production is served from a home connection through a Cloudflare tunnel.
Cloudflare compresses for the browser, but only at its edge: without this the
home uplink still carries the full body. /data alone is ~760 KB of JSON
(about 90 KB gzipped), so on a ~200-300 KB/s uplink one response took 3-6 s and
a second open tab pushed polls past the dashboard's 12 s timeout ("Offline").

Cloudflare asks the origin for gzip and passes or re-encodes it for clients,
so compressing here shrinks the uplink leg without changing what browsers get.
"""

from __future__ import annotations

import gzip

# Below this, gzip framing costs more than it saves.
MIN_SIZE_BYTES = 1024
# Level 5 gets within ~4% of level 6 on /data at about two-thirds the CPU.
COMPRESS_LEVEL = 5
COMPRESSIBLE_MIMETYPES = frozenset(
    {
        "application/json",
        "application/javascript",
        "text/html",
        "text/plain",
        "text/css",
        "text/csv",
    }
)


def _accepts_gzip(header_value: str | None) -> bool:
    """True when Accept-Encoding allows gzip (a ``q=0`` entry refuses it)."""
    for part in (header_value or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() not in {"gzip", "*"}:
            continue
        params = params.replace(" ", "").lower()
        if params.startswith("q="):
            try:
                return float(params[2:]) > 0
            except ValueError:
                return False
        return True
    return False


def _add_vary(response, value: str) -> None:
    existing = [v.strip() for v in (response.headers.get("Vary") or "").split(",")]
    existing = [v for v in existing if v]
    if not any(v.lower() == value.lower() or v == "*" for v in existing):
        existing.append(value)
        response.headers["Vary"] = ", ".join(existing)


def maybe_gzip(response, accept_encoding: str | None):
    """Return ``response`` gzipped in place when that is safe and worthwhile."""
    if response.direct_passthrough or response.is_streamed:
        return response  # files and generators: never buffer them
    if response.status_code != 200:
        return response
    if response.mimetype not in COMPRESSIBLE_MIMETYPES:
        return response
    # Whether or not this one is compressed, the body depends on the header.
    _add_vary(response, "Accept-Encoding")
    if response.headers.get("Content-Encoding"):
        return response
    if "no-transform" in (response.headers.get("Cache-Control") or "").lower():
        return response
    if not _accepts_gzip(accept_encoding):
        return response
    body = response.get_data()
    if len(body) < MIN_SIZE_BYTES:
        return response
    # mtime=0 keeps the output byte-for-byte stable for identical bodies.
    response.set_data(gzip.compress(body, compresslevel=COMPRESS_LEVEL, mtime=0))
    response.headers["Content-Encoding"] = "gzip"
    etag = response.headers.get("ETag")
    if etag and not etag.startswith("W/"):
        # The bytes changed, so a strong validator would now be wrong.
        response.headers["ETag"] = f"W/{etag}"
    return response


def install_gzip(app) -> None:
    """Register the compression hook on a Flask app."""
    from flask import request

    @app.after_request
    def _mw_gzip_response(response):
        try:
            return maybe_gzip(response, request.headers.get("Accept-Encoding"))
        except Exception:
            # Compression is an optimisation; never fail a request over it.
            return response
