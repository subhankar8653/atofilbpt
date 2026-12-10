"""
Filename parser — pure stdlib, no network, fully unit-testable.

Input : a Telegram file name or caption, e.g.
          "Pushpa 2 The Rule (2024) Hindi 1080p WEB-DL x264 mkv"
          "[SubsPlease] Sousou no Frieren - 12 (1080p) [ABC123].mkv"
          "Money.Heist.S03E05.720p.NF.WEB-DL.Hindi.Eng.mkv"
Output: ParsedName(title, year, season, episode, episode_end, quality, source,
                   languages, is_series, is_pack, anime_score, kind_guess ...)

How detection works (same idea as A501's PTN/guessit pipeline, but dependency free):
  1. strip promo (@handles, urls, emoji) and extension
  2. normalise tech tokens (WEB-DL, x264, DDP5.1 ...)
  3. find season / episode markers  -> decides movie vs series
  4. the title is everything BEFORE the first "tech" marker (year, resolution, source, codec, S01E01 ...)
  5. count anime hints (fansub group, OVA, Crunchyroll, "Dual Audio", `- 12` numbering ...)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Tuple

# ───────────────────────────── constants ─────────────────────────────
_EXTENSIONS = {
    "mkv", "mp4", "avi", "mov", "webm", "flv", "m4v", "m2ts", "wmv", "mpg", "mpeg",
    "srt", "zip", "rar", "ass",
}

_RESOLUTION_RE = re.compile(r"^(?:(\d{3,4})[pi]|4k|8k|uhd|\d{3,4}x\d{3,4})$", re.I)
_YEAR_RE = re.compile(r"^(19[2-9]\d|20[0-4]\d)$")

# tokens that always mean "title is over"
_TECH = {
    # source
    "webdl", "webrip", "web", "bluray", "brrip", "bdrip", "bd", "hdrip", "dvdrip", "dvdscr",
    "hdtv", "hdcam", "cam", "camrip", "hdts", "telesync", "predvd", "pdvd", "hdtc", "remux",
    "pdtv", "dvd", "hybrid",
    # video / audio codec
    "x264", "x265", "h264", "h265", "hevc", "avc", "xvid", "divx", "10bit", "8bit", "hi10p", "hi10",
    "aac", "ac3", "eac3", "dd", "ddp", "dts", "truehd", "atmos", "flac", "mp3", "opus",
    "hdr", "hdr10", "hdr10plus", "dv", "sdr", "dolby", "vision",
    # platforms
    "amzn", "nf", "dsnp", "hmax", "hulu", "atvp", "zee5", "hotstar", "jiocinema", "sonyliv",
    "voot", "mxplayer", "sunnxt", "aha", "crunchyroll", "funimation", "cr", "netflix", "amazon",
    "tataplay", "ds4k",
    # release flags
    "esub", "esubs", "subs", "subbed", "hardsub", "softsub", "uncut", "extended", "unrated",
    "proper", "repack", "internal", "imax", "hq", "remastered", "complete", "combined", "batch",
    "dubbed", "org", "hc", "multi", "dual",
}

_LANG_MAP = {
    "hindi": "Hindi", "hin": "Hindi", "english": "English", "eng": "English",
    "tamil": "Tamil", "tam": "Tamil", "telugu": "Telugu", "tel": "Telugu",
    "malayalam": "Malayalam", "mal": "Malayalam", "kannada": "Kannada", "kan": "Kannada",
    "bengali": "Bengali", "bangla": "Bengali", "punjabi": "Punjabi", "marathi": "Marathi",
    "gujarati": "Gujarati", "gujrati": "Gujarati", "bhojpuri": "Bhojpuri", "urdu": "Urdu",
    "odia": "Odia", "assamese": "Assamese", "japanese": "Japanese", "jap": "Japanese",
    "korean": "Korean", "kor": "Korean", "chinese": "Chinese", "mandarin": "Chinese",
    "spanish": "Spanish", "french": "French", "german": "German", "russian": "Russian",
    "arabic": "Arabic", "portuguese": "Portuguese", "thai": "Thai", "turkish": "Turkish",
    "indonesian": "Indonesian",
}
# languages that are safe to treat as language even without context (full words only)
_LANG_FULL = {k for k in _LANG_MAP if len(k) > 3}

# single trailing words that are never part of a title
_TRAILING_JUNK = {"full", "download", "watch", "online", "latest", "uncut", "dubbed", "hd"}
# trailing word PAIRS that are fluff ("Full Movie", "Web Series") – a lone "Movie" can be part of a title
_TRAILING_PAIRS = {
    ("full", "movie"), ("full", "film"), ("full", "series"), ("full", "episode"), ("full", "episodes"),
    ("web", "series"), ("tv", "series"), ("tv", "show"), ("all", "episodes"), ("all", "seasons"),
    ("hindi", "dubbed"), ("new", "movie"), ("latest", "movie"),
}

# anime fansub / release groups (when they open the file name in [brackets])
_ANIME_GROUPS = {
    "subsplease", "erai-raws", "erai raws", "horriblesubs", "judas", "toonshub", "ember",
    "anime time", "yameii", "commie", "coalgirls", "deadfish", "animerg", "neoncyan",
    "asw", "df68", "nanako", "tsundere-raws", "sallysubs", "bonkai77", "kawaiika-raws",
    "animekaizoku", "anime kaizoku", "baha", "ani", "puyasubs", "hatsuyuki", "gj.y",
    "reaktor", "yoru", "seiya", "anime land", "toonworld4all", "anime bot",
}
_ANIME_WORDS_STRONG = {
    "anime", "ova", "ona", "oad", "raws", "fansub", "subsplease", "crunchyroll", "funimation",
    "erai", "horriblesubs", "toonshub", "animekaizoku", "hi10p",
}
_ANIME_WORDS_WEAK = {"dual", "batch", "bd"}

_WS = re.compile(r"\s+")

# audio channel layouts must be removed while the dots are still there: "DDP5.1", "DD+ 7.1", "AAC 2.0", "5.1"
_AUDIO_LAYOUT_NORMALISERS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:ddp|dd\+|dd|aac|ac3|eac3|dts|truehd|atmos|flac|opus)[\s._-]?\d(?:[\s._]\d)?(?![\d])", re.I), " aac "),
    (re.compile(r"(?<![\w])[257][._]\s?[01](?![\w])"), " "),
]

# multi-word tech patterns -> single token (run after separators became spaces)
_TECH_NORMALISERS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bweb[\s._-]?dl\b", re.I), " webdl "),
    (re.compile(r"\bweb[\s._-]?rip\b", re.I), " webrip "),
    (re.compile(r"\bblu[\s._-]?ray\b", re.I), " bluray "),
    (re.compile(r"\bbd[\s._-]?rip\b", re.I), " bdrip "),
    (re.compile(r"\bbr[\s._-]?rip\b", re.I), " brrip "),
    (re.compile(r"\bhd[\s._-]?rip\b", re.I), " hdrip "),
    (re.compile(r"\bdvd[\s._-]?rip\b", re.I), " dvdrip "),
    (re.compile(r"\bdvd[\s._-]?scr\b", re.I), " dvdscr "),
    (re.compile(r"\bhd[\s._-]?cam\b", re.I), " hdcam "),
    (re.compile(r"\bhd[\s._-]?ts\b", re.I), " hdts "),
    (re.compile(r"\bpre[\s._-]?dvd\b", re.I), " predvd "),
    (re.compile(r"\bh[\s._-]?26([45])\b", re.I), r" h26\1 "),
    (re.compile(r"\bx[\s._-]?26([45])\b", re.I), r" x26\1 "),
    (re.compile(r"\b10[\s._-]?bit\b", re.I), " 10bit "),
    (re.compile(r"\bdual[\s._-]?audio\b", re.I), " dual audio "),
    (re.compile(r"\bmulti[\s._-]?audio\b", re.I), " multi audio "),
    (re.compile(r"\bhdr[\s._-]?10\+?(?=\W|$)", re.I), " hdr10 "),
]

# ───────────────────────────── regexes: season / episode ─────────────────────────────
_SEP = r"[\s._-]*"
_RANGE_SEP = r"(?:-|–|—|to|&|\+)"

_RE_SXXEYY = re.compile(
    rf"\bs(\d{{1,2}}){_SEP}e(?:p)?(\d{{1,4}})"
    rf"(?:{_SEP}{_RANGE_SEP}?{_SEP}e?(?:p)?(\d{{1,4}}))?\b",
    re.I,
)
_RE_SEASON_EPISODE_WORDS = re.compile(
    rf"\bseason{_SEP}(\d{{1,2}})[\s,._-]*(?:episode|ep|e){_SEP}(\d{{1,4}})"
    rf"(?:{_SEP}{_RANGE_SEP}{_SEP}(?:episode|ep|e)?{_SEP}(\d{{1,4}}))?\b",
    re.I,
)
_RE_NXNN = re.compile(r"\b(\d{1,2})x(\d{2,3})\b", re.I)
_RE_EP_ONLY = re.compile(
    rf"\b(?:episodes?|epi|ep)\.?{_SEP}(\d{{1,4}})(?:{_SEP}{_RANGE_SEP}{_SEP}(?:episodes?|ep)?{_SEP}(\d{{1,4}}))?\b",
    re.I,
)
_RE_E_ONLY = re.compile(r"\be(\d{1,3})(?:-e?(\d{1,3}))?\b", re.I)
_RE_SEASON_RANGE = re.compile(
    rf"\b(?:seasons?|s){_SEP}(\d{{1,2}}){_SEP}{_RANGE_SEP}{_SEP}(?:seasons?|s)?{_SEP}(\d{{1,2}})\b", re.I
)
_RE_SEASON_ONLY = re.compile(rf"\b(?:season|saison|s){_SEP}(\d{{1,2}})\b(?!{_SEP}e\d)", re.I)
_RE_PACK_WORDS = re.compile(r"\b(complete|combined|batch|all[\s._-]episodes|full[\s._-]season|season[\s._-]pack)\b", re.I)
_RE_ANIME_DASH_EP = re.compile(r"^(?P<title>.+?)\s+-\s+(?P<ep>\d{1,4})(?:v\d)?$", re.I)

_RE_PROMO = re.compile(r"(?:https?://\S+|www\.\S+|t\.me/\S+|@[\w\d_]+)", re.I)
_RE_BRACKET_LEAD = re.compile(r"^\s*[\[\(\{]([^\]\)\}]{1,40})[\]\)\}]\s*")
_RE_NONASCII = re.compile(r"[^\x20-\x7E]")


@dataclass
class ParsedName:
    raw: str = ""
    title: str = ""
    year: Optional[int] = None
    season: Optional[int] = None
    season_end: Optional[int] = None
    episode: Optional[int] = None
    episode_end: Optional[int] = None
    quality: Optional[str] = None
    source: Optional[str] = None
    languages: List[str] = field(default_factory=list)
    is_series: bool = False
    is_pack: bool = False          # whole season / episode range in one file
    anime_score: int = 0
    anime_hints: List[str] = field(default_factory=list)
    group: Optional[str] = None    # leading [release group]
    kind_guess: str = "movie"      # movie | series | anime   (resolver may refine it)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def search_title(self) -> str:
        return self.title


# ───────────────────────────── helpers ─────────────────────────────
def _normalise(text: str) -> Tuple[str, Optional[str], List[str]]:
    """Return (clean_text, leading_group, leading_groups_all)."""
    t = _RE_NONASCII.sub(" ", text or "")
    t = _RE_PROMO.sub(" ", t)

    groups: List[str] = []
    while True:
        m = _RE_BRACKET_LEAD.match(t)
        if not m:
            break
        groups.append(m.group(1).strip())
        t = t[m.end():]
        if len(groups) >= 3:
            break

    # drop extension (".mkv" or DB-normalised " mkv")
    t = re.sub(r"[\s._-]+(%s)\s*$" % "|".join(sorted(_EXTENSIONS)), " ", t, flags=re.I)

    # 1) audio layouts first (they contain dots), 2) every dot/underscore/plus becomes a space,
    # 3) glue multi-word tech names (WEB-DL, x 264 ...) into single tokens
    for pat, rep in _AUDIO_LAYOUT_NORMALISERS:
        t = pat.sub(rep, t)
    t = re.sub(r"[._+]+", " ", t)
    for pat, rep in _TECH_NORMALISERS:
        t = pat.sub(rep, t)
    t = re.sub(r"[\[\]\(\)\{\}|,;:~]", " ", t)
    t = _WS.sub(" ", t).strip()
    return t, (groups[0] if groups else None), groups


def _tokens(clean: str) -> List[str]:
    return [tok for tok in clean.split(" ") if tok]


def _is_resolution(tok: str) -> bool:
    return bool(_RESOLUTION_RE.match(tok))


def _res_label(tok: str) -> str:
    t = tok.lower()
    if t in ("4k", "uhd"):
        return "2160p"
    if t == "8k":
        return "4320p"
    m = re.match(r"^(\d{3,4})[pi]$", t)
    if m:
        return f"{int(m.group(1))}p"
    m = re.match(r"^\d{3,4}x(\d{3,4})$", t)
    if m:
        return f"{int(m.group(1))}p"
    return tok


def _source_label(tokens_lower: List[str]) -> Optional[str]:
    s = set(tokens_lower)
    for key, label in (
        ("webdl", "WEB-DL"), ("webrip", "WEBRip"), ("bluray", "BluRay"), ("bdrip", "BluRay"),
        ("brrip", "BluRay"), ("remux", "BluRay Remux"), ("hdrip", "HDRip"), ("dvdrip", "DVDRip"),
        ("hdtv", "HDTV"), ("hdcam", "CAM"), ("camrip", "CAM"), ("cam", "CAM"), ("hdts", "HDTS"),
        ("telesync", "HDTS"), ("predvd", "PreDVD"), ("dvdscr", "DVDScr"),
    ):
        if key in s:
            return label
    return None


def _tidy_title(words: List[str]) -> str:
    ws = list(words)
    changed = True
    while changed and len(ws) > 1:
        changed = False
        if len(ws) > 2 and (ws[-2].lower(), ws[-1].lower()) in _TRAILING_PAIRS:
            ws = ws[:-2]
            changed = True
        elif ws[-1].lower() in _TRAILING_JUNK or ws[-1].lower() in _LANG_FULL or ws[-1] in ("-", "&", "|"):
            ws.pop()
            changed = True
    while len(ws) > 1 and ws[0] in ("-", "&", "|"):
        ws.pop(0)
    title = " ".join(ws).strip(" -._&")
    return _WS.sub(" ", title)


def _find_season_episode(clean: str) -> dict:
    """Return dict(season, season_end, episode, episode_end, pack, span_start) – span_start is the
    char offset where the marker starts (used to cut the title)."""
    res = {"season": None, "season_end": None, "episode": None, "episode_end": None, "pack": False, "pos": None}

    m = _RE_SXXEYY.search(clean)
    if m:
        s, e1, e2 = int(m.group(1)), int(m.group(2)), m.group(3)
        res.update(season=s, episode=e1, pos=m.start())
        if e2 and int(e2) > e1:
            res.update(episode_end=int(e2), pack=True)
        return res

    m = _RE_SEASON_EPISODE_WORDS.search(clean)
    if m:
        s, e1, e2 = int(m.group(1)), int(m.group(2)), m.group(3)
        res.update(season=s, episode=e1, pos=m.start())
        if e2 and int(e2) > e1:
            res.update(episode_end=int(e2), pack=True)
        return res

    m = _RE_NXNN.search(clean)
    if m and int(m.group(1)) <= 40:
        res.update(season=int(m.group(1)), episode=int(m.group(2)), pos=m.start())
        return res

    m = _RE_SEASON_RANGE.search(clean)
    if m and int(m.group(2)) > int(m.group(1)):
        res.update(season=int(m.group(1)), season_end=int(m.group(2)), pack=True, pos=m.start())
        return res

    m_season = _RE_SEASON_ONLY.search(clean)
    m_ep = _RE_EP_ONLY.search(clean) or _RE_E_ONLY.search(clean)
    if m_season and m_ep and m_ep.start() >= m_season.start():
        e1 = int(m_ep.group(1))
        e2 = m_ep.group(2)
        res.update(season=int(m_season.group(1)), episode=e1, pos=m_season.start())
        if e2 and int(e2) > e1:
            res.update(episode_end=int(e2), pack=True)
        return res
    if m_season:
        res.update(season=int(m_season.group(1)), pos=m_season.start())
        # "S02" with no episode -> season pack
        res["pack"] = True
        return res
    if m_ep:
        e1 = int(m_ep.group(1))
        e2 = m_ep.group(2)
        res.update(episode=e1, pos=m_ep.start())
        if e2 and int(e2) > e1:
            res.update(episode_end=int(e2), pack=True)
        return res
    return res


# ───────────────────────────── public API ─────────────────────────────
def parse_name(name: str, caption: Optional[str] = None) -> ParsedName:
    """Parse a file name (caption used only as fallback for title-less names)."""
    raw = name or ""
    out = ParsedName(raw=raw)

    clean, group, groups = _normalise(raw)
    if (not clean or len(clean) < 2) and caption:
        clean, group, groups = _normalise(caption)
    if not clean:
        out.title = "Unknown"
        return out
    out.group = group

    lowered = clean.lower()
    toks = _tokens(clean)
    toks_l = [t.lower() for t in toks]

    # ── season / episode ──
    se = _find_season_episode(clean)
    season, episode = se["season"], se["episode"]
    pos = se["pos"]

    # anime style "Title - 12" (only when no other marker explains the number)
    anime_dash_title = None
    if season is None and episode is None and not se["pack"]:
        probe = list(toks)
        # cut at first resolution/tech token so "Title - 12 1080p" works
        for i, tl in enumerate(toks_l):
            if i > 0 and (_is_resolution(toks[i]) or tl in _TECH):
                probe = toks[:i]
                break
        # "Title - 01 (Hindi Dubbed)" -> drop trailing language / fluff words before matching
        while len(probe) > 2 and (probe[-1].lower() in _LANG_MAP or probe[-1].lower() in _TRAILING_JUNK):
            probe.pop()
        cut_probe = " ".join(probe)
        m = _RE_ANIME_DASH_EP.match(cut_probe)
        if m and not _YEAR_RE.match(m.group("ep")):
            episode = int(m.group("ep"))
            anime_dash_title = m.group("title").strip()
            out.anime_hints.append("dash-episode")
            out.anime_score += 1

    # ── first hard marker index ──
    hard_idx = None
    for i, (tok, tl) in enumerate(zip(toks, toks_l)):
        if i == 0:
            continue  # title can't be empty
        if _is_resolution(tok) or tl in _TECH:
            hard_idx = i
            break

    # season/episode marker -> token index
    se_idx = None
    if pos is not None:
        # map char offset -> token index
        acc = 0
        for i, tok in enumerate(toks):
            if acc >= pos:
                se_idx = i
                break
            acc += len(tok) + 1
        if se_idx is None:
            se_idx = len(toks)
        if se_idx == 0:
            se_idx = None  # marker at very start = part of title like "S2 Premiere"

    # ── year ──
    year = None
    year_idx = None
    limit = min([x for x in (hard_idx, se_idx) if x is not None], default=len(toks))
    cands = [i for i, t in enumerate(toks[:max(limit, 0) + 1]) if _YEAR_RE.match(t)]
    # also accept a year slightly after the limit (e.g. "Title S01 2023")
    if not cands:
        cands = [i for i, t in enumerate(toks) if _YEAR_RE.match(t) and i >= 1]
    cands = [i for i in cands if i >= 1] or []
    if cands:
        year_idx = cands[-1] if (limit == len(toks) or cands[-1] <= limit) else cands[0]
        year = int(toks[year_idx])
    elif toks and _YEAR_RE.match(toks[0]) and len(toks) > 1:
        # "2012 1080p BluRay": the year IS the title
        year = None

    # ── title cut ──
    cut_candidates = [x for x in (hard_idx, se_idx, year_idx) if x is not None and x > 0]
    cut = min(cut_candidates) if cut_candidates else len(toks)
    title_words = toks[:cut]

    # strip trailing extension tokens if no marker was found at all
    while title_words and title_words[-1].lower() in _EXTENSIONS:
        title_words.pop()

    if anime_dash_title:
        title = _tidy_title(anime_dash_title.split(" "))
    else:
        title = _tidy_title(title_words) if title_words else clean
    if not title:
        title = clean

    # ── quality / source / languages ──
    tail_idx = min(cut, len(toks))
    for tok in toks:
        if _is_resolution(tok):
            out.quality = _res_label(tok)
            break
    out.source = _source_label(toks_l)

    langs: List[str] = []
    for tok, tl in zip(toks[tail_idx:], toks_l[tail_idx:]):
        lang = _LANG_MAP.get(tl)
        if lang and (tl in _LANG_FULL or tl in ("hin", "eng", "tam", "tel", "mal", "kan")):
            if lang not in langs:
                langs.append(lang)
    if "dual" in toks_l[tail_idx:] and "audio" in toks_l[tail_idx:]:
        out.anime_hints.append("dual-audio")
        out.anime_score += 1
        langs.append("Dual Audio") if "Dual Audio" not in langs else None
    if "multi" in toks_l[tail_idx:]:
        langs.append("Multi Audio") if "Multi Audio" not in langs else None
    out.languages = langs

    # ── series flags ──
    out.season = season
    out.season_end = se["season_end"]
    out.episode = episode
    out.episode_end = se["episode_end"]
    out.is_pack = bool(se["pack"]) or bool(_RE_PACK_WORDS.search(clean) and (season is not None))
    out.is_series = bool(season is not None or episode is not None or out.is_pack)

    # ── anime hints ──
    if group and group.lower() in _ANIME_GROUPS:
        out.anime_score += 3
        out.anime_hints.append(f"group:{group}")
    for tl in toks_l:
        if tl in _ANIME_WORDS_STRONG:
            out.anime_score += 2
            out.anime_hints.append(tl)
        elif tl in _ANIME_WORDS_WEAK and tl not in out.anime_hints:
            pass
    if "bd" in toks_l and "10bit" in toks_l:
        out.anime_score += 1
        out.anime_hints.append("bd-10bit")
    for g in groups[1:]:
        if g.lower() in _ANIME_GROUPS:
            out.anime_score += 1

    out.title = title
    out.year = year
    out.kind_guess = "anime" if out.anime_score >= 3 else ("series" if out.is_series else "movie")
    return out


def base_title_key(title: str) -> str:
    """Stable key used to de-duplicate episodes / qualities of the same show on the home page."""
    t = (title or "").lower()
    t = re.sub(r"\b(season|s)\s*\d{1,2}\b", " ", t)
    t = re.sub(r"\b(episode|ep|e)\s*\d{1,4}\b", " ", t)
    t = re.sub(r"[^a-z0-9]+", "", t)
    return t
