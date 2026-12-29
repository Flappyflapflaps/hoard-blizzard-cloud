#!/usr/bin/env python3
"""
blizzard_cloud.py -- Blizzard's hourly auction snapshot collected in the cloud (GitHub), so it keeps coming while the owner's PC is off.

In plain words (the owner, 24 Nov 2026: "And there's no way to do this without the PC being on?" ... "Yeah, let's make that happen."):
Until now the owner's PC read Blizzard's hourly snapshot of his auction house itself (blizzard_prices.py, every auto-update run). With the PC
off, nothing was collected: no price history, no sale counts, no phone alerts. Now a free GitHub robot runs the SAME code once an hour on
GitHub's computers. It runs in its own small PUBLIC repo, Flappyflapflaps/hoard-blizzard-cloud (CLOUD_REPO), built from these files by
cloud/make_public_repo.py: public repos get GitHub Actions minutes free and unlimited, and the private repos' free minutes ran out in
Nov 2026 (the owner, 25 Nov: "we used up all our free minutes"). No addon code goes there; only this collector, the price and TSM readers it
needs, sealed.py, the public item table and one small Hoard table. The deal rules are NOT public (29 Nov 2026): deal_alerts.py and the Hoard
tables only it reads come as a sealed rules pack (rules.bin, locked with the owner's master key: build_rules_pack, push_rules on the PC,
load_rules in the cloud with the secret HOARD_MASTER_KEY):

    CLOUD (collect, every hour)                               PC (sync, every auto-update run while it is on)
    1. gets back what it knew last hour                       1. reads the cloud's status (one small file)
    2. reads Blizzard's newest snapshot (blizzard_prices)     2. downloads every hourly snapshot it does not have yet (59 days back)
    3. keeps the snapshot whole, and the sold log             3. takes the cloud's sold log days
    4. sends the phone alerts (from the sealed rules pack)    4. once the cloud has run a whole day: takes the cloud's figures for Hoard
    5. puts it all back for the next hour and for the PC         instead of downloading the snapshot itself
                                                              5. stays quiet on the phone while the cloud sends the alerts

Where it is kept: GitHub "releases" of that public repo, never in git history (a snapshot is ~3 MB with commodities, ~75 MB a day; Blizzard's
auction data is public anyway):
    release "blizzard-cloud"            status.json, state.tar.gz (what the robot remembers), alerts.bin (what the alerts remember, sealed with the key), sold-<day>.json.gz,
                                        tsm.bin (TSM's two price files, sealed with the key: not ours to hand out),
                                        rules.bin + rules.id (the sealed rules pack and its fingerprint, sent by the PC's rules_step)
    release "blizzard-snapshots-<month>" one <day>T<HHMM>Z.json.gz per hourly snapshot (as Blizzard sent it, gzip); kept 62 days in the cloud
Both are marked "pre-release", so nothing that looks for the latest release ever sees them. The PC keeps its own copy for good
(blizzard_prices.keep_snapshot's 30 GB rule).

The two Blizzard codes, the phone's ntfy topic and the master key live ONLY in that repo's GitHub Actions secrets BLIZZARD_CLIENT_ID,
BLIZZARD_CLIENT_SECRET, HOARD_NTFY_TOPIC and HOARD_MASTER_KEY (the owner pastes them once on GitHub's own page; secrets stay locked in a public
repo too). They are never written to a release, a log or the repo. Without the codes the robot only says "waiting for the Blizzard codes";
without the topic, the key or the rules pack it sends no alerts (status.json says why) and everything else runs as before. The Actions
log is public, so the cloud run logs alert counts only, never item names, prices or rule text. Extras (29 Nov 2026): a pack may also
carry extra files, named in its manifest (pack.json), and one of them may be a hook; when it is there the run calls it every hour
(extras_hook) and puts its counts in status.json ("extras"). This file knows nothing more about them. A retired release (RETIRED_TAGS)
is removed by the run when it is still there.

The PC stays the backup: when the cloud has nothing newer than 2.5 hours, the PC reads Blizzard itself exactly as before (and alerts as
before), so a GitHub outage loses nothing while the PC is on. The PC reads the public releases with the GitHub sign-in it already uses for
"git fetch" (Git Credential Manager); no new password. No sign-in = the PC simply carries on alone, as before.

Cost: nothing. Standard GitHub runners are free and unlimited for public repos (in a private repo the hourly run would use about 720 of the
~2,000 free minutes a month). Release files do not count against the Actions storage.

Rules (tests: tools/tests/test_blizzard_cloud.py):
  * the cloud run never fails loudly: every problem becomes "ok": false and a reason in status.json (a red run every hour would email the owner);
  * the PC side never raises and never fails or marks as stuck an auto-update run; no sign-in or no cloud = nothing changes on the PC;
  * nothing secret is ever uploaded: credentials.json, token.json and alerts/settings.json (the topic) are never put in state.tar.gz;
    the master key and the opened rules pack are never packed, uploaded or logged;
  * the PC only takes the cloud's figures for the same Blizzard house it uses, and only from a cloud that has run for a whole day;
  * one alert per deal: while the cloud's alerts are live the PC sends none, and the PC learns which listings the cloud already sent.

By hand:  python tools/blizzard_cloud.py --collect   (what the GitHub workflow runs; needs GITHUB_TOKEN and the two Blizzard secrets)
          python tools/blizzard_cloud.py --status    (on the PC: what the cloud says, downloads nothing else)
          python tools/blizzard_cloud.py --fetch <folder> [--days 2]   (status.json, the sold log of the last days and the newest
                                                     snapshot, e.g. for the daily strategy run in a Claude cloud session;
                                                     --others adds every other house; no GitHub API? the public links are used)
"""
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

THIS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR))

REPO = "Flappyflapflaps/hoard-tools"                    # this repo: where the PC's git sign-in comes from
CLOUD_REPO = "Flappyflapflaps/hoard-blizzard-cloud"    # the small PUBLIC repo the hourly robot runs in (public = free Actions minutes; 25 Nov 2026)
API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
USER_AGENT = "HoardBlizzardCloud/1"
TIMEOUT = 60

STATE_TAG = "blizzard-cloud"
SNAP_TAG = "blizzard-snapshots-{month}"                # one release a month: at most 31 x 24 = 744 files (GitHub allows 1,000)
STATUS_ASSET = "status.json"
STATE_ASSET = "state.tar.gz"
ALERTS_ASSET = "alerts-state.json"                      # the OLD plain file (until 29 Nov 2026); the run removes it, the PC still reads one if it finds it
ALERTS_SEALED = "alerts.bin"                           # what the cloud's alerts remember (which listings the rules flagged), sealed with derive(K, "alerts/v1")
ALERTS_LABEL = "alerts/v1"
ALERTS_STATE = "alerts/state.json"                     # in the run's data folder only: never in state.tar.gz (it shows which auctions the rules flagged)
SOLD_ASSET = "sold-{day}.json.gz"
TSM_SEALED = "tsm.bin"                                 # the run's own copy of TSM's two price files (TSM_FILES), sealed with derive(K, "tsm/v1")
TSM_LABEL = "tsm/v1"
SEAL_TSM = True                                        # False = the two files travel inside state.tar.gz again, as until 29 Dec 2026

HOUSE = 114                                            # EU Normal Horde: the house the owner's PC matched with TSM on 24 Nov 2026 (re-checked weekly)
# the phone's ntfy topic comes ONLY from the robot's secret HOARD_NTFY_TOPIC (never in code or a release: anyone with it could read the pushes)
CLOUD_SNAP_KEEP_DAYS = 62                              # the PC keeps its own copy for good
SOLD_KEEP_DAYS = 35                                    # = blizzard_prices.SOLD_KEEP_DAYS

LIVE_FOR = int(2.5 * 3600)                             # the cloud counts as live while its newest snapshot is younger than this
STALE_ALARM = 3 * 3600                                 # R10 (29 Nov 2026): older than this = the cloud has STOPPED; one desktop warning and one phone
                                                       # note per outage (watch_outage), one more of each when it is back. Every hour since it
                                                       # went live (26 Nov 19:52 UTC) had a snapshot, so 3 hours is never a normal gap.
PROVEN_AFTER = 24 * 3600                               # the PC takes the cloud's figures only after the cloud has run this long
SYNC_EVERY = 10 * 60                                   # the PC looks at most this often (every auto-update run is 15 minutes)
SYNC_FAIL_RETRY = 30 * 60
SYNC_DAYS = 59                                         # snapshots the PC fetches back: all the cloud still holds (62 days, a little margin), so a PC
                                                       # off for up to two months loses no hour (the owner 28 Nov 2026: "Hold data forever"; was 14)
SYNC_MAX_FILES = 40                                    # snapshot files per PC run (~70 MB), newest first; the rest next run
STATE_FILES = ("blizzard/prev.json.gz", "blizzard/sales.json", "blizzard/block.lua.txt", "blizzard/index.json",
               "cloud.json")                           # never alerts/settings.json (the topic)
# TSM's price files are TSM's to publish, not ours (29 Dec 2026): the public state no longer carries them. The run still needs its last copy, because
# "only if changed" (each file at most once per update, TSM's own rule) can only be asked by someone who still holds the file: so it is kept sealed.
TSM_FILES = ("tsm/region-eu.csv", "tsm/realm-eu-normal-horde.csv")
NEVER_UPLOAD = ("credentials.json", "token.json")
MAX_ASSET = 64 * 1024 * 1024

# The rules pack (29 Nov 2026, build contract section 4): the phone-note rules and the Hoard tables they read are NOT in the
# public repo. The owner's PC packs them (build_rules_pack), seals them with derive(master key, "rules/v1") (sealed.py) and puts the box
# on release "blizzard-cloud" (push_rules). The hourly run opens it with the secret HOARD_MASTER_KEY into a temporary folder that is never
# packed or uploaded (load_rules). No key or no pack = no phone notes from the cloud that hour; everything else runs as before.
# R10 (29 Nov 2026): which code the cloud runs. status.json carries a fingerprint of the published files (code_hash); the PC compares it
# with what its own code would publish (local_code_hash, through cloud/make_public_repo.py) and warns once on the desktop when they have
# differed for CODE_GRACE (watch_code): a fix that never reached the public copy is no longer silent. CODE_FILES = every file
# make_public_repo publishes except the READMEs and .gitignore (tests/test_blizzard_cloud.py OldCloudCode checks the two lists).
CODE_FILES = ("blizzard_cloud.py", "blizzard_prices.py", "crowd_prices.py", "other_houses.py", "sealed.py", "recipes/raw_nd/gear_items.csv",
              "cloud/hoard/SuffixBonus_Data.lua", "cloud/hoard/req_levels.csv", ".github/workflows/collect.yml")
CODE_GRACE = 6 * 3600                                  # a merge on the PC gives the hand rebuild of the public copy this long before it warns

RULES_ASSET = "rules.bin"
RULES_ID_ASSET = "rules.id"
RULES_LABEL = "rules/v1"
RULES_MODULE = "deal_alerts.py"
RULES_HOARD = "cloud/hoard"
RULE_FILES = ("deal_alerts.py", "cloud/hoard/ItemFacts_Data.lua", "cloud/hoard/SuffixStats_Data.lua", "cloud/hoard/SuffixValue.lua",
              "dials.py", "rates/dials.json")          # the dials are rule numbers too: the alerts read them (TSM hold, nugget pushes), so the
                                                       # cloud's notes follow the same numbers as the PC's and the game's, and a moved dial re-sends the pack
# Extras (29 Nov 2026): on the owner's PC a private module (pack_extras: EXTRA_FILES, HOOK, KEY_FILE; never public) names extra files the
# pack carries and the one hook the hourly run calls. The pack's manifest (PACK_MANIFEST) lists them for the cloud, which takes out only
# names that pass extra_name_ok. Without pack_extras (the cloud, the public copy) the pack carries the rule files alone.
PACK_MANIFEST = "pack.json"                            # {"v": 1, "extras": [names], "hook": name or null}
MANIFEST_MAX = 64 * 1024
EXTRA_MAX = 64                                         # at most this many extra files
EXTRA_NAME = re.compile(r"[a-z0-9_./-]{1,128}")
RULES_MAX = 8 * 1024 * 1024
RULES_RETRY = 6 * 3600                                 # the PC tries a failed upload again after this
try:
    import pack_extras as _extras                      # the owner's PC only
except ImportError:
    _extras = None
MASTER_KEY_FILE = Path(_extras.KEY_FILE) if _extras is not None else None   # under tools/data (git-ignored); the PC only. Never printed,
                                                                             # logged, packed or uploaded (the cloud reads HOARD_MASTER_KEY)
RETIRED_TAGS = ("hoard-prices",)                       # releases the run removes when they are still there (data it no longer makes)


# ---------------------------------------------------------------------------
# small helpers

def _why(exc):
    return " ".join(f"{type(exc).__name__}: {exc}".split())[:160]


def _read_json(path, default=None):
    try:
        p = Path(path)
        raw = p.read_bytes()
        if p.suffix == ".gz":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, EOFError):
        return default


def _write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _write_json(path, doc):
    _write_bytes(path, json.dumps(doc, indent=1, sort_keys=True).encode("utf-8"))


def _day(t):
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def sold_days(now, odd=True):
    """Every UTC day (newest first) that the longest sold window (blizzard_prices.SOLD_PRICE_HOURS_3D, the sold_hours dial, and with WEEK_ON
    the week table's WEEK_DAYS) touches: the sold-<day>.json.gz files a run must read back before sold_prices / week_rows (6 Dec 2026: only
    two were read, so the 72 h figures held ~36 h; 21 Dec 2026: 8 days for the week table)."""
    import blizzard_prices as B
    try:
        hours = max(int(getattr(B, "SOLD_PRICE_HOURS_3D", 72)), int(B.sold_hours()))
    except Exception:  # noqa: BLE001
        hours = 72
    try:
        if getattr(B, "WEEK_ON", False) or getattr(B, "PROVEN_ON", False):      # (26 Dec 2026: the proven-buyers table reads the same week)
            hours = max(hours, int(B.WEEK_DAYS) * 24)
        if odd and getattr(B, "ODD_ON", False):                                 # (28 Dec 2026: the odd-sales table looks back four weeks)
            hours = max(hours, int(B.ODD_DAYS) * 24)
    except Exception:  # noqa: BLE001
        pass
    first = _day(int(now) - hours * 3600)
    out, d = [], 0
    while True:
        day = _day(int(now) - d * 86400)
        if day < first:
            break
        out.append(day)
        d += 1
    return out


def _stamp(t):
    return time.strftime("%d %b %H:%M", time.gmtime(t)) if t else "?"


def snapshot_asset_name(day, file_name):
    """data\\blizzard\\snapshots\\2026-11-24\\1823Z.json.gz -> "2026-11-24T1823Z.json.gz" (release blizzard-snapshots-2026-11)."""
    return f"{day}T{file_name}"


def snapshot_local_path(snap_dir, asset_name):
    """The reverse: "2026-11-24T1823Z.json.gz" -> <snap_dir>/2026-11-24/1823Z.json.gz, or None for any other name."""
    name = str(asset_name)
    if len(name) != len("2026-11-24T1823Z.json.gz") or name[10] != "T" or not name.endswith("Z.json.gz"):
        return None
    day, hhmm = name[:10], name[11:15]
    if not (day[:4].isdigit() and day[4] == "-" and day[5:7].isdigit() and day[7] == "-" and day[8:].isdigit() and hhmm.isdigit()):
        return None
    return Path(snap_dir) / day / f"{hhmm}Z.json.gz"


# ---------------------------------------------------------------------------
# GitHub releases (the only place the cloud keeps anything)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib hook
        return None                                       # a release file answers with a redirect to storage: followed by hand, WITHOUT the token


class GitHubReleases:
    """Just the release calls the cloud and the PC need. token = a GitHub token (the workflow's GITHUB_TOKEN, or the PC's git sign-in).
    http(method, url, headers, data) -> (status, headers, body) can be swapped in by a test."""

    def __init__(self, token, repo=REPO, http=None):
        self.repo = repo
        self.token = token
        self.http = http or self._http

    @staticmethod
    def _http(method, url, headers=None, data=None):
        req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})})
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=TIMEOUT) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(MAX_ASSET + 1)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308, 404, 422):
                return exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, exc.read() if exc.code != 302 else b""
            raise

    def _auth(self, extra=None):
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        h.update(extra or {})
        return h

    def _json(self, method, path, doc=None):
        data = json.dumps(doc).encode("utf-8") if doc is not None else None
        hdrs = self._auth({"Content-Type": "application/json"} if data is not None else None)
        status, _h, body = self.http(method, API + path, hdrs, data)
        if status == 404:
            return None
        if status >= 300:
            raise ValueError(f"GitHub answered {status} to {method} {path.split('?')[0]}")
        return json.loads(body.decode("utf-8")) if body else {}

    def get_release(self, tag):
        """The release with this tag ({id, tag_name, assets: [{id, name, size, updated_at, download_count}]}) or None. Every asset, not just
        the first page. download_count is GitHub's own public count of downloads of that file (0 when GitHub gives none)."""
        rel = self._json("GET", f"/repos/{self.repo}/releases/tags/{urllib.parse.quote(tag)}")
        if not rel:
            return None
        assets, page = [], 1
        while True:
            got = self._json("GET", f"/repos/{self.repo}/releases/{rel['id']}/assets?per_page=100&page={page}") or []
            assets.extend({"id": a["id"], "name": a["name"], "size": a.get("size", 0), "updated_at": a.get("updated_at", ""),
                           "download_count": a.get("download_count") if isinstance(a.get("download_count"), int) else 0} for a in got)
            if len(got) < 100:
                break
            page += 1
        rel["assets"] = assets
        return rel

    def list_releases(self):
        out, page = [], 1
        while page < 20:
            got = self._json("GET", f"/repos/{self.repo}/releases?per_page=100&page={page}") or []
            out.extend({"id": r["id"], "tag_name": r["tag_name"]} for r in got)
            if len(got) < 100:
                break
            page += 1
        return out

    def create_release(self, tag, name, body):
        rel = self._json("POST", f"/repos/{self.repo}/releases",
                         {"tag_name": tag, "name": name, "body": body, "prerelease": True, "make_latest": "false"})
        rel["assets"] = []
        return rel

    def delete_release(self, rel):
        self._json("DELETE", f"/repos/{self.repo}/releases/{rel['id']}")
        self._json("DELETE", f"/repos/{self.repo}/git/refs/tags/{urllib.parse.quote(rel['tag_name'])}")

    def delete_asset(self, asset):
        self._json("DELETE", f"/repos/{self.repo}/releases/assets/{asset['id']}")

    def upload(self, rel, name, data):
        """Puts a file in a release, replacing one of the same name. Updates rel["assets"]."""
        for a in [a for a in rel.get("assets", []) if a["name"] == name]:
            self.delete_asset(a)
            rel["assets"].remove(a)
        url = f"{UPLOADS}/repos/{self.repo}/releases/{rel['id']}/assets?name={urllib.parse.quote(name)}"
        status, _h, body = self.http("POST", url, self._auth({"Content-Type": "application/octet-stream"}), bytes(data))
        if status >= 300:
            raise ValueError(f"GitHub answered {status} to the upload of {name}")
        a = json.loads(body.decode("utf-8"))
        rel.setdefault("assets", []).append({"id": a["id"], "name": a["name"], "size": a.get("size", len(data)),
                                             "updated_at": a.get("updated_at", "")})
        return a

    def download(self, asset):
        """The file's bytes. GitHub answers with a redirect to its file storage, which is followed without the token."""
        url = f"{API}/repos/{self.repo}/releases/assets/{asset['id']}"
        status, hdrs, body = self.http("GET", url, self._auth({"Accept": "application/octet-stream"}), None)
        for _hop in range(3):
            if status in (301, 302, 303, 307, 308) and hdrs.get("location"):
                status, hdrs, body = self.http("GET", hdrs["location"], {"Accept": "application/octet-stream"}, None)
                continue
            break
        if status != 200:
            raise ValueError(f"GitHub answered {status} to the download of {asset.get('name')}")
        if len(body) > MAX_ASSET:
            raise ValueError("file far bigger than expected")
        return body


def asset(rel, name):
    for a in (rel or {}).get("assets", []):
        if a["name"] == name:
            return a
    return None


# ---------------------------------------------------------------------------
# the state the cloud carries from one hour to the next

def pack_state(data_dir, names=None):
    """tar.gz bytes of the named files under data_dir (None = what the public state.tar.gz carries: STATE_FILES, and TSM_FILES only while
    SEAL_TSM is off). Missing ones are left out; credentials and the sign-in token never go in."""
    if names is None:
        names = STATE_FILES if SEAL_TSM else STATE_FILES + TSM_FILES
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        for rel in names:
            p = Path(data_dir) / rel
            if p.name in NEVER_UPLOAD or not p.is_file():
                continue
            raw = p.read_bytes()
            info = tarfile.TarInfo(rel)
            info.size, info.mtime, info.mode = len(raw), 0, 0o644
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def unpack_state(blob, data_dir, only=STATE_FILES):
    """Writes the named files of a state.tar.gz into data_dir. Anything else in the archive (other names, folders, links) is ignored.
    Returns the names written."""
    wrote = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        for m in tar.getmembers():
            if m.name not in only or not m.isfile() or Path(m.name).name in NEVER_UPLOAD or m.size > MAX_ASSET:
                continue
            f = tar.extractfile(m)
            if f is None:
                continue
            _write_bytes(Path(data_dir) / m.name, f.read())
            wrote.append(m.name)
    return wrote


def tsm_bytes(data_dir):
    """{name: bytes} of TSM_FILES as they are under data_dir (missing ones left out)."""
    return {rel: (Path(data_dir) / rel).read_bytes() for rel in TSM_FILES if (Path(data_dir) / rel).is_file()}


# ---------------------------------------------------------------------------
# the rules pack: sealed on the PC, opened in the cloud

def pack_extras_list():
    """(extra file names, hook name or None) from the owner's private pack_extras module; ((), None) where it is not (the cloud)."""
    if _extras is None:
        return (), None
    names = tuple(sorted(set(getattr(_extras, "EXTRA_FILES", ()) or ())))
    hook = getattr(_extras, "HOOK", None)
    return names, (hook if hook in names else None)


def extra_name_ok(name):
    """True for a name an extra file may have: relative, only a-z 0-9 _ . / -, no "..", no empty or "." part, not a rule file or the
    manifest itself. The pack is sealed, but every name is checked anyway before anything is written."""
    if not isinstance(name, str) or not EXTRA_NAME.fullmatch(name) or name.startswith("/") or name.endswith("/"):
        return False
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return name not in RULE_FILES and name != PACK_MANIFEST


def read_manifest(data):
    """(extra names, hook or None) from a pack manifest's bytes. Anything wrong (not json, wrong shape, a bad or repeated name, too
    many, a hook that is not one of them) gives ((), None): no extras at all, the rules still load. Never raises."""
    try:
        doc = json.loads(bytes(data).decode("utf-8"))
        names = doc.get("extras") if isinstance(doc, dict) and doc.get("v") == 1 else None
        if not isinstance(names, list) or len(names) > EXTRA_MAX or len(set(map(str, names))) != len(names):
            return (), None
        if not all(extra_name_ok(n) for n in names):
            return (), None
        hook = doc.get("hook")
        if hook is not None and (hook not in names or not str(hook).endswith(".py")):
            return (), None
        return tuple(names), hook
    except (ValueError, TypeError, UnicodeDecodeError, AttributeError):
        return (), None


def build_rules_pack(tools_dir=THIS_DIR):
    """(tar.gz bytes, sha256 hex id) of RULE_FILES under tools_dir, plus the extra files and the manifest (PACK_MANIFEST) when the
    private pack_extras module is there (the owner's PC). The same files always give the same bytes: sorted names, no times, no owners.
    Raises OSError when a rule file or an extra file is missing."""
    extras, hook = pack_extras_list()
    files = {rel: (Path(tools_dir) / rel).read_bytes() for rel in RULE_FILES}
    if extras:
        bad = [n for n in extras if not extra_name_ok(n)]
        if bad:
            raise OSError("an extra file has a name the cloud refuses: " + ", ".join(bad))
        for rel in extras:
            files[rel] = (Path(tools_dir) / rel).read_bytes()
        files[PACK_MANIFEST] = json.dumps({"v": 1, "extras": list(extras), "hook": hook}, sort_keys=True).encode("utf-8")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for rel in sorted(files):
            data = files[rel]
            info = tarfile.TarInfo(rel)
            info.size, info.mtime, info.mode, info.uid, info.gid, info.uname, info.gname = len(data), 0, 0o644, 0, 0, "", ""
            tar.addfile(info, io.BytesIO(data))
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0, filename="") as gz:
        gz.write(raw.getvalue())
    pack = buf.getvalue()
    return pack, hashlib.sha256(pack).hexdigest()


def push_rules(api, key, tools_dir=THIS_DIR):
    """PC: uploads rules.bin (the pack sealed with derive(key, "rules/v1")) and rules.id to release "blizzard-cloud" when the cloud's
    rules.id differs from this PC's pack. Returns (one short log line or "", the pack id or None when it did not get there). Never raises."""
    try:
        import sealed
        pack, pid = build_rules_pack(tools_dir)
        rel = api.get_release(STATE_TAG)
        if rel is None:
            rel = api.create_release(STATE_TAG, "Blizzard prices (cloud data, not a version)",
                                     "Written every hour by the hourly workflow (blizzard_cloud.py). Not an addon release: nothing installs it.")
        a, b = asset(rel, RULES_ID_ASSET), asset(rel, RULES_ASSET)
        if a and b:
            try:
                if api.download(a).decode("ascii", "replace").strip() == pid:
                    return "", pid
            except (ValueError, OSError):
                pass
        api.upload(rel, RULES_ASSET, sealed.seal(sealed.derive(key, RULES_LABEL), pack))
        api.upload(rel, RULES_ID_ASSET, (pid + "\n").encode("ascii"))
        return f"Rules pack: sealed copy sent to the cloud ({pid[:12]})", pid
    except Exception as exc:  # noqa: BLE001 - a courtesy: never fails a run
        return f"Rules pack: not sent ({type(exc).__name__})", None


def rules_step(now, last, data_dir, tools_dir=THIS_DIR, api=None, token_fn=None):
    """PC, every auto-update run: makes the master key file if there is none, and sends the sealed rules pack when it changed since the
    last copy that got there. Returns (log text, record to remember). Never raises; quick when nothing changed (no network at all)."""
    last = dict(last) if isinstance(last, dict) else {}
    rec = dict(last)
    try:
        import sealed
        if MASTER_KEY_FILE is None:
            return "", rec                                    # not the owner's PC (no pack_extras): no key file to make
        key = sealed.make_master(Path(data_dir) / MASTER_KEY_FILE)
        if not key:
            if last.get("said_key") and now - last["said_key"] < 86400:
                return "", rec
            rec["said_key"] = int(now)
            return f"Rules pack: {Path(data_dir) / MASTER_KEY_FILE} is not a key (64 hex characters); not sent", rec
        _pack, pid = build_rules_pack(tools_dir)
        if pid == last.get("id"):
            return "", rec
        if last.get("tried_id") == pid and 0 <= now - int(last.get("tried") or 0) < RULES_RETRY:
            return "", rec
        rec.update(tried=int(now), tried_id=pid)
        if api is None:
            token = (token_fn or git_token)()
            if not token:
                return "", rec                                # sync already says once a day that there is no sign-in
            api = GitHubReleases(token, repo=CLOUD_REPO)
        text, got = push_rules(api, key, tools_dir)
        if got:
            rec["id"] = got
        return text, rec
    except Exception as exc:  # noqa: BLE001
        return f"Rules pack: skipped ({type(exc).__name__})", rec


def load_rules(api, rel, env, dest_dir):
    """CLOUD: opens rules.bin with the secret HOARD_MASTER_KEY into dest_dir (a temporary folder outside the data folder: never packed,
    never uploaded) and loads the alerts module from it. Only RULE_FILES come out of the pack, plus the extra files its manifest names
    (each name checked by extra_name_ok; the manifest is written next to them for extras_hook). Returns (module, Hoard tables folder, "")
    or (None, None, plain reason). Never raises."""
    try:
        import importlib.util
        import sealed
        key = sealed.parse_key(env.get("HOARD_MASTER_KEY"))
        if key is None:
            return None, None, "no master key (GitHub secret HOARD_MASTER_KEY)"
        a = asset(rel, RULES_ASSET)
        if not a:
            return None, None, "no rules pack yet (the owner's PC sends it)"
        try:
            pack = sealed.open(sealed.derive(key, RULES_LABEL), api.download(a))
        except sealed.BadBox:
            return None, None, "the rules pack does not open with this key"
        dest = Path(dest_dir)
        wrote = set()
        with tarfile.open(fileobj=io.BytesIO(gzip.decompress(pack)), mode="r:") as tar:
            members = tar.getmembers()
            extras, hook = (), None
            mans = [m for m in members if m.name == PACK_MANIFEST]
            if len(mans) == 1 and mans[0].isfile() and mans[0].size <= MANIFEST_MAX:
                f = tar.extractfile(mans[0])
                extras, hook = read_manifest(f.read() if f is not None else b"")
            allowed = set(RULE_FILES) | set(extras)
            for m in members:
                if m.name not in allowed or not m.isfile() or m.size > RULES_MAX or m.name in wrote:
                    continue                                  # only the named files; no links, folders, "../" or absolute names
                f = tar.extractfile(m)
                if f is None:
                    continue
                _write_bytes(dest / m.name, f.read())
                wrote.add(m.name)
        if hook is not None and hook in wrote:
            _write_bytes(dest / PACK_MANIFEST, json.dumps({"v": 1, "extras": sorted(set(extras) & wrote), "hook": hook}).encode("utf-8"))
        if RULES_MODULE not in wrote:
            return None, None, "the rules pack has no alerts module"
        if str(dest) not in sys.path:
            sys.path.append(str(dest))
        spec = importlib.util.spec_from_file_location("hoard_cloud_rules", str(dest / RULES_MODULE))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, dest / RULES_HOARD, ""
    except Exception as exc:  # noqa: BLE001
        return None, None, f"the rules pack could not be loaded ({type(exc).__name__})"


def extras_hook(dest_dir):
    """CLOUD: the hook module of an opened rules pack (the "hook" its manifest names, in dest_dir), or None when the pack has none or it
    does not load. Public code knows nothing more about the extras than this. Never raises."""
    try:
        import importlib.util
        man = Path(dest_dir) / PACK_MANIFEST
        if not man.is_file():
            return None
        _names, hook = read_manifest(man.read_bytes())
        p = Path(dest_dir) / hook if hook else None
        if p is None or not p.is_file():
            return None
        spec = importlib.util.spec_from_file_location("hoard_cloud_extras", str(p))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod if callable(getattr(mod, "run", None)) else None
    except Exception:  # noqa: BLE001
        return None


def public_alert_line(text):
    """The alerts' log text cut down to counts for the PUBLIC Actions log: no item names, prices or rule wording."""
    out = []
    for part in str(text or "").split(" | "):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"(Deal|Big ticket) alerts: sent (\d+)", part)
        n = re.match(r"Deal alerts: none worth a push in this snapshot \((\d+) ", part)
        k = re.match(r"Deal alerts: skipped \((\w+)", part)
        if m:
            out.append(f"{m.group(1)} alerts: sent {m.group(2)}")
        elif n:
            out.append(f"Deal alerts: none sent ({n.group(1)} found, all sent before or capped)")
        elif k:
            out.append(f"Deal alerts: skipped ({k.group(1)})")
        elif part.startswith("Deal alerts: skipped"):
            out.append("Deal alerts: skipped")
        elif part.startswith("Deal alerts: first push sent"):
            out.append("Deal alerts: first push sent")
        else:
            out.append("Deal alerts: ran")
    return " | ".join(out)


# ---------------------------------------------------------------------------
# CLOUD: one hourly run (the GitHub workflow)

def _hello(ntfy_topic, http=None, alerts=None):
    if alerts is None:
        import deal_alerts as alerts
    alerts.send_ntfy(ntfy_topic, "Hoard deal alerts now come from the cloud",
                          "Blizzard's hourly auction data is now read on GitHub, so deal alerts keep coming while your PC is off "
                          "(a few a day at most, never 23:00-07:00). Nothing is ever bought for you.", http=http)


def collect(now, api, env, work_dir, repo_dir=THIS_DIR, blizzard_http=None, tsm_fetch=None, ntfy_http=None, retry=False):
    """One hourly cloud run. Returns (status dict, log lines). Never raises: a problem is written into status.json as ok False + why.
    retry: the second look of the hour (collect_hour): Blizzard is asked again although the first look was only minutes ago."""
    import blizzard_prices as B
    import crowd_prices
    import sealed
    import tempfile
    log = []
    mkey = None
    work, data = Path(work_dir), Path(work_dir) / "data"
    bz = data / "blizzard"
    status = {"v": 1, "updated": int(now), "ok": False, "why": ""}
    status["code"] = code_hash(repo_dir)                     # R10: which code this run is (the PC warns when it is not its own)
    rel = None
    rules_tmp = None
    try:
        rel = api.get_release(STATE_TAG) or api.create_release(
            STATE_TAG, "Blizzard prices (cloud data, not a version)",
            "Written every hour by .github/workflows/blizzard-cloud.yml (tools/blizzard_cloud.py). Not an addon release: nothing installs it.")
        old = {}
        a = asset(rel, STATUS_ASSET)
        if a:
            try:
                old = json.loads(api.download(a).decode("utf-8"))
            except (ValueError, OSError):
                old = {}
        old = old if isinstance(old, dict) else {}
        for k in ("since", "snap", "house", "snaps", "hello", "alerts"):
            if k in old:
                status[k] = old[k]
        cid, sec = str(env.get("BLIZZARD_CLIENT_ID") or "").strip(), str(env.get("BLIZZARD_CLIENT_SECRET") or "").strip()
        if not cid or not sec:
            status["why"] = "waiting for the Blizzard codes (GitHub secrets BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET)"
            log.append(status["why"])
            api.upload(rel, STATUS_ASSET, json.dumps(status, indent=1, sort_keys=True).encode("utf-8"))
            return status, log

        # 1. what the robot knew last hour
        a = asset(rel, STATE_ASSET)
        state_blob = api.download(a) if a else None
        if state_blob:
            unpack_state(state_blob, data)
        # what the alerts remember is public-page data that shows which auctions the rules flagged: it travels sealed (alerts.bin), never
        # inside state.tar.gz. With the key: the sealed copy, or once, the copy an older run left in the state. Without the key: nothing.
        mkey = sealed.parse_key(env.get("HOARD_MASTER_KEY"))
        if mkey is not None:
            a = asset(rel, ALERTS_SEALED)
            try:
                if a:
                    _write_bytes(data / ALERTS_STATE, sealed.open(sealed.derive(mkey, ALERTS_LABEL), api.download(a)))
                elif state_blob:
                    unpack_state(state_blob, data, only=(ALERTS_STATE,))
            except (sealed.BadBox, OSError, tarfile.TarError):
                log.append("Deal alerts: what they remembered could not be opened (starting afresh)")
        # TSM's two files: a copy inside the state (an older run's, or SEAL_TSM off) is always the newest there is, else the sealed one. A box
        # that will not open is not fatal: the files are simply fetched from TSM again.
        tsm_box, tsm_had = asset(rel, TSM_SEALED), None      # tsm_had = what the sealed copy holds, so it is only sent again when that changed
        if not (state_blob and unpack_state(state_blob, data, only=TSM_FILES)) and tsm_box and mkey is not None:
            try:
                unpack_state(sealed.open(sealed.derive(mkey, TSM_LABEL), api.download(tsm_box)), data, only=TSM_FILES)
                tsm_had = tsm_bytes(data)
            except Exception as exc:  # noqa: BLE001
                log.append(f"TSM prices: the kept copy could not be opened ({type(exc).__name__}), fetched again")
        must = set(sold_days(now, odd=False))               # (28 Dec 2026: only the days the older tables need may stop a run; one of the three weeks before them may not)
        lost = 0
        for day in sold_days(now):                          # (6 Dec 2026: every day the 72 h sold window touches, not just two; 21 Dec: the week's 8)
            a = asset(rel, SOLD_ASSET.format(day=day))
            if not a or (lost >= 2 and day not in must):    # (two that would not come: the network is having a bad hour, the rest are not waited for)
                continue
            try:
                blob = api.download(a)
            except Exception as exc:  # noqa: BLE001
                if day in must:
                    raise
                lost += 1
                log.append(f"The sold list of {day} could not be read back ({type(exc).__name__}): the older sales are a little short this run")
                continue
            _write_bytes(bz / B.SOLD_DIR / f"{day}.json.gz", blob)
        cloud = _read_json(data / "cloud.json", {})
        cloud = cloud if isinstance(cloud, dict) else {}
        B.save_credentials(cid, sec, bz)                     # this run's temporary folder only; never packed (NEVER_UPLOAD)
        last = cloud.get("blizzard") if isinstance(cloud.get("blizzard"), dict) else {}
        if not last.get("house"):
            last = {"house": int(env.get("HOARD_HOUSE") or HOUSE), "matched": int(now)}
        if retry:
            last = {k: v for k, v in last.items() if k != "tried"}   # blizzard_prices waits 14 minutes between looks; this one is on purpose
        topic = str(env.get("HOARD_NTFY_TOPIC") or "").strip()
        topic = topic if re.fullmatch(r"[A-Za-z0-9_-]{16,64}", topic) else ""
        settings = {"topic": topic or "hoard-no-topic-set-0000", "on": bool(topic)}   # rebuilt every run from the secret; never packed
        _write_json(data / "alerts" / "settings.json", settings)
        if not (data / "alerts" / "state.json").is_file():
            _write_json(data / "alerts" / "state.json", {"welcomed": int(now)})     # the cloud says its own hello (below), not the PC's

        # 2. TSM's files (the house check and the alerts use them), only-if-changed
        addons = work / "addons"
        (addons / "Hoard").mkdir(parents=True, exist_ok=True)
        ctext = ""
        if (SEAL_TSM and mkey is None and not tsm_bytes(data)
                and now - int(last.get("matched") or 0) < B.MATCH_EVERY):
            # no key = no place to keep the files, so asking every hour would download the same file every hour: only the weekly house check does
            log.append("TSM prices: not asked (no key to keep them with)")
        else:
            crec, ctext = crowd_prices.refresh(addons, now, cloud.get("crowd"), fetch=tsm_fetch, cache_dir=data / "tsm")
            cloud["crowd"] = crec
        if ctext:
            log.append(ctext)

        # 3. Blizzard's newest snapshot, with the same code as the PC
        B.SNAP_MIN_FREE = 0                                  # GitHub's machine: the snapshot is uploaded and removed straight away
        B.SUFFIX_BONUS_FILE = Path(repo_dir) / "cloud" / "hoard" / "SuffixBonus_Data.lua"
        B.REQ_LEVEL_FILE = Path(repo_dir) / "cloud" / "hoard" / "req_levels.csv"   # (7 Dec 2026: each level's floor; missing = rows as before)
        brec, btext = B.refresh(now, last, http=blizzard_http, data_dir=bz, tsm_csv=data / "tsm" / "realm-eu-normal-horde.csv")
        cloud["blizzard"] = brec
        if btext:
            log.append(btext)
        new_snap = int(brec.get("snap") or 0)
        got_new = bool(new_snap) and new_snap != int(last.get("snap") or 0)

        # 4. keep the snapshot and the sold log where the PC can fetch them
        for p in sorted((bz / B.SNAP_DIR).glob("*/*.json.gz")):
            day = p.parent.name
            srel = api.get_release(SNAP_TAG.format(month=day[:7])) or api.create_release(
                SNAP_TAG.format(month=day[:7]), f"Blizzard hourly snapshots {day[:7]} (cloud data, not a version)",
                "Every hourly Blizzard auction snapshot of the owner's auction house this month, as Blizzard sent it (gzip). Written by "
                "tools/blizzard_cloud.py. Not an addon release.")
            api.upload(srel, snapshot_asset_name(day, p.name), p.read_bytes())
            p.unlink()
        if got_new:
            for p in sorted((bz / B.SOLD_DIR).glob("*.json.gz")):
                if p.name[:10] >= _day(new_snap - 86400):
                    api.upload(rel, SOLD_ASSET.format(day=p.name[:10]), p.read_bytes())

        # 5. the phone alerts, from the sealed rules pack (load_rules); without the key or the pack: none this hour, the PC sends them.
        #    The pack is opened once a run whenever the key is there (the extras hook below runs every hour); the alerts only run on a
        #    new snapshot, as before.
        alerts = dict(status.get("alerts") or {})
        rules = rules_hoard = None
        rules_why = ""
        if got_new or mkey is not None:
            rules_tmp = Path(tempfile.mkdtemp(prefix="hoard-rules-"))      # outside work_dir: never packed into the state, never uploaded
            rules, rules_hoard, rules_why = load_rules(api, rel, env, rules_tmp)
        if got_new:
            if rules is None:
                alerts.update(ok=False, checked=int(now), why=rules_why)
                log.append(f"Deal alerts: off this hour ({rules_why})")
            else:
                try:
                    text = rules.run(now, data_dir=data, hoard_dir=rules_hoard, http=ntfy_http,
                                     gear_csv=Path(repo_dir) / "recipes" / "raw_nd" / "gear_items.csv")
                except Exception as exc:  # noqa: BLE001 - the rules are private: the public page gets the error's type and nothing else
                    text = f"Deal alerts: skipped ({type(exc).__name__})"
                alerts.update(ok=bool(topic) and not text.startswith("Deal alerts: skipped"), checked=int(now),
                              why="" if topic else "no phone topic (GitHub secret HOARD_NTFY_TOPIC)")
                if text.startswith("Deal alerts: sent"):
                    alerts["last_sent"] = int(now)
                if text:
                    log.append(public_alert_line(text))                # the Actions log is public: counts only
                if topic and not status.get("hello") and alerts["ok"] and not rules.quiet_now(now, settings):
                    try:
                        _hello(topic, http=ntfy_http, alerts=rules)
                        status["hello"] = int(now)
                        log.append("Deal alerts: hello push sent (alerts now come from the cloud)")
                    except Exception as exc:  # noqa: BLE001
                        log.append(f"Deal alerts: hello push failed ({type(exc).__name__})")
        status["alerts"] = alerts

        # 6. put it all back: the state first, then the status that points at it
        cloud["v"] = 1
        _write_json(data / "cloud.json", cloud)
        # TSM's sealed copy goes first: were the state (its "only if changed" tags) saved and the copy not, an old copy would pass for the new one
        if SEAL_TSM and mkey is not None and tsm_bytes(data) not in (tsm_had, {}):
            api.upload(rel, TSM_SEALED, sealed.seal(sealed.derive(mkey, TSM_LABEL), pack_state(data, TSM_FILES)))
        api.upload(rel, STATE_ASSET, pack_state(data))
        st_alerts = _read_json(data / ALERTS_STATE, {})
        if mkey is not None and isinstance(st_alerts, dict) and (got_new or not asset(rel, ALERTS_SEALED)):
            api.upload(rel, ALERTS_SEALED, sealed.seal(sealed.derive(mkey, ALERTS_LABEL),
                                                       json.dumps(st_alerts, sort_keys=True).encode("utf-8")))
        a = asset(rel, ALERTS_ASSET)
        if a:                                                # the old plain copy: gone from the public page for good
            api.delete_asset(a)
            rel["assets"] = [x for x in rel.get("assets", []) if x.get("name") != ALERTS_ASSET]
        snaps = [int(t) for t in (status.get("snaps") or []) if isinstance(t, (int, float)) and now - t < 2 * 86400]
        if got_new:
            snaps.append(new_snap)
            if not status.get("since"):
                status["since"] = new_snap
        status.update(snaps=sorted(set(snaps)), snap=new_snap or status.get("snap") or 0, house=brec.get("house"),
                      matched=brec.get("matched"), lastmod=brec.get("lastmod") or "", count=brec.get("count") or 0)
        status["ok"] = bool(brec.get("ok")) and bool(status["snap"])
        status["why"] = "" if status["ok"] else (btext or "no snapshot yet")[:300]

        # 6b. the other Horde houses (PvP, RP, RP-PvP), for comparison only: nothing of theirs reaches the game (other_houses.py, 26 Nov)
        if str(env.get("HOARD_OTHER_HOUSES", "1")).strip() != "0":
            import other_houses
            osum, olog = other_houses.run(now, api, (cid, sec), work, int(brec.get("house") or HOUSE),
                                          blizzard_http=blizzard_http, tsm_fetch=tsm_fetch)
            status["others"] = osum
            log.extend(olog)

        # 6c. retired releases (data the run no longer makes) are removed while they are still there
        for tag in RETIRED_TAGS:
            old = api.get_release(tag)
            if old:
                api.delete_release(old)
                log.append(f"Removed the retired release {tag}")

        # 6d. extras: a pack may carry one hook (its manifest names it); this only calls it. The public page gets counts only.
        if rules is not None and rules_tmp is not None:
            hook = extras_hook(rules_tmp)
            if hook is not None:
                import crowd_prices as _cp
                try:
                    xsum = hook.run(now, api, mkey, bz / B.BLOCK_FILE, _cp.REALM, work / "others", log)
                except Exception as exc:  # noqa: BLE001 - the public log: the kind of error only
                    xsum = {"ok": False, "on": 0, "checked": int(now)}
                    log.append(f"Extras: skipped this hour ({type(exc).__name__})")
                if isinstance(xsum, dict):                     # the public page: counts only, never a name, a hash or a message
                    status["extras"] = {"ok": xsum.get("ok") is True, "on": int(xsum.get("on") or 0), "checked": int(now)}

        # 7. tidy: sold days and snapshot months the cloud no longer keeps (the PC has its own copies)
        for a in list(rel.get("assets", [])):
            if a["name"].startswith("sold-") and a["name"][5:15] < _day(now - SOLD_KEEP_DAYS * 86400):
                api.delete_asset(a)
                rel["assets"].remove(a)
        oldest = _day(now - CLOUD_SNAP_KEEP_DAYS * 86400)[:7]
        for r in api.list_releases():
            t = r["tag_name"]
            if t.startswith("blizzard-snapshots-") and len(t) == len("blizzard-snapshots-2026-11") and t[-7:] < oldest:
                api.delete_release(r)
                log.append(f"removed the cloud copy of {t[-7:]} (older than {CLOUD_SNAP_KEEP_DAYS} days)")
    except Exception as exc:  # noqa: BLE001 - the robot never goes red: it says why in status.json
        status["ok"] = False
        status["why"] = f"cloud run failed: {type(exc).__name__}"     # status.json and the Actions log are public: the type, never the message
        log.append(status["why"])
    if rules_tmp is not None:                                # the opened rules go with the run: nothing of them is left behind
        while str(rules_tmp) in sys.path:
            sys.path.remove(str(rules_tmp))
        for name, mod in list(sys.modules.items()):          # and whatever the rules imported from their own folder (dials)
            if str(getattr(mod, "__file__", None) or "").startswith(str(rules_tmp)):
                del sys.modules[name]
        shutil.rmtree(rules_tmp, ignore_errors=True)
    if rel is not None:
        try:
            api.upload(rel, STATUS_ASSET, json.dumps(status, indent=1, sort_keys=True).encode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            log.append(f"status not saved: {type(exc).__name__}")
    return status, log


# ---------------------------------------------------------------------------
# PC: fetch what the cloud collected (called by auto_update.py every run)

def git_token(tools_dir=THIS_DIR, runner=None):
    """The GitHub token Git already uses on this PC for "git fetch" (Git Credential Manager), or None. Never prompts, never shows a window.
    It is only ever sent to api.github.com."""
    inp = f"protocol=https\nhost=github.com\npath={REPO}.git\n\n"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_ASKPASS="", SSH_ASKPASS="")
    cmd = ["git", "-c", "credential.interactive=false", "credential", "fill"]
    try:
        if runner:
            out = runner(cmd, inp)
        else:
            flags = 0x08000000 if os.name == "nt" else 0
            out = subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=30, cwd=str(tools_dir), env=env,
                                 creationflags=flags).stdout
    except Exception:  # noqa: BLE001
        return None
    for line in str(out or "").splitlines():
        if line.startswith("password="):
            tok = line[len("password="):].strip()
            return tok or None
    return None


def _missing_snapshots(api, now, snap_dir):
    """[(release, asset, local path)] for cloud snapshots of the last SYNC_DAYS days this PC does not have, newest first."""
    months = sorted({_day(now - d * 86400)[:7] for d in range(SYNC_DAYS + 1)})
    since = _day(now - SYNC_DAYS * 86400)
    out = []
    for m in months:
        rel = api.get_release(SNAP_TAG.format(month=m))
        for a in (rel or {}).get("assets", []):
            p = snapshot_local_path(snap_dir, a["name"])
            if p is None or a["name"][:10] < since or p.is_file():
                continue
            out.append((rel, a, p))
    out.sort(key=lambda x: x[1]["name"], reverse=True)
    return out


def _merge_alerts(path, cloud_doc, now):
    """The PC learns which listings and items the cloud already pushed, so a PC that takes over never sends them again."""
    mine = _read_json(path, {})
    mine = mine if isinstance(mine, dict) else {}
    changed = False
    for k in ("sent", "keys"):
        theirs = cloud_doc.get(k) if isinstance(cloud_doc.get(k), dict) else {}
        have = mine.get(k) if isinstance(mine.get(k), dict) else {}
        for key, t in theirs.items():
            if isinstance(t, (int, float)) and now - t < 3 * 86400 and float(have.get(key, 0)) < t:
                have[key] = int(t)
                changed = True
        mine[k] = have
    if cloud_doc.get("day") == _day(now) and int(cloud_doc.get("today") or 0) > (int(mine.get("today") or 0) if mine.get("day") == _day(now) else 0):
        mine.update(day=cloud_doc["day"], today=int(cloud_doc["today"]))
        changed = True
    if changed:
        _write_json(path, mine)
    return changed


def code_hash(folder, files=CODE_FILES):
    """A short fingerprint of the cloud's code files in folder (line endings ignored, so a Windows checkout gives the same)."""
    h = hashlib.sha256()
    for rel in files:
        try:
            body = (Path(folder) / rel).read_bytes().replace(b"\r\n", b"\n")
        except OSError:
            body = b"\0missing"
        h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(body).digest())
    return h.hexdigest()[:16]


def local_code_hash(tools_dir=THIS_DIR):
    """The fingerprint the cloud would show if it were rebuilt from this PC's code now (cloud/make_public_repo.py builds the public copy
    into a temporary folder), or "" when it cannot be built here (the public copy itself has no make_public_repo.py). Never raises."""
    try:
        import importlib.util
        import tempfile
        spec = importlib.util.spec_from_file_location("hoard_make_public_repo", Path(tools_dir) / "cloud" / "make_public_repo.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory(prefix="hoard-cloud-code-") as d:
            mod.build(Path(d) / "public")
            return code_hash(Path(d) / "public")
    except (Exception, SystemExit):  # noqa: BLE001 - a build the leak check refuses is no fingerprint
        return ""


def watch_code(now, status, rec, local=None):
    """R10: warn once (a desktop note in rec["due"], no phone) when the cloud's code fingerprint has differed from this PC's for
    CODE_GRACE. The clock restarts only when the cloud's code changes, so more merges on the PC never push the warning back.
    No fingerprint in status.json (a cloud from before this change) or none here = nothing. local = this PC's fingerprint (None = work
    it out)."""
    cloud = status.get("code") if isinstance(status.get("code"), str) else ""
    if cloud:
        local = local_code_hash() if local is None else local
    if not cloud or not local or local == cloud:
        rec.pop("code_off", None)
        return
    off = dict(rec["code_off"]) if isinstance(rec.get("code_off"), dict) else {}
    if off.get("cloud") != cloud:
        off = {"cloud": cloud, "since": int(now)}
    off["local"] = local
    if not off.get("told") and now - int(off.get("since") or now) >= CODE_GRACE:
        due = [n for n in (rec.get("due") or []) if isinstance(n, dict)]
        due.append(_note("code", "Hoard's cloud runs OLD code",
                         "The cloud price collector has run older code than your PC for over 6 hours, so the newest fixes to it are not "
                         "running yet. Tell Claude in the project chat: the cloud copy needs rebuilding.", push=False))
        rec["due"] = due
        off["told"] = int(now)
    rec["code_off"] = off


def _note(kind, title, text, push=True, icon="Warning"):
    return {"k": kind, "title": title, "text": text, "push": bool(push), "icon": icon}


def watch_outage(now, status, rec):
    """R10 (29 Nov 2026): a cloud that stops must be LOUD (the relay stops for good after 3 refused restarts, and the PC only said so in a
    log line every 6 hours). Changes rec in place: rec["outage"] while the newest snapshot is over STALE_ALARM old, and a note in rec["due"]
    (shown on the desktop and sent to the phone by auto_update.deliver_notes) once when an outage starts and once when it ends. An outage
    that ends before its note was shown (night, the Update Now button) says nothing at all."""
    snap = int(status.get("snap") or 0)
    if not status.get("since") or not snap:
        return                                               # a cloud that never had a snapshot is not an outage
    due = [n for n in (rec.get("due") or []) if isinstance(n, dict)]
    out = rec.get("outage") if isinstance(rec.get("outage"), dict) else None
    hours = max(0, int((now - snap) // 3600))
    if now - snap > STALE_ALARM:
        if out is None:
            rec["outage"] = {"since": snap, "began": int(now)}
            due.append(_note("down", "Hoard cloud prices have STOPPED",
                             f"The cloud's newest auction snapshot is from {_stamp(snap)} UTC, {hours} hours ago. Phone deal alerts and price "
                             "history now only come while your PC is on. Tell Claude in the project chat."))
    elif out is not None:
        rec.pop("outage", None)
        if any(n.get("k") == "down" for n in due):
            due = [n for n in due if n.get("k") != "down"]   # never shown: nobody needs to hear it is over
        else:
            due.append(_note("up", "Hoard cloud prices are running again",
                             f"Newest snapshot {_stamp(snap)} UTC. Phone deal alerts come from the cloud again.", icon="Info"))
    if due:
        rec["due"] = due
    else:
        rec.pop("due", None)


def sync(now, last, bz_last, data_dir, api=None, token_fn=None):
    """The PC's part. last = what the previous call returned; bz_last = the PC's own blizzard_prices record.
    Returns (blizzard record to use instead of bz_last, or None; log text; record to remember). Never raises."""
    import blizzard_prices as B
    last = dict(last) if isinstance(last, dict) else {}
    rec = dict(last)
    notes = []
    try:
        data = Path(data_dir)
        bz = data / "blizzard"
        if not (bz / B.CREDS_FILE).is_file():
            return None, "", last                            # no Blizzard on this PC at all
        tried = int(last.get("tried") or 0)
        if tried and 0 <= now - tried < (SYNC_EVERY if last.get("ok", True) else SYNC_FAIL_RETRY):
            return None, "", last
        rec["tried"] = int(now)
        if api is None:
            token = (token_fn or git_token)()
            if not token:
                rec["ok"] = False
                said = "" if last.get("said_no_token") and now - last["said_no_token"] < 86400 else \
                    "Cloud prices: this PC has no GitHub sign-in for downloads, so it carries on alone"
                if said:
                    rec["said_no_token"] = int(now)
                return None, said, rec
            api = GitHubReleases(token, repo=CLOUD_REPO)
        rel = api.get_release(STATE_TAG)
        a = asset(rel, STATUS_ASSET)
        if not a:
            rec["ok"] = True
            return None, "", rec                             # the cloud has not run yet
        status = json.loads(api.download(a).decode("utf-8"))
        cloud_snap = int(status.get("snap") or 0)
        watch_outage(now, status, rec)
        watch_code(now, status, rec)
        pc_house = (bz_last or {}).get("house") if isinstance(bz_last, dict) else None
        same_house = not pc_house or not status.get("house") or int(status["house"]) == int(pc_house)
        live = bool(status.get("ok")) and cloud_snap and 0 <= now - cloud_snap <= LIVE_FOR and same_house
        if not same_house:
            notes.append(f"Cloud prices: ignored (the cloud reads house {status.get('house')}, this PC house {pc_house})")

        # phone alerts: quiet on the PC while the cloud sends them
        alerts = status.get("alerts") if isinstance(status.get("alerts"), dict) else {}
        until = cloud_snap + LIVE_FOR if live and alerts.get("ok") else 0
        marker = data / "alerts" / "cloud.json"
        if (_read_json(marker, {}) or {}).get("until") != until:
            _write_json(marker, {"until": until, "checked": int(now)})
        aa, plain = asset(rel, ALERTS_SEALED), False         # sealed since 29 Nov 2026 (this PC's master key opens it); an older cloud left a plain one
        if not aa:
            aa, plain = asset(rel, ALERTS_ASSET), True
        if aa and aa.get("updated_at") != last.get("alerts_at"):
            raw = api.download(aa)
            if not plain:
                import sealed
                mkey = sealed.read_master(data / MASTER_KEY_FILE) if MASTER_KEY_FILE is not None else None
                try:
                    raw = sealed.open(sealed.derive(mkey, ALERTS_LABEL), raw) if mkey else None
                except sealed.BadBox:
                    raw = None
            doc = json.loads(raw.decode("utf-8")) if raw else None
            if isinstance(doc, dict):
                _merge_alerts(data / "alerts" / "state.json", {k: doc.get(k) for k in ("sent", "keys", "day", "today")}, now)
            rec["alerts_at"] = aa.get("updated_at")

        if not same_house:
            rec["ok"] = True
            return None, " | ".join(notes), rec

        # every hourly snapshot the PC missed (the history), within the drive's room
        got = 0
        free = B._free_bytes(bz)
        if free is None or free >= B.SNAP_MIN_FREE:
            for srel, sa, p in _missing_snapshots(api, now, bz / B.SNAP_DIR)[:SYNC_MAX_FILES]:
                _write_bytes(p, api.download(sa))
                got += 1
        if got:
            notes.append(f"Cloud prices: {got} hourly snapshot{'s' if got != 1 else ''} fetched from the cloud")

        # the sold log days (for the tip grader): the cloud's day replaces this PC's when it watched at least as many hours
        seen = dict(last.get("sold") or {})
        for sa in (rel or {}).get("assets", []):
            name = sa["name"]
            if not (name.startswith("sold-") and name.endswith(".json.gz")) or name[5:15] < _day(now - B.SOLD_KEEP_DAYS * 86400):
                continue
            if seen.get(name) == sa.get("updated_at"):
                continue
            blob = api.download(sa)
            theirs = json.loads(gzip.decompress(blob).decode("utf-8"))
            p = bz / B.SOLD_DIR / f"{name[5:15]}.json.gz"
            mine = _read_json(p, {})
            if len((theirs or {}).get("w") or []) >= len((mine or {}).get("w") or []):
                _write_bytes(p, blob)
            seen[name] = sa.get("updated_at")
        rec["sold"] = {k: v for k, v in seen.items() if k[5:15] >= _day(now - B.SOLD_KEEP_DAYS * 86400)}

        # Hoard's figures: from a cloud that has run a whole day, instead of the PC asking Blizzard itself
        adopted = None
        since = int(status.get("since") or 0)
        pc_snap = int((bz_last or {}).get("snap") or 0) if isinstance(bz_last, dict) else 0
        if live and since and now - since >= PROVEN_AFTER and cloud_snap > pc_snap:
            sa = asset(rel, STATE_ASSET)
            if sa:
                wrote = unpack_state(api.download(sa), data,
                                     only=("blizzard/prev.json.gz", "blizzard/sales.json", "blizzard/block.lua.txt"))
                if "blizzard/prev.json.gz" in wrote and "blizzard/block.lua.txt" in wrote:
                    adopted = dict(bz_last) if isinstance(bz_last, dict) else {}
                    adopted.update(snap=cloud_snap, lastmod=status.get("lastmod") or "", house=int(status.get("house") or pc_house or HOUSE),
                                   ok=True, tried=int(now), count=int(status.get("count") or 0))
                    if status.get("matched"):
                        adopted["matched"] = int(status["matched"])
                    adopted.pop("match", None)
                    notes.append(f"Cloud prices: Hoard's Blizzard figures taken from the cloud (snapshot {_stamp(cloud_snap)} UTC)")
        elif not live and status.get("since"):
            if not last.get("said_stale") or now - last["said_stale"] >= 6 * 3600:
                notes.append(f"Cloud prices: the cloud's newest snapshot is from {_stamp(cloud_snap)} UTC"
                             + (f" ({status.get('why')})" if status.get("why") else "") + "; this PC reads Blizzard itself")
                rec["said_stale"] = int(now)
        rec.update(ok=True, live=bool(live), snap=cloud_snap)
        return adopted, " | ".join(notes), rec
    except Exception as exc:  # noqa: BLE001 - a courtesy: never fails a run
        rec["ok"] = False
        notes.append(f"Cloud prices: skipped ({_why(exc)})")
        return None, " | ".join(notes), rec


# ---------------------------------------------------------------------------
# anyone else (the daily strategy run in a Claude cloud session): the sold log days and the newest snapshot, never credentials

def fetch(api, now, out_dir, days=2):
    """Downloads into out_dir: status.json, sold/<day>.json.gz for the last `days` days (today included) and the newest hourly snapshot as
    snapshots/<day>/<HHMM>Z.json.gz. Returns the paths written."""
    out, wrote = Path(out_dir), []
    rel = api.get_release(STATE_TAG)
    a = asset(rel, STATUS_ASSET)
    if a:
        _write_bytes(out / STATUS_ASSET, api.download(a))
        wrote.append(out / STATUS_ASSET)
    for d in range(days):
        day = _day(now - d * 86400)
        a = asset(rel, SOLD_ASSET.format(day=day))
        if a:
            _write_bytes(out / "sold" / f"{day}.json.gz", api.download(a))
            wrote.append(out / "sold" / f"{day}.json.gz")
    for m in sorted({_day(now)[:7], _day(now - 86400)[:7]}, reverse=True):
        names = sorted((a for a in (api.get_release(SNAP_TAG.format(month=m)) or {}).get("assets", [])
                        if snapshot_local_path(out, a["name"])), key=lambda a: a["name"])
        if names:
            p = snapshot_local_path(out / "snapshots", names[-1]["name"])
            _write_bytes(p, api.download(names[-1]))
            wrote.append(p)
            break
    return wrote


PUBLIC_URL = "https://github.com/{repo}/releases/download/{tag}/{name}"


def public_get(tag, name, repo=CLOUD_REPO):
    """A release file's bytes through the plain public download link (no sign-in, no api.github.com), or None when there is no such file.
    The public repo's files are open to anyone, so a Claude session that cannot reach the GitHub API (403 there) still gets them."""
    url = PUBLIC_URL.format(repo=repo, tag=urllib.parse.quote(tag), name=urllib.parse.quote(name))
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=TIMEOUT) as resp:
            body = resp.read(MAX_ASSET + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if len(body) > MAX_ASSET:
        raise ValueError("file far bigger than expected")
    return body


def snapshot_name(snap):
    """Unix time of a snapshot -> its file name in blizzard-snapshots-<month>, e.g. "2026-11-27T0821Z.json.gz"."""
    return snapshot_asset_name(_day(snap), time.strftime("%H%MZ.json.gz", time.gmtime(snap)))


def fetch_public(now, out_dir, days=2, get=public_get):
    """fetch() without the GitHub API: the same files, by name. The newest snapshot is named from status.json's "snap"."""
    out, wrote = Path(out_dir), []
    raw = get(STATE_TAG, STATUS_ASSET)
    if raw is None:
        return wrote
    _write_bytes(out / STATUS_ASSET, raw)
    wrote.append(out / STATUS_ASSET)
    for d in range(days):
        day = _day(now - d * 86400)
        blob = get(STATE_TAG, SOLD_ASSET.format(day=day))
        if blob is not None:
            _write_bytes(out / "sold" / f"{day}.json.gz", blob)
            wrote.append(out / "sold" / f"{day}.json.gz")
    snap = int(json.loads(raw.decode("utf-8")).get("snap") or 0)
    if snap:
        name = snapshot_name(snap)
        blob = get(SNAP_TAG.format(month=name[:7]), name)
        if blob is not None:
            p = snapshot_local_path(out / "snapshots", name)
            _write_bytes(p, blob)
            wrote.append(p)
    return wrote


# ---------------------------------------------------------------------------
# The relay: GitHub's own hourly timer never fired in the public repo (26 Nov 2026: 10 hours, not one scheduled run), so each run
# starts the next one itself. A run collects, waits until the next look, starts a fresh run (a workflow's own token may start
# a workflow_dispatch run) and ends; the fresh run collects about a minute later. One relay at a time: a run that sees another run of
# this workflow waiting or running (a push, the timer if it ever wakes, a hand-started run) leaves the baton to that one.
# R10 (29 Nov 2026): the run moved from :52 to :30 (Blizzard then stamped every snapshot :21 to :24).
# Hoard SPEC 407 (18 Dec 2026): Blizzard now stamps each snapshot at :02 to :03 (48 in a row, 16-18 Dec), so a :30 look left the Mac's
# prices about half an hour old. The look now FOLLOWS Blizzard: LOOK_AFTER seconds after the minute and second of the last snapshot (so
# a later move of Blizzard's clock is followed within the hour), and when the newest snapshot is overdue the run looks again every
# RETRY_EVERY seconds, RETRY_LOOKS times.

LOOK_AFTER = 75                   # the started run begins about 30-60 s after the relay asks: it reads Blizzard about 2 minutes after the stamp
DEFAULT_LOOK = 3 * 60 + 30        # no snapshot known yet: about :03:30 (Blizzard's minute in mid-December)
OVERDUE = 50 * 60                 # a snapshot older than this: the next hourly one is due
RETRY_EVERY = 3 * 60
RETRY_LOOKS = 3
WORKFLOW_FILE = "collect.yml"
LOOK_FILE = "next_look.txt"       # the collect step tells the relay step (same job, same RUNNER_TEMP) the newest snapshot's time


def look_offset(snap):
    """Seconds after the hour for the relay's next look: LOOK_AFTER after the last snapshot's own minute and second; DEFAULT_LOOK without one."""
    try:
        snap = int(snap or 0)
    except (TypeError, ValueError):
        snap = 0
    if snap <= 0:
        return DEFAULT_LOOK
    return (snap % 3600 + LOOK_AFTER) % 3600


def next_at(now, offset=DEFAULT_LOOK):
    """Unix time of the next hh:mm:ss (offset seconds after an hour) strictly after now."""
    t = (int(now) // 3600) * 3600 + int(offset)
    return t if t > now else t + 3600


def collect_hour(now, api, env, work, collect_fn=None, sleep=time.sleep, clock=time.time):
    """The --collect run: collect once; while the newest snapshot is overdue (older than OVERDUE: Blizzard's next hourly one has not
    come yet, "not modified"), look again every RETRY_EVERY seconds, RETRY_LOOKS times at most. Returns (status, log)."""
    collect_fn = collect_fn or collect
    status, log = collect_fn(now, api, env, work)
    log = list(log)
    for _ in range(RETRY_LOOKS):
        snap = int(status.get("snap") or 0) if isinstance(status, dict) else 0
        if snap and clock() - snap < OVERDUE:
            break
        sleep(RETRY_EVERY)
        status, more = collect_fn(clock(), api, env, work, retry=True)
        log += list(more)
    return status, log


def chain(now, env, http=None, sleep=time.sleep, clock=time.time, snap=None):
    """Wait for the next look (look_offset(snap)), then start the next run unless another one is already waiting or running. Never raises."""
    try:
        token = str(env.get("GITHUB_TOKEN") or "")
        repo = str(env.get("GITHUB_REPOSITORY") or CLOUD_REPO)
        me = str(env.get("GITHUB_RUN_ID") or "")
        http = http or GitHubReleases._http
        wait = next_at(now, look_offset(snap)) - clock()
        if wait > 0:
            sleep(wait)
        hdrs = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "Authorization": "Bearer " + token}
        status, _h, body = http("GET", f"{API}/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/runs?per_page=20", hdrs, None)
        if status >= 300:
            return f"Relay: could not list runs (GitHub {status}); not starting another, the timer or a push restarts it"
        others = [r for r in json.loads(body.decode("utf-8")).get("workflow_runs", [])
                  if r.get("status") != "completed" and str(r.get("id")) != me]
        if others:
            return f"Relay: run {others[0].get('id')} is already {others[0].get('status')}; it carries on"
        ref = str(env.get("GITHUB_REF_NAME") or "main")
        for attempt in range(3):
            status, _h, body = http("POST", f"{API}/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/dispatches",
                                    dict(hdrs, **{"Content-Type": "application/json"}), json.dumps({"ref": ref}).encode("utf-8"))
            if status in (200, 204):
                return "Relay: next run started"
            sleep(20 * (attempt + 1))
        return f"Relay: GitHub refused to start the next run ({status})"
    except Exception as exc:  # noqa: BLE001 - the relay must never turn the run red
        return f"Relay: failed ({type(exc).__name__}: {exc})"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--collect" in argv:
        import tempfile
        api = GitHubReleases(os.environ.get("GITHUB_TOKEN", ""), repo=os.environ.get("GITHUB_REPOSITORY") or CLOUD_REPO)
        work = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()) / "hoard-cloud"
        status, log = collect_hour(time.time(), api, os.environ, work)
        try:
            work.mkdir(parents=True, exist_ok=True)
            (work / LOOK_FILE).write_text(str(int(status.get("snap") or 0)), encoding="utf-8")
        except (OSError, TypeError, ValueError):
            pass
        for line in log:
            print(line)
        print(("OK" if status.get("ok") else "NOT OK") + f": snapshot {_stamp(status.get('snap'))} UTC, house {status.get('house')}"
              + (f" ({status['why']})" if status.get("why") else ""))
        return 0                                             # never red: status.json says what went wrong
    if "--chain" in argv:
        import tempfile
        snap = None
        try:
            snap = int((Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()) / "hoard-cloud" / LOOK_FILE).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            snap = None
        print(chain(time.time(), os.environ, snap=snap))
        return 0                                             # never red
    if "--status" in argv:
        token = git_token()
        if not token:
            print("No GitHub sign-in found on this PC.")
            return 1
        api = GitHubReleases(token, repo=CLOUD_REPO)
        a = asset(api.get_release(STATE_TAG), STATUS_ASSET)
        print(api.download(a).decode("utf-8") if a else "The cloud has not run yet.")
        return 0
    if "--fetch" in argv:
        i = argv.index("--fetch")
        out = argv[i + 1] if len(argv) > i + 1 and not argv[i + 1].startswith("--") else "blizzard-cloud-data"
        days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 2
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or git_token() or ""   # "" = a session whose proxy signs in
        api, now = GitHubReleases(token, repo=CLOUD_REPO), time.time()
        import other_houses                                  # --others: every other house too, into <dir>/others/<house>/
        try:
            wrote = fetch(api, now, out, days)
            if "--others" in argv:
                wrote += other_houses.fetch(api, now, out, days)
        except (OSError, ValueError) as exc:                 # e.g. 403: this session cannot reach the GitHub API
            print(f"GitHub API refused ({_why(exc)}); using the public download links instead")
            wrote = fetch_public(now, out, days, public_get)
            if "--others" in argv:
                wrote += other_houses.fetch_public(now, out, public_get, days)
        for p in wrote:
            print(p)
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
