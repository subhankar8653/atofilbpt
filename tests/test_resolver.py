"""Resolver tests with a FAKE network (no internet / no aiohttp needed)."""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from LucyBot.meta import providers as P          # noqa: E402
from LucyBot.meta import resolver as R           # noqa: E402
from LucyBot.meta import settings as S           # noqa: E402

CALLS = []


def tmdb_details(kind, tid, title, genres, lang="en", country="US", date_key="release_date", date="2023-01-01",
                 imdb="tt1234567"):
    d = {
        "id": tid, ("title" if kind == "movie" else "name"): title, date_key: date,
        "poster_path": f"/poster{tid}.jpg", "backdrop_path": f"/back{tid}.jpg",
        "genres": [{"id": i, "name": n} for i, n in genres], "vote_average": 8.14, "overview": "plot",
        "original_language": lang, "origin_country": [country], "external_ids": {"imdb_id": imdb},
        "images": {"logos": [{"iso_639_1": "en", "file_path": f"/logo{tid}.png"}]},
    }
    if kind == "movie":
        d["runtime"] = 120
    else:
        d["episode_run_time"] = [45]
    return d


TMDB_DB = {
    ("movie", "oppenheimer"): (872585, tmdb_details("movie", 872585, "Oppenheimer", [(18, "Drama")], date="2023-07-19")),
    ("tv", "money heist"): (71446, tmdb_details("tv", 71446, "Money Heist", [(80, "Crime")], lang="es", country="ES",
                                                 date_key="first_air_date", date="2017-05-02")),
    ("tv", "naruto shippuden"): (31910, tmdb_details("tv", 31910, "Naruto Shippuden",
                                                      [(16, "Animation"), (10759, "Action & Adventure")], lang="ja",
                                                      country="JP", date_key="first_air_date", date="2007-02-15")),
    ("tv", "tom and jerry"): (4194, tmdb_details("tv", 4194, "Tom and Jerry", [(16, "Animation"), (10751, "Family")],
                                                  lang="en", country="US", date_key="first_air_date", date="1940-02-10")),
    ("tv", "squid game"): (93405, tmdb_details("tv", 93405, "Squid Game", [(18, "Drama")], lang="ko", country="KR",
                                                date_key="first_air_date", date="2021-09-17")),
}

ANILIST_DB = {
    "sousou no frieren": {"id": 154587, "title": {"romaji": "Sousou no Frieren", "english": "Frieren: Beyond Journey's End"},
                          "synonyms": [], "format": "TV", "seasonYear": 2023, "description": "An <b>elf</b> mage.",
                          "genres": ["Adventure"], "averageScore": 91, "duration": 24, "countryOfOrigin": "JP",
                          "coverImage": {"extraLarge": "https://anilist/cover_xl.jpg", "large": "https://anilist/cover_l.jpg"},
                          "bannerImage": "https://anilist/banner.jpg"},
    "naruto shippuden": {"id": 1735, "title": {"romaji": "Naruto: Shippuuden", "english": "Naruto Shippuden"},
                         "synonyms": [], "format": "TV", "seasonYear": 2007, "description": "ninja", "genres": ["Action"],
                         "averageScore": 83, "duration": 23, "countryOfOrigin": "JP",
                         "coverImage": {"extraLarge": "https://anilist/naruto_xl.jpg", "large": "https://anilist/naruto_l.jpg"},
                         "bannerImage": "https://anilist/naruto_banner.jpg"},
}


async def fake_get_json(url, params=None, headers=None, retries=2):
    CALLS.append(("GET", url, dict(params or {})))
    if "themoviedb.org" in url:
        if not S.TMDB_API_KEY:
            return None
        parts = url.split("/3/", 1)[1].split("/")
        if parts[0] == "search":
            kind, q = parts[1], (params or {}).get("query", "").lower()
            hit = TMDB_DB.get((kind, q))
            if not hit:
                return {"results": []}
            return {"results": [{"id": hit[0], "title": hit[1].get("title"), "name": hit[1].get("name"),
                                 "release_date": hit[1].get("release_date"), "first_air_date": hit[1].get("first_air_date"),
                                 "popularity": 50}]}
        kind, tid = parts[0], int(parts[1])
        if len(parts) >= 4 and parts[2] == "season":
            return {"name": "The Plan", "still_path": "/still.jpg", "overview": "ep overview"}
        if len(parts) == 3 and parts[2] == "alternative_titles":
            return {"titles": [], "results": []}
        for (k, _), (i, d) in TMDB_DB.items():
            if k == kind and i == tid:
                return d
        return None
    if "api.ani.zip" in url:
        return {"mappings": {"themoviedb_id": "209867", "imdb_id": "tt22248376"},
                "images": [{"coverType": "Clearlogo", "url": "https://ani.zip/logo.png"}],
                "episodes": {"12": {"title": {"en": "Ep Twelve"}, "image": "https://ani.zip/e12.jpg", "overview": "x"}}}
    if "cinemeta" in url:
        if "/catalog/" in url:
            if "obscure.movie" in url:
                return {"metas": [{"imdb_id": "tt7777777", "name": "Obscure Movie", "releaseInfo": "2020"}]}
            return {"metas": []}
        return {"meta": {"name": "Obscure Movie", "year": "2020", "poster": "https://cm/poster.jpg",
                         "background": "https://cm/bg.jpg", "logo": "https://cm/logo.png", "genres": ["Drama"],
                         "imdbRating": "6.5", "description": "d"}}
    return None


async def fake_post_json(url, json=None, headers=None, retries=1):
    CALLS.append(("POST", url, json))
    q = (json or {}).get("variables", {}).get("search", "").lower()
    for key, media in ANILIST_DB.items():
        if q.startswith(key):
            return {"data": {"Media": media}}
    return {"data": {"Media": None}}


class ResolverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        CALLS.clear()
        for c in (R._CORE, R._EPISODES, R._ANIZIP):
            c.clear()
        R.set_store(None)
        self._orig = (P.Http.get_json, P.Http.post_json, S.TMDB_API_KEY)
        P.Http.get_json = staticmethod(fake_get_json)
        P.Http.post_json = staticmethod(fake_post_json)
        S.TMDB_API_KEY = "fake-key"

    def tearDown(self):
        P.Http.get_json, P.Http.post_json, S.TMDB_API_KEY = self._orig

    async def test_movie_tmdb(self):
        r = await R.resolve_file("Oppenheimer (2023) Hindi 1080p WEB-DL x264 mkv")
        self.assertTrue(r["matched"])
        self.assertEqual((r["source"], r["type"], r["kind"], r["category"]), ("tmdb", "movie", "movie", "movies"))
        self.assertEqual(r["title"], "Oppenheimer")
        self.assertEqual(r["year"], "2023")
        self.assertTrue(r["backdrop"].endswith("/w1280/back872585.jpg"))
        self.assertTrue(r["backdropHd"].endswith("/original/back872585.jpg"))
        self.assertTrue(r["poster"].endswith("/w185/poster872585.jpg"))
        self.assertTrue(r["logo"].endswith("/w300/logo872585.png"))
        self.assertEqual(r["rating"], "8.1")
        self.assertEqual(r["imdbId"], "tt1234567")
        self.assertEqual(r["quality"], "1080p")
        self.assertIn("Hindi", r["languages"])

    async def test_series_tmdb_with_episode(self):
        r = await R.resolve_file("Money.Heist.S03E05.720p.NF.WEB-DL.Hindi.mkv", with_episode=True)
        self.assertEqual((r["type"], r["kind"], r["category"]), ("series", "series", "webseries"))
        self.assertEqual((r["season"], r["episode"]), (3, 5))
        self.assertEqual(r["episodeTitle"], "The Plan")
        self.assertTrue(r["episodeStill"].endswith("/w780/still.jpg"))

    async def test_fansub_anime_goes_anilist_first(self):
        r = await R.resolve_file("[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC12345].mkv", with_episode=True)
        self.assertEqual((r["source"], r["kind"], r["category"], r["isAnime"]), ("anilist", "anime", "anime", True))
        self.assertEqual(r["banner"], "https://anilist/banner.jpg")
        self.assertEqual(r["backdrop"], "https://anilist/banner.jpg")
        self.assertEqual(r["posterMd"], "https://anilist/cover_xl.jpg")
        self.assertEqual(r["logo"], "https://ani.zip/logo.png")
        self.assertEqual(r["overview"], "An elf mage.")
        self.assertEqual(r["episodeTitle"], "Ep Twelve")
        self.assertEqual(r["rating"], "9.1")

    async def test_unhinted_anime_detected_from_tmdb_genre_and_language(self):
        r = await R.resolve_file("Naruto Shippuden S05E12 Hindi Dubbed 720p mkv")
        self.assertEqual((r["kind"], r["category"], r["isAnime"]), ("anime", "anime", True))
        self.assertEqual(r["source"], "tmdb")                      # facts from TMDB ...
        self.assertEqual(r["banner"], "https://anilist/naruto_banner.jpg")  # ... wide banner from AniList
        self.assertTrue(r["backdrop"].endswith("/w1280/back31910.jpg"))
        self.assertEqual(r["anilistId"], 1735)

    async def test_western_cartoon_is_not_anime(self):
        r = await R.resolve_file("Tom and Jerry 1940 S01E02 480p mkv")
        self.assertEqual((r["kind"], r["category"], r["isAnime"]), ("series", "cartoon", False))
        self.assertFalse([c for c in CALLS if c[0] == "POST"], "AniList must not be probed for non-Japanese animation")

    async def test_korean_drama(self):
        r = await R.resolve_file("Squid Game S01E01 Hindi 720p mkv")
        self.assertEqual(r["category"], "korean")
        self.assertEqual(r["kind"], "series")

    async def test_cinemeta_fallback_without_tmdb_key(self):
        S.TMDB_API_KEY = ""
        r = await R.resolve_file("Obscure Movie (2020) 720p WEB-DL mkv")
        self.assertEqual(r["source"], "cinemeta")
        self.assertEqual(r["backdrop"], "https://cm/bg.jpg")
        self.assertEqual(r["imdbId"], "tt7777777")

    async def test_not_found_keeps_parsed_info_and_cover(self):
        r = await R.resolve_file("Totally Unknown Film (1999) 480p mkv")
        self.assertFalse(r["matched"])
        self.assertEqual((r["title"], r["year"], r["kind"]), ("Totally Unknown Film", "1999", "movie"))
        self.assertTrue(r["coverPath"].startswith("/api/cover?text=Totally%20Unknown%20Film"))
        self.assertIsNone(r["poster"])

    async def test_single_flight_one_upstream_call_for_many_requests(self):
        names = [f"Oppenheimer 2023 {q} WEB-DL mkv" for q in ("480p", "720p", "1080p", "2160p")] * 5
        res = await R.resolve_many([{"file_name": n} for n in names])
        self.assertEqual(len(res), 20)
        searches = [c for c in CALLS if "/search/movie" in c[1]]
        self.assertEqual(len(searches), 1, f"expected 1 TMDB search, got {len(searches)}")

    async def test_negative_cache(self):
        await R.resolve_file("Totally Unknown Film (1999) 480p mkv")
        n = len(CALLS)
        await R.resolve_file("Totally Unknown Film (1999) 720p mkv")
        self.assertEqual(len(CALLS), n, "second lookup of an unknown title must be served from the negative cache")

    async def test_resolve_title_api(self):
        r = await R.resolve_title("Naruto Shippuden", kind="series")
        self.assertEqual(r["kind"], "anime")

    async def test_persistent_store_is_used(self):
        saved = {}

        class Store(R.PersistentStore):
            async def get(self, key):
                return saved.get(key)

            async def set(self, key, value):
                saved[key] = value

        R.set_store(Store())
        await R.resolve_file("Oppenheimer 2023 1080p mkv")
        self.assertEqual(len(saved), 1)
        R._CORE.clear()
        CALLS.clear()
        r = await R.resolve_file("Oppenheimer 2023 720p mkv")   # memory wiped -> must come from the store
        self.assertEqual(r["title"], "Oppenheimer")
        self.assertFalse(CALLS)

    async def test_dedupe_files(self):
        files = [{"file_name": f"Attack on Titan S03E{i:02d} 720p mkv"} for i in range(1, 6)] + [
            {"file_name": "Jawan 2023 1080p mkv"}, {"file_name": "Jawan 2023 720p mkv"}]
        out = R.dedupe_files(files)
        self.assertEqual(len(out), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
