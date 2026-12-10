import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# import the module file directly so the test does not need pyrogram/motor installed
import importlib.util

_spec = importlib.util.spec_from_file_location(
    "parser_under_test",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "LucyBot", "meta", "parser.py"),
)
P = importlib.util.module_from_spec(_spec)
sys.modules["parser_under_test"] = P
_spec.loader.exec_module(P)
parse_name = P.parse_name


class MovieTests(unittest.TestCase):
    def check(self, name, title, year=None, quality=None, kind="movie"):
        r = parse_name(name)
        self.assertEqual(r.title, title, f"title for {name!r} -> {r}")
        self.assertEqual(r.year, year, f"year for {name!r} -> {r}")
        if quality:
            self.assertEqual(r.quality, quality, f"quality for {name!r}")
        self.assertEqual(r.kind_guess, kind, f"kind for {name!r} -> {r}")
        return r

    def test_plain(self):
        self.check("Pushpa 2 The Rule (2024) Hindi 1080p WEB-DL x264 mkv", "Pushpa 2 The Rule", 2024, "1080p")

    def test_dots(self):
        self.check("Oppenheimer.2023.1080p.BluRay.x265.10bit.mkv", "Oppenheimer", 2023, "1080p")

    def test_db_normalised(self):
        self.check("Jawan 2023 Hindi 720p HDRip x264 mkv", "Jawan", 2023, "720p")

    def test_title_is_year(self):
        r = self.check("1917 2019 1080p BluRay x264 mkv", "1917", 2019, "1080p")

    def test_year_as_title_only(self):
        self.check("2012 1080p BluRay mkv", "2012", None, "1080p")

    def test_number_in_title(self):
        self.check("Blade Runner 2049 2017 720p BluRay mkv", "Blade Runner 2049", 2017, "720p")

    def test_hyphen_title(self):
        self.check("Spider-Man.No.Way.Home.2021.2160p.WEB-DL.DDP5.1.Atmos.mkv", "Spider-Man No Way Home", 2021, "2160p")

    def test_language_trailing_title(self):
        self.check("Animal Hindi 2023 1080p mkv", "Animal", 2023, "1080p")

    def test_english_vinglish(self):
        self.check("English Vinglish 2012 720p BluRay mkv", "English Vinglish", 2012, "720p")

    def test_full_movie_fluff(self):
        self.check("Kalki 2898 AD Full Movie Hindi 2024 480p HDRip mkv", "Kalki 2898 AD", 2024, "480p")

    def test_promo_prefix(self):
        self.check("@MoviesChannel Leo 2023 Tamil 1080p WEB-DL mkv", "Leo", 2023, "1080p")

    def test_bracket_prefix_channel(self):
        self.check("[TG Movies] Dunki (2023) 1080p WEB-DL.mkv", "Dunki", 2023, "1080p")

    def test_cam(self):
        r = self.check("Fighter 2024 HDCAM x264 mkv", "Fighter", 2024)
        self.assertEqual(r.source, "CAM")

    def test_4k(self):
        self.check("Avatar The Way of Water 2022 4K HDR WEB-DL mkv", "Avatar The Way of Water", 2022, "2160p")

    def test_no_markers(self):
        r = parse_name("Some Random Movie mkv")
        self.assertEqual(r.title, "Some Random Movie")
        self.assertFalse(r.is_series)


class SeriesTests(unittest.TestCase):
    def test_sxxexx(self):
        r = parse_name("Money.Heist.S03E05.720p.NF.WEB-DL.Hindi.mkv")
        self.assertEqual((r.title, r.season, r.episode), ("Money Heist", 3, 5))
        self.assertTrue(r.is_series)
        self.assertEqual(r.kind_guess, "series")
        self.assertEqual(r.quality, "720p")
        self.assertIn("Hindi", r.languages)

    def test_db_normalised(self):
        r = parse_name("Panchayat S03E02 1080p WEB DL Hindi mkv")
        self.assertEqual((r.title, r.season, r.episode), ("Panchayat", 3, 2))

    def test_season_episode_words(self):
        r = parse_name("Mirzapur Season 2 Episode 4 Hindi 720p mkv")
        self.assertEqual((r.title, r.season, r.episode), ("Mirzapur", 2, 4))

    def test_nxnn(self):
        r = parse_name("Friends 2x05 The One 720p mkv")
        self.assertEqual((r.title, r.season, r.episode), ("Friends", 2, 5))

    def test_episode_range(self):
        r = parse_name("The Boys S04 E01-E04 1080p mkv")
        self.assertEqual((r.season, r.episode, r.episode_end), (4, 1, 4))
        self.assertTrue(r.is_pack)
        self.assertEqual(r.title, "The Boys")

    def test_s01e01e02(self):
        r = parse_name("Dark.S01E01E02.1080p.mkv")
        self.assertEqual((r.season, r.episode, r.episode_end), (1, 1, 2))

    def test_season_pack_s(self):
        r = parse_name("Breaking Bad S02 Complete 720p BluRay mkv")
        self.assertEqual((r.title, r.season, r.episode), ("Breaking Bad", 2, None))
        self.assertTrue(r.is_pack and r.is_series)

    def test_season_pack_word(self):
        r = parse_name("Stranger Things Season 4 Hindi Dubbed 1080p mkv")
        self.assertEqual((r.title, r.season), ("Stranger Things", 4))
        self.assertTrue(r.is_series)

    def test_multi_season(self):
        r = parse_name("Game of Thrones S01-S08 1080p BluRay mkv")
        self.assertEqual((r.season, r.season_end), (1, 8))
        self.assertEqual(r.title, "Game of Thrones")

    def test_year_with_series(self):
        r = parse_name("The Last of Us (2023) S01E03 1080p WEB-DL mkv")
        self.assertEqual((r.title, r.year, r.season, r.episode), ("The Last of Us", 2023, 1, 3))

    def test_combined_keyword(self):
        r = parse_name("Squid Game S02 Combined 1080p mkv")
        self.assertEqual((r.season, r.title), (2, "Squid Game"))
        self.assertTrue(r.is_pack)


class AnimeTests(unittest.TestCase):
    def test_subsplease(self):
        r = parse_name("[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC12345].mkv")
        self.assertEqual(r.title, "Sousou no Frieren")
        self.assertEqual(r.episode, 12)
        self.assertEqual(r.quality, "1080p")
        self.assertEqual(r.kind_guess, "anime")
        self.assertTrue(r.is_series)

    def test_erai(self):
        r = parse_name("[Erai-raws] Jujutsu Kaisen - 05 [720p][Multiple Subtitle].mkv")
        self.assertEqual((r.title, r.episode), ("Jujutsu Kaisen", 5))
        self.assertEqual(r.kind_guess, "anime")

    def test_anime_sxxexx_no_group(self):
        r = parse_name("Naruto Shippuden S05E12 Hindi Dubbed 720p mkv")
        self.assertEqual((r.title, r.season, r.episode), ("Naruto Shippuden", 5, 12))
        # no fansub hints -> resolver (AniList / TMDB genre) decides anime-ness
        self.assertEqual(r.kind_guess, "series")

    def test_anime_word(self):
        r = parse_name("One Piece Episode 1071 Hindi Anime 720p mkv")
        self.assertEqual((r.title, r.episode), ("One Piece", 1071))
        self.assertGreaterEqual(r.anime_score, 2)

    def test_ova(self):
        r = parse_name("Hellsing Ultimate OVA 1 BD 1080p 10bit Dual Audio mkv")
        self.assertGreaterEqual(r.anime_score, 3)
        self.assertEqual(r.kind_guess, "anime")

    def test_anime_movie(self):
        r = parse_name("Your Name 2016 1080p BluRay Dual Audio 10bit mkv")
        self.assertEqual((r.title, r.year), ("Your Name", 2016))
        self.assertFalse(r.is_series)

    def test_doraemon(self):
        r = parse_name("Doraemon Episode 12 Hindi 480p mkv")
        self.assertEqual((r.title, r.episode), ("Doraemon", 12))
        self.assertTrue(r.is_series)


class RegressionTests(unittest.TestCase):
    def test_dash_episode_with_language_in_brackets(self):
        r = parse_name("Solo Leveling - 01 (Hindi Dubbed) 1080p Crunchyroll mkv")
        self.assertEqual((r.title, r.episode, r.kind_guess), ("Solo Leveling", 1, "anime"))

    def test_dashed_movie_titles_are_not_episodes(self):
        for n, t in (("Spider-Man - Homecoming 2017 1080p", "Spider-Man - Homecoming"),
                     ("Mission Impossible - Fallout 2018 720p", "Mission Impossible - Fallout")):
            r = parse_name(n)
            self.assertEqual((r.title, r.episode, r.is_series), (t, None, False))

    def test_dotted_names_keep_quality_and_language(self):
        r = parse_name("Money.Heist.S03E05.720p.NF.WEB-DL.Hindi.mkv")
        self.assertEqual((r.quality, r.languages), ("720p", ["Hindi"]))

    def test_lone_movie_word_is_kept(self):
        self.assertEqual(parse_name("Some Random Movie mkv").title, "Some Random Movie")


class MiscTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(parse_name("").title, "Unknown")

    def test_only_promo(self):
        self.assertEqual(parse_name("@channel").title, "Unknown")

    def test_caption_fallback(self):
        r = parse_name("", caption="Inception 2010 1080p BluRay")
        self.assertEqual((r.title, r.year), ("Inception", 2010))

    def test_base_title_key(self):
        k = P.base_title_key
        self.assertEqual(k("Attack on Titan S3 Ep 13"), k("Attack on Titan S3 Ep 12"))
        self.assertEqual(k("Breaking Bad"), "breakingbad")


if __name__ == "__main__":
    unittest.main(verbosity=2)
