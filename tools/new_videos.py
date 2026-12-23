#!/usr/bin/env python3
"""Put a channel's new public videos on its website.

Reads the channel's public YouTube feed (no key), updates data/episodes.json, saves the thumbnail and runs the site's
own build. It never commits: the workflow does that, and only after this script has finished without an error.
Settings are in tools/new_videos.json.

  python tools/new_videos.py              update the working copy (does nothing when nothing is new)
  python tools/new_videos.py --trial      the same, and always run the build to prove it reproduces the committed pages
  options for tests: --feed FILE  --thumb FILE  --offline

Rules: only videos in this channel's feed, never Shorts, nothing published before "since" unless the site already lists
it as upcoming. Entries this script wrote carry "auto": true; it never edits any other published entry.

The site features only its three most-viewed videos. data/ranking.json holds them, best first ("top"), with the view
counts that ranking was made from. It is rewritten only when the three or their order change, and a feed that cannot be
read leaves it as it is. Every other video keeps its page; the site's build just stops listing it.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "tools" / "new_videos.json").read_text(encoding="utf-8"))
DATA = ROOT / "data" / "episodes.json"
STATE = ROOT / "data" / "video-thumbnails.json"
RANKING = ROOT / "data" / "ranking.json"
TOP = 3
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015", "m": "http://search.yahoo.com/mrss/"}
UA = {"User-Agent": "Mozilla/5.0 (site updater)", "Accept-Language": "en-US,en"}
ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
FEED_SIZE = 15                                   # YouTube lists at most this many


class FeedError(Exception):
    pass


# ---------------------------------------------------------------- network
def get(url: str, tries: int = 3) -> tuple[int, bytes]:
    """(status, body). 4xx is an answer; anything else is retried, then raised."""
    last = None
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500 and e.code != 429 and n == tries - 1:
                return e.code, b""
            last = e
        except OSError as e:
            last = e
        if n < tries - 1:
            time.sleep(3 * (n + 1))
    raise FeedError(f"{url.split('?')[0]}: {last}")


def read_feed(raw: bytes) -> list[dict]:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise FeedError(f"the feed is not valid XML: {e}")
    chan = root.findtext("yt:channelId", "", NS)
    if chan and CFG["channel_id"].removeprefix("UC") != chan.removeprefix("UC"):
        raise FeedError("the feed belongs to another channel")
    out = []
    for e in root.findall("a:entry", NS):
        link = next((x.get("href", "") for x in e.findall("a:link", NS) if x.get("rel") == "alternate"), "")
        v = {"id": e.findtext("yt:videoId", "", NS), "title": " ".join(e.findtext("a:title", "", NS).split()),
             "published": e.findtext("a:published", "", NS), "short": "/shorts/" in link,
             "text": e.findtext("m:group/m:description", "", NS) or ""}
        views = e.find("m:group/m:community/m:statistics", NS)
        v["views"] = int(views.get("views")) if views is not None and (views.get("views") or "").isdigit() else None
        if e.findtext("yt:channelId", "", NS) != CFG["channel_id"] or not ID.match(v["id"]) or not v["title"]:
            continue
        v["when"] = datetime.fromisoformat(v["published"].replace("Z", "+00:00"))
        if re.search(r"#shorts\b", v["title"], re.I):
            v["short"] = True
        out.append(v)
    return out


def fetch_feed() -> list[dict]:
    code, raw = get(f"https://www.youtube.com/feeds/videos.xml?channel_id={CFG['channel_id']}")
    if code != 200:
        raise FeedError(f"YouTube answered {code} for the feed")
    return read_feed(raw)


def watch_facts(vid: str) -> dict:
    """Length and whether it is still a scheduled premiere. Best effort: YouTube may refuse this page to a server."""
    try:
        code, raw = get(f"https://www.youtube.com/watch?v={vid}", tries=1)
    except FeedError:
        return {}
    page = raw.decode("utf-8", "replace") if code == 200 else ""
    m = re.search(r'"videoDetails":\{"videoId":"' + re.escape(vid) + r'".{0,600}?"lengthSeconds":"(\d+)"', page, re.S)
    facts = {"upcoming": '"isUpcoming":true' in page}
    if m and int(m.group(1)) > 0:
        facts["duration_s"] = int(m.group(1))
    return facts


# ---------------------------------------------------------------- text
CHAPTER = re.compile(r"^\W{0,2}((?:\d{1,2}:)?\d{1,2}:\d{2})\)?\s*[-–—:|]?\s*(\S.*)$")
HEADING = re.compile(r"^\W*(chapters?|timestamps?|sources?|credits?|sources\s*(&|and).*|music|references|links|follow|further reading)\b[^.!?]{0,40}:?\W*$", re.I)
SKIP = re.compile(r"https?://|www\.|\*\*|\[[^\]]*\]|^#|^(previous|next) (episode|film|video)\b|^(subscribe|watch next)\b|^(follow|join) (us|me|the channel|along|@)|^like (this|the video|and)\b", re.I)


EPISODE = re.compile(r"(?<!Previous )(?<!Next )\bE(?:pisode|PISODE) ([IVXLC]+|\d{1,3})\b")      # "Episode III", not "Previous episode: ..."


def secs(t: str) -> int:
    n = 0
    for part in t.split(":"):
        n = n * 60 + int(part)
    return n


def clock(s: int) -> str:
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def read_text(text: str) -> tuple[list[str], list[dict]]:
    """The opening paragraphs of a YouTube description, and its chapters. Links, credits and calls to action are left out."""
    paras, buf, chapters, body = [], [], [], True
    for line in text.splitlines() + [""]:
        s = " ".join(line.split())
        c = CHAPTER.match(s)
        if c:
            chapters.append({"t": clock(secs(c.group(1))), "title": c.group(2).strip()})
        if c or HEADING.match(s) or (s and not re.search(r"\w", s)):
            if paras or buf:
                body = False                     # the summary ends at the first chapter, heading or divider line
        elif body and s:
            buf.append(s)
            continue
        if buf:
            p = " ".join(buf)
            buf = []
            if not SKIP.search(p) and not p.isupper():
                paras.append(p)
    times = [secs(c["t"]) for c in chapters]
    if len(times) < 3 or times[0] != 0 or times != sorted(set(times)):
        chapters = []                            # the same rule YouTube applies
    return paras[:4], chapters


def short_title(title: str) -> str:
    return title.split(" | ")[0].strip() or title


def slugify(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower().replace("'", "").replace("’", "")).strip("-")
    return s[:70].rsplit("-", 1)[0] if len(s) > 70 else (s or "film")


NUM = dict(zip("one two three four five six seven eight nine ten".split(), "1 2 3 4 5 6 7 8 9 10".split()))
STOP = set("a an the of and or to in on at for with how what why who when is are was were do does could would will can us we our you your it its look like".split())


def words(title: str) -> set[str]:
    return {NUM.get(w, w) for w in re.findall(r"[a-z0-9]+", title.lower().replace("'", ""))} - STOP


def same_film(planned: str, live: str) -> bool:
    a, b = words(planned), words(live)
    return len(a) >= 2 and len(a & b) / len(a) >= 0.8


# ---------------------------------------------------------------- thumbnails
def fit(im, w: int, h: int):
    from PIL import Image, ImageOps
    return ImageOps.fit(im, (w, h), Image.LANCZOS)


def signature(im) -> list[int]:
    return list(fit(im.convert("L"), 16, 9).tobytes())


def thumbnail(entry: dict, state: dict, local: str | None) -> bool:
    """Save the video's thumbnail in the sizes the site uses. True when a picture was written."""
    from PIL import Image
    raw, best = None, False
    if local:
        raw, best = Path(local).read_bytes(), True
    else:
        for name in ("maxresdefault", "sddefault", "hqdefault"):
            code, raw = get(f"https://i.ytimg.com/vi/{entry['youtube_id']}/{name}.jpg")
            if code == 200 and raw:
                best = name == "maxresdefault"
                break
            raw = None
    if not raw:
        return False
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    if im.width < 320:
        return False
    if im.width * 9 != im.height * 16:           # the smaller sizes are 4:3 with black bars
        im = fit(im, im.width, im.width * 9 // 16)
    sig, old = signature(im), state.get(entry["slug"])
    files = [(ROOT / t["path"].format(slug=entry["slug"]), t) for t in CFG["thumbnails"]]
    if old and old["id"] == entry["youtube_id"] and all(p.exists() for p, _ in files):
        moved = sum(abs(a - b) for a, b in zip(sig, old["look"])) / len(sig)
        if moved < 6 and (old["full"] or not best):
            return False                         # the same picture
    for p, t in files:
        p.parent.mkdir(parents=True, exist_ok=True)
        out = fit(im, t["w"], t["h"])
        if p.suffix == ".webp":
            out.save(p, "WEBP", quality=84, method=6)
        else:
            out.save(p, "JPEG", quality=88, optimize=True, progressive=True)
    state[entry["slug"]] = {"id": entry["youtube_id"], "full": best, "look": sig}
    return True


# ---------------------------------------------------------------- the update
def local_day(when: datetime) -> str:
    return when.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()


def update(feed: list[dict], doc: dict, args) -> list[str]:
    eps = doc["episodes"]
    since = datetime.fromisoformat(CFG["since"])
    listed = set(CFG.get("also_listed", []))
    notes = []
    for v in sorted(feed, key=lambda x: x["when"]):
        if v["short"] or v["id"] in listed:
            continue
        paras, chapters = read_text(v["text"])
        facts = {"title": short_title(v["title"]), "description": paras, "chapters": chapters}
        number = EPISODE.search(v["text"])
        if number:
            facts["number"] = number.group(1)
        entry = next((e for e in eps if e.get("youtube_id") == v["id"]), None)
        if entry and not entry.get("auto"):
            continue
        new = None
        if not entry:
            entry = next((e for e in eps if e.get("status") == "upcoming" and not e.get("youtube_id")
                          and same_film(e.get("title", ""), v["title"])), None)
            if not entry and v["when"] < since:
                continue
            seen = {} if args.offline else watch_facts(v["id"])
            if seen.get("upcoming"):
                print(f"waiting: {v['id']} is a scheduled premiere")
                continue
            if entry is None:
                slug = base = slugify(facts["title"])
                n = 2
                while any(e["slug"] == slug for e in eps):
                    slug, n = f"{base}-{n}", n + 1
                entry = {"slug": slug}
                eps.insert(0, entry)
                new = "Add"
            else:
                new = "Publish"
                facts["planned_title"] = entry.get("title", "")
            facts.update({"youtube_id": v["id"], "published_at": local_day(v["when"]), "auto": True})
            if seen.get("duration_s"):
                facts["duration_s"] = seen["duration_s"]
        back = entry.get("status") == "hidden"
        facts["status"] = "published"
        if any(entry.get(k) != val for k, val in facts.items()):
            entry.update(facts)
            notes.append(f"{new or ('Restore' if back else 'Update')}: {facts['title']}")
    notes += hide_gone(feed, eps, args)
    return notes


def hide_gone(feed: list[dict], eps: list[dict], args) -> list[str]:
    """A video this script added that has left the public feed (made private, unlisted or deleted) comes off the site."""
    oldest = min((v["when"] for v in feed), default=None)

    def missing(now: list[dict]) -> list[dict]:
        ids = {v["id"] for v in now}
        return [e for e in eps if e.get("auto") and e.get("status") == "published" and e["youtube_id"] not in ids
                and (len(now) < FEED_SIZE or e["published_at"] > local_day(oldest))]
    gone = missing(feed)
    if gone and not args.feed:                   # one odd answer is not proof: ask again
        time.sleep(20)
        again = missing(fetch_feed())
        gone = [e for e in gone if e in again]
    notes = []
    for e in gone:
        code = 404
        if not args.offline:
            code, _ = get(f"https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v={e['youtube_id']}")
        if code == 200 and not feed:             # an empty feed while the video still answers is a feed fault
            continue
        e["status"] = "hidden"
        notes.append(f"Remove: {e['title']}")
    return notes


def still_public(vid: str, args) -> bool:
    if args.offline:
        return False
    try:
        return get(f"https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v={vid}")[0] == 200
    except FeedError:
        return True                              # cannot tell: keep it rather than guess


def rank(feed: list[dict], doc: dict, args) -> tuple[dict | None, list[str]]:
    """The three most-viewed videos that have a page on the site, best first. (new ranking or None, notes)"""
    old = json.loads(RANKING.read_text(encoding="utf-8")) if RANKING.exists() else {}
    on_site = {e["youtube_id"]: e for e in doc["episodes"] if e.get("status") == "published" and e.get("youtube_id")}
    views = {v["id"]: v["views"] for v in feed if not v["short"] and v["id"] in on_site and v["views"] is not None}
    full = len(feed) >= FEED_SIZE
    for vid, n in old.get("views", {}).items():  # a video that was ranked but is missing from this feed
        if vid in on_site and vid not in views and (full or still_public(vid, args)):
            views[vid] = n                           # dropped out of the latest 15, or a passing feed fault: keep its last count
    if not views and old.get("top"):
        return None, []                          # an empty answer is not a reason to stop featuring everything
    when = {e["youtube_id"]: e.get("published_at", "") for e in on_site.values()}
    top = sorted(views, key=lambda i: (-views[i], [-ord(c) for c in when[i]], i))[:TOP]
    if top == old.get("top"):
        return None, []
    names = ", ".join(on_site[i]["title"] for i in top) or "none yet"
    return {"top": top, "views": {i: views[i] for i in sorted(views)}}, [f"Featured: {names}"]


def write_json(path: Path, value, **kw) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, **kw) + "\n", encoding="utf-8", newline="\n")


def pages() -> set[str]:
    base = ROOT / CFG["pages"]
    return {p.relative_to(base).as_posix() for p in base.rglob("*.html") if ".git" not in p.parts}


def build(may_drop: bool) -> None:
    before = pages()
    for cmd in CFG["build"]:
        subprocess.run([sys.executable, *cmd], cwd=ROOT, check=True)
    lost = before - pages()
    if lost and not may_drop:
        raise SystemExit(f"stopped: the build would remove pages: {sorted(lost)[:5]}")


def output(**kw) -> None:
    for k, v in kw.items():
        print(f"{k}={v}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                f.write(f"{k}={v}\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trial", action="store_true")
    ap.add_argument("--strict", action="store_true", help="report an unreachable feed as a failure")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--feed")
    ap.add_argument("--thumb")
    args = ap.parse_args()

    try:
        feed = read_feed(Path(args.feed).read_bytes()) if args.feed else fetch_feed()
        print(f"feed: {len(feed)} videos, {sum(v['short'] for v in feed)} Shorts")
        doc = json.loads(DATA.read_text(encoding="utf-8"))
        state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
        notes = update(feed, doc, args)
        known = {v["id"] for v in feed}
        for e in doc["episodes"]:
            if e.get("auto") and e.get("status") == "published" and e["youtube_id"] in known and (args.thumb or not args.offline):
                if thumbnail(e, state, args.thumb) and not any(e["title"] in n for n in notes):
                    notes.append(f"New thumbnail: {e['title']}")
        ranking, ranked = rank(feed, doc, args)
        notes += ranked
    except FeedError as e:
        print(f"::warning::{e}. The site was left as it is.")
        output(changed="false")
        return 1 if args.strict or args.trial else 0

    if notes:
        write_json(DATA, doc, indent=2)
        if state or STATE.exists():
            write_json(STATE, state)
    if ranking:
        write_json(RANKING, ranking, indent=2)
    if notes or args.trial:
        build(may_drop=any(n.startswith("Remove") for n in notes))
    message = re.sub(r"[\r\n]+", " ", "; ".join(notes))[:200]
    output(changed=str(bool(notes)).lower(), message=message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
