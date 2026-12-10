"""
LucyBot.meta
============
Server-side media intelligence:

* parser.py    -> filename / caption  ->  title, year, season, episode, quality, language, anime hints
* providers.py -> TMDB, AniList (+ani.zip), Cinemeta/Metahub clients (async, retried, rate-limited)
* resolver.py  -> parser + providers  ->  poster / banner / logo / type (movie | series | anime)
* cache.py     -> in-memory LRU/TTL + MongoDB persistent cache + in-flight de-duplication
"""
from .parser import parse_name, ParsedName  # noqa: F401
