"""Env-driven knobs for the metadata engine (all optional – sane defaults for a small Railway box)."""
from os import environ


def _int(key: str, default: int) -> int:
    try:
        return int(str(environ.get(key, default)).strip())
    except ValueError:
        return default


def _bool(key: str, default: bool) -> bool:
    val = str(environ.get(key, "")).strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on", "y", "enable", "enabled")


# TMDB: v3 API key (32 chars) OR v4 "API Read Access Token" (starts with eyJ...) – both work.
TMDB_API_KEY = environ.get("TMDB_API_KEY", "").strip()
META_LANGUAGE = environ.get("META_LANGUAGE", "en-US").strip() or "en-US"

ENABLE_ANILIST = _bool("ENABLE_ANILIST", True)      # anime banners + ids (no key needed)
ENABLE_CINEMETA = _bool("ENABLE_CINEMETA", True)    # free fallback (works even without TMDB key)

META_CONCURRENCY = max(1, _int("META_CONCURRENCY", 8))          # simultaneous outbound API calls
META_HTTP_TIMEOUT = max(3, _int("META_HTTP_TIMEOUT", 10))       # seconds per request
META_MEM_MAX = max(100, _int("META_MEM_MAX", 3000))             # in-memory cache entries
META_CACHE_TTL_HOURS = max(1, _int("META_CACHE_TTL_HOURS", 24))
META_NEGATIVE_TTL_MIN = max(1, _int("META_NEGATIVE_TTL_MIN", 30))
META_CACHE_TTL_DAYS = max(1, _int("META_CACHE_TTL_DAYS", 30))   # MongoDB persistent cache TTL
META_BATCH_MAX = max(1, _int("META_BATCH_MAX", 40))             # items per /api/home or /api/meta/batch
