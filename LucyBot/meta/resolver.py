"""
Resolver: filename  ->  parsed info  ->  artwork + type.

Output shape (kept backwards-compatible with the existing website's TMDB objects, plus new fields):
{
  id, tmdbId, imdbId, anilistId,
  title, year ("2024"), type ("movie"|"series"), kind ("movie"|"series"|"anime"),
  isAnime, category ("movies"|"webseries"|"anime"|"cartoon"|"korean"),
  poster (w185) posterMd (w342) posterLg (w500)      <- portrait cards
  backdrop (w1280) backdropHd (original) banner       <- hero / banner strip
  logo, rating ("7.8"), overview, genres[], genreIds[], runtime, language, country,
  source ("tmdb"|"anilist"|"cinemeta"|"none"), matched (bool), coverPath (/api/cover?...),
  # per file:
  season, episode, episodeEnd, isPack, quality, languages[], episodeTitle, episodeStill, episodeOverview
}
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from . import providers as P
from . import settings as S
from .cache import PersistentStore, TTLCache, cached_call
from .parser import ParsedName, base_title_key, parse_name

log = logging.getLogger("meta.resolver")

_CORE = TTLCache(S.META_MEM_MAX)
_EPISODES = TTLCache(2000)
_ANIZIP = TTLCache(1000)
_store: Optional[PersistentStore] = None

POSITIVE_TTL = S.META_CACHE_TTL_HOURS * 3600
NEGATIVE_TTL = S.META_NEGATIVE_TTL_MIN * 60
CACHE_VERSION = "v2"


def set_store(store: Optional[PersistentStore]) -> None:
    """Plug the MongoDB persistent cache (database/media_meta_db.py)."""
    global _store
    _store = store


async def close() -> None:
    await P.Http.close()


# ───────────────────────────── builders ─────────────────────────────
def cover_path(title: str, portrait: bool = True) -> str:
    base = f"/api/cover?text={quote((title or 'Media').strip() or 'Media')}"
    return base + ("&o=portrait" if portrait else "")


def _rating(v) -> Optional[str]:
    try:
        f = float(v)
        return f"{f:.1f}" if f > 0 else None
    except (TypeError, ValueError):
        return None


def _empty_core(title: str = "") -> dict:
    return {
        "id": None, "tmdbId": None, "imdbId": None, "anilistId": None,
        "title": title, "year": None, "type": "movie", "kind": "movie", "isAnime": False,
        "category": "movies",
        "poster": None, "posterMd": None, "posterLg": None,
        "backdrop": None, "backdropHd": None, "banner": None, "logo": None,
        "rating": None, "overview": None, "genres": [], "genreIds": [], "runtime": None,
        "language": None, "country": [], "source": "none", "matched": False,
    }


def _build_tmdb(kind: str, d: dict) -> dict:
    out = _empty_core()
    title, year = P.tmdb_title_year(d, kind)
    genres = d.get("genres") or []
    ext = d.get("external_ids") or {}
    countries = list(d.get("origin_country") or []) + [
        c.get("iso_3166_1") for c in (d.get("production_countries") or []) if c.get("iso_3166_1")
    ]
    runtime = d.get("runtime") or ((d.get("episode_run_time") or [None])[0])
    out.update({
        "id": d.get("id"), "tmdbId": d.get("id"), "imdbId": d.get("imdb_id") or ext.get("imdb_id"),
        "title": title, "year": str(year) if year else None,
        "type": "series" if kind == "tv" else "movie",
        "poster": P.tmdb_img(d.get("poster_path"), "w185"),
        "posterMd": P.tmdb_img(d.get("poster_path"), "w342"),
        "posterLg": P.tmdb_img(d.get("poster_path"), "w500"),
        "backdrop": P.tmdb_img(d.get("backdrop_path"), "w1280"),
        "backdropHd": P.tmdb_img(d.get("backdrop_path"), "original"),
        "logo": P.pick_tmdb_logo(d.get("images")),
        "rating": _rating(d.get("vote_average")), "overview": d.get("overview") or None,
        "genres": [g.get("name") for g in genres if g.get("name")],
        "genreIds": [g.get("id") if isinstance(g, dict) else g for g in (genres or d.get("genre_ids") or [])],
        "runtime": f"{runtime} min" if runtime else None,
        "language": d.get("original_language"), "country": list(dict.fromkeys(countries)),
        "source": "tmdb", "matched": True,
    })
    if not out["genreIds"] and d.get("genre_ids"):
        out["genreIds"] = list(d["genre_ids"])
    out["banner"] = out["backdrop"]
    return out


def _build_anilist(media: dict, doc: Optional[dict]) -> dict:
    out = _empty_core()
    titles = media.get("title") or {}
    cover = media.get("coverImage") or {}
    maps = (doc or {}).get("mappings") or {}
    images = (doc or {}).get("images") or []
    year = media.get("seasonYear") or (media.get("startDate") or {}).get("year")
    score = media.get("averageScore")
    tmdb_id = maps.get("themoviedb_id")
    try:
        tmdb_id = int(tmdb_id) if tmdb_id else None
    except (TypeError, ValueError):
        tmdb_id = None
    poster = cover.get("extraLarge") or cover.get("large") or P.anizip_image(images, "Poster")
    banner = media.get("bannerImage")
    backdrop = banner or P.anizip_image(images, "Fanart") or P.anizip_image(images, "Banner")
    duration = media.get("duration")
    out.update({
        "id": tmdb_id or media.get("id"), "tmdbId": tmdb_id, "imdbId": maps.get("imdb_id"),
        "anilistId": media.get("id"),
        "title": titles.get("english") or titles.get("romaji") or "",
        "year": str(year) if year else None,
        "type": "movie" if media.get("format") == "MOVIE" else "series",
        "isAnime": True,
        "poster": cover.get("large") or poster, "posterMd": poster, "posterLg": poster,
        "backdrop": backdrop, "backdropHd": backdrop, "banner": banner or backdrop,
        "logo": P.anizip_image(images, "Clearlogo"),
        "rating": _rating((score or 0) / 10.0), "overview": P.strip_html(media.get("description") or "") or None,
        "genres": media.get("genres") or [],
        "runtime": f"{duration} min" if duration else None,
        "language": "ja", "country": [media.get("countryOfOrigin") or "JP"],
        "source": "anilist", "matched": True,
    })
    return out


def _build_cinemeta(kind: str, meta: dict, imdb_id: str) -> dict:
    out = _empty_core()
    imgs = P.metahub_images(imdb_id)
    year = P.year_of(meta.get("year") or meta.get("releaseInfo") or meta.get("released"))
    poster = meta.get("poster") or imgs["poster"]
    background = meta.get("background") or imgs["backdrop"]
    out.update({
        "id": meta.get("moviedb_id") or imdb_id, "tmdbId": meta.get("moviedb_id"), "imdbId": imdb_id,
        "title": meta.get("name") or "", "year": str(year) if year else None,
        "type": "series" if kind in ("tv", "series") else "movie",
        "poster": poster, "posterMd": poster, "posterLg": poster,
        "backdrop": background, "backdropHd": background, "banner": background,
        "logo": meta.get("logo") or imgs["logo"],
        "rating": _rating(meta.get("imdbRating")), "overview": meta.get("description") or None,
        "genres": meta.get("genres") or meta.get("genre") or [],
        "runtime": meta.get("runtime") or None,
        "source": "cinemeta", "matched": True,
    })
    return out


def _merge_anilist_artwork(base: dict, media: dict, doc: Optional[dict]) -> None:
    """Keep TMDB facts, but take AniList's wide banner (and cover when TMDB had none)."""
    cover = media.get("coverImage") or {}
    banner = media.get("bannerImage") or P.anizip_image((doc or {}).get("images"), "Fanart")
    base["isAnime"] = True
    base["anilistId"] = media.get("id")
    if banner:
        base["banner"] = banner
        if not base.get("backdrop"):
            base["backdrop"] = base["backdropHd"] = banner
    if not base.get("poster") and (cover.get("large") or cover.get("extraLarge")):
        base["poster"] = cover.get("large") or cover.get("extraLarge")
        base["posterMd"] = base["posterLg"] = cover.get("extraLarge") or cover.get("large")
    if not base.get("logo"):
        base["logo"] = P.anizip_image((doc or {}).get("images"), "Clearlogo")
    if not base.get("overview"):
        base["overview"] = P.strip_html(media.get("description") or "") or None


def _looks_anime(base: dict) -> bool:
    """TMDB says: Animation genre + Japanese origin."""
    ids = set(base.get("genreIds") or [])
    names = {str(g).lower() for g in (base.get("genres") or [])}
    animated = P.ANIMATION_GENRE_ID in ids or "animation" in names or "anime" in names
    japanese = base.get("language") == "ja" or "JP" in (base.get("country") or [])
    return bool(animated and japanese)


def _is_animated(base: dict) -> bool:
    ids = set(base.get("genreIds") or [])
    names = {str(g).lower() for g in (base.get("genres") or [])}
    return P.ANIMATION_GENRE_ID in ids or "animation" in names


def _categorise(core: dict) -> str:
    if core.get("isAnime"):
        return "anime"
    if _is_animated(core):
        return "cartoon"
    if core.get("type") == "series":
        if core.get("language") == "ko" or "KR" in (core.get("country") or []):
            return "korean"
        return "webseries"
    return "movies"


# ───────────────────────────── core lookup (cached per TITLE, not per file) ─────────────────────────────
async def _anizip(anilist_id: int) -> Optional[dict]:
    doc = _ANIZIP.get(anilist_id, None)
    if doc is None:
        doc = await P.anizip_mappings(anilist_id)
        if doc:
            _ANIZIP.set(anilist_id, doc, POSITIVE_TTL)
    return doc


async def _lookup(title: str, year: Optional[int], is_tv: bool, anime_strong: bool,
                  season: Optional[int]) -> Optional[dict]:
    base: Optional[dict] = None
    kinds = ["tv", "movie"] if is_tv else ["movie", "tv"]

    # 1) strong anime hint -> AniList first (banner + cover are best there)
    if anime_strong:
        media = await P.anilist_search(title, season, movie=not is_tv, year=year)
        if media is None and is_tv:  # maybe it is an anime movie named like an episode
            media = await P.anilist_search(title, None, movie=True, year=year)
        if media:
            doc = await _anizip(media["id"])
            base = _build_anilist(media, doc)
            # enrich with TMDB (cast / HD backdrop) only when AniList mapped to a TMDB id
            if base.get("tmdbId") and P.tmdb_enabled():
                kind = "tv" if base["type"] == "series" else "movie"
                det = await P.tmdb_details(kind, base["tmdbId"])
                if det:
                    tm = _build_tmdb(kind, det)
                    base["imdbId"] = base["imdbId"] or tm["imdbId"]
                    base["genreIds"] = tm["genreIds"] or base["genreIds"]
                    base["logo"] = base["logo"] or tm["logo"]
                    if not base["backdrop"]:
                        base["backdrop"], base["backdropHd"] = tm["backdrop"], tm["backdropHd"]
                    base["banner"] = base["banner"] or tm["backdrop"]

    # 2) TMDB
    if base is None and P.tmdb_enabled():
        for k in kinds:
            match = await P.tmdb_best_match(k, title, year)
            if match:
                det = await P.tmdb_details(k, match["id"]) or match
                base = _build_tmdb(k, det)
                break

    # 3) Cinemeta / Metahub (no key needed)
    if base is None and S.ENABLE_CINEMETA:
        for k in kinds:
            match = await P.cinemeta_best_match(k, title, year)
            if match:
                meta = await P.cinemeta_meta(k, match["id"])
                if meta:
                    base = _build_cinemeta(k, meta, match["id"])
                    break

    if base is None:
        return None

    # 4) anime detection for files WITHOUT fansub hints
    if not base["isAnime"] and S.ENABLE_ANILIST:
        probe = _looks_anime(base) or (base["source"] == "cinemeta" and _is_animated(base))
        if probe:
            media = await P.anilist_search(title, season, movie=(base["type"] == "movie"), year=year)
            # Cinemeta can't tell the origin language -> demand a near-exact AniList title match
            if media and (base["source"] == "tmdb" or media.get("_score", 0) >= 0.85):
                doc = await _anizip(media["id"])
                _merge_anilist_artwork(base, media, doc)

    base["kind"] = "anime" if base["isAnime"] else base["type"]
    base["category"] = _categorise(base)
    return base


def _core_key(title: str, year: Optional[int], is_tv: bool, anime_strong: bool) -> str:
    return f"{CACHE_VERSION}:{'tv' if is_tv else 'mv'}:{P.normalize_title(title)}:{year or 0}:{int(anime_strong)}"


async def resolve_core(parsed: ParsedName) -> Optional[dict]:
    title = (parsed.title or "").strip()
    if not title or title == "Unknown":
        return None
    is_tv = bool(parsed.is_series)
    anime_strong = parsed.anime_score >= 3
    key = _core_key(title, parsed.year, is_tv, anime_strong)

    async def produce():
        try:
            return await _lookup(title, parsed.year, is_tv, anime_strong, parsed.season)
        except Exception as exc:  # never let a provider bug kill the request
            log.warning("lookup failed for %r: %s", title, exc)
            return None

    return await cached_call(
        _CORE, key, produce, ttl=POSITIVE_TTL, negative_ttl=NEGATIVE_TTL, ns="core",
        store=_store, store_key=key,
    )


# ───────────────────────────── per-episode details ─────────────────────────────
async def _episode_info(core: dict, season: Optional[int], episode: Optional[int]) -> Dict[str, Any]:
    if not core or not season and not episode:
        return {}
    season = season or 1
    key = (core.get("source"), core.get("tmdbId") or core.get("anilistId"), season, episode)

    async def produce():
        try:
            if core.get("source") == "anilist" and core.get("anilistId"):
                doc = await _anizip(core["anilistId"]) or {}
                ep = (doc.get("episodes") or {}).get(str(episode)) or {}
                t = ep.get("title")
                t = t.get("en") if isinstance(t, dict) else t
                if not (t or ep.get("image")):
                    return None
                return {"episodeTitle": t, "episodeStill": ep.get("image"),
                        "episodeOverview": ep.get("overview") or ep.get("summary")}
            if core.get("tmdbId") and core.get("type") == "series" and P.tmdb_enabled():
                ep = await P.tmdb_episode(core["tmdbId"], season, episode)
                if not ep:
                    return None
                return {"episodeTitle": ep.get("name"), "episodeStill": P.tmdb_img(ep.get("still_path"), "w780"),
                        "episodeOverview": ep.get("overview")}
        except Exception as exc:
            log.debug("episode lookup failed: %s", exc)
        return None

    info = await cached_call(_EPISODES, key, produce, ttl=POSITIVE_TTL, negative_ttl=NEGATIVE_TTL, ns="ep")
    return info or {}


# ───────────────────────────── public API ─────────────────────────────
def _per_file(parsed: ParsedName) -> dict:
    return {
        "season": parsed.season, "episode": parsed.episode, "episodeEnd": parsed.episode_end,
        "isPack": parsed.is_pack, "quality": parsed.quality, "source_tag": parsed.source,
        "languages": parsed.languages, "parsedTitle": parsed.title, "parsedYear": parsed.year,
    }


async def resolve_parsed(parsed: ParsedName, *, with_episode: bool = False) -> dict:
    core = await resolve_core(parsed)
    if core is None:
        out = _empty_core(parsed.title)
        out["year"] = str(parsed.year) if parsed.year else None
        out["type"] = "series" if parsed.is_series else "movie"
        out["kind"] = parsed.kind_guess
        out["isAnime"] = parsed.kind_guess == "anime"
        out["category"] = "anime" if out["isAnime"] else ("webseries" if parsed.is_series else "movies")
    else:
        out = dict(core)
        out["genres"] = list(core.get("genres") or [])
        out["genreIds"] = list(core.get("genreIds") or [])
    out["coverPath"] = cover_path(out.get("title") or parsed.title)
    out.update(_per_file(parsed))
    if with_episode and core is not None and parsed.episode:
        out.update(await _episode_info(core, parsed.season, parsed.episode))
    return out


async def resolve_file(file_name: str, caption: Optional[str] = None, *, with_episode: bool = False) -> dict:
    return await resolve_parsed(parse_name(file_name, caption), with_episode=with_episode)


async def resolve_title(title: str, year: Optional[int] = None, kind: str = "auto",
                        season: Optional[int] = None, episode: Optional[int] = None,
                        *, with_episode: bool = False) -> dict:
    kind = (kind or "auto").lower()
    p = ParsedName(raw=title, title=title.strip(), year=year, season=season, episode=episode)
    if kind in ("series", "tv", "webseries", "anime", "korean") or season or episode:
        p.is_series = True
    if kind == "anime":
        p.anime_score = 3
    p.kind_guess = "anime" if kind == "anime" else ("series" if p.is_series else "movie")
    return await resolve_parsed(p, with_episode=with_episode)


async def resolve_many(items: List[dict], *, with_episode: bool = False) -> List[dict]:
    """items: [{file_name, caption?, ...passthrough}] -> same order, each merged with resolved info.
    Runs concurrently; the Http semaphore + single-flight cache keep the upstream load small."""

    async def one(item: dict) -> dict:
        try:
            res = await resolve_file(item.get("file_name") or "", item.get("caption"), with_episode=with_episode)
        except Exception as exc:
            log.warning("resolve failed for %r: %s", item.get("file_name"), exc)
            res = _empty_core(item.get("file_name") or "")
        return res

    return list(await asyncio.gather(*[one(i) for i in items]))


def dedupe_files(files: List[dict]) -> List[dict]:
    """One card per show/movie: collapses episodes / qualities of the same title (keeps newest first)."""
    seen, out = set(), []
    for f in files:
        p = parse_name(f.get("file_name") or "", f.get("caption"))
        key = base_title_key(p.title)
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out
