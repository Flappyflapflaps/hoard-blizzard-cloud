#!/usr/bin/env python3
"""
friend_prices.py -- Blizzard's hourly prices for a FRIEND's PC, ready to drop into the game, one file per auction house.

In plain words (the owner, 28 Nov 2026: "If we were to give this add-on to a friend ... would he need to go and get his own Blizzard AH data?"
and "it needs to walk him through how to at least get the Blizzard data when it first starts up"):
the owner's PC gets Blizzard's prices through the auto-updater, which needs the owner's Blizzard codes and GitHub sign-in. A friend has neither.
The hourly cloud robot (blizzard_cloud.py, in the PUBLIC repo hoard-blizzard-cloud) already reads every EU auction house of WoW Forever and
already builds Hoard's Blizzard block for each (blizzard_prices.refresh, the same code as the owner's PC). This file turns each block into a
complete CrowdPrices.lua and puts them in one public release:

    release "hoard-prices" (pre-release, not a version)
        CrowdPrices-normal-horde.lua, CrowdPrices-normal-alliance.lua, CrowdPrices-pvp-horde.lua, ... (one per house with a TSM name)
        index.json   { v, updated, houses = { slug: { name, house, snap, bytes } } }

A public release file downloads with no sign-in and no key. The friend's helper (friend/HoardPrices.ps1, shipped inside the Hoard folder
of the friends' zip by make_release.py) downloads the file for their own auction house every hour and writes it as Hoard\\CrowdPrices.lua.
The game reads it at login or /reload; Hoard's welcome (Hoard SPEC 280) shows a tick once it has arrived.

What the file holds: Blizzard's block only (lowest, usual, listed, sells a day, the rolls, the sold log), named for that house. NO TSM
figures (TSM's own terms: each user downloads TSM's free files themselves), no the owner prices, no nuggets, no dials, nothing from the owner's save.
The top table has no v / items, so Hoard never mistakes it for TSM prices (Crowd.Table stays nil).

ON since the owner said yes (28 Nov 2026, 22:23 UTC). HOARD_FRIEND_PRICES=0 switches it off for a run. Never raises: a problem is one log line and the other houses carry on. Tests: tools/tests/test_friend_prices.py.
"""
import json
import re
import time
from pathlib import Path

ON = True                             # THE SWITCH. On since the owner said yes (28 Nov 2026, 22:23 UTC: "Yes, publish them", Blizzard prices only).
                                      # Off = False here, or the repo variable HOARD_FRIEND_PRICES=0 (an explicit 0 always wins). Off = nothing is uploaded.
TAG = "hoard-prices"
ASSET = "CrowdPrices-{slug}.lua"
INDEX_ASSET = "index.json"
INDEX_V = 1
MIN_BYTES = 200                       # a block shorter than this is not a block
MAX_AGE = 2 * 86400                   # a block whose snapshot is older than this is not published (Hoard would not show it either)
SLUG_RE = re.compile(r"^[a-z]+(-[a-z]+)*$")
NAME_RE = re.compile(r'(local B = \{ v = 1, house = \d+, name = )"[^"]*"')
UPDATED_RE = re.compile(r"local B = \{ v = 1, house = (\d+), name = \"[^\"]*\", updated = (\d+)")
OTHERS_FILE = "friend.json"           # other_houses.run leaves {house id: {label, tsm}} here for this run

RULE_WORDS = {"normal": "Normal", "pvp": "PvP", "roleplay": "RP", "roleplay-pvp": "RP-PvP"}


def enabled(env=None):
    """True when the friends' price files may be published this run: ON, or HOARD_FRIEND_PRICES=1 (an explicit 0 always wins)."""
    v = str((env or {}).get("HOARD_FRIEND_PRICES", "")).strip()
    if v == "0":
        return False
    return ON or v == "1"


def house_name(slug, region="eu"):
    """'roleplay-pvp-alliance' -> 'EU RP-PvP Alliance' (plain words only, safe inside Lua quotes)."""
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        return region.upper()
    faction = slug.rsplit("-", 1)[-1]
    rules = slug[: -len(faction) - 1] if "-" in slug else ""
    return f"{region.upper()} {RULE_WORDS.get(rules, rules.title())} {faction.title()}".strip()


def block_info(text):
    """(house id, snapshot epoch) read from a block's first table line, or (None, None)."""
    m = UPDATED_RE.search(text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def prices_lua(block, slug, now):
    """A whole CrowdPrices.lua for one house: header, the top table, the block with the house's own name. None when block is no block."""
    if not isinstance(block, str) or len(block) < MIN_BYTES or "Hoard.CrowdPrices.blizzard = B" not in block or not SLUG_RE.match(slug or ""):
        return None
    name = house_name(slug)
    body, n = NAME_RE.subn(lambda m: m.group(1) + '"' + name + '"', block, count=1)
    if n != 1:
        return None
    head = [
        "-- Hoard/CrowdPrices.lua  for " + name + "  (written by HoardPrices.ps1 on this PC; made by tools/friend_prices.py in the Hoard cloud)",
        "-- Blizzard's own hourly auction-house prices for this auction house (Hoard SPEC.md section 230). Shown only: nothing buys, posts or",
        "-- prices on them. Rewritten every hour by the 'Hoard prices' task while the PC is on; the game reads it at login or /reload.",
        "Hoard = Hoard or {}",
        'Hoard.CrowdPrices = { source = "Hoard cloud", house = "%s", fetched = %.0f }' % (slug, float(now)),
    ]
    return "\n".join(head) + "\n" + body.rstrip("\n") + "\n"


def collect(main_block, main_slug, others_dir):
    """[(slug, block text)] for the owner's house and every other house the survey named with a TSM file. Missing files are left out."""
    out = []
    try:
        if main_block and Path(main_block).is_file():
            out.append((main_slug, Path(main_block).read_text(encoding="ascii")))
    except (OSError, ValueError):
        pass
    try:
        folder = Path(others_dir)
        labels = json.loads((folder / OTHERS_FILE).read_text(encoding="utf-8")) if (folder / OTHERS_FILE).is_file() else {}
    except (OSError, ValueError):
        labels = {}
    for hid, info in sorted((labels or {}).items()):
        slug = (info or {}).get("tsm") or ""
        if not SLUG_RE.match(slug) or slug == main_slug:
            continue
        p = folder / str(hid) / "block.lua.txt"
        try:
            if p.is_file():
                out.append((slug, p.read_text(encoding="ascii")))
        except (OSError, ValueError):
            continue
    return out


def _old_index(api, rel):
    """The houses of the index.json already in the release ({} when there is none or it cannot be read)."""
    try:
        for a in (rel or {}).get("assets", []):
            if a.get("name") == INDEX_ASSET:
                doc = json.loads(api.download(a).decode("utf-8"))
                houses = doc.get("houses") if isinstance(doc, dict) else None
                return houses if isinstance(houses, dict) else {}
    except Exception:  # noqa: BLE001 - an unreadable index only means every house is uploaded again
        pass
    return {}


def publish(now, api, blocks, log=None):
    """Upload one CrowdPrices-<slug>.lua per fresh block whose snapshot is new since the last upload, and the index when anything was
    uploaded. Returns a summary dict for status.json. Never raises."""
    log = log if log is not None else []
    summary = {"ok": False, "houses": 0, "why": ""}
    try:
        fresh = []
        for slug, block in blocks:
            hid, snap = block_info(block)
            if not snap or now - snap > MAX_AGE:
                continue
            text = prices_lua(block, slug, now)
            if text:
                fresh.append((slug, hid, snap, text.encode("ascii", "replace")))
        if not fresh:
            summary["why"] = "no fresh house block to publish"
            return summary
        rel = api.get_release(TAG)
        index = _old_index(api, rel) if rel else {}
        files = []
        for slug, hid, snap, data in fresh:
            if (index.get(slug) or {}).get("snap") == snap:
                continue                      # the same Blizzard snapshot as the file already up: nothing new to send
            files.append((ASSET.format(slug=slug), data))
            index[slug] = {"name": house_name(slug), "house": hid, "snap": snap, "bytes": len(data)}
        summary["ok"] = True
        if not files:
            log.append("Friends' prices: every house unchanged since the last upload")
            return summary
        rel = rel or api.create_release(
            TAG, "Hoard prices for friends (cloud data, not a version)",
            "One CrowdPrices.lua per WoW Forever EU auction house: Blizzard's hourly prices, ready for Hoard. Written every hour by "
            "tools/friend_prices.py. Downloaded by the Hoard prices helper on a friend's PC. Not an addon release.")
        for name, data in files:
            api.upload(rel, name, data)
        api.upload(rel, INDEX_ASSET, json.dumps({"v": INDEX_V, "updated": int(now), "houses": index}, indent=1, sort_keys=True).encode("utf-8"))
        summary["houses"] = len(files)
        log.append(f"Friends' prices: {len(files)} house file(s) published ({', '.join(sorted(n[12:-4] for n, _ in files))})")
    except Exception as exc:  # noqa: BLE001 - never stops the hourly run
        summary.update(ok=False, why=f"{type(exc).__name__}: {exc}"[:200])
        log.append(f"Friends' prices: not published ({summary['why']})")
    return summary


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3:
        print(prices_lua(Path(sys.argv[1]).read_text(encoding="ascii"), sys.argv[2], time.time()) or "not a block")
    else:
        print("usage: friend_prices.py <block.lua.txt> <slug>     (prints the CrowdPrices.lua a friend would get)")
