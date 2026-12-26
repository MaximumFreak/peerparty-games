#!/usr/bin/env python3
"""Build the PeerParty P2P multiplayer game compatibility catalog.

Data sources (all public, zero API keys required):
  1. Steam IStoreQueryService/Query/v1 — top multiplayer, co-op, campaign co-op, LAN games + reviews
  2. PCGamingWiki MediaWiki API (50-page batch revisions) — p2p, dedicated, self-hosting, LAN, players, modes, middleware, anti-cheat
  3. AreWeAntiCheatYet (master/games.json) — kernel anti-cheat auto-exclusion (EAC, BattlEye, etc.)
  4. api.steamcmd.net — launch executable stems for serverless BitTorrent DHT live player counts
  5. data/reports/*.json — community-verified compatibility reports (submitted via GitHub Issue Forms)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
REPORTS_DIR = DATA_DIR / "reports"
PCGW_CACHE_PATH = DATA_DIR / "pcgw_cache.json"
EXE_CACHE_PATH = DATA_DIR / "exe_cache.json"
GAMES_JSON_PATH = DATA_DIR / "games.json"
README_PATH = ROOT / "README.md"

LIVE_GIST_RAW = (
    "https://gist.githubusercontent.com/MaximumFreak/"
    "b5e68af8fac1b669fa3217d225f7555e/raw/live.json"
)
PAGES_URL = "https://maximumfreak.github.io/peerparty-games/"
PEERPARTY_REPO = "https://github.com/MaximumFreak/PeerParty"
COMPAT_REPO = "https://github.com/MaximumFreak/peerparty-games"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
AWACY_URL = "https://raw.githubusercontent.com/AreWeAntiCheatYet/AreWeAntiCheatYet/master/games.json"
STEAM_QUERY_URL = "https://api.steampowered.com/IStoreQueryService/Query/v1/"
STEAM_ITEMS_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
PCGW_API_URL = "https://www.pcgamingwiki.com/w/api.php"
STEAMCMD_URL = "https://api.steamcmd.net/v1/info/"

CACHE_TTL_DAYS = 30

# Steam category IDs
CAT_MULTIPLAYER = 1
CAT_COOP = 9
CAT_MMO = 20
CAT_SHARED_SPLIT = 24
CAT_CROSS_PLATFORM = 27
CAT_CONTROLLER = 28
CAT_ONLINE_PVP = 36
CAT_SPLIT_PVP = 37
CAT_ONLINE_COOP = 38
CAT_SPLIT_COOP = 39
CAT_LAN_PVP = 47
CAT_LAN_COOP = 48
CAT_PVP = 49
ONLINE_CATS = {CAT_ONLINE_PVP, CAT_ONLINE_COOP}
MP_CATS = {CAT_MULTIPLAYER, CAT_COOP, CAT_MMO, CAT_ONLINE_PVP, CAT_ONLINE_COOP, CAT_LAN_PVP, CAT_LAN_COOP, CAT_PVP}

# Steam tag IDs of interest
TAG_CAMPAIGN_COOP = 4508
TAG_ONLINE_COOP = 3843
TAG_LOCAL_COOP = 3841
TAG_COOP = 1685
TAG_MULTIPLAYER = 3859
TAG_LOCAL_MP = 7368
TAG_SPLIT_SCREEN = 10816
TAG_PVP = 1775
TAG_SHOOTER = 1774
TAG_FPS = 1663
TAG_INDIE = 492
TAG_MMO = 128
TAG_MMORPG = 1754

# All PeerParty-supported multiplayer SDKs / services
SDK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)\bsteamworks\b|\bsteam\b"), "Steamworks"),
    (re.compile(r"(?i)epic online services|\beos\b"), "Epic Online Services"),
    (re.compile(r"(?i)\bplayfab\b"), "PlayFab"),
    (re.compile(r"(?i)gog galaxy|\bgalaxy\b"), "GOG Galaxy"),
    (re.compile(r"(?i)\bdiscord\b"), "Discord SDK"),
    (re.compile(r"(?i)\bphoton\b|\bpun\b|photon fusion|photon bolt"), "Photon"),
    (re.compile(r"(?i)unity (gaming services|relay|lobbies|multiplayer|services)|\bvivox\b"), "Unity Gaming Services"),
    (re.compile(r"(?i)\bdemonware\b"), "Demonware"),
    (re.compile(r"(?i)\bblaze\b|dirtysdk"), "EA Blaze"),
    (re.compile(r"(?i)\bquazal\b|ubisoft connect|uplay"), "Ubisoft Quazal"),
    (re.compile(r"(?i)\bgamespy\b"), "GameSpy"),
    (re.compile(r"(?i)\brallyhere\b"), "RallyHere"),
    (re.compile(r"(?i)xbox live|mpsd"), "Xbox Live"),
    (re.compile(r"(?i)games for windows live|\bgfwl\b"), "GFWL"),
    (re.compile(r"(?i)\baccelbyte\b"), "AccelByte"),
    (re.compile(r"(?i)\bbeamable\b"), "Beamable"),
    (re.compile(r"(?i)\bbraincloud\b"), "brainCloud"),
    (re.compile(r"(?i)\bcoherence\b"), "Coherence"),
    (re.compile(r"(?i)\bcolyseus\b"), "Colyseus"),
    (re.compile(r"(?i)\bhydra\b"), "Hydra"),
    (re.compile(r"(?i)\blootlocker\b"), "LootLocker"),
    (re.compile(r"(?i)\bnakama\b"), "Nakama"),
    (re.compile(r"(?i)\bnormcore\b"), "Normcore"),
    (re.compile(r"(?i)\bpragma\b"), "Pragma"),
    (re.compile(r"(?i)\bpros\b|prism ray"), "PROS"),
    (re.compile(r"(?i)\bshift\b"), "SHiFT"),
]

# Anti-cheat engines that block PeerParty (kernel AC or explicitly stopped by PeerParty)
BLOCKING_AC_RE = re.compile(
    r"(?i)easy\s*anti[- ]?cheat|\beac\b|battleye|vanguard|ricochet|javelin|"
    r"faceit|nprotect|gameguard|xigncode|wellbia|denuvo anti-cheat|equ8|hyperion|neac|ace\b|anti-cheat expert"
)

BIG_STUDIOS = [
    "2k", "electronic arts", "ea", "dice", "bioware", "respawn", "criterion", "codemasters",
    "ubisoft", "activision", "activision blizzard", "blizzard", "treyarch", "infinity ward",
    "raven software", "sledgehammer games", "microsoft", "xbox", "343 industries", "the coalition",
    "playground games", "turn 10", "mojang", "sony", "playstation", "take-two", "rockstar",
    "warner bros.?", "wb", "netherrealm", "square enix", "bandai namco", "namco", "namco bandai",
    "capcom", "sega", "bethesda", "zenimax", "id software", "epic", "riot", "nintendo", "konami",
    "tencent", "netease", "krafton", "pubg", "nexon", "ncsoft", "bungie", "cd projekt( red)?",
    "embark", "kojima productions",
]
STUDIO_WORDS = (
    "entertainment|computer entertainment|interactive|games|game studios|studios|studio|corporation|"
    "publishing|software|online|digital|europe|america|of america|japan|montreal|toronto|quebec|paris|"
    "annecy|milan|shanghai|sofia|kyiv|kiev|massive|reflections|osaka|tokyo|softworks|sports|play|"
    "marin|australia|czech|china|vancouver|redwood shores|media|labs|holdings|blizzard"
)
BIG_STUDIO_RE = re.compile(
    r"(?i)^(" + "|".join(BIG_STUDIOS) + r")(\s+(" + STUDIO_WORDS + r"))*"
    r"(,?\s*(inc|ltd|llc|co|corp|s\.a|gmbh)\.?)*$"
)

ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
EDITION_RE = re.compile(
    r"\b(digital |premium |deluxe |complete |definitive |ultimate |gold |goty |game of the year )+"
    r"edition\b|\bgoty\b"
)
IGNORE_EXE_RE = re.compile(
    r"(?i)(unins|setup|redist|vcredist|dxsetup|crash|report|updater|eac|battleye|"
    r"launcher|config|settings|editor|modtool|benchmark|dedicated|server|dotnet|directx)"
)


def http_json(url: str, timeout: int = 25, retries: int = 2) -> Any:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"HTTP failed for {url[:120]}: {last_err}")


def plain_title(title: str) -> str:
    t = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower().replace("'", "")
    t = EDITION_RE.sub(" ", " ".join(re.findall(r"[a-z0-9]+", t)))
    words = [ROMAN.get(w, w) for w in t.split()]
    return " ".join(words[1:] if words[:1] == ["the"] else words)


def load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def save_json(path: Path, data: Any, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=indent, separators=(",", ":") if indent is None else None),
        encoding="utf-8",
    )
    tmp.replace(path)


def fetch_steam_catalog(tag_queries: list[tuple[int, int, int]], reports: dict[int, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    extra_appids = set(reports.keys())
    """Fetch top multiplayer/co-op games from Steam IStoreQueryService."""
    games: dict[int, dict[str, Any]] = {}

    def ingest_item(item: dict[str, Any]) -> None:
        if item.get("type") != 0 or not item.get("appid") or not item.get("name"):
            return
        appid = int(item["appid"])
        cats_obj = item.get("categories") or {}
        player_cats = [int(c) for c in cats_obj.get("supported_player_categoryids") or []]
        ctrl_cats = [int(c) for c in cats_obj.get("controller_categoryids") or []]
        tagids = [int(t) for t in item.get("tagids") or []]
        rev = (item.get("reviews") or {}).get("summary_filtered") or {}
        review_count = int(rev.get("review_count") or 0)
        review_pct = rev.get("percent_positive")
        review_label = rev.get("review_score_label") or ""
        basic = item.get("basic_info") or {}
        devs = [d.get("name", "") for d in basic.get("developers") or [] if d.get("name")]
        pubs = [p.get("name", "") for p in basic.get("publishers") or [] if p.get("name")]
        rel = item.get("release") or {}
        ts = rel.get("steam_release_date") or rel.get("original_release_date")
        year = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).year if isinstance(ts, (int, float)) and ts > 0 else None
        plats = item.get("platforms") or {}

        games[appid] = {
            "appid": appid,
            "title": item["name"].strip(),
            "is_free": bool(item.get("is_free")),
            "review_pct": int(review_pct) if isinstance(review_pct, (int, float)) and review_count > 0 else None,
            "review_count": review_count,
            "review_label": review_label if review_count > 0 else "",
            "year": year,
            "developers": devs[:4],
            "publishers": pubs[:4],
            "player_cats": sorted(set(player_cats)),
            "controller": CAT_CONTROLLER in ctrl_cats,
            "tagids": tagids[:25],
            "platforms": {
                "win": bool(plats.get("windows", True)),
                "linux": bool(plats.get("steamos_linux")),
            },
        }

    for tagid, sort_id, limit in tag_queries:
        fetched = 0
        start = 0
        while fetched < limit:
            batch = min(100, limit - fetched)
            q = {
                "query": {
                    "start": start,
                    "count": batch,
                    "sort": sort_id,
                    "filters": {
                        "type_filters": {"include_games": True},
                        "tagids_must_match": [{"tagids": [tagid]}],
                    },
                },
                "context": {"language": "english", "country_code": "US"},
                "data_request": {
                    "include_reviews": True,
                    "include_basic_info": True,
                    "include_release": True,
                    "include_platforms": True,
                    "include_tag_count": 20,
                },
            }
            url = STEAM_QUERY_URL + "?input_json=" + urllib.parse.quote(json.dumps(q, separators=(",", ":")))
            try:
                res = http_json(url)
            except Exception as exc:
                print(f"[warn] Steam query tag={tagid} start={start} failed: {exc}", file=sys.stderr)
                break
            items = (res.get("response") or {}).get("store_items") or []
            if not items:
                break
            for it in items:
                ingest_item(it)
            fetched += len(items)
            start += len(items)
            if len(items) < batch:
                break
            time.sleep(0.15)

    # Ensure any community-reported appids are also fetched
    missing = sorted(a for a in extra_appids if a not in games)
    for i in range(0, len(missing), 50):
        chunk = missing[i : i + 50]
        ask = {
            "ids": [{"appid": a} for a in chunk],
            "context": {"language": "english", "country_code": "US"},
            "data_request": {
                "include_reviews": True,
                "include_basic_info": True,
                "include_release": True,
                "include_platforms": True,
                "include_tag_count": 20,
            },
        }
        url = STEAM_ITEMS_URL + "?input_json=" + urllib.parse.quote(json.dumps(ask, separators=(",", ":")))
        try:
            res = http_json(url)
            for it in (res.get("response") or {}).get("store_items") or []:
                ingest_item(it)
        except Exception as exc:
            print(f"[warn] Steam GetItems chunk failed: {exc}", file=sys.stderr)

    # Synthesize entries for community-reported games that are delisted or not returned by Steam
    for appid, rep in reports.items():
        if appid not in games and rep.get("title"):
            games[appid] = {
                "appid": appid,
                "title": str(rep["title"]).strip(),
                "is_free": False,
                "review_pct": None,
                "review_count": 0,
                "review_label": "",
                "year": rep.get("year"),
                "developers": [],
                "publishers": [],
                "player_cats": [CAT_MULTIPLAYER, CAT_COOP, CAT_ONLINE_COOP],
                "controller": False,
                "tagids": [],
                "platforms": {"win": True, "linux": False},
            }

    # Filter to games that actually have multiplayer/co-op/LAN categories (or are community-reported)
    coop_lan_cats = {CAT_COOP, CAT_ONLINE_COOP, CAT_LAN_COOP, CAT_LAN_PVP}
    filtered = {}
    for appid, g in games.items():
        cats = set(g["player_cats"])
        if appid in extra_appids:
            filtered[appid] = g
        elif (cats & coop_lan_cats) and g["review_count"] >= 20:
            filtered[appid] = g
        elif (cats & MP_CATS) and g["review_count"] >= 50:
            filtered[appid] = g
    return filtered


def fetch_awacy() -> tuple[dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Download AreWeAntiCheatYet dataset and index by Steam AppID and normalized title."""
    by_appid: dict[int, dict[str, Any]] = {}
    by_title: dict[str, dict[str, Any]] = {}
    try:
        rows = http_json(AWACY_URL, timeout=25)
    except Exception as exc:
        print(f"[warn] AWACY fetch failed: {exc}", file=sys.stderr)
        return by_appid, by_title
    for r in rows or []:
        acs = [str(a).strip() for a in r.get("anticheats") or [] if str(a).strip()]
        if not acs:
            continue
        entry = {"anticheats": acs, "status": r.get("status") or "", "name": r.get("name") or ""}
        store_ids = r.get("storeIds") or {}
        steam_id = store_ids.get("steam")
        if steam_id and str(steam_id).isdigit():
            by_appid[int(steam_id)] = entry
        pt = plain_title(r.get("name") or "")
        if pt:
            by_title[pt] = entry
    return by_appid, by_title


def wiki_field(text: str, name: str) -> str:
    m = re.search(r"(?im)^\|[ \t]*" + re.escape(name) + r"[ \t]*=[ \t]*([^\n]*)$", text)
    v = m.group(1) if m else ""
    v = re.sub(r"<ref[^>]*/>|<ref.*?(</ref>|$)", "", v)
    v = re.sub(r"\{\{[^{}]*\}\}|<[^>]+>", " ", v)
    v = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", v)
    return " ".join(v.split())[:220]


def parse_pcgw_wikitext(page_title: str, text: str) -> dict[str, Any]:
    appids = [
        int(x)
        for x in re.findall(
            r"\d+", " ".join(re.findall(r"(?im)^\|[ \t]*steam appid(?: side)?[ \t]*=([^\n]*)", text))
        )
    ]

    def f(k: str, lower: bool = False) -> str:
        val = wiki_field(text, k)
        return val.lower() if lower else val

    return {
        "page": page_title,
        "url": "https://www.pcgamingwiki.com/wiki/" + urllib.parse.quote(page_title.replace(" ", "_")),
        "appids": appids,
        "online": f("online play", True),
        "online_players": f("online play players"),
        "online_modes": f("online play modes"),
        "lan": f("lan play", True),
        "lan_players": f("lan play players"),
        "lan_modes": f("lan play modes"),
        "local": f("local play", True),
        "local_players": f("local play players"),
        "local_modes": f("local play modes"),
        "p2p": f("p2p", True),
        "dedicated": f("dedicated", True),
        "self_hosting": f("self-hosting", True),
        "middleware": f("multiplayer"),
        "anticheat": f("anti-cheat") or f("anticheat"),
    }


def enrich_pcgw(games: dict[int, dict[str, Any]], max_batches: int = 80) -> dict[str, dict[str, Any]]:
    """Batch-fetch PCGamingWiki pages (50 titles/request) with 30-day cache."""
    cache: dict[str, dict[str, Any]] = load_json(PCGW_CACHE_PATH, {})
    now = time.time()
    ttl = CACHE_TTL_DAYS * 86400

    # Prioritize highest review count games that aren't cached or are stale
    to_fetch = [
        g
        for g in sorted(games.values(), key=lambda x: -x["review_count"])
        if str(g["appid"]) not in cache or (now - cache[str(g["appid"])].get("_at", 0)) > ttl
    ]

    batch_size = 15
    batches_done = 0
    for i in range(0, len(to_fetch), batch_size):
        if batches_done >= max_batches:
            break
        chunk = to_fetch[i : i + batch_size]
        # Clean title for MediaWiki lookup
        title_map: dict[str, list[dict[str, Any]]] = {}
        titles: list[str] = []
        for g in chunk:
            # Strip trademark symbols that MediaWiki titles omit
            clean = re.sub(r"[™®©]", "", g["title"]).strip()
            if not clean:
                continue
            key = clean.lower()
            if key not in title_map:
                titles.append(clean)
                title_map[key] = []
            title_map[key].append(g)

        if not titles:
            continue

        params = {
            "action": "query",
            "format": "json",
            "titles": "|".join(titles),
            "prop": "revisions",
            "rvprop": "content",
            "rvslots": "main",
            "redirects": "1",
        }
        url = PCGW_API_URL + "?" + urllib.parse.urlencode(params)
        try:
            res = http_json(url, timeout=30)
        except Exception as exc:
            print(f"[warn] PCGW batch {batches_done} failed: {exc}", file=sys.stderr)
            break

        query = res.get("query") or {}
        # Follow normalized and redirected titles back to original requested titles
        norm_map = {n["from"]: n["to"] for n in query.get("normalized") or []}
        redir_map = {r["from"]: r["to"] for r in query.get("redirects") or []}
        pages_by_title: dict[str, dict[str, Any]] = {}
        for page in (query.get("pages") or {}).values():
            if page.get("missing") is not None:
                continue
            revs = page.get("revisions") or []
            if not revs:
                continue
            content = ((revs[0].get("slots") or {}).get("main") or {}).get("*") or ""
            if content:
                pages_by_title[page["title"].lower()] = parse_pcgw_wikitext(page["title"], content)

        for req_title in titles:
            resolved = redir_map.get(norm_map.get(req_title, req_title), norm_map.get(req_title, req_title))
            parsed = pages_by_title.get(resolved.lower())
            for g in title_map[req_title.lower()]:
                appid = g["appid"]
                if parsed and (not parsed["appids"] or appid in parsed["appids"]):
                    entry = dict(parsed)
                    entry["_at"] = now
                    cache[str(appid)] = entry
                else:
                    cache[str(appid)] = {"missing": True, "_at": now}

        batches_done += 1
        time.sleep(1.2)

    save_json(PCGW_CACHE_PATH, cache)
    return cache


def fetch_exe_stems_for_appid(appid: int) -> list[str]:
    """Fetch Windows launch .exe stems from api.steamcmd.net."""
    try:
        res = http_json(f"{STEAMCMD_URL}{appid}", timeout=15, retries=1)
    except Exception:
        return []
    info = ((res or {}).get("data") or {}).get(str(appid)) or {}
    launch = ((info.get("config") or {}).get("launch") or {})
    stems: list[str] = []
    fallback: list[str] = []
    for entry in launch.values() if isinstance(launch, dict) else []:
        if not isinstance(entry, dict):
            continue
        oslist = ((entry.get("config") or {}).get("oslist") or "").lower()
        if oslist and "windows" not in oslist:
            continue
        exe = (entry.get("executable") or "").strip().replace("\\", "/")
        if not exe.lower().endswith(".exe"):
            continue
        stem = os.path.splitext(os.path.basename(exe))[0].lower()
        if not stem:
            continue
        if IGNORE_EXE_RE.search(stem):
            if stem not in fallback:
                fallback.append(stem)
        elif stem not in stems:
            stems.append(stem)
    return stems[:3] if stems else fallback[:1]


def enrich_exe_stems(appids: list[int], max_fetch: int = 350) -> dict[str, list[str]]:
    """Fetch launch exe stems in parallel with 30-day cache."""
    cache: dict[str, dict[str, Any]] = load_json(EXE_CACHE_PATH, {})
    now = time.time()
    ttl = CACHE_TTL_DAYS * 86400

    todo = [a for a in appids if str(a) not in cache or (now - cache[str(a)].get("_at", 0)) > ttl][:max_fetch]
    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(fetch_exe_stems_for_appid, a): a for a in todo}
            for fut in concurrent.futures.as_completed(futs):
                a = futs[fut]
                try:
                    stems = fut.result()
                except Exception:
                    stems = []
                cache[str(a)] = {"stems": stems, "_at": now}
        save_json(EXE_CACHE_PATH, cache)
    return {k: v.get("stems") or [] for k, v in cache.items()}


def load_reports() -> dict[int, dict[str, Any]]:
    reports: dict[int, dict[str, Any]] = {}
    if not REPORTS_DIR.exists():
        return reports
    for p in sorted(REPORTS_DIR.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if d.get("appid"):
                reports[int(d["appid"])] = d
        except Exception as exc:
            print(f"[warn] Bad report {p.name}: {exc}", file=sys.stderr)
    return reports


def extract_sdks(pcgw: dict[str, Any]) -> list[str]:
    raw = pcgw.get("middleware") or ""
    found: list[str] = []
    for pat, name in SDK_PATTERNS:
        if pat.search(raw) and name not in found:
            found.append(name)
    return found


def parse_max_players(pcgw: dict[str, Any]) -> int | None:
    nums: list[int] = []
    for field in ("online_players", "lan_players", "local_players"):
        val = pcgw.get(field) or ""
        for m in re.findall(r"\b(\d{1,3})\b", val):
            n = int(m)
            if 2 <= n <= 256:
                nums.append(n)
    return max(nums) if nums else None


def is_big_studio(g: dict[str, Any]) -> str | None:
    for col in ("publishers", "developers"):
        for name in g.get(col) or []:
            if BIG_STUDIO_RE.match(name.strip()):
                return name.strip()
    return None


def classify_game(
    g: dict[str, Any],
    pcgw: dict[str, Any],
    awacy: dict[str, Any] | None,
    report: dict[str, Any] | None,
) -> dict[str, Any]:
    cats = set(g["player_cats"])
    tags = set(g["tagids"])
    pc = pcgw if pcgw and not pcgw.get("missing") else {}

    sdks = extract_sdks(pc)
    reasons: list[str] = []

    # Collect anti-cheat signals
    anticheats: list[str] = []
    if awacy:
        anticheats.extend(awacy.get("anticheats") or [])
    if pc.get("anticheat"):
        for part in re.split(r",|/|;", pc["anticheat"]):
            p = part.strip()
            if p and p.lower() not in ("none", "false", "n/a", "unknown") and p not in anticheats:
                anticheats.append(p)
    blocking_ac = [ac for ac in anticheats if BLOCKING_AC_RE.search(ac)]

    # Build modes list
    modes: list[str] = []
    online_modes_l = (pc.get("online_modes") or "").lower()
    lan_modes_l = (pc.get("lan_modes") or "").lower()
    if TAG_CAMPAIGN_COOP in tags or "campaign" in online_modes_l:
        modes.append("Campaign Co-op")
    if CAT_ONLINE_COOP in cats or TAG_ONLINE_COOP in tags or "co-op" in online_modes_l:
        modes.append("Online Co-op")
    if CAT_ONLINE_PVP in cats or "versus" in online_modes_l or "pvp" in online_modes_l:
        modes.append("Online PvP")
    if CAT_LAN_COOP in cats or CAT_LAN_PVP in cats or pc.get("lan") == "true":
        modes.append("LAN")
    if (
        CAT_SPLIT_COOP in cats
        or CAT_SPLIT_PVP in cats
        or CAT_SHARED_SPLIT in cats
        or TAG_SPLIT_SCREEN in tags
        or TAG_LOCAL_COOP in tags
        or pc.get("local") == "true"
    ):
        modes.append("Native Split-Screen")

    # P2P / hosting flags from PCGW
    p2p_yes = pc.get("p2p") in ("true", "limited")
    self_host = pc.get("self_hosting") == "true"
    dedicated_yes = pc.get("dedicated") == "true"
    lan_yes = pc.get("lan") == "true"
    is_mmo = (CAT_MMO in cats) or (TAG_MMORPG in tags)

    status = "unverified"
    confidence = "heuristic"

    # 1. Community report takes top precedence
    if report and report.get("status") in ("verified", "tweaks", "incompatible"):
        status = report["status"]
        confidence = "community"
        if report.get("notes"):
            reasons.append(f"Community report: {report['notes']}")
        for m in report.get("modes") or []:
            if m not in modes:
                modes.append(m)
        for s in report.get("sdks") or []:
            if s not in sdks:
                sdks.append(s)
    # 2. Blocking anti-cheat
    elif blocking_ac:
        status = "incompatible"
        confidence = "evidence"
        reasons.append(f"Uses {', '.join(blocking_ac)} (PeerParty blocks anti-cheat games)")
    # 3. PCGamingWiki direct evidence
    elif p2p_yes or self_host or lan_yes:
        status = "likely"
        confidence = "evidence"
        if p2p_yes:
            reasons.append("PCGamingWiki: peer-to-peer" + (" (limited)" if pc.get("p2p") == "limited" else ""))
        if self_host:
            reasons.append("PCGamingWiki: player self-hosting supported")
        if lan_yes:
            reasons.append("PCGamingWiki: native LAN play")
        if sdks:
            reasons.append(f"Uses {', '.join(sdks)}")
    elif is_mmo:
        status = "incompatible"
        confidence = "evidence"
        reasons.append("Listed as an MMO (runs on publisher servers)")
    elif dedicated_yes and pc.get("p2p") == "false" and not self_host:
        status = "incompatible"
        confidence = "evidence"
        reasons.append("PCGamingWiki: dedicated servers only, no P2P or self-hosting")
    elif sdks and pc.get("p2p") != "false":
        status = "likely"
        confidence = "evidence"
        reasons.append(f"Built on {', '.join(sdks)} (PeerParty supported)")
    else:
        # 4. Heuristic fallback — never promoted to 'likely', kept clearly separated
        studio = is_big_studio(g)
        is_pvp_shooter = (TAG_SHOOTER in tags or TAG_FPS in tags) and (CAT_ONLINE_PVP in cats) and (TAG_INDIE not in tags)
        if studio or is_pvp_shooter:
            status = "incompatible"
            confidence = "heuristic"
            why = f"Big studio release ({studio})" if studio else "Non-indie online PvP shooter"
            reasons.append(f"{why} — likely official dedicated servers (unverified)")
        else:
            status = "unverified"
            confidence = "heuristic"
            reasons.append("No PCGamingWiki networking data yet — likely P2P if player-hosted, needs community test")

    return {
        "status": status,
        "confidence": confidence,
        "modes": modes,
        "max_players": (report.get("max_players") if report else None) or parse_max_players(pc),
        "sdks": sdks,
        "anticheat": blocking_ac,
        "reasons": reasons[:4],
        "pcgw_url": pc.get("url"),
        "p2p_modes": pc.get("online_modes") or pc.get("lan_modes") or "",
        "report_count": int(report.get("report_count", 1)) if report else 0,
        "notes": (report.get("notes") or "") if report else "",
    }


def write_readme(games: list[dict[str, Any]], stats: dict[str, int]) -> None:
    verified = [g for g in games if g["status"] in ("verified", "tweaks")][:100]
    likely = [g for g in games if g["status"] == "likely" and g["review_count"] >= 500][:60]
    updated = dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def row(g: dict[str, Any]) -> str:
        badge = {"verified": "✅ Verified", "tweaks": "🟡 Tweaks", "likely": "🟢 Likely P2P"}.get(g["status"], g["status"])
        modes = ", ".join(g["modes"][:3]) or "Online"
        players = str(g["max_players"]) if g.get("max_players") else "—"
        score = f"{g['review_pct']}% ({g['review_count']:,})" if g.get("review_pct") is not None else "—"
        sdks = ", ".join(g["sdks"][:2]) or "—"
        return f"| [{g['title']}](https://store.steampowered.com/app/{g['appid']}/) | {badge} | {modes} | {players} | {score} | {sdks} |"

    lines = [
        "# PeerParty Compatible Games",
        "",
        f"**[Browse the full interactive compatibility list & live Public Sessions player counts →]({PAGES_URL})**",
        "",
        f"Automated + community-verified compatibility catalog for [PeerParty]({PEERPARTY_REPO}) (split-screen, LAN, room-code & serverless Public Sessions for P2P PC games).",
        "",
        f"- **Total games tracked:** {stats['total']:,}",
        f"- **Community Verified / Tweaks:** {stats['verified'] + stats['tweaks']:,}",
        f"- **Likely Compatible (P2P / Self-Hosted / Supported SDK):** {stats['likely']:,}",
        f"- **Incompatible (Anti-Cheat / MMO / Dedicated-only):** {stats['incompatible']:,}",
        f"- **Last updated:** {updated}",
        "",
        f"Want to verify a game or add notes? **[Submit a Compatibility Report]({COMPAT_REPO}/issues/new?template=compatibility-report.yml)** — approved reports automatically update the list.",
        "",
    ]

    if verified:
        lines += [
            "## Community Verified Games",
            "",
            "| Game | Status | Modes | Max Players | Steam Reviews | SDKs |",
            "|---|---|---|---:|---:|---|",
            *[row(g) for g in verified],
            "",
        ]

    lines += [
        "## Top Likely Compatible P2P Games (by Popularity)",
        "",
        "| Game | Status | Modes | Max Players | Steam Reviews | SDKs |",
        "|---|---|---|---:|---:|---|",
        *[row(g) for g in likely],
        "",
        f"See all **{stats['total']:,}** games with live search, filters, and real-time Public Sessions counts on the **[interactive site]({PAGES_URL})**.",
        "",
    ]
    README_PATH.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pcgw-batches", type=int, default=150, help="Max PCGamingWiki 15-title batches to fetch")
    ap.add_argument("--exe-fetch", type=int, default=500, help="Max steamcmd.net exe lookups per run")
    ap.add_argument("--skip-exe", action="store_true", help="Skip steamcmd.net exe lookups")
    args = ap.parse_args()

    print("1/6 Loading community reports...")
    reports = load_reports()
    print(f"    Loaded {len(reports)} community reports")

    print("2/6 Fetching Steam multiplayer & co-op catalog...")
    steam_games = fetch_steam_catalog(
        tag_queries=[
            # Sort 10 = Relevance/Popularity, 30 = Most Played, 11 = Top Sellers
            (TAG_ONLINE_COOP, 10, 2500),
            (TAG_ONLINE_COOP, 30, 1500),
            (TAG_ONLINE_COOP, 11, 1000),
            (TAG_COOP, 10, 2500),
            (TAG_COOP, 30, 1500),
            (TAG_COOP, 11, 1000),
            (TAG_CAMPAIGN_COOP, 10, 1000),
            (TAG_CAMPAIGN_COOP, 30, 500),
            (TAG_MULTIPLAYER, 10, 2000),
            (TAG_MULTIPLAYER, 30, 1500),
            (TAG_LOCAL_COOP, 10, 1000),
            (TAG_LOCAL_MP, 10, 600),
            (TAG_SPLIT_SCREEN, 10, 600),
            (TAG_PVP, 30, 800),
        ],
        reports=reports,
    )
    print(f"    Found {len(steam_games)} Steam multiplayer games")

    print("3/6 Fetching AreWeAntiCheatYet dataset...")
    awacy_by_id, awacy_by_title = fetch_awacy()
    print(f"    Loaded {len(awacy_by_id)} Steam AppID anti-cheat entries")

    print("4/6 Enriching from PCGamingWiki (batched 50/req)...")
    pcgw_cache = enrich_pcgw(steam_games, max_batches=args.pcgw_batches)
    pcgw_hits = sum(1 for a in steam_games if bool((pcgw_cache.get(str(a)) or {}).get("page")))
    print(f"    Matched {pcgw_hits} games on PCGamingWiki")

    # Classify all games first so we know which ones to fetch exe stems for
    prelim: list[dict[str, Any]] = []
    for appid, g in steam_games.items():
        pcgw = pcgw_cache.get(str(appid)) or {}
        awacy = awacy_by_id.get(appid) or awacy_by_title.get(plain_title(g["title"]))
        rep = reports.get(appid)
        cls = classify_game(g, pcgw, awacy, rep)
        prelim.append({**g, **cls})

    # Fetch exe stems for verified/tweaks/likely games (sorted by popularity)
    exe_targets = [
        g["appid"]
        for g in sorted(prelim, key=lambda x: (0 if x["status"] in ("verified", "tweaks") else 1, -x["review_count"]))
        if g["status"] in ("verified", "tweaks", "likely")
    ]
    if args.skip_exe:
        exe_map = {k: v.get("stems") or [] for k, v in load_json(EXE_CACHE_PATH, {}).items()}
    else:
        print(f"5/6 Fetching launch .exe stems from steamcmd.net (up to {args.exe_fetch})...")
        exe_map = enrich_exe_stems(exe_targets, max_fetch=args.exe_fetch)

    final_games: list[dict[str, Any]] = []
    for g in prelim:
        rep = reports.get(g["appid"]) or {}
        stems: list[str] = []
        for s in (rep.get("exe_stems") or []) + (exe_map.get(str(g["appid"])) or []):
            s_clean = s.strip().lower().removesuffix(".exe")
            if s_clean and s_clean not in stems:
                stems.append(s_clean)
        final_games.append(
            {
                "appid": g["appid"],
                "title": g["title"],
                "status": g["status"],
                "confidence": g["confidence"],
                "modes": g["modes"],
                "max_players": g["max_players"],
                "sdks": g["sdks"],
                "anticheat": g["anticheat"],
                "review_pct": g["review_pct"],
                "review_count": g["review_count"],
                "review_label": g["review_label"],
                "year": g["year"],
                "is_free": g["is_free"],
                "controller": g["controller"],
                "reasons": g["reasons"],
                "p2p_modes": g["p2p_modes"],
                "pcgw_url": g["pcgw_url"],
                "exe_stems": stems,
                "report_count": g["report_count"],
                "notes": g["notes"],
            }
        )

    # Sort: verified/tweaks first, then likely, then unverified, then incompatible; by review_count desc
    order = {"verified": 0, "tweaks": 1, "likely": 2, "unverified": 3, "incompatible": 4}
    final_games.sort(key=lambda x: (order.get(x["status"], 9), -x["review_count"], x["title"].lower()))

    stats = {
        "total": len(final_games),
        "verified": sum(1 for g in final_games if g["status"] == "verified"),
        "tweaks": sum(1 for g in final_games if g["status"] == "tweaks"),
        "likely": sum(1 for g in final_games if g["status"] == "likely"),
        "unverified": sum(1 for g in final_games if g["status"] == "unverified"),
        "incompatible": sum(1 for g in final_games if g["status"] == "incompatible"),
    }

    payload = {
        "generated_at": dt.datetime.now(tz=dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "live_gist_url": LIVE_GIST_RAW,
        "stats": stats,
        "games": final_games,
    }
    print(f"6/6 Writing {GAMES_JSON_PATH} and {README_PATH}...")
    save_json(GAMES_JSON_PATH, payload)
    write_readme(final_games, stats)
    print(f"Done! {stats}")


if __name__ == "__main__":
    main()
