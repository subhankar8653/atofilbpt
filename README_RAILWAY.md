# SuhaniBots – Railway deploy guide

Railway → **New Project → Deploy from GitHub repo** (Dockerfile auto-detect) → **Variables** tab → add the vars below →
**Settings → Networking → Generate Domain**.  Health check: `https://<domain>/api/health`

## 1) Required
| Variable | Meaning |
|---|---|
| `API_ID`, `API_HASH` | my.telegram.org |
| `BOT_TOKEN` | @BotFather |
| `DATABASE_URI` | MongoDB URI (`DATABASE_URI2` optional 2nd DB) |
| `DATABASE_NAME` | Mongo DB name |
| `LOG_CHANNEL` | channel id (`-100…`). **Bot + all MULTI_TOKEN bots must be admin** – streaming reads files from here |
| `ADMINS` | your Telegram id(s), space separated |

## 2) Railway / links
| Variable | Value |
|---|---|
| `PORT` | Railway sets automatically |
| `NO_PORT` | `True` |
| `FQDN` | optional – `RAILWAY_PUBLIC_DOMAIN` is auto-detected. Set only for a custom domain (no `https://`) |
| `HAS_SSL` | `True` |

## 3) Artwork + movie/series/anime detection
| Variable | Default | Meaning |
|---|---|---|
| `TMDB_API_KEY` | – | Recommended. v3 key **or** v4 token. Without it Cinemeta/Metahub + AniList still give posters/banners |
| `ENABLE_ANILIST` | True | anime banner/cover + anime detection |
| `ENABLE_CINEMETA` | True | keyless fallback |
| `META_CONCURRENCY` | 8 | parallel outbound metadata calls |
| `META_CACHE_TTL_DAYS` | 30 | MongoDB cache lifetime (`media_meta_cache`) |
| `META_CACHE_TTL_HOURS` | 24 | in-memory cache lifetime |
| `META_BATCH_MAX` | 40 | max cards per `/api/home` call |

## 4) Speed
| Variable | Default | Meaning |
|---|---|---|
| `MULTI_TOKEN1…N` | – | extra bot tokens. Each also serves chunks of the same stream → faster + more viewers |
| `STREAM_PARALLELISM` | 3 | simultaneous 1 MB chunks per viewer |
| `STREAM_PREFETCH` | 3 | chunks buffered per viewer |
| `MAX_CONCURRENT_STREAMS` | 30 | above this → clean `503 Retry-After` instead of OOM |
| `BOT_WORKERS` | 150 | pyrogram handler workers |

Everything else in `info.py` (VERIFY, shortener, premium, FSUB …) works exactly as before.

## Website (Vercel/Netlify) env
`VITE_API_BASE` = your Railway domain · `VITE_BOT_USERNAME` · `VITE_CHANNEL_USERNAME`
`VITE_TMDB_KEY…` are now only a *fallback* (used if the bot API is unreachable).

## API added
`/api/home?category=all|movies|webseries|anime|cartoon|korean&limit=12&page=1` · `/api/meta?file_name=…|title=…` ·
`POST /api/meta/batch` · `/api/cover?text=…` · `/api/health`. Existing endpoints unchanged (search/trending now also return
`kind,title,year,season,episode,quality,languages`).

## Tests
`for t in tests/test_*.py; do python3 $t; done`
