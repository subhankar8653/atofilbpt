"""
Metadata providers. Everything here is async and defensive: a provider failing must never
break the page – it just returns None / [] and the resolver falls through to the next one.

Priority used by the resolver (same philosophy as A501):
  anime  : AniList (banner + cover) -> ani.zip ids/episodes -> TMDB -> Cinemeta
  others : TMDB (poster + backdrop + logo) -> Cinemeta / Metahub (no key needed)
"""
from __future__ import annotations

import asyncio
import logging
import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from . import settings as S

log = logging.getLogger("meta.providers")

try:  # optional, much better than difflib; falls back automatically
    from rapidfuzz import fuzz as _fuzz  # type: ignore
except Exception:  # pragma: no cover
    _fuzz = None

# ───────────────────────────── title similarity ─────────────────────────────
_ARTICLE = re.compile(r"^(the|a|an)\s+", re.I)


def normalize_title(t: str) -> str:
    t = (t or "").lower().strip()
    t = _ARTICLE.sub("", t)
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _fuzzy(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    ta, tb = a.split(), b.split()
    coverage = min(len(ta), len(tb)) / max(len(ta), len(tb)) if ta and tb else 0.0
    if _fuzz is not None:
        try:
            set_r = _fuzz.token_set_ratio(a, b) / 100.0
            sort_r = _fuzz.token_sort_ratio(a, b) / 100.0
            return max(sort_r, set_r * coverage)
        except Exception:
            pass
    seq = SequenceMatcher(None, a, b).ratio()
    sa, sb = set(ta), set(tb)
    set_r = (2 * len(sa & sb) / (len(sa) + len(sb))) if (sa and sb) else 0.0
    return max(seq, set_r * coverage)


def similarity(a: str, b: str) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    return _fuzzy(na, nb) if na and nb else 0.0


def year_of(value: Any) -> int:
    if not value:
        return 0
    m = re.search(r"(\d{4})", str(value))
    return int(m.group(1)) if m else 0


def score_candidate(query_title: str, query_year: Optional[int], cand_title: str, cand_year: int,
                    *, year_reliable: bool = True, year_lower_bound: bool = False) -> float:
    """Title similarity adjusted by year (port of A501's _score_candidate)."""
    score = similarity(query_title, cand_title)
    if score < 0.5:
        return score
    if query_year and cand_year:
        if year_lower_bound:  # TV: file year can be any season's year -> never penalise
            if int(query_year) >= cand_year and score >= 0.80:
                score += 0.15 / (1 + (int(query_year) - cand_year) * 0.1)
            return score
        diff = abs(int(query_year) - cand_year)
        if year_reliable:
            if diff > 2:
                score = max(0.0, score - 0.10 * (diff - 2))
            elif score >= 0.80:
                score = min(1.0, score + (0.20 if diff == 0 else 0.07 if diff == 1 else 0.0))
        elif diff == 0 and score >= 0.80:
            score = min(1.0, score + 0.05)
    elif query_year and year_reliable and not year_lower_bound:
        score = max(0.0, score - 0.20)
    return score


# ───────────────────────────── HTTP ─────────────────────────────
class Http:
    """One shared aiohttp session + a global semaphore = bounded, keep-alive friendly outbound calls."""
    _session = None
    _sem: Optional[asyncio.Semaphore] = None

    @classmethod
    def _semaphore(cls) -> asyncio.Semaphore:
        if cls._sem is None:
            cls._sem = asyncio.Semaphore(S.META_CONCURRENCY)
        return cls._sem

    @classmethod
    async def session(cls):
        import aiohttp  # lazy: keeps this module importable without aiohttp (tests)

        if cls._session is None or cls._session.closed:
            cls._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=S.META_HTTP_TIMEOUT),
                connector=aiohttp.TCPConnector(limit=40, ttl_dns_cache=300),
                headers={"User-Agent": "SuhaniBots-Meta/2.0"},
            )
        return cls._session

    @classmethod
    async def close(cls) -> None:
        if cls._session is not None and not cls._session.closed:
            await cls._session.close()
        cls._session = None

    @classmethod
    async def request_json(cls, method: str, url: str, *, params=None, headers=None, json=None,
                           retries: int = 2) -> Optional[Any]:
        for attempt in range(retries + 1):
            try:
                async with cls._semaphore():
                    sess = await cls.session()
                    async with sess.request(method, url, params=params, headers=headers, json=json) as resp:
                        if resp.status == 200:
                            return await resp.json(content_type=None)
                        if resp.status == 429 or resp.status >= 500:
                            wait = 1.0 * (attempt + 1)
                            try:
                                wait = min(float(resp.headers.get("Retry-After", wait)), 5.0)
                            except ValueError:
                                pass
                        else:
                            return None  # 4xx (not found / bad key) – retrying will not help
            except asyncio.TimeoutError:
                wait = 0.5 * (attempt + 1)
            except Exception as exc:  # network error
                log.debug("HTTP %s %s failed: %s", method, url, exc)
                wait = 0.5 * (attempt + 1)
            if attempt < retries:
                await asyncio.sleep(wait)
        return None

    @classmethod
    async def get_json(cls, url, params=None, headers=None, retries: int = 2):
        return await cls.request_json("GET", url, params=params, headers=headers, retries=retries)

    @classmethod
    async def post_json(cls, url, json=None, headers=None, retries: int = 1):
        return await cls.request_json("POST", url, json=json, headers=headers, retries=retries)


# ───────────────────────────── TMDB ─────────────────────────────
TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_IMG = "https://image.tmdb.org/t/p"
ANIMATION_GENRE_ID = 16


def tmdb_enabled() -> bool:
    return bool(S.TMDB_API_KEY)


def tmdb_img(path: Optional[str], size: str) -> Optional[str]:
    return f"{TMDB_IMG}/{size}{path}" if path else None


def _tmdb_auth():
    key = S.TMDB_API_KEY
    if key.startswith("eyJ"):  # v4 read-access token (JWT)
        return {}, {"Authorization": f"Bearer {key}", "accept": "application/json"}
    return {"api_key": key}, {"accept": "application/json"}


async def tmdb_get(path: str, **params) -> Optional[dict]:
    if not tmdb_enabled():
        return None
    auth_params, headers = _tmdb_auth()
    q = {"language": S.META_LANGUAGE, **auth_params, **{k: v for k, v in params.items() if v is not None}}
    return await Http.get_json(f"{TMDB_BASE}{path}", params=q, headers=headers)


async def tmdb_search(kind: str, title: str, year: Optional[int] = None) -> List[dict]:
    """kind: 'movie' | 'tv'."""
    params: Dict[str, Any] = {"query": title, "page": 1, "include_adult": "false"}
    if kind == "movie" and year:
        params["year"] = year
    data = await tmdb_get(f"/search/{kind}", **params)
    results = (data or {}).get("results") or []
    if not results and kind == "movie" and year:  # file year may be wrong -> retry without
        data = await tmdb_get("/search/movie", query=title, page=1, include_adult="false")
        results = (data or {}).get("results") or []
    return results


async def tmdb_alt_titles(kind: str, tmdb_id: int) -> List[str]:
    data = await tmdb_get(f"/{kind}/{tmdb_id}/alternative_titles")
    entries = list((data or {}).get("titles") or []) + list((data or {}).get("results") or [])
    return [e.get("title") for e in entries if e.get("title")]


async def tmdb_details(kind: str, tmdb_id: int) -> Optional[dict]:
    return await tmdb_get(
        f"/{kind}/{tmdb_id}",
        append_to_response="external_ids,images,credits",
        include_image_language="en,null",
    )


async def tmdb_episode(tv_id: int, season: int, episode: int) -> Optional[dict]:
    return await tmdb_get(f"/tv/{tv_id}/season/{season}/episode/{episode}")


def tmdb_title_year(item: dict, kind: str) -> tuple:
    if kind == "movie":
        return item.get("title") or "", year_of(item.get("release_date"))
    return item.get("name") or "", year_of(item.get("first_air_date"))


async def tmdb_best_match(kind: str, title: str, year: Optional[int], threshold: float = 0.55,
                          strong: float = 0.92) -> Optional[dict]:
    results = await tmdb_search(kind, title, year)
    if not results:
        return None
    reliable = kind == "movie"
    scored = []
    best, best_score = None, 0.0
    for item in results[:10]:
        t, y = tmdb_title_year(item, kind)
        sc = score_candidate(title, year, t, y, year_reliable=reliable, year_lower_bound=not reliable)
        # popularity is a gentle tie-breaker between same-titled entries (remakes, reboots)
        sc += min(float(item.get("popularity") or 0), 100.0) / 5000.0
        scored.append((sc, item, y))
        if sc > best_score:
            best, best_score = item, sc
    if best_score >= strong:
        return best
    # try alternative (e.g. Hindi / romanised) titles of the top candidates
    scored.sort(key=lambda x: x[0], reverse=True)
    for _, item, y in scored[:3]:
        for alt in await tmdb_alt_titles(kind, item.get("id")):
            sc = score_candidate(title, year, alt, y, year_reliable=reliable, year_lower_bound=not reliable)
            if sc > best_score:
                best, best_score = item, sc
        if best_score >= strong:
            break
    return best if (best is not None and best_score >= threshold) else None


def pick_tmdb_logo(images: Optional[dict]) -> Optional[str]:
    logos = (images or {}).get("logos") or []
    for lg in logos:
        if lg.get("iso_639_1") == "en" and lg.get("file_path"):
            return tmdb_img(lg["file_path"], "w300")
    for lg in logos:
        if lg.get("file_path"):
            return tmdb_img(lg["file_path"], "w300")
    return None


# ───────────────────────────── AniList + ani.zip ─────────────────────────────
ANILIST_URL = "https://graphql.anilist.co"
ANIZIP_URL = "https://api.ani.zip/mappings"
ANIME_TITLE_THRESHOLD = 0.60

_ANILIST_FIELDS = """
  id
  idMal
  title { romaji english native }
  synonyms
  format
  seasonYear
  startDate { year }
  description(asHtml: false)
  genres
  averageScore
  duration
  episodes
  countryOfOrigin
  coverImage { extraLarge large color }
  bannerImage
"""
_Q_ANIME = "query ($search: String) { Media(search: $search, type: ANIME) {" + _ANILIST_FIELDS + "} }"
_Q_ANIME_MOVIE = "query ($search: String) { Media(search: $search, type: ANIME, format: MOVIE) {" + _ANILIST_FIELDS + "} }"
_HTML = re.compile(r"<[^>]+>")


def strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", _HTML.sub(" ", text or "")).strip()


def anilist_match_score(query: str, media: dict) -> float:
    titles = media.get("title") or {}
    cands = [titles.get("romaji"), titles.get("english"), *(media.get("synonyms") or [])]
    best = 0.0
    for c in cands:
        if c:
            best = max(best, similarity(query, c))
    return best


def _season_queries(title: str, season: Optional[int]) -> List[str]:
    if season and int(season) > 1:
        return [f"{title} Season {season}", f"{title} {season}", title]
    return [title]


async def anilist_search(title: str, season: Optional[int] = None, movie: bool = False,
                         year: Optional[int] = None) -> Optional[dict]:
    if not S.ENABLE_ANILIST:
        return None
    queries = [title] if movie else _season_queries(title, season)
    for q in queries:
        data = await Http.post_json(
            ANILIST_URL, json={"query": _Q_ANIME_MOVIE if movie else _Q_ANIME, "variables": {"search": q}}
        )
        media = ((data or {}).get("data") or {}).get("Media")
        if not media:
            continue
        score = anilist_match_score(title, media)
        if score < ANIME_TITLE_THRESHOLD:
            log.info("AniList rejected '%s' -> '%s' (%.2f)", title, (media.get("title") or {}).get("romaji"), score)
            continue
        m_year = media.get("seasonYear") or (media.get("startDate") or {}).get("year") or 0
        if movie and year and m_year and abs(int(year) - int(m_year)) > 2:
            continue  # same title but a different film
        media["_score"] = score
        return media
    return None


async def anizip_mappings(anilist_id: int) -> Optional[dict]:
    return await Http.get_json(ANIZIP_URL, params={"anilist_id": anilist_id}, retries=1)


def anizip_image(images: Optional[list], cover_type: str) -> Optional[str]:
    for img in images or []:
        if str(img.get("coverType", "")).lower() == cover_type.lower() and img.get("url"):
            return img["url"]
    return None


# ───────────────────────────── Cinemeta + Metahub (no key) ─────────────────────────────
CINEMETA = "https://v3-cinemeta.strem.io"
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE00-\uFE0F]+")


def metahub_images(imdb_id: Optional[str]) -> Dict[str, Optional[str]]:
    if not imdb_id:
        return {"poster": None, "backdrop": None, "logo": None}
    return {
        "poster": f"https://images.metahub.space/poster/medium/{imdb_id}/img",
        "backdrop": f"https://images.metahub.space/background/medium/{imdb_id}/img",
        "logo": f"https://images.metahub.space/logo/medium/{imdb_id}/img",
    }


async def cinemeta_search(kind: str, query: str, limit: int = 8) -> List[dict]:
    if not S.ENABLE_CINEMETA:
        return []
    cleaned = re.sub(r"\s+", " ", re.sub(r"[^\w\s\-'&:.]", " ", _EMOJI.sub(" ", query))).strip()
    if not cleaned:
        return []
    c_type = "series" if kind in ("tv", "series") else "movie"
    # same URL shape A501 uses in production: words joined by dots, lower-case
    normalized = ".".join(cleaned.lower().split())
    url = f"{CINEMETA}/catalog/{c_type}/imdb/search={quote(normalized, safe='.')}.json"
    data = await Http.get_json(url, retries=1)
    out = []
    for meta in ((data or {}).get("metas") or [])[:limit]:
        imdb_id = meta.get("imdb_id") or meta.get("id")
        if imdb_id:
            out.append({"id": imdb_id, "title": meta.get("name", ""), "year": year_of(meta.get("releaseInfo") or meta.get("year")),
                        "poster": meta.get("poster")})
    return out


async def cinemeta_meta(kind: str, imdb_id: str) -> Optional[dict]:
    c_type = "series" if kind in ("tv", "series") else "movie"
    data = await Http.get_json(f"{CINEMETA}/meta/{c_type}/{imdb_id}.json", retries=1)
    meta = (data or {}).get("meta")
    return meta if meta and meta.get("name") else None


async def cinemeta_best_match(kind: str, title: str, year: Optional[int], threshold: float = 0.60) -> Optional[dict]:
    is_tv = kind in ("tv", "series")
    best, best_score = None, 0.0
    for q in dict.fromkeys([title, f"{title} {year}" if year else title]):
        for r in await cinemeta_search(kind, q):
            sc = score_candidate(title, year, r["title"], r["year"], year_reliable=not is_tv, year_lower_bound=is_tv)
            if sc > best_score:
                best, best_score = r, sc
        if best_score >= 0.92:
            break
    return best if best_score >= threshold else None
