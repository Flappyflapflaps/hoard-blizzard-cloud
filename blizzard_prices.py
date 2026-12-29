#!/usr/bin/env python3
"""
blizzard_prices.py -- Blizzard's own hourly auction-house snapshot for YOUR auction house, handed to Hoard next to the TSM price.

In plain words (the owner, 23 Nov 2026, picked "Yes, Blizzard data" on the card "Add Blizzard's hourly auction data next to TSM?"):
Since 6 Nov 2026 Blizzard's Game Data API publishes every WoW Forever auction house about once an hour: every listing, with its item, roll,
quantity, buyout and time left. Every Forever price site (wowfah, forevermastery, AHledger, ...) is built on it. the owner's PC now reads it too:
the auto-updater (every 15 minutes) asks for the newest snapshot of the owner's auction house (EU Normal Horde), works out per item

    lowest buyout now . usual price (the cheapest 15% of units on sale) . units listed . about how many sell a day

and hands that to Hoard inside Hoard\\CrowdPrices.lua (as Hoard.CrowdPrices.blizzard, read by Hoard/Crowd.lua, Hoard SPEC.md section 230).
Random-suffix gear ("of the Bandit") gets its own row per roll: on Forever Blizzard sends the roll as a bonus list id
(item "bonus_lists"), named with Hoard's own table Hoard\\SuffixBonus_Data.lua; a bonus that table cannot name stays a plain listing.

What the owner does once: make a free Battle.net developer "client" and paste its two codes into the "Hoard Blizzard Sign-in" window
(tools\\blizzard_signin.py; the updater makes its desktop shortcut and opens it once). The codes stay in tools\\data\\blizzard\\credentials.json
on his PC (git-ignored; never committed, never sent anywhere but Blizzard's own sign-in address). No codes = this step does nothing.

How "sells a day" is estimated (no API gives sales): each listing has its own id. A listing seen with "2 hours or more left" (LONG or
VERY_LONG) that is gone from the next snapshot, under 2.5 hours later, cannot have run out: it was bought or cancelled. A gone listing whose
seller put the same item and quantity back up at the same or a lower price in the same snapshot is counted as a repost (cancelled to
undercut), not a sale. The units left are summed per item over the last 7 days of snapshots and divided by the hours watched. Cancels the
repost rule cannot see still count, so it is "about"; quiet items show nothing until there are 12 hours of snapshots.

Which auction house is the owner's? Blizzard's API does not name the ruleset (Forever has no realms; each ruleset + faction is one auction
house). Each candidate house's lowest prices are compared with TSM's file for EU Normal Horde (tools\\data\\tsm\\realm-eu-normal-horde.csv,
already on this PC): the house whose lowest buyouts agree with TSM's on the most items is the owner's. It is re-checked every 7 days. Until one
house clearly wins, nothing is handed to Hoard (the log says the scores).

Rules (tests: tools/tests/test_blizzard_prices.py):
  * never raises and never fails or marks as stuck an auto-update run; a broken download changes nothing (the last good figures stay);
  * asks "only if changed" (If-Modified-Since) and not before about an hour after the last snapshot's own time; at most MATCH_PER_RUN
    houses are downloaded in one run while finding the house;
  * only numbers are written for Hoard, so whatever Blizzard sends, the Lua loads;
  * personal use on the owner's PC only: snapshots and figures stay in tools\\data\\blizzard (git-ignored);
  * every listing that vanished that way is also kept with its own price, by day, in tools\\data\\blizzard\\sold (5 weeks), so the
    sniper tip grader (backtest/tipgrade.py --blizzard) can check what buyers really paid (the owner, 24 Nov 2026: "hourly data, that must be
    absolutely epic for us");
  * on Forever the house answer's "commodities" is only a link: that second download (cloth, ore, herbs, potions...) is fetched too and
    counted like any listing, in the figures, the sales, the sold log and the kept snapshot (24 Nov 2026); a failure keeps the rest;
  * every hourly snapshot is also kept whole, gzip, in tools\\data\\blizzard\\snapshots\\<day>\\<HHMM>Z.json.gz (~1.5 MB each, ~40 MB a day):
    price history for the backtest and the tip grader (the owner, 24 Nov 2026: "Do you have all the price history from today? Like each
    hourly?"). None while the drive has under 20 GB free; over 30 GB the oldest days go first;
  * REAL_BUYERS (7 Dec 2026, sold_rows): each roll's sold row also says how many of its 72 h sales were at the floor price of its required
    level and which prices real buyers paid, and the block carries each level's floor (tools/tests/test_real_buyers.py).

By hand (for a look, writes nothing to the game):  python tools\\blizzard_prices.py --show
"""
import base64
import gzip
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path

REGION = "eu"
RULESET = 2                                            # Forever rulesets (community-read, Nov 2026): 1 PvP, 2 Normal, 3 Roleplay, 15 Roleplay PvP
FACTION = "horde"
API = "https://{region}.api.blizzard.com"
TOKEN_URL = "https://oauth.battle.net/token"
NAMESPACE = "dynamic-forever-{region}"
LOCALE = "en_GB"
INDEX_PATH = "/data/wow/ruleset/{ruleset}/auctions/"   # the trailing slash is needed (community note, 6 Nov 2026)
HOUSE_PATH = "/data/wow/ruleset/{ruleset}/auctions/{house}"
COMMODITIES_PATH = "/data/wow/ruleset/{ruleset}/auctions/{house}/commodities"   # Forever: stackables are a second download (24 Nov 2026)
DEV_SITE = "https://develop.battle.net/access/clients"

THIS_DIR = Path(__file__).resolve().parent
DATA_DIR = THIS_DIR / "data" / "blizzard"
TSM_REALM_CSV = THIS_DIR / "data" / "tsm" / "realm-eu-normal-horde.csv"
CREDS_FILE = "credentials.json"
BLOCK_FILE = "block.lua.txt"
SUFFIX_BONUS_FILE = THIS_DIR.parent / "Hoard" / "SuffixBonus_Data.lua"  # Hoard's own bonus list id -> suffix id table (Hoard SPEC.md section 114)                           # the Lua text crowd_prices.py appends to Hoard\\CrowdPrices.lua

USER_AGENT = "HoardBlizzardPrices/1"
TIMEOUT = 60
MAX_BYTES = 96 * 1024 * 1024                           # the busiest house is about 9 MB (Nov 2026)
SNAPSHOT_EVERY = 55 * 60                               # Blizzard publishes about hourly: no question before 55 min after the last snapshot
FAIL_RETRY = 30 * 60
MATCH_EVERY = 7 * 86400
MATCH_RETRY = 6 * 3600                                 # no clear winner: look again later
MATCH_PER_RUN = 3
MATCH_MIN_COMMON = 100                                 # items both sides price before a score counts
MATCH_NEAR = 0.05                                      # lowest buyouts within 5% "agree"
MATCH_MIN_SCORE = 0.5
MATCH_MIN_MARGIN = 0.15
MAX_GAP = int(2.5 * 3600)                              # snapshots further apart than this are not compared for sales
KEEP_DAYS = 8
SOLD_DIR = "sold"                                      # data\blizzard\sold\YYYY-MM-DD.json.gz: every listing that vanished, with its price
SOLD_KEEP_DAYS = 35                                    # days the working folder holds; older days move to sold\old\ (never deleted) ...
SOLD_KEEP_FOREVER = True                               # ... the owner, 27-28 Nov 2026: "Keep all raw Blizzard data", "Hold data forever". False = deleted
SOLD_OLD_DIR = "old"
SOLD_PRICE_HOURS = 48                                  # Hoard is handed what each item / roll sold for over this long (sold_prices)
SOLD_PRICE_HOURS_3D = 72                               # ... and, over a FIXED 3 days, the best, second best, middle and count (the strategy switch)

# REAL BUYERS (7 Dec 2026; the owner, 14:28 UTC: "I think there's something pretty wrong with the logic that we're using to price things and value things
# and sell things"; he tapped "Build all three" at 17:03 UTC). The review of that day: every required level of random-suffix gear has one flat FLOOR
# price where dumped gear is listed and swept up (about 0.88g at required level 41-45, 1.00g at 46-50, 1.75g at 51-55, 2.75g at 56-57; 24-60% of a
# level's sales sit within 3% of it). Those sales are not players buying to wear, but they drag the 72 h lower middle down to the floor, and Hoard,
# which got only the middle, could not take the owner's own purchases out of the price either. So each ROLL row of the sold table also carries how many
# of its 72 h sales were floor sales, how many were buyers, and the buyers' prices (sold_rows); the block carries each level's floor (block_lua).
# Undo: REAL_BUYERS = False (rows and block byte for byte as before), or delete cloud/hoard/req_levels.csv (the same, quietly).
REAL_BUYERS = True
FLOOR_MIN_MARKS = 30                                   # a required level needs this many 72 h sales (every roll of that level) before it has a floor
FLOOR_BAND = 0.03                                      # the floor = the sold price with the most sales within +-3% of it (ties: the lower price) ...
FLOOR_MIN_SHARE = 0.20                                 # ... when at least this share of the level's sales are there; else that level has no floor
FLOOR_MIN_ITEMS = 10                                   # ... and those sales come from at least this many DIFFERENT items. One busy item is not a floor: on 7 Dec
                                                       # one item with no required level (10504, 111 sales at 1.95g) made a "floor" for level 0 and 16 of its 17
                                                       # real sales were thrown out; the true walls span 16-30 items each. 1 = any number of items (as first built)
FLOOR_ZONE = 1.25                                      # a sale at or under floor x this is a FLOOR sale; every other sale is a BUYER sale
BUYERS_MAX = 12                                        # buyer prices sent per roll: all of them up to this, else an even spread keeping the lowest and highest
REQ_LEVEL_FILE = THIS_DIR / "cloud" / "hoard" / "req_levels.csv"   # item id -> required level, made from Hoard's ItemFacts_Data.lua (--req-levels)

# THE WEEK TABLE (21 Dec 2026): a piece's week value is the MEDIAN of its real sales
# over the last 7 DAYS (3 or more sales), so the block carries B.week = { ["itemID"] or ["itemID:suffix"] = { median, sales } } (week_rows).
# Single pieces only: a key with any vanished listing of more than 1 in the window stacks and is left out. Only the main house gets it.
# Undo: WEEK_ON = False (the block byte for byte as before, and the cloud reads back 3-4 sold days again, not 8).
WEEK_ON = True
WEEK_DAYS = 7                                          # the window: sales gone within this many days before the snapshot
WEEK_MIN_SALES = 3                                     # a key needs this many single sales in the window before it has a row
WEEK_HOUSES = (114,)                                   # Normal Horde main only: every other house's block is exactly as before
# 24 Dec 2026: for a ROLL key whose middle pair holds a price ending in one of these coppers, the week row is the LOWER of
# the two middle prices, not their mean, so the ending is kept. False = the plain mean for every key, as before.
# 25 Dec 2026: 17 added to the list.
WEEK_KEEP_MARK = True
WEEK_LONE_MARKS = (77, 67, 57, 17)
# 28 Dec 2026: the median of an even count is the mean of its two middle prices, and a reader cannot get those back from a mean. So a
# ROLL key with an even count whose two middle prices differ carries them too: { median, sales, lower middle, upper middle }. The first
# two figures are exactly as before, for every reader. False = two figures a row, as before.
WEEK_PAIR = True


def sold_hours():
    """SOLD_PRICE_HOURS, or the dial in rates/dials.json ("pc": {"sold_hours"}, 24 to 96; Hoard SPEC 248) when there is a sound one. Never raises:
    a copy without dials.py (the public cloud collector) keeps 48."""
    try:
        import dials
        return int(dials.pc_value("sold_hours", SOLD_PRICE_HOURS))
    except Exception:  # noqa: BLE001
        return SOLD_PRICE_HOURS
SOLD_PRICE_SLACK = 1.02                                # a sale counts only when it was the cheapest listing of its key (x this): dearer ones that went are likely cancels
SNAP_DIR = "snapshots"                                 # data\blizzard\snapshots\YYYY-MM-DD\HHMMZ.json.gz: every hourly snapshot, whole, as Blizzard sent it
SNAP_MIN_FREE = 20 * 1024 ** 3                         # no snapshot kept while the drive has under 20 GB free (Hoard's figures go on regardless)
SNAP_MAX_BYTES = 30 * 1024 ** 3                        # over 30 GB of snapshots (about 2 years at ~40 MB a day): the oldest days go first
SNAP_KEEP_FOREVER = True                               # the owner: "Keep all raw Blizzard data" (27 Nov 2026), "Hold data forever" (28 Nov): no day is
                                                       # ever trimmed; SNAP_MIN_FREE still stops NEW snapshots. False = the 30 GB rule above
SALES_DAYS = 7
SALES_MIN_HOURS = 12
MARKET_SHARE = 0.15                                    # "usual price" = average of the cheapest 15% of units on sale
MAX_COPPER = 100000000000
MAX_AUCTIONS = 1000000
LONG_BANDS = (3, 4)                                    # LONG, VERY_LONG: 2 hours or more left
BANDS = {"SHORT": 1, "MEDIUM": 2, "LONG": 3, "VERY_LONG": 4}


# ---------------------------------------------------------------------------
# small helpers

def _int(v, lo=0, hi=MAX_COPPER):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f < lo or f > hi:
        return None
    return int(f)


def _read_json(path, default=None):
    try:
        p = Path(path)
        raw = p.read_bytes()
        if p.suffix == ".gz":
            raw = gzip.decompress(raw)
        doc = json.loads(raw.decode("utf-8"))
        return doc
    except (OSError, ValueError, EOFError):
        return default


def _write_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    if isinstance(data, str):
        data = data.encode("utf-8")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _write_json(path, doc):
    raw = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode("utf-8")
    _write_atomic(path, gzip.compress(raw, 6) if str(path).endswith(".gz") else raw)


def _http_time(text):
    try:
        dt = parsedate_to_datetime(str(text))
        return int(dt.timestamp())
    except (TypeError, ValueError, IndexError, OverflowError):
        return 0


def _why(exc):
    return " ".join(f"{type(exc).__name__}: {exc}".split())[:160]


# ---------------------------------------------------------------------------
# credentials and the sign-in token

def read_credentials(data_dir=None):
    """(client_id, client_secret) from tools\\data\\blizzard\\credentials.json, or None."""
    doc = _read_json(Path(data_dir or DATA_DIR) / CREDS_FILE, {})
    if not isinstance(doc, dict):
        return None
    cid, sec = str(doc.get("client_id") or "").strip(), str(doc.get("client_secret") or "").strip()
    if not cid or not sec or len(cid) > 200 or len(sec) > 200:
        return None
    return cid, sec


def save_credentials(client_id, client_secret, data_dir=None):
    _write_json(Path(data_dir or DATA_DIR) / CREDS_FILE, {"client_id": client_id.strip(), "client_secret": client_secret.strip()})


def http_request(url, headers=None, data=None, timeout=TIMEOUT):
    """(status, headers dict lower-cased, body bytes). 304 is returned, not raised; other HTTP errors raise."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310 - fixed https addresses
            body = resp.read(MAX_BYTES + 1)
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            status = resp.status
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return 304, {k.lower(): v for k, v in (exc.headers or {}).items()}, b""
        raise
    if len(body) > MAX_BYTES:
        raise ValueError("answer far bigger than expected")
    if hdrs.get("content-encoding", "").lower() == "gzip":
        body = gzip.decompress(body)
    return status, hdrs, body


def get_token(creds, now, http=None, data_dir=None):
    """A bearer token (cached in data\\blizzard\\token.json until 10 minutes before it runs out). Raises when Blizzard refuses the codes."""
    http = http or http_request
    path = Path(data_dir or DATA_DIR) / "token.json"
    cached = _read_json(path, {})
    who = hashlib.sha256(creds[0].encode("utf-8")).hexdigest()[:12]
    if isinstance(cached, dict) and cached.get("who") == who and _int(cached.get("until"), 0, 1e12) and cached["until"] > now + 600:
        return str(cached.get("token"))
    basic = base64.b64encode(f"{creds[0]}:{creds[1]}".encode("utf-8")).decode("ascii")
    status, _h, body = http(TOKEN_URL, {"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"},
                            b"grant_type=client_credentials")
    doc = json.loads(body.decode("utf-8"))
    token = doc.get("access_token")
    if status != 200 or not token:
        raise ValueError("Blizzard gave no sign-in token")
    life = _int(doc.get("expires_in"), 0, 1e7) or 3600
    try:
        _write_json(path, {"token": token, "until": int(now) + life, "who": who})
    except OSError:
        pass
    return str(token)


def api_url(path, region=REGION):
    q = urllib.parse.urlencode({"namespace": NAMESPACE.format(region=region), "locale": LOCALE})
    return API.format(region=region) + path + "?" + q


def check_credentials(client_id, client_secret, now, http=None, data_dir=None, region=REGION):
    """For the sign-in window: (True, how many auction houses Blizzard lists) or (False, a plain reason). Never raises."""
    try:
        token = get_token((client_id.strip(), client_secret.strip()), now, http=http, data_dir=data_dir)
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 401, 403):
            return False, "Blizzard did not accept those two codes. Copy them again from the Blizzard page (no spaces) and try once more."
        return False, f"Blizzard's sign-in answered with error {exc.code}. Try again in a few minutes."
    except Exception as exc:  # noqa: BLE001
        return False, f"Could not reach Blizzard ({_why(exc)}). Check the internet connection and try again."
    try:
        status, _h, body = (http or http_request)(api_url(INDEX_PATH.format(ruleset=RULESET), region), {"Authorization": "Bearer " + token})
        houses = list_houses(json.loads(body.decode("utf-8")))
        return True, len(houses)
    except Exception as exc:  # noqa: BLE001
        return False, f"The codes work, but Blizzard's auction list did not answer ({_why(exc)}). Your PC will keep trying by itself."


# ---------------------------------------------------------------------------
# reading Blizzard's answers

def list_houses(doc):
    """The index answer -> [{"id": int, "name": str}] (any shape that lists auction houses with an id)."""
    out, seen = [], set()
    items = doc.get("auctions") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        items = doc.get("auction_houses") if isinstance(doc, dict) else None
    for h in items if isinstance(items, list) else []:
        if not isinstance(h, dict):
            continue
        hid = _int(h.get("id"), 1, 1e9)
        if hid is None:
            href = str((h.get("key") or {}).get("href") or "") if isinstance(h.get("key"), dict) else ""
            tail = href.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
            hid = _int(tail, 1, 1e9) if tail.isdigit() else None
        if hid is None or hid in seen:
            continue
        seen.add(hid)
        name = h.get("name")
        if isinstance(name, dict):
            name = name.get("en_GB") or name.get("en_US") or next(iter(name.values()), "")
        out.append({"id": hid, "name": str(name or "")[:80]})
    return out


def faction_houses(houses, faction=FACTION):
    """The houses whose name says the faction; every house when no name does (Blizzard may not name them)."""
    named = [h for h in houses if faction in h["name"].lower()]
    return named if named else list(houses)


_BONUS_CACHE = {}


def read_bonus_map(path=None):
    """{bonus list id: suffix id} from Hoard's SuffixBonus_Data.lua (its `map` block only; the `unresolved` ones are never guessed).
    On WoW Forever the roll of random-suffix gear rides in a bonus list id (Blizzard's answer: "item":{"bonus_lists":[12718],"id":7443},
    no "rand"), and Hoard keys a roll by its suffix id, so the two are joined with Hoard's own table. Missing or unreadable file = {}."""
    p = Path(path or SUFFIX_BONUS_FILE)
    try:
        st = p.stat()
        hit = _BONUS_CACHE.get(str(p))
        if hit and hit[0] == (st.st_mtime, st.st_size):
            return dict(hit[1])
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out, inside = {}, False
    for line in text.splitlines():
        t = line.strip()
        if not inside:
            inside = t.startswith("map") and t.rstrip().endswith("{")
            continue
        if t.startswith("}"):
            break
        if t.startswith("[") and "]=" in t:
            k, _, v = t[1:].partition("]=")
            b, sfx = _int(k.strip(), 1, 1e9), _int(v.strip().rstrip(","), 1, 1e9)
            if b is not None and sfx is not None:
                out[b] = sfx
    _BONUS_CACHE[str(p)] = ((st.st_mtime, st.st_size), dict(out))
    return out


_REQ_CACHE = {}
REQ_MAX = 100                                          # no WoW Forever item asks for more than level 60: a bigger number is not a level


def req_levels_csv(item_facts_text):
    """The text of cloud/hoard/req_levels.csv from Hoard's ItemFacts_Data.lua: its `items` rows "id class subclass slot req" -> "id,req",
    one item a line, by id (req -1 = not known: left out). Raises ValueError when the text has no items block."""
    try:
        body = item_facts_text.split("items = [[", 1)[1].split("]]", 1)[0]
    except IndexError:
        raise ValueError("no items block") from None
    rows = {}
    for line in body.splitlines():
        f = line.split()
        if len(f) == 5 and all(x.lstrip("-").isdigit() for x in f) and 0 <= int(f[4]) <= REQ_MAX:
            rows[int(f[0])] = int(f[4])
    if not rows:
        raise ValueError("no items")
    head = "# Required level of every item that can roll a random suffix. Made from Hoard/ItemFacts_Data.lua by: python blizzard_prices.py --req-levels\n"
    return head + "item,req\n" + "".join(f"{i},{r}\n" for i, r in sorted(rows.items()))


def read_req_levels(path=None):
    """{item id: required level} from cloud/hoard/req_levels.csv (REQ_LEVEL_FILE). Missing or unreadable file, or any line that is not
    "id,level", = {} (sold_rows then writes the rows as before). Never raises."""
    p = Path(path or REQ_LEVEL_FILE)
    try:
        st = p.stat()
        hit = _REQ_CACHE.get(str(p))
        if hit and hit[0] == (st.st_mtime, st.st_size):
            return dict(hit[1])
        text = p.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return {}
    out = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#") or line == "item,req":
            continue
        f = line.split(",")
        iid = _int(f[0], 1, 1e7) if len(f) == 2 and f[0].isdigit() else None
        req = _int(f[1], 0, REQ_MAX) if len(f) == 2 and f[1].isdigit() else None
        if iid is None or req is None:
            return {}                                  # a broken table is no table: never half a feature
        out[iid] = req
    _REQ_CACHE[str(p)] = ((st.st_mtime, st.st_size), dict(out))
    return out


def _roll_of(item, bonus_map):
    """The roll Hoard knows this listing by: the classic "rand" when Blizzard sends one, else the suffix id of the first bonus list id
    Hoard's table names, else 0 (plain: a bonus Hoard cannot name is never guessed)."""
    rand = _int(item.get("rand", 0), -1e9, 1e9) or 0
    if rand:
        return rand
    bl = item.get("bonus_lists")
    if isinstance(bl, list) and bonus_map:
        for b in bl:
            sfx = bonus_map.get(_int(b, 1, 1e9))
            if sfx:
                return sfx
    return 0


def parse_auctions(doc, bonus_map=None):
    """A house's answer -> list of (auctionId, itemId, rand, unitBuyout or 0, quantity, band 1-4 or 0).
    rand = the roll's suffix id (see _roll_of); bonus_map defaults to Hoard's own file next to tools. Reads "auctions" and, when
    Blizzard sends any, "commodities" (stackables priced per unit)."""
    rows = []
    if bonus_map is None:
        bonus_map = read_bonus_map()
    lists = [doc.get(k) for k in ("auctions", "commodities")] if isinstance(doc, dict) else []
    for a in [x for lst in lists if isinstance(lst, list) for x in lst]:
        if len(rows) >= MAX_AUCTIONS:
            break
        if not isinstance(a, dict):
            continue
        item = a.get("item") if isinstance(a.get("item"), dict) else {}
        aid, iid = _int(a.get("id"), 1, 1e15), _int(item.get("id"), 1, 1e7)
        qty = _int(a.get("quantity", 1), 1, 1e6)
        if aid is None or iid is None or qty is None:
            continue
        rand = _roll_of(item, bonus_map)
        unit = _int(a.get("unit_price"), 0) or 0
        if not unit:
            buy = _int(a.get("buyout"), 0) or 0
            unit = int(round(buy / qty)) if buy else 0
        tl = a.get("time_left")
        band = BANDS.get(str(tl).upper(), 0) if not isinstance(tl, (int, float)) else (_int(tl, 1, 4) or 0)
        rows.append((aid, iid, rand, unit, qty, band))
    return rows


# ---------------------------------------------------------------------------
# the listing book (Hoard SPEC 407, the owner 18 Dec 2026: "rather than scanning the auction house in game ... downloads the freshest auction
# house data"): every listing of the snapshot, packed small, so Hoard can fill its price book from Blizzard's list at login / reload as if
# it had run a full scan (Hoard\Scanner.lua Scanner.FoldBook). Per item ("itemID") or roll ("itemID:suffix", the same roll naming as the
# rows above) one string: the listings with a buyout, cheapest first, "unitxqty" or "unitxqtyxn" (n listings of exactly that unit price and
# stack). unit = floor(buyout / quantity), as the game's own list gives it (Scanner.ProcessRow); a commodity's unit_price as Blizzard sends it.
# A bid-only listing (no buyout) is left out, as the full scan leaves it out of the prices.

BOOK_ON = True                 # off switch: False and the block is exactly as before (Hoard then folds nothing)
BOOK_MAX_ROWS = 600000         # a snapshot bigger than this many listings is not one (Blizzard's busiest list here: ~380,000)
BOOK_HOUSES = (114, 113)       # only the houses the owner plays (Normal Horde main, PvP Horde 2nd account): the cloud keeps 16 houses' blocks and
                               # a book is ~0.5 MB zipped each; other players' copies never fold one (Hoard SPEC 407)


def book_for(house, doc):
    """The book for this house's block, or None (BOOK_ON off, or a house the owner does not play)."""
    try:
        if not BOOK_ON or int(house) not in BOOK_HOUSES:
            return None
    except (TypeError, ValueError):
        return None
    return book_rows(doc)


def book_rows(doc, bonus_map=None):
    """{"itemID" | "itemID:suffix": "unitxqty[xn],..."} from Blizzard's answer (auctions + commodities). Never raises; {} for junk."""
    try:
        if bonus_map is None:
            bonus_map = read_bonus_map()
        groups = {}
        n = 0
        lists = [doc.get(k) for k in ("auctions", "commodities")] if isinstance(doc, dict) else []
        for a in [x for lst in lists if isinstance(lst, list) for x in lst]:
            n += 1
            if n > BOOK_MAX_ROWS:
                return {}
            if not isinstance(a, dict):
                continue
            item = a.get("item") if isinstance(a.get("item"), dict) else {}
            iid, qty = _int(item.get("id"), 1, 1e7), _int(a.get("quantity", 1), 1, 1e6)
            if iid is None or qty is None:
                continue
            unit = _int(a.get("unit_price"), 1) or 0
            if not unit:
                buy = _int(a.get("buyout"), 1) or 0
                unit = buy // qty if buy else 0
            if unit <= 0:
                continue
            k = _key(iid, _roll_of(item, bonus_map))
            g = groups.setdefault(k, {})
            g[(unit, qty)] = g.get((unit, qty), 0) + 1
        return {k: ",".join(f"{u}x{q}" + (f"x{c}" if c > 1 else "") for (u, q), c in sorted(g.items())) for k, g in groups.items()}
    except Exception:  # noqa: BLE001 - the book is a courtesy: never stops the figures
        return {}


def _key(iid, rand):
    return f"{iid}:{rand}" if rand else str(iid)


def summarize(rows):
    """Per item id ("123", every roll together) and per roll ("123:-19"): [lowest unit buyout, usual price, units listed]."""
    units = {}
    for _aid, iid, rand, unit, qty, _band in rows:
        keys = (str(iid),) if not rand else (str(iid), _key(iid, rand))
        for k in keys:
            u = units.setdefault(k, [0, []])
            u[0] += qty
            if unit > 0:
                u[1].append((unit, qty))
    out = {}
    for k, (qty, priced) in units.items():
        if not priced:
            out[k] = [0, 0, qty]
            continue
        priced.sort()
        want = max(1, int(sum(q for _u, q in priced) * MARKET_SHARE + 0.999))
        got, total = 0, 0
        for unit, q in priced:
            take = min(q, want - got)
            got += take
            total += take * unit
            if got >= want:
                break
        out[k] = [priced[0][0], int(round(total / got)), qty]
    return out


# Hoard SPEC 240 (the owner, 25 Nov 2026, "sure all" to the flood spotter): ONE SELLER'S PILE. Blizzard names no seller, but listing ids count up as listings are
# posted (about 100 a second across the region in the 24 Nov snapshot). Copies of one item at one price whose ids follow each other closely were posted together:
# one seller's pile. Same item + price gaps in the 24 Nov snapshot: 116 at the 10th percentile, 173 at the 25th, 15,915 at the median (other sellers).
PILE_MIN = 5                                           # copies posted together that make a pile (the owner's example: 11 helms at 20g)
PILE_GAP = 2000                                        # listing ids at most this far apart are "posted together" (about 20 seconds)


def piles(rows):
    """{itemId: [copies, unit price]}: the CHEAPEST price at which one seller posted PILE_MIN or more single copies together.
    Single copies only (quantity 1: gear is always one; nine stacks of cloth at one price is how everyone posts, not a dump). Every roll of an item together."""
    by = {}
    for aid, iid, _rand, unit, qty, _band in rows:
        if qty != 1 or unit <= 0:
            continue
        by.setdefault(iid, {}).setdefault(unit, []).append(aid)
    out = {}
    for iid, prices in by.items():
        for unit in sorted(prices):
            ids = sorted(prices[unit])
            if len(ids) < PILE_MIN:
                continue
            run = best = 1
            for i in range(1, len(ids)):
                run = run + 1 if ids[i] - ids[i - 1] <= PILE_GAP else 1
                best = max(best, run)
            if best >= PILE_MIN:
                out[iid] = [best, unit]
                break
    return out


def lowest_prices(rows):
    """{itemId: lowest unit buyout} for plain items (rand 0): what the house match compares with TSM's minBuyout."""
    low = {}
    for _aid, iid, rand, unit, _q, _b in rows:
        if rand or unit <= 0:
            continue
        if iid not in low or unit < low[iid]:
            low[iid] = unit
    return low


def match_score(low, tsm_min):
    """(share of common items whose lowest buyouts agree within MATCH_NEAR, common items)."""
    common = agree = 0
    for iid, mine in low.items():
        theirs = tsm_min.get(iid)
        if not theirs or theirs <= 0:
            continue
        common += 1
        if abs(mine / theirs - 1) <= MATCH_NEAR:
            agree += 1
    return (agree / common if common else 0.0), common


def pick_house(scores):
    """scores {houseId: (score, common)} -> houseId when one house clearly agrees with TSM's file for the owner's auction house, else None."""
    good = sorted(((s, hid) for hid, (s, c) in scores.items() if c >= MATCH_MIN_COMMON), reverse=True)
    if not good or good[0][0] < MATCH_MIN_SCORE:
        return None
    if len(good) > 1 and good[0][0] - good[1][0] < MATCH_MIN_MARGIN:
        return None
    return good[0][1]


def tsm_min_buyouts(path=None):
    """{itemId: minBuyout} from TSM's file for the owner's auction house (already downloaded by crowd_prices.py), or {}."""
    try:
        import crowd_prices
        text = Path(path or TSM_REALM_CSV).read_text(encoding="utf-8")
        rows, _upd = crowd_prices.parse_realm_csv(text)
        return {iid: r[1] for iid, r in rows.items() if r[1] > 0}
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------------------
# sales from one snapshot to the next

def vanished_listings(prev, cur_rows, gap):
    """prev = {auctionId: [itemKey, qty, unit, band, firstSeen]} from the last snapshot (firstSeen 0 = was there before we looked; the
    23 Nov format has no firstSeen); cur_rows = this one's parse_auctions rows; gap = seconds between.
    Returns [[auctionId, itemKey, qty, unit, firstSeen, low], ...]: listings that had 2 hours or more left and are gone, minus reposts (same
    item key and quantity newly listed at the same or a lower unit price). low = the cheapest unit buyout of that item key in prev: a dear
    listing that went while a cheaper one stayed is more likely a cancel than a buyer (the tip grader only counts the cheapest, like Hoard).
    [] when the gap is too long to tell expiry from a sale."""
    if not prev or gap <= 0 or gap > MAX_GAP:
        return []
    now_ids = set()
    new_by_key = {}
    for aid, iid, rand, unit, qty, _band in cur_rows:
        now_ids.add(aid)
        if str(aid) not in prev:
            new_by_key.setdefault(_key(iid, rand), []).append([qty, unit, False])
    low = {}
    for rec in prev.values():
        if isinstance(rec, list) and len(rec) >= 4 and rec[2] and (rec[0] not in low or rec[2] < low[rec[0]]):
            low[rec[0]] = rec[2]
    out = []
    for aid, rec in prev.items():
        if not isinstance(rec, list) or len(rec) < 4:
            continue
        key, qty, unit, band = rec[0], rec[1], rec[2], rec[3]
        first = rec[4] if len(rec) > 4 else 0
        if band not in LONG_BANDS or int(aid) in now_ids:
            continue
        repost = None
        for cand in new_by_key.get(key, ()):
            if not cand[2] and cand[0] == qty and (not unit or (cand[1] and cand[1] <= unit)):
                repost = cand
                break
        if repost is not None:
            repost[2] = True
            continue
        out.append([int(aid), key, qty, unit, first, low.get(key, 0)])
    return out


def vanished_sales(prev, cur_rows, gap):
    """{itemKey: units bought (about)} from vanished_listings; a roll's units count for the roll and for the item. {} when the gap is too long."""
    sold = {}
    for _aid, key, qty, _unit, _first, _low in vanished_listings(prev, cur_rows, gap):
        sold[key] = sold.get(key, 0) + qty
        base = key.split(":")[0]
        if base != key:
            sold[base] = sold.get(base, 0) + qty
    return sold


def snapshot_index(rows, prev=None, snap=0):
    """{auctionId: [itemKey, qty, unit, band, firstSeen]}. firstSeen = the snapshot a listing was first seen in, carried over from prev;
    0 when it was already there in the first snapshot we looked at (or prev is in the old 4-field format)."""
    out = {}
    for aid, iid, rand, unit, qty, band in rows:
        old = prev.get(str(aid)) if prev else None
        if not prev:
            first = 0
        elif isinstance(old, list):
            first = old[4] if len(old) > 4 else 0
        else:
            first = int(snap)                          # new since prev (0 when the gap was too long to say when it came)
        out[str(aid)] = [_key(iid, rand), qty, unit, band, first]
    return out


def log_sold(data_dir, prev_snap, new_snap, listings, keep_days=SOLD_KEEP_DAYS):
    """Adds the hour watched ([prev_snap, new_snap] under "w") and each vanished listing ([aid, key, qty, unit, firstSeen, goneBy, low] under "s")
    to data\\blizzard\\sold\\<day of new_snap>.json.gz, and moves day files older than keep_days into sold\\old\\ (SOLD_KEEP_FOREVER). For the sniper tip grader and the backtest
    (hoard-tools backtest/tipgrade.py): the price each listing went at, which sales.json does not keep."""
    import time as _t
    folder = Path(data_dir) / SOLD_DIR
    day = _t.strftime("%Y-%m-%d", _t.gmtime(new_snap))
    path = folder / f"{day}.json.gz"
    doc = _read_json(path, {})
    doc = doc if isinstance(doc, dict) else {}
    w = doc.get("w") if isinstance(doc.get("w"), list) else []
    s = doc.get("s") if isinstance(doc.get("s"), list) else []
    win = [int(prev_snap), int(new_snap)]
    if win not in w:
        w.append(win)
        s.extend([aid, key, qty, unit, first, int(new_snap), low] for aid, key, qty, unit, first, low in listings)
    _write_json(path, {"w": w, "s": s})
    cutoff = _t.strftime("%Y-%m-%d", _t.gmtime(new_snap - keep_days * 86400))
    for p in folder.glob("*.json.gz"):
        if p.name[:10] < cutoff:
            try:
                if SOLD_KEEP_FOREVER:
                    _keep_old_day(p, folder / SOLD_OLD_DIR)
                else:
                    p.unlink()
            except OSError:
                pass


def _keep_old_day(p, old_dir):
    """Moves a sold-log day out of the working folder into old_dir (nothing is ever deleted). A day already there is never overwritten: an
    identical copy just leaves the working folder, a different one is kept beside it as <day>.1.json.gz, .2, ..."""
    old_dir.mkdir(parents=True, exist_ok=True)
    dest = old_dir / p.name
    n = 0
    while dest.exists():
        if dest.read_bytes() == p.read_bytes():
            p.unlink()
            return
        n += 1
        dest = old_dir / f"{p.name[:10]}.{n}.json.gz"
    os.replace(p, dest)


def sold_prices(data_dir, now, hours=SOLD_PRICE_HOURS):
    """{itemKey: [price, sales, best72, n72, mid72, next72]} from the sold log (data\\blizzard\\sold): what each item ("2589") and roll ("15192:14307") really went for in the last
    `hours`. Only a listing that was the cheapest of its key when it went counts (like the tip grader: a dearer one that vanished while a cheaper one
    stayed is more likely a cancel); price = the lower middle of those (two sales: the lower one), per unit. the owner, 26 Nov 2026: "Why did none of them pop
    up on my sniper?": the evening's five buys were found from these prices, which until now stayed on the PC. Broken rows are skipped; never raises.
    Entries 3-6 (1 Dec 2026, the strategy switch) are over a FIXED SOLD_PRICE_HOURS_3D (72 h), same filters: the highest price, the count, the lower
    middle, and the second highest (equal to the highest when two sales share the top price; 0 with one sale, so one lucky top sale can be skipped).
    A key that sold only in the 72 h window gets [0, 0, ...]: Hoard (Crowd.lua C.BlizzardSold) rejects a row whose price is not a good copper or
    whose sales are under 1, so entries 1-2 mean exactly what they did. A key that sold only in a `hours` window wider than 72 h gets 0, 0, 0, 0 there.
    The log is read once, over whichever window is longer. With REAL_BUYERS, refresh calls sold_rows instead (the same rows, rolls longer)."""
    try:
        return _six_rows(*_sold_marks(data_dir, now, hours))
    except (OSError, ValueError, TypeError):
        return {}


def _sold_marks(data_dir, now, hours):
    """({key: [unit, ...] over `hours`}, {key: [unit, ...] over SOLD_PRICE_HOURS_3D}): the sales sold_prices counts (see there). May raise."""
    import time as _t
    folder = Path(data_dir) / SOLD_DIR
    since = int(now) - int(hours * 3600)
    since3 = int(now) - int(SOLD_PRICE_HOURS_3D * 3600)
    first = min(since, since3)
    days = {_t.strftime("%Y-%m-%d", _t.gmtime(t)) for t in range(first, int(now) + 86400, 86400)}
    units, units3 = {}, {}
    for day in sorted(days):
        doc = _read_json(folder / f"{day}.json.gz", {})
        rows = doc.get("s") if isinstance(doc, dict) else None
        if not isinstance(rows, list):
            continue
        for r in rows:
            if not isinstance(r, list) or len(r) < 6 or not isinstance(r[1], str):
                continue
            unit, gone = _int(r[3], 1), _int(r[5], 0, 1e12)
            low = _int(r[6], 0) if len(r) > 6 else 0
            if unit is None or gone is None or gone < first or gone > now + 3600:
                continue
            if low and unit > low * SOLD_PRICE_SLACK:
                continue
            if gone >= since:
                units.setdefault(r[1], []).append(unit)
            if gone >= since3:
                units3.setdefault(r[1], []).append(unit)
    return units, units3


def week_for(house, data_dir, now):
    """The week table for this house's block, or None (WEEK_ON off, or not a WEEK_HOUSES house)."""
    try:
        if not WEEK_ON or int(house) not in WEEK_HOUSES:
            return None
    except (TypeError, ValueError):
        return None
    return week_rows(data_dir, now)


def _week_mid(key, xs):
    """week_rows' median of one key's prices (see there)."""
    xs = sorted(xs)
    n = len(xs)
    if n % 2:
        return xs[n // 2]
    if WEEK_KEEP_MARK and ":" in key and (xs[n // 2 - 1] % 100 in WEEK_LONE_MARKS or xs[n // 2] % 100 in WEEK_LONE_MARKS):
        return xs[n // 2 - 1]      # (never the mean of a marked price: the mark would be lost and the lift stay in)
    return (xs[n // 2 - 1] + xs[n // 2]) // 2


def _week_pair(key, xs):
    """[lower middle, upper middle] of one ROLL key's prices when their count is even and the two differ, else [] (WEEK_PAIR)."""
    xs = sorted(xs)
    n = len(xs)
    if WEEK_PAIR and n and n % 2 == 0 and ":" in key and xs[n // 2 - 1] != xs[n // 2]:
        return [xs[n // 2 - 1], xs[n // 2]]
    return []


def week_rows(data_dir, now, days=WEEK_DAYS):
    """{key: [median copper, sales]} over the last `days` days of the sold log (THE WEEK TABLE), for keys with WEEK_MIN_SALES or more
    (a roll key with an even count and two different middle prices: [median, sales, lower middle, upper middle], WEEK_PAIR).
    A sale counts as _sold_marks counts one (the same row checks, gone within the window and at most an hour after now, the cheapest of
    its key when it went x SOLD_PRICE_SLACK) and only when its quantity is 1: a key with ANY valid row of quantity over 1 in the window
    (cheapest or not: a stack that went, sold or cancelled, says the item stacks) is left out altogether. The sold log does not say
    whether a listing was a commodity; commodities stack, so the quantity rule is what keeps them out. median = the true median of the
    prices (an even count: the mean of the two middle ones, rounded down to a whole copper; for a roll key whose two middle prices
    hold one ending in a WEEK_LONE_MARKS copper, the lower of the two: WEEK_KEEP_MARK). Never raises; {} on trouble."""
    import time as _t
    try:
        now = int(now)
        folder = Path(data_dir) / SOLD_DIR
        since = now - int(days * 86400)
        names = {_t.strftime("%Y-%m-%d", _t.gmtime(t)) for t in range(since, now + 86400, 86400)}
        units, stacks = {}, set()
        for day in sorted(names):
            doc = _read_json(folder / f"{day}.json.gz", {})
            rows = doc.get("s") if isinstance(doc, dict) else None
            if not isinstance(rows, list):
                continue
            for r in rows:
                if not isinstance(r, list) or len(r) < 6 or not isinstance(r[1], str):
                    continue
                unit, gone, qty = _int(r[3], 1), _int(r[5], 0, 1e12), _int(r[2], 1, 1e6)
                low = _int(r[6], 0) if len(r) > 6 else 0
                if unit is None or gone is None or qty is None or gone < since or gone > now + 3600:
                    continue
                if qty > 1:
                    stacks.add(r[1])
                    continue
                if low and unit > low * SOLD_PRICE_SLACK:
                    continue
                units.setdefault(r[1], []).append(unit)
        out = {}
        for key, xs in units.items():
            if key in stacks or len(xs) < WEEK_MIN_SALES:
                continue
            out[key] = [_week_mid(key, xs), len(xs)] + _week_pair(key, xs)
        return out
    except Exception:  # noqa: BLE001 - the week table is a courtesy: never stops the figures
        return {}


# THE PROVEN-BUYERS TABLE (26 Dec 2026, Hoard SPEC 447). For the main house the block carries
# B.proven = { ks = { 6, 8 }, rows = { ["itemID:suffix"] = { 6th highest, 8th highest or 0 } } }: for every roll with 6 or more single
# sales in the week, the K-th HIGHEST sale price of the last 7 days (the price at least K buyers paid), and ONE figure for the whole
# market, the dear-price index: each sale of the last 48 h against the middle of the same piece's sales in the 5 days before it.
# Under 1 = dear pieces are selling under their own recent price. Undo: PROVEN_ON = False (the block byte for byte as before).
PROVEN_ON = True
PROVEN_KS = (6, 8)                                     # which K-th highest sales a row carries
PROVEN_INDEX_HOURS = 48                                # the index looks at sales gone within this long ...
PROVEN_INDEX_BACK_DAYS = 5                             # ... each against the middle of the same roll's sales in this many days before it ...
PROVEN_INDEX_MIN_PRIOR = 3                             # ... when there are this many of them ...
PROVEN_INDEX_MIN_MID = 50000                           # ... and that middle is 5g or more (a dear piece)
PROVEN_INDEX_MIN_SALES = 30                            # fewer ratios than this: no index


def proven_for(house, data_dir, now):
    """The proven-buyers table for this house's block, or None (PROVEN_ON off, or not a WEEK_HOUSES house)."""
    try:
        if not PROVEN_ON or int(house) not in WEEK_HOUSES:
            return None
    except (TypeError, ValueError):
        return None
    return proven_rows(data_dir, now)


def _true_median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def proven_rows(data_dir, now, days=WEEK_DAYS):
    """{"rows": {roll key: [k-th highest copper for each k of PROVEN_KS, 0 when the roll has fewer sales]}, "index": float or None, "indexN": int}
    over the last `days` days of the sold log (THE PROVEN-BUYERS TABLE). A sale counts exactly as week_rows counts one (the same row checks,
    gone within the window and at most an hour after now, quantity 1, the cheapest of its key when it went x SOLD_PRICE_SLACK; a key with any
    valid row of quantity over 1 in the window is left out). ROLL keys only ("itemID:suffix"), with PROVEN_KS[0] or more sales.
    index: for every counted sale gone within PROVEN_INDEX_HOURS, its price over the true median of the same roll's counted sales gone BEFORE
    it and no more than PROVEN_INDEX_BACK_DAYS days before it (PROVEN_INDEX_MIN_PRIOR or more of them, that median PROVEN_INDEX_MIN_MID or
    more); the true median of those ratios, 4 decimals, when there are PROVEN_INDEX_MIN_SALES or more (else None). indexN = how many ratios.
    Never raises; {"rows": {}, "index": None, "indexN": 0} on trouble."""
    import time as _t
    empty = {"rows": {}, "index": None, "indexN": 0}
    try:
        now = int(now)
        folder = Path(data_dir) / SOLD_DIR
        since = now - int(days * 86400)
        names = {_t.strftime("%Y-%m-%d", _t.gmtime(t)) for t in range(since, now + 86400, 86400)}
        sales, stacks = {}, set()
        for day in sorted(names):
            doc = _read_json(folder / f"{day}.json.gz", {})
            rows = doc.get("s") if isinstance(doc, dict) else None
            if not isinstance(rows, list):
                continue
            for r in rows:
                if not isinstance(r, list) or len(r) < 6 or not isinstance(r[1], str):
                    continue
                unit, gone, qty = _int(r[3], 1), _int(r[5], 0, 1e12), _int(r[2], 1, 1e6)
                low = _int(r[6], 0) if len(r) > 6 else 0
                if unit is None or gone is None or qty is None or gone < since or gone > now + 3600:
                    continue
                if qty > 1:
                    stacks.add(r[1])
                    continue
                if low and unit > low * SOLD_PRICE_SLACK:
                    continue
                if _roll_item(r[1]) is None:
                    continue
                sales.setdefault(r[1], []).append((gone, unit))
        out, ratios = {}, []
        k_min = min(PROVEN_KS)
        recent = now - int(PROVEN_INDEX_HOURS * 3600)
        back = int(PROVEN_INDEX_BACK_DAYS * 86400)
        for key, xs in sales.items():
            if key in stacks:
                continue
            if len(xs) >= k_min:
                high = sorted((u for _g, u in xs), reverse=True)
                out[key] = [high[k - 1] if len(high) >= k else 0 for k in PROVEN_KS]
            if len(xs) > PROVEN_INDEX_MIN_PRIOR:
                xs.sort()
                for gone, unit in xs:
                    if gone < recent:
                        continue
                    prior = [u for g, u in xs if g < gone and g >= gone - back]
                    if len(prior) >= PROVEN_INDEX_MIN_PRIOR:
                        mid = _true_median(prior)
                        if mid >= PROVEN_INDEX_MIN_MID:
                            ratios.append(unit / mid)
        index = round(_true_median(ratios), 4) if len(ratios) >= PROVEN_INDEX_MIN_SALES else None
        return {"rows": out, "index": index, "indexN": len(ratios)}
    except Exception:  # noqa: BLE001 - the table is a courtesy: never stops the figures
        return empty


def _six_rows(units, units3):
    out = {}
    for key in set(units) | set(units3):
        xs, ys = sorted(units.get(key, ())), sorted(units3.get(key, ()))
        row = [xs[(len(xs) + 1) // 2 - 1], len(xs)] if xs else [0, 0]
        row += [ys[-1], len(ys), ys[(len(ys) + 1) // 2 - 1], ys[-2] if len(ys) > 1 else 0] if ys else [0, 0, 0, 0]
        out[key] = row
    return out


# THE ODD-SALES TABLE (28 Dec 2026, Hoard SPEC 470). For the main house the block carries
# B.odd = { v = 1, steps = { 4, 5, 6, 8 }, ks = { 6, 8 }, count = { [step] = N }, rows = { [step] = { ["itemID:suffix"] = { mid72, n72, midWeek, nWeek, k6, k8 [, lower, upper] } } },
# few = { ["itemID:suffix"] = 1 } }. rows, for each step: rolls whose week holds sales over that many times their own four-week middle, and their
# figures without those (lower, upper = the week's two middle prices, as WEEK_PAIR says). few: rolls with a short history. No other table changes.
# Undo: ODD_ON = False (the block byte for byte as before, and the cloud reads back 8 sold days again, not 29).
ODD_ON = True
ODD_DAYS = 28                                          # how far back a roll's own usual price looks
ODD_STEPS = (4, 5, 6, 8)                               # one set of rows per step; the reader picks its own
ODD_MIN_OLDER = 3                                      # older sales needed
ODD_MIN_DAYS = 14                                      # fewer sold-log days on disk than this: no table at all


def odd_for(house, data_dir, now, floors=None, req_of=None):
    """The odd-sales table for this house's block, or None (ODD_ON off, or not a WEEK_HOUSES house)."""
    try:
        if not ODD_ON or int(house) not in WEEK_HOUSES:
            return None
    except (TypeError, ValueError):
        return None
    return odd_rows(data_dir, now, floors, req_of)


def _lower_mid(xs):
    xs = sorted(xs)
    return xs[(len(xs) + 1) // 2 - 1]


def odd_rows(data_dir, now, floors=None, req_of=None):
    """{"rows": {step: {roll key: [mid72, n72, midWeek, nWeek, k-th highest of the week per PROVEN_KS]}}, "few": {roll key, ...}} (THE ODD-SALES
    TABLE; every one of ODD_STEPS has its own rows, holding the rolls with a sale this week over step x usual), or None with under ODD_MIN_DAYS sold-log days on disk or on trouble. ROLL keys only; a sale counts exactly as week_rows counts one, and a key with
    any valid row of quantity over 1 in the week is left out. usual = the lower middle of the counted sales gone within ODD_DAYS but not within
    SOLD_PRICE_HOURS_3D. Without the odd ones: mid72 / n72 = the lower middle and count of the 72 h buyer sales (buyer_split's rule, floors =
    level_floors' answer; all of them when none is a buyer sale), midWeek / nWeek = week_rows' median and count, then the k-th highest (0 = fewer
    sales than that). A window with nothing left says usual, 0. An even week whose two middle prices differ ends with those two (WEEK_PAIR).
    Never raises."""
    import time as _t
    try:
        now = int(now)
        folder = Path(data_dir) / SOLD_DIR
        since, week, recent = now - ODD_DAYS * 86400, now - WEEK_DAYS * 86400, now - int(SOLD_PRICE_HOURS_3D * 3600)
        names = {_t.strftime("%Y-%m-%d", _t.gmtime(t)) for t in range(since, now + 86400, 86400)}
        sales, stacks, rolls, held = {}, set(), {}, 0
        for day in sorted(names):
            doc = _read_json(folder / f"{day}.json.gz", {})
            rows = doc.get("s") if isinstance(doc, dict) else None
            if not isinstance(rows, list):
                continue
            held += 1
            for r in rows:
                if not isinstance(r, list) or len(r) < 6 or not isinstance(r[1], str):
                    continue
                is_roll = rolls.get(r[1])                # (a million rows, some 60,000 keys: each key is looked at once)
                if is_roll is None:
                    is_roll = rolls[r[1]] = _roll_item(r[1]) is not None
                if not is_roll:
                    continue
                unit, gone, qty = _int(r[3], 1), _int(r[5], 0, 1e12), _int(r[2], 1, 1e6)
                low = _int(r[6], 0) if len(r) > 6 else 0
                if unit is None or gone is None or qty is None or gone < since or gone > now + 3600:
                    continue
                if qty > 1:
                    if gone >= week:
                        stacks.add(r[1])
                    continue
                if low and unit > low * SOLD_PRICE_SLACK:
                    continue
                sales.setdefault(r[1], []).append((gone, unit))
        if held < ODD_MIN_DAYS:
            return None
        out, few = {step: {} for step in ODD_STEPS}, set()
        for key, xs in sales.items():
            wk = [(g, u) for g, u in xs if g >= week]
            if not wk or key in stacks:
                continue
            older = [u for g, u in xs if g < recent]
            if len(older) < ODD_MIN_OLDER:
                few.add(key)
                continue
            usual = _lower_mid(older)
            top = max(u for _g, u in wk)
            floor = (floors or {}).get((req_of or {}).get(_roll_item(key)))
            for step in ODD_STEPS:
                line = usual * step
                if top <= line:
                    continue
                left = [u for _g, u in wk if u <= line]
                left3 = [u for g, u in wk if g >= recent and u <= line]
                buyers = [u for u in left3 if u > floor * FLOOR_ZONE] if floor else left3
                pay = buyers or left3
                high = sorted(left, reverse=True)
                row = [_lower_mid(pay) if pay else usual, len(pay), _week_mid(key, left) if left else usual, len(left)]
                out[step][key] = row + [high[k - 1] if len(high) >= k else 0 for k in PROVEN_KS] + _week_pair(key, left)
        return {"rows": out, "few": few}
    except Exception:  # noqa: BLE001 - the table is a courtesy: never stops the figures
        return None


def _roll_item(key):
    """The item id of a ROLL key ("15192:14307" -> 15192); None for a plain item key or anything else."""
    parts = key.split(":") if isinstance(key, str) else ()
    return _int(parts[0], 1, 1e7) if len(parts) == 2 and parts[0].isdigit() else None


def level_floors(marks_by_key, req_of):
    """{required level: floor copper} (REAL_BUYERS). marks_by_key = {key: [unit, ...]}, the 72 h sales sold_prices counts; req_of = {item id: level}.
    Per required level, the sales of every ROLL of an item of that level are pooled; with at least FLOOR_MIN_MARKS of them, the floor is the sold
    price with the most sales within +-FLOOR_BAND of it (ties: the lower price), kept only when that is at least FLOOR_MIN_SHARE of the level's sales
    and the sales in that band come from at least FLOOR_MIN_ITEMS different items (one busy item is not a floor)."""
    import bisect
    pools = {}
    for key, marks in (marks_by_key or {}).items():
        item = _roll_item(key)
        req = req_of.get(item)
        if req is not None:
            pools.setdefault(req, []).extend((int(u), item) for u in marks if u and u > 0)
    out = {}
    for req, pairs in pools.items():
        if len(pairs) < FLOOR_MIN_MARKS:
            continue
        pairs.sort()
        xs = [u for u, _item in pairs]
        best_u, best_n = 0, 0
        for u in sorted(set(xs)):
            n = bisect.bisect_right(xs, u * (1 + FLOOR_BAND)) - bisect.bisect_left(xs, u * (1 - FLOOR_BAND))
            if n > best_n:
                best_u, best_n = u, n
        if best_n < FLOOR_MIN_SHARE * len(xs) - 1e-9:
            continue
        lo, hi = bisect.bisect_left(xs, best_u * (1 - FLOOR_BAND)), bisect.bisect_right(xs, best_u * (1 + FLOOR_BAND))
        if len({item for _u, item in pairs[lo:hi]}) >= FLOOR_MIN_ITEMS:
            out[req] = best_u
    return out


def buyer_split(marks, floor):
    """[nFloor, nBuyers, b1, ..., bk] for one roll's 72 h sales (REAL_BUYERS): a sale at or under floor x FLOOR_ZONE is a floor sale, every other
    sale (all of them when floor is None or 0) a buyer sale. b = the buyer prices ascending; over BUYERS_MAX of them, BUYERS_MAX evenly spread
    ones, the lowest and the highest kept (index round(i * (n - 1) / (BUYERS_MAX - 1)), halves up)."""
    zone = floor * FLOOR_ZONE if floor else None
    buyers = sorted(int(u) for u in marks if zone is None or u > zone)
    n = len(buyers)
    if n > BUYERS_MAX:
        m = BUYERS_MAX - 1
        buyers = [buyers[(2 * i * (n - 1) + m) // (2 * m)] for i in range(BUYERS_MAX)]
    return [len(marks) - n, n] + buyers


def sold_rows(data_dir, now, hours=SOLD_PRICE_HOURS, req_of=None):
    """(rows, floors) for the block (refresh). rows = sold_prices' rows, but with REAL_BUYERS each ROLL key that sold in the 72 h window gets
    buyer_split's numbers after its 6: { price48, n48, best72, n72, mid72, next72, nFloor72, nBuyers72, b1..bk } (entries 1-6 unchanged; old
    Hoard versions read only those). floors = level_floors of the same 72 h sales. req_of = {item id: required level}, default read_req_levels().
    REAL_BUYERS off, or no required-level table: (sold_prices' rows exactly, None). Never raises."""
    if not REAL_BUYERS:
        return sold_prices(data_dir, now, hours), None
    req_of = read_req_levels() if req_of is None else req_of
    if not req_of:
        return sold_prices(data_dir, now, hours), None
    try:
        units, units3 = _sold_marks(data_dir, now, hours)
        rows = _six_rows(units, units3)
        floors = level_floors(units3, req_of)
        for key, ys in units3.items():
            iid = _roll_item(key)
            if iid is not None and ys:
                rows[key] = rows[key] + buyer_split(ys, floors.get(req_of.get(iid)))
    except (OSError, ValueError, TypeError):
        return {}, None
    return rows, floors


def _free_bytes(path):
    """Free bytes on the drive that holds path (None when unknown)."""
    import shutil
    try:
        return shutil.disk_usage(str(path)).free
    except OSError:
        return None


def _mb(n):
    return f"{n / 1024 / 1024:.1f} MB"


def keep_snapshot(data_dir, snap, body):
    """Keeps one hourly snapshot whole (Blizzard's own answer, gzip) as data\\blizzard\\snapshots\\<day>\\<HHMM>Z.json.gz, for the backtest,
    the tip grader and any later look at price history (the owner, 24 Nov 2026: "Do you have all the price history from today? Like each hourly?").
    Not while the drive has under SNAP_MIN_FREE free. Every day is kept for good (SNAP_KEEP_FOREVER, the owner 27-28 Nov 2026); with it switched off,
    over SNAP_MAX_BYTES the oldest days go first (never today's). Returns a short note."""
    import shutil
    import time as _t
    root = Path(data_dir) / SNAP_DIR
    free = _free_bytes(Path(data_dir))
    if free is not None and free < SNAP_MIN_FREE:
        return f"snapshot not kept: the drive has under {SNAP_MIN_FREE // 1024 ** 3} GB free"
    day = _t.strftime("%Y-%m-%d", _t.gmtime(snap))
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (_t.strftime("%H%M", _t.gmtime(snap)) + "Z.json.gz")
    tmp = path.with_suffix(".part")
    tmp.write_bytes(gzip.compress(bytes(body), 6))
    os.replace(tmp, path)
    days = sorted(p for p in root.iterdir() if p.is_dir() and len(p.name) == 10)
    sizes = {p: sum(f.stat().st_size for f in p.glob("*.json.gz")) for p in days}
    total = sum(sizes.values())
    for p in days:
        if SNAP_KEEP_FOREVER or total <= SNAP_MAX_BYTES or p.name >= day:
            break
        shutil.rmtree(p, ignore_errors=True)
        total -= sizes[p]
    n = sum(1 for p in root.iterdir() if p.is_dir() for _f in p.glob("*.json.gz"))
    return f"snapshot kept ({_mb(path.stat().st_size)}; {n} kept, {_mb(total)})"


def add_sales(days, when, hours, sold):
    """days = {"YYYY-MM-DD": {"h": hours watched, "s": {key: units}}}; keeps KEEP_DAYS days."""
    import time as _t
    day = _t.strftime("%Y-%m-%d", _t.gmtime(when))
    d = days.setdefault(day, {"h": 0.0, "s": {}})
    d["h"] = round(float(d.get("h", 0)) + hours, 3)
    s = d.setdefault("s", {})
    for k, n in sold.items():
        s[k] = s.get(k, 0) + n
    for old in sorted(days)[:-KEEP_DAYS]:
        days.pop(old, None)
    return days


def per_day(days, when):
    """({key: units a day}, hours watched) over the last SALES_DAYS days; {} until SALES_MIN_HOURS hours have been watched."""
    import time as _t
    recent = [_t.strftime("%Y-%m-%d", _t.gmtime(when - i * 86400)) for i in range(SALES_DAYS)]
    hours, total = 0.0, {}
    for day in recent:
        d = days.get(day)
        if not isinstance(d, dict):
            continue
        hours += float(d.get("h", 0))
        for k, n in (d.get("s") or {}).items():
            total[k] = total.get(k, 0) + n
    if hours < SALES_MIN_HOURS:
        return {}, hours
    return {k: n * 24.0 / hours for k, n in total.items()}, hours


# ---------------------------------------------------------------------------
# the Lua text for Hoard

def _num(f):
    s = f"{f:.2f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


BLOCK_CHUNK = 4000          # rows per little Lua function (see block_lua)


def block_lua(house, name, updated, summary, rates, hours, piles=None, sold=None, sold_window=SOLD_PRICE_HOURS, sold3_window=SOLD_PRICE_HOURS_3D,
              floors=None, book=None, week=None, proven=None, odd=None):
    """The text crowd_prices.py appends to Hoard\\CrowdPrices.lua (numbers and fixed words only):
    Hoard.CrowdPrices.blizzard = { house, name, updated, hours, count, items = { [itemID] = { lowest, usual, listed, perDay } },
                                   rolls = { ["itemID:suffix"] = { lowest, usual, listed, perDay } },
                                   piles = { [itemID] = { copies, unit price } },
                                   soldHours, sold3Hours, sold = { ["itemID"] or ["itemID:suffix"] = { price, sales, best72, n72, mid72, next72 } },
                                   floors = { [required level] = floor copper }, floorZone }
    (copper; perDay -1 = not known yet; piles: Hoard SPEC 240, only when given; sold: what it really went for, sold_prices, only when given;
    a 2-entry sold row is written as 2 entries, and sold3Hours only when some row carries the 72 h figures; REAL_BUYERS (7 Dec 2026, sold_rows):
    a roll's row may go on with { ..., nFloor72, nBuyers72, b1..bk }, 8 to 8 + BUYERS_MAX entries, and floors / floorZone are written only
    when floors is given, even empty: floors=None leaves the text exactly as before; book (Hoard SPEC 407, book_rows): every listing of the
    snapshot, packed, as B.book = { v = 1, snap = <updated>, count = <keys>, rows = { ["itemID"] or ["itemID:suffix"] = "unitxqty[xn],..." } };
    book=None or empty leaves the text exactly as before; week (THE WEEK TABLE, week_rows): B.week = { v = 1, days = WEEK_DAYS,
    min = WEEK_MIN_SALES, count = <keys>, rows = { ["itemID"] or ["itemID:suffix"] = { median, sales [, lower middle, upper middle] } } }; week=None, empty or WEEK_ON
    off leaves the text exactly as before; proven (THE PROVEN-BUYERS TABLE, proven_rows): B.proven = { v = 1, days = WEEK_DAYS,
    ks = { PROVEN_KS }, indexHours, index (only when known), indexN, count = <keys>, rows = { ["itemID:suffix"] = { one price per k } } };
    proven=None, no good row or PROVEN_ON off leaves the text exactly as before; odd (THE ODD-SALES TABLE, odd_rows): B.odd = { v = 1, steps, ks,
    count = { [step] = <keys> }, rows = { [step] = { ["itemID:suffix"] = { six whole numbers, or eight } } }, few = { ["itemID:suffix"] = 1 } }; odd=None or ODD_ON off: as before)
    24 Nov 2026: the rows are NOT inside an "if ... then ... end" (Lua 5.1 cannot jump over a block that big: "control structure too long", and
    then the game reads NONE of CrowdPrices.lua, TSM's prices included). They are built in a local table, BLOCK_CHUNK rows per little function
    (each Lua 5.1 function holds at most 262,143 different numbers and words), and handed to Hoard by one short "if" at the end."""
    def row(k):
        low, usual, qty = summary[k]
        rate = rates.get(k)
        return f"{{{int(low)},{int(usual)},{int(qty)},{_num(rate) if rate is not None else '-1'}}}"
    items = sorted((int(k), k) for k in summary if ":" not in k)
    rolls = sorted(((int(k.split(":")[0]), int(k.split(":")[1])), k) for k in summary if ":" in k)
    safe_name = "".join(ch for ch in str(name) if ch.isalnum() or ch in " -")[:40] or "your auction house"
    safe = sorted((k, v) for k, v in (sold or {}).items() if isinstance(k, str) and all(p.lstrip("-").isdigit() for p in k.split(":"))
                  and len(k.split(":")) <= 2 and isinstance(v, (list, tuple)) and (len(v) in (2, 6) or 8 <= len(v) <= 8 + BUYERS_MAX))
    three = f", sold3Hours = {int(sold3_window)}" if any(len(v) >= 6 for _k, v in safe) else ""
    floor_text = ""
    if isinstance(floors, dict):
        good = sorted((int(r), int(c)) for r, c in floors.items() if isinstance(r, int) and not isinstance(r, bool) and 0 <= r <= REQ_MAX
                      and isinstance(c, (int, float)) and not isinstance(c, bool) and 1 <= c <= MAX_COPPER)
        floor_text = (", floors = { " + ", ".join(f"[{r}] = {c}" for r, c in good) + f" }}, floorZone = {_num(FLOOR_ZONE)}")
    out = ["-- Blizzard's own hourly auction-house snapshot for your auction house (tools\\blizzard_prices.py, Hoard SPEC.md section 230)",
           "do",
           f'local B = {{ v = 1, house = {int(house)}, name = "{safe_name}", updated = {int(updated)}, '
           f"hours = {_num(hours)}, count = {len(items)}, items = {{}}, rolls = {{}}{', piles = {}' if piles else ''}"
           f"{(', soldHours = ' + str(int(sold_window)) + three + ', sold = {}') if sold else ''}{floor_text} }}",
           "local function put(into, rows) for k, v in pairs(rows) do into[k] = v end end"]
    good_book = sorted((k, v) for k, v in (book or {}).items() if isinstance(k, str) and isinstance(v, str) and v
                       and all(p.isdigit() for p in k.split(":")) and len(k.split(":")) <= 2
                       and all(ch.isdigit() or ch in "x," for ch in v)) if BOOK_ON else []
    if good_book:
        out.append(f"B.book = {{ v = 1, snap = {int(updated)}, count = {len(good_book)}, rows = {{}} }}")
    good_week = sorted((k, tuple(int(x) for x in v)) for k, v in (week or {}).items() if isinstance(k, str) and k
                       and all(p.lstrip("-").isdigit() for p in k.split(":")) and len(k.split(":")) <= 2
                       and isinstance(v, (list, tuple)) and len(v) in (2, 4)
                       and all(isinstance(x, int) and not isinstance(x, bool) for x in v)
                       and 1 <= v[0] <= MAX_COPPER and 1 <= v[1] <= MAX_AUCTIONS
                       and (len(v) == 2 or 1 <= v[2] < v[3] <= MAX_COPPER)) if WEEK_ON and isinstance(week, dict) else []
    if good_week:
        out.append(f"B.week = {{ v = 1, days = {int(WEEK_DAYS)}, min = {int(WEEK_MIN_SALES)}, count = {len(good_week)}, rows = {{}} }}")

    good_proven, proven_head = [], ""
    if PROVEN_ON and isinstance(proven, dict) and isinstance(proven.get("rows"), dict):
        nk = len(PROVEN_KS)
        for k, v in proven["rows"].items():
            if not (isinstance(k, str) and len(k.split(":")) == 2 and all(p.lstrip("-").isdigit() for p in k.split(":"))):
                continue
            if not (isinstance(v, (list, tuple)) and len(v) == nk and all(isinstance(x, int) and not isinstance(x, bool) for x in v)):
                continue
            if not (1 <= v[0] <= MAX_COPPER and all(0 <= x <= MAX_COPPER for x in v) and all(v[i] >= v[i + 1] for i in range(nk - 1))):
                continue
            good_proven.append((k, tuple(int(x) for x in v)))
        good_proven.sort()
        if good_proven:
            idx, idx_n = proven.get("index"), proven.get("indexN")
            idx_ok = isinstance(idx, float) and idx == idx and 0.1 <= idx <= 10
            idx_n = int(idx_n) if isinstance(idx_n, int) and not isinstance(idx_n, bool) and 0 <= idx_n <= MAX_AUCTIONS else 0
            proven_head = (f"B.proven = {{ v = 1, days = {int(WEEK_DAYS)}, ks = {{ {', '.join(str(int(k)) for k in PROVEN_KS)} }}, "
                           f"indexHours = {int(PROVEN_INDEX_HOURS)}, {('index = ' + f'{idx:.4f}'.rstrip('0').rstrip('.') + ', ') if idx_ok else ''}indexN = {idx_n}, "
                           f"count = {len(good_proven)}, rows = {{}} }}")
            out.append(proven_head)
    good_odd, good_few = {}, []
    if ODD_ON and isinstance(odd, dict) and isinstance(odd.get("rows"), dict):
        def roll(k):
            return isinstance(k, str) and len(k.split(":")) == 2 and all(p.lstrip("-").isdigit() for p in k.split(":"))
        def good(v):
            six = 4 + len(PROVEN_KS)
            return (isinstance(v, (list, tuple)) and len(v) in (six, six + 2)
                    and all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= MAX_COPPER for x in v) and v[0] >= 1 and v[2] >= 1
                    and (len(v) == six or 1 <= v[six] < v[six + 1]))
        good_odd = {int(step): sorted((k, tuple(v)) for k, v in (odd["rows"].get(step) or {}).items() if roll(k) and good(v)) for step in ODD_STEPS}
        good_few = sorted(k for k in odd.get("few") or () if roll(k))
        out.append(f"B.odd = {{ v = 1, steps = {{ {', '.join(str(step) for step in good_odd)} }}, ks = {{ {', '.join(str(int(k)) for k in PROVEN_KS)} }}, "
                   f"count = {{ {', '.join(f'[{step}] = {len(rows)}' for step, rows in good_odd.items())} }}, "
                   f"rows = {{ {', '.join(f'[{step}] = {{}}' for step in good_odd)} }}, few = {{}} }}")

    def chunks(where, lines):
        for i in range(0, len(lines), BLOCK_CHUNK):
            out.append(f"put(B.{where}, (function() return {{")
            out.extend(lines[i:i + BLOCK_CHUNK])
            out.append("} end)())")
    chunks("items", [f"[{iid}]={row(k)}," for iid, k in items])
    chunks("rolls", [f'["{iid}:{rand}"]={row(k)},' for (iid, rand), k in rolls])
    if piles:
        chunks("piles", [f"[{int(iid)}]={{{int(n)},{int(unit)}}}," for iid, (n, unit) in sorted(piles.items())])
    if good_book:
        chunks("book.rows", [f'["{k}"]="{v}",' for k, v in good_book])
    if sold:
        chunks("sold", [f'["{k}"]={{{",".join(str(int(x)) for x in v)}}},' for k, v in safe])
    if good_week:
        chunks("week.rows", [f'["{k}"]={{{",".join(str(x) for x in v)}}},' for k, v in good_week])
    if good_proven:
        chunks("proven.rows", [f'["{k}"]={{{",".join(str(x) for x in v)}}},' for k, v in good_proven])
    for step, rows in good_odd.items():
        chunks(f"odd.rows[{step}]", [f'["{k}"]={{{",".join(str(x) for x in v)}}},' for k, v in rows])
    if good_few:
        chunks("odd.few", [f'["{k}"]=1,' for k in good_few])
    out.append('if type(Hoard) == "table" and type(Hoard.CrowdPrices) == "table" then Hoard.CrowdPrices.blizzard = B end')
    out.append("end")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# one auto-update step

def _house_name(region, ruleset=RULESET, faction=FACTION):
    rules = {1: "PvP", 2: "Normal", 3: "Roleplay", 15: "Roleplay PvP"}.get(ruleset, "")
    return f"{region.upper()} {rules} {faction.title()}".strip()


def _stamp(t):
    import time as _t
    return _t.strftime("%d %b %H:%M", _t.gmtime(t)) if t else "?"


def refresh(now, last=None, http=None, data_dir=None, tsm_csv=None, region=REGION):
    """Keep data\\blizzard\\block.lua.txt fresh. last = what the previous call returned. Returns (record to remember, log text). Never raises.
    No credentials: ({...}, "") and nothing happens."""
    last = dict(last) if isinstance(last, dict) else {}
    rec = dict(last)
    notes = []
    try:
        data = Path(data_dir or DATA_DIR)
        creds = read_credentials(data)
        if not creds:
            return last, ""
        http = http or http_request
        tried, ok = _int(last.get("tried"), 0, 1e12) or 0, bool(last.get("ok", True))
        if tried and 0 <= now - tried < (14 * 60 if ok else FAIL_RETRY):
            return last, ""
        snap = _int(last.get("snap"), 0, 1e12) or 0
        house = _int(last.get("house"), 1, 1e9)
        matched = _int(last.get("matched"), 0, 1e12) or 0
        need_match = house is None or now - matched >= MATCH_EVERY
        if house is not None and not need_match and snap and 0 <= now - snap < SNAPSHOT_EVERY:
            return last, ""
        rec["tried"] = int(now)
        token = get_token(creds, now, http=http, data_dir=data)
        auth = {"Authorization": "Bearer " + token}
        # R10 (29 Nov 2026): Blizzard can cancel a token before the time it gave, and the kept one was trusted until 10 minutes before
        # that. A 401 now drops the kept token and asks once more with a new one; a second 401 in the same run is a real failure.
        plain_http, renewed, token_dir = http, [], data

        def http(url, headers=None):
            hdrs = dict(headers or {})
            while True:
                if "Authorization" in hdrs:
                    hdrs["Authorization"] = auth["Authorization"]
                try:
                    st, rh, body = plain_http(url, hdrs)
                except urllib.error.HTTPError as exc:
                    if exc.code != 401 or renewed or "Authorization" not in hdrs:
                        raise
                else:
                    if st != 401 or renewed or "Authorization" not in hdrs:
                        return st, rh, body
                renewed.append(int(now))
                try:
                    (token_dir / "token.json").unlink()
                except OSError:
                    pass
                auth["Authorization"] = "Bearer " + get_token(creds, now, http=plain_http, data_dir=token_dir)

        # 1. which house is the owner's (compared with TSM's file for EU Normal Horde)
        if need_match:
            m = dict(last.get("match")) if isinstance(last.get("match"), dict) and now - (_int(last["match"].get("since"), 0, 1e12) or 0) < MATCH_EVERY else {}
            if m.get("wait") and now < m["wait"]:
                rec["ok"] = True
                return rec, ""
            if not m.get("todo"):
                _st, _h, body = http(api_url(INDEX_PATH.format(ruleset=RULESET), region), auth)
                index = json.loads(body.decode("utf-8"))
                try:
                    _write_json(data / "index.json", index)
                except OSError:
                    pass
                houses = list_houses(index)
                if not houses:
                    raise ValueError("Blizzard listed no auction houses")
                m = {"since": int(now), "todo": [h["id"] for h in faction_houses(houses)], "scores": {}}
            tsm_min = tsm_min_buyouts(tsm_csv)
            if len(tsm_min) < MATCH_MIN_COMMON:
                rec.update(ok=True, match=m)
                notes.append("Blizzard prices: waiting for TSM's file for your auction house to tell which Blizzard house is yours")
                return rec, " | ".join(notes)
            for hid in list(m["todo"])[:MATCH_PER_RUN]:
                _st, _h, body = http(api_url(HOUSE_PATH.format(ruleset=RULESET, house=hid), region), auth)
                rows = parse_auctions(json.loads(body.decode("utf-8")))
                score, common = match_score(lowest_prices(rows), tsm_min)
                m["scores"][str(hid)] = [round(score, 3), common]
                m["todo"].remove(hid)
            if m["todo"]:
                rec.update(ok=True, match=m)
                return rec, ""
            won = pick_house({int(k): tuple(v) for k, v in m["scores"].items()})
            said = ", ".join(f"{k}: {v[0]:.0%} of {v[1]}" for k, v in sorted(m["scores"].items()))
            if won is None:
                m.update(todo=[], wait=int(now) + MATCH_RETRY)
                rec.update(ok=True, match=m)
                notes.append(f"Blizzard prices: no house clearly matches your auction house yet ({said}); looking again in 6 hours")
                return rec, " | ".join(notes)
            if won != house:
                rec.pop("snap", None)
                rec.pop("lastmod", None)
                snap = 0
                for p in ("prev.json.gz", "sales.json"):
                    try:
                        (data / p).unlink()
                    except OSError:
                        pass
            house = won
            rec.update(house=won, matched=int(now), match={})
            notes.append(f"Blizzard prices: your auction house is Blizzard house {won} ({said})")

        # 2. the newest snapshot of the owner's house
        hdrs = dict(auth)
        if rec.get("lastmod") and (data / "prev.json.gz").is_file():
            hdrs["If-Modified-Since"] = str(rec["lastmod"])[:100]
        status, rh, body = http(api_url(HOUSE_PATH.format(ruleset=RULESET, house=house), region), hdrs)
        rec["ok"] = True
        if status == 304:
            return rec, " | ".join(notes)
        doc = json.loads(body.decode("utf-8"))
        com_note = ""
        if isinstance(doc, dict) and isinstance(doc.get("commodities"), dict):
            # 24 Nov 2026 (the gold study): "commodities" is only a LINK on Forever; cloth, ore, herbs and potions sit behind it. Our own
            # address is asked (never the link's), with the same sign-in; a failure keeps the rest of the snapshot.
            try:
                _cs, _ch, cbody = http(api_url(COMMODITIES_PATH.format(ruleset=RULESET, house=house), region), auth)
                cdoc = json.loads(cbody.decode("utf-8"))
                lst = cdoc.get("auctions") if isinstance(cdoc, dict) else None
                if not isinstance(lst, list):
                    lst = cdoc.get("commodities") if isinstance(cdoc, dict) else None
                doc["commodities"] = lst if isinstance(lst, list) else []
                com_note = f"; {len(doc['commodities'])} commodity listings"
            except Exception as exc:  # noqa: BLE001
                doc["commodities"] = []
                com_note = f"; commodities not read ({_why(exc)})"
            body = json.dumps(doc, separators=(",", ":")).encode("utf-8")      # the kept snapshot holds both downloads
        rows = parse_auctions(doc)
        if not rows:
            raise ValueError("the snapshot lists no auctions")
        new_snap = _http_time(rh.get("last-modified")) or int(now)
        if snap and new_snap <= snap:
            rec["snap"] = snap
            return rec, " | ".join(notes)
        try:
            smp = _read_json(data / "sample.json", {})
            if not isinstance(smp, dict) or smp.get("v") != 2 or now - (data / "sample.json").stat().st_mtime > 86400:
                aucs = doc.get("auctions") if isinstance(doc.get("auctions"), list) else []
                com = doc.get("commodities") if isinstance(doc.get("commodities"), list) else []
                with_bonus = [a for a in aucs if isinstance(a, dict) and isinstance(a.get("item"), dict) and a["item"].get("bonus_lists")]
                _write_json(data / "sample.json", {
                    "v": 2, "keys": sorted(doc.keys()), "auctions": aucs[:25], "commodities": com[:10], "counts": {
                        "auctions": len(aucs), "commodities": len(com), "with_bonus_lists": len(with_bonus),
                        "rolls_named": sum(1 for r in rows if r[2]), "bonus_map": len(read_bonus_map())},
                    "with_bonus_lists": with_bonus[:15]})
        except (OSError, AttributeError):
            pass
        prev = _read_json(data / "prev.json.gz", {})
        prev_ids = prev.get("ids") if isinstance(prev, dict) else None
        prev_snap = _int(prev.get("snap"), 0, 1e12) if isinstance(prev, dict) else 0
        days = _read_json(data / "sales.json", {})
        days = days if isinstance(days, dict) else {}
        gap = new_snap - (prev_snap or 0)
        if isinstance(prev_ids, dict) and prev_snap and 0 < gap <= MAX_GAP:
            add_sales(days, new_snap, gap / 3600.0, vanished_sales(prev_ids, rows, gap))
            try:
                log_sold(data, prev_snap, new_snap, vanished_listings(prev_ids, rows, gap))
            except (OSError, ValueError, TypeError):
                pass                                   # the sold log is for the grader only: it never stops Hoard's figures
        _write_json(data / "prev.json.gz", {"snap": new_snap, "ids": snapshot_index(rows, prev_ids if isinstance(prev_ids, dict) else None,
                                                                              new_snap if 0 < gap <= MAX_GAP else 0)})
        _write_json(data / "sales.json", days)
        rates, hours = per_day(days, new_snap)
        summary = summarize(rows)
        sold_win = sold_hours()                            # (the sold_hours dial, Hoard SPEC 248: 48 unless the loop moved it)
        sold_for, floors = sold_rows(data, new_snap, sold_win)   # (26 Nov 2026: what each roll really went for; {} when there is no sold log yet;
                                                                  #  1 Dec 2026: + best / count / middle / second best over a fixed 72 h;
                                                                  #  7 Dec 2026, REAL_BUYERS: + floor / buyer split per roll and the floors)
        _write_atomic(data / BLOCK_FILE, block_lua(house, _house_name(region), new_snap, summary, rates, hours, piles=piles(rows), sold=sold_for,
                                                   sold_window=sold_win, floors=floors, book=book_for(house, doc),
                                                   week=week_for(house, data, new_snap), proven=proven_for(house, data, new_snap),
                                                   odd=odd_for(house, data, new_snap, floors, read_req_levels())))
        rec.update(snap=new_snap, lastmod=rh.get("last-modified") or "", count=len(rows))
        try:
            kept = "; " + keep_snapshot(data, new_snap, body)
        except (OSError, ValueError, TypeError) as exc:
            kept = f"; snapshot not kept ({_why(exc)})"   # the history is for the backtest only: it never stops Hoard's figures
        notes.append(f"Blizzard prices: {len([k for k in summary if ':' not in k])} items, {len(rows)} listings "
                     f"(snapshot {_stamp(new_snap)} UTC, sales from {hours:.0f} h of snapshots{com_note}{kept})")
        return rec, " | ".join(notes)
    except Exception as exc:  # noqa: BLE001 - a courtesy: never fails a run
        rec["ok"] = False
        notes.append(f"Blizzard prices: skipped, the old ones stay ({_why(exc)})")
        return rec, " | ".join(notes)


def block_text(data_dir=None):
    """The Lua block for Hoard\\CrowdPrices.lua, or "" when there is none yet."""
    try:
        return (Path(data_dir or DATA_DIR) / BLOCK_FILE).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return ""


def main(argv=None):
    import time
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--req-levels" in argv:                         # remakes cloud/hoard/req_levels.csv from Hoard's ItemFacts_Data.lua (Hoard next to tools)
        src = THIS_DIR.parent / "Hoard" / "ItemFacts_Data.lua"
        _write_atomic(REQ_LEVEL_FILE, req_levels_csv(src.read_text(encoding="utf-8")).encode("ascii"))
        print(f"{REQ_LEVEL_FILE}: {len(read_req_levels())} items")
        return 0
    if "--show" not in argv:
        print(__doc__)
        return 0
    creds = read_credentials()
    if not creds:
        print("No Blizzard codes yet: open 'Hoard Blizzard Sign-in' (tools\\blizzard_signin.py).")
        return 1
    ok, said = check_credentials(creds[0], creds[1], time.time())
    print(f"Blizzard lists {said} auction houses for {_house_name(REGION)}'s ruleset." if ok else said)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
