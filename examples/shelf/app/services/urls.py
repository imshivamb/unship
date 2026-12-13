"""URL handling for saved items."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PREFIXES = ("utm_", "fbclid", "gclid", "mc_")


def normalize_url(url: str) -> str:
    """Lower-case scheme and host, drop tracking parameters, fragment and trailing slash."""
    parts = urlsplit(url.strip())
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith(TRACKING_PREFIXES)
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), "")
    ).removesuffix("/")


def canonical_url(url: str) -> str:
    """Canonical form for duplicate detection: lower-case, no query string, no fragment."""
    parts = urlsplit(url.strip().lower())
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"
