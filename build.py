"""Static site generator for The Animated Analyzer (Python 3.12 or newer, plus Pillow for images).

    python build.py            # builds ./docs (what GitHub Pages serves)
    python build.py --images   # also re-makes the web images from assets-src/

Content:
  site.json               site settings (name, base_url, YouTube channel)
  data/episodes.json      an episode appears once it has a youtube_id and status "published"; newest published_at first.
                          Needed: slug, title, status, youtube_id, published_at (YYYY-MM-DD). Used when present: chapters [{t: "m:ss", title}],
                          description (plain paragraphs), teaser (one plain sentence for cards), intro and sources (written HTML).
  assets-src/thumbnails/<slug>.jpg|png|webp   the YouTube thumbnail; every build makes its web sizes and the sharing card once per picture
                          (data/thumbnails.json remembers which picture they came from). Commit both.
The same data always gives the same files, on any machine and any day. Any problem ends the build with exit code 1.
  content/pages/*.html    stand-alone pages: a JSON header, a line '---', then the HTML body
Shortcodes in bodies: {{yt}} channel URL, {{root}} site root, {{yt_buttons}} channel + subscribe buttons.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs"
SITE = json.loads((ROOT / "site.json").read_text(encoding="utf-8"))
esc = html.escape

NAV = [("", "Home"), ("episodes/", "Episodes"), ("analyzer/", "Meet the Analyzer"), ("how-we-work/", "How we work"), ("about/", "About")]
YT_SVG = ('<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path fill="currentColor" d="M23 7.2a3 3 0 0 0-2.1-2.1C19 4.6 12 4.6 12 4.6s-7 0-8.9.5A3 3 0 0 0 1 7.2 '
          '31 31 0 0 0 .5 12a31 31 0 0 0 .5 4.8 3 3 0 0 0 2.1 2.1c1.9.5 8.9.5 8.9.5s7 0 8.9-.5a3 3 0 0 0 2.1-2.1 31 31 0 0 0 .5-4.8 31 31 0 0 0-.5-4.8ZM9.7 15.1V8.9l5.8 3.1-5.8 3.1Z"/></svg>')
# Only the channel's own artwork ships: the profile picture, the host portrait and frames from the approved style clips.
STILLS = {
    "rome-bargain": "Ancient Rome: a man in a scorched tunic tears at his hair in front of his burning apartment building while a calm man in a toga dangles a small purse of coins.",
    "rome-neighbor": "A bearded Roman in a laurel wreath spills his wine in alarm as a smiling man in a toga leans in and offers him a purse.",
    "sparta-lie": "Sparta at dusk: a nervous boy in a red cloak looks up at a scowling instructor with a braided beard.",
    "sparta-lineup": "Three Spartan boys, one round, one small and one very tall, stand in line at dusk. The small one in the red cloak is sweating.",
    "sparta-fox": "A Spartan boy wails as a fox hidden in his red cloak bites his ear. His instructor walks away in the distance.",
    "knight-flowers": "A knight with a blond mustache kneels in a spring garden and holds up an enormous bouquet.",
    "knight-gallop": "A knight in a white gown and a crown gallops past striped tents with his lance lowered and his long braids flying.",
    "knight-lances": "An exhausted knight in a tattered white gown leans on a huge pile of broken lances.",
    "knight-home": "A knight arrives home in a crown and a ruined gown. His wife waits at the door with her arms folded.",
}
APPROVED = set(STILLS) | {"analyzer-logo", "analyzer-profile", "analyzer-portrait", "og-card", "favicon", "apple-touch-icon"} | set(SITE.get("approved_images", []))


def load(path: Path) -> dict:
    head, _, body = path.read_text(encoding="utf-8").partition("\n---\n")
    meta = json.loads(head)
    meta["body"] = body.strip()
    meta.setdefault("slug", path.stem)
    return meta


PAGES = [p for p in (load(f) for f in sorted((ROOT / "content" / "pages").glob("*.html"))) if not p.get("draft")]


def load_episodes() -> list[dict]:
    """Published episodes, newest first. Unpublished work is never listed; a published entry with a mistake stops the build."""
    eps = [e for e in json.loads((ROOT / "data" / "episodes.json").read_text(encoding="utf-8"))["episodes"] if e.get("status") == "published"]
    bad = []
    for e in eps:
        who = e.get("slug") or e.get("title") or "an entry"
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(e.get("slug") or "")):
            bad.append(f"{who}: slug must be lowercase words joined by hyphens")
        if not str(e.get("title") or "").strip():
            bad.append(f"{who}: no title")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(e.get("youtube_id") or "")):
            bad.append(f"{who}: youtube_id must be the 11-character video id")
        try:
            date.fromisoformat(e.get("published_at") or "")
        except (TypeError, ValueError):
            bad.append(f"{who}: published_at must be YYYY-MM-DD")
        if not all(isinstance(x, str) for x in e.get("description") or []) or isinstance(e.get("description"), str):
            bad.append(f"{who}: description must be a list of paragraphs")
        for c in e.get("chapters") or []:
            if not (isinstance(c, dict) and re.fullmatch(r"(\d+:)?\d{1,2}:\d\d", str(c.get("t") or "")) and c.get("title")):
                bad.append(f"{who}: bad chapter {c}")
    for key in ("slug", "youtube_id"):
        seen = [e.get(key) for e in eps]
        bad += [f"{key} used twice: {v}" for v in sorted({str(v) for v in seen if v and seen.count(v) > 1})]
    if bad:
        sys.exit("data/episodes.json has problems:\n - " + "\n - ".join(bad))
    return sorted(eps, key=lambda e: (e["published_at"], e["slug"]), reverse=True)


def featured(eps: list[dict]) -> list[dict]:
    """The episodes the site promotes: the three most-viewed, best first, from data/ranking.json (tools/new_videos.py keeps it).
    Without a ranking, the newest three. Every other episode keeps its page; it is just not listed or linked."""
    rank_file = ROOT / "data" / "ranking.json"
    if not rank_file.exists():
        return eps[:3]
    by_id = {e["youtube_id"]: e for e in eps}
    return [by_id[i] for i in json.loads(rank_file.read_text(encoding="utf-8")).get("top", []) if i in by_id][:3] or eps[:1]


ALL_EPISODES = load_episodes()                    # every published episode keeps its page
EPISODES = featured(ALL_EPISODES)                # the ones listed: home and the episodes page
YEAR = max([SITE["since"]] + [int(e["published_at"][:4]) for e in ALL_EPISODES])
APPROVED |= {f"ep-{e['slug']}" for e in ALL_EPISODES} | {f"ep-{e['slug']}-card" for e in ALL_EPISODES}
SITEMAP: list[str] = []
IMG_DIMS: dict[str, tuple[int, int]] = {}
CSS_V = hashlib.sha1((ROOT / "static" / "site.css").read_text(encoding="utf-8").encode()).hexdigest()[:8]     # same on Windows and Linux


def rel(src: str, target: str) -> str:
    depth = src.count("/")
    return ("../" * depth) + target if (depth or target) else "./"


def absolute(path: str) -> str:
    return SITE["base_url"].rstrip("/") + "/" + path


def img(src: str, name: str, alt: str, cls: str = "", eager=False, sizes="100vw") -> str:
    base, stem = ROOT / "static" / "img", Path(name).stem
    attrs = f' class="{cls}"' if cls else ""
    if (base / f"{stem}-800.webp").exists():
        main = f"static/img/{stem}-800.webp"
        attrs += f' srcset="{rel(src, main)} 800w, {rel(src, f"static/img/{stem}-1600.webp")} 1600w" sizes="{sizes}"'
    else:
        main = f"static/img/{name}"
    if Path(main).name in IMG_DIMS:
        attrs += ' width="%d" height="%d"' % IMG_DIMS[Path(main).name]
    attrs += ' decoding="async"' + (' fetchpriority="high"' if eager else ' loading="lazy"')
    return f'<img src="{rel(src, main)}" alt="{esc(alt)}"{attrs}>'


def btn(href: str, label: str, ghost=False, yt=True) -> str:
    ext = href.startswith("http")
    return (f'<a class="btn{" ghost" if ghost else ""}" href="{href}"{" rel=\"noopener\" target=\"_blank\"" if ext else ""}>{YT_SVG if yt else ""}'
            f'<span>{esc(label)}</span>{"<span class=\"sr-only\"> (opens in a new tab)</span>" if ext else ""}</a>')


def yt_buttons(ghost_first=False) -> str:
    first = "Watch on YouTube" if EPISODES else "Visit the channel"
    return (f'<div class="btn-row">{btn(SITE["youtube_url"], first, ghost=ghost_first)}'
            f'{btn(SITE["youtube_url"] + "?sub_confirmation=1", "Subscribe", ghost=not ghost_first)}</div>')


def expand(src: str, body: str) -> str:
    body = body.replace("{{portrait}}", img(src, "analyzer-portrait.webp", "Will, drawn as the Animated Analyzer: smiling, in his black hoodie, with his hands open in welcome and the rooftops of ancient Rome behind him.", sizes="(min-width: 56rem) 30rem, 90vw"))
    body = re.sub(r"\{\{still:([a-z-]+)\}\}", lambda m: still(src, m[1]), body)
    body = body.replace("{{yt_buttons}}", yt_buttons())
    body = body.replace("{{yt}}", SITE["youtube_url"]).replace("{{root}}", rel(src, ""))
    return body


def still(src: str, name: str, eager=False, sizes="(min-width: 72rem) 70rem, 94vw") -> str:
    return f'<div class="still">{img(src, name + ".webp", STILLS[name], eager=eager, sizes=sizes)}</div>'


OG_ALT = f"{SITE['name']}: a panicking Roman in front of his burning apartment building, and a calm man in a toga offering him a purse."
ORG = {"@context": "https://schema.org", "@type": "Organization", "name": SITE["name"], "slogan": SITE["tagline"]}


def org_ld():
    return dict(ORG, **{"@id": absolute("#org"), "url": absolute(""), "logo": absolute("static/img/analyzer-profile.png"), "sameAs": [SITE["youtube_url"]]})


def crumbs(items):
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": absolute(p)} for i, (p, n) in enumerate(items)]}


def page(path: str, title: str, description: str, body: str, nav: str = "-", jsonld: list | None = None, noindex=False,
         og_image="static/img/og-card.jpg", og_type="website", og_alt="") -> None:
    full = title if title == SITE["name"] else f"{title} | {SITE['name']}"
    canon = absolute(path)
    ld = "".join(f'<script type="application/ld+json">{json.dumps(j, ensure_ascii=False).replace("<", "\\u003c")}</script>' for j in (jsonld or []))
    nav_html = "".join(f'<li><a href="{rel(path, p)}"{" aria-current=\"page\"" if nav == p else ""}>{esc(n)}</a></li>' for p, n in NAV)
    nav_html += (f'<li class="yt"><a href="{SITE["youtube_url"]}" rel="noopener" target="_blank">{YT_SVG}YouTube'
                 f'<span class="sr-only"> (opens in a new tab)</span></a></li>')
    doc = f"""<!DOCTYPE html>
<html lang="en-US">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(full)}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{canon}">
{'<meta name="robots" content="noindex">' if noindex else ''}
<meta name="theme-color" content="#1d1540">
<meta property="og:site_name" content="{esc(SITE['name'])}">
<meta property="og:type" content="{og_type}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:url" content="{canon}">
<meta property="og:image" content="{absolute(og_image)}">
<meta property="og:image:alt" content="{esc(og_alt or OG_ALT)}">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="{rel(path, 'static/img/favicon.png')}" type="image/png">
<link rel="apple-touch-icon" href="{rel(path, 'static/img/apple-touch-icon.png')}">
<link rel="stylesheet" href="{rel(path, 'static/site.css')}?v={CSS_V}">
{ld}
</head>
<body>
<a class="skip" href="#main">Skip to the content</a>
<header class="top"><div class="bar">
  <a class="brand" href="{rel(path, '')}" aria-label="{esc(SITE['name'])}, home">
    {img(path, 'analyzer-logo.webp', '', eager=True)}
    <span class="name"><span>The Animated</span> <span>Analyzer</span></span>
  </a>
  <nav aria-label="Main"><ul>{nav_html}</ul></nav>
</div></header>
<main id="main"{" class=\"home\"" if path == "" else ""}>
{body}
</main>
<footer class="site">
  <div class="cols">
    <div>
      <p class="f-name">{esc(SITE['name'])}</p>
      <p>{esc(SITE['tagline'])} Animated, in full color, on YouTube.</p>
      {yt_buttons(ghost_first=True)}
    </div>
    <div>
      <h2>Explore</h2>
      <ul>
        <li><a href="{rel(path, 'episodes/')}">Episodes</a></li>
        <li><a href="{rel(path, 'analyzer/')}">Meet the Analyzer</a></li>
        <li><a href="{rel(path, 'about/')}">About</a></li>
      </ul>
    </div>
    <div>
      <h2>Trust</h2>
      <ul>
        <li><a href="{rel(path, 'how-we-work/')}">How we work</a></li>
        <li><a href="{rel(path, 'corrections/')}">Corrections</a></li>
        <li><a href="{rel(path, 'credits/')}">Credits</a></li>
        <li><a href="{rel(path, 'contact/')}">Contact</a></li>
      </ul>
    </div>
  </div>
  <p class="fine">&copy; {YEAR} {esc(SITE['name'])}. {esc(SITE['tagline'])}</p>
</footer>
</body>
</html>
"""
    out = OUT / path / "index.html" if (path == "" or path.endswith("/")) else OUT / path
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8", newline="\n")
    if not noindex:
        SITEMAP.append(path)


# ------------------------------------------------------------------------------------------------ episodes
YT_JS = """<script>
document.querySelectorAll('.video[data-yt]').forEach(function (box) {
  var b = box.querySelector('button');
  function play(at) {
    var f = document.createElement('iframe');
    f.src = 'https://www.youtube-nocookie.com/embed/' + encodeURIComponent(box.dataset.yt) + '?autoplay=1&rel=0&start=' + at;
    f.title = b.getAttribute('aria-label').replace(' (loads YouTube)', '');
    f.allow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture';
    f.allowFullscreen = true; f.referrerPolicy = 'strict-origin-when-cross-origin';
    box.replaceChildren(f); f.focus({ preventScroll: true }); box.scrollIntoView({ block: 'nearest' });
  }
  b.addEventListener('click', function () { play(0); });
  document.querySelectorAll('.chapters a').forEach(function (a) {
    a.addEventListener('click', function (e) { e.preventDefault(); play(+a.dataset.t); });
  });
});
</script>"""


def seconds(t: str) -> int:
    n = 0
    for part in t.split(":"):
        n = n * 60 + int(part)
    return n


def ep_date(e) -> str:
    d = date.fromisoformat(e["published_at"])
    return f'<time datetime="{d}">{d:%B} {d.day}, {d.year}</time>'


def ep_teaser(e) -> str:
    """One plain sentence or two for cards and search results: the written teaser, else the start of the description."""
    if e.get("teaser"):
        return e["teaser"]
    text = (e.get("description") or [""])[0]
    if len(text) <= 200:
        return text
    cut = text[:200]
    end = max(cut.rfind(c) for c in (". ", "? ", "! "))
    return cut[:end + 1] if end > 60 else cut.rsplit(" ", 1)[0] + "\u2026"


def ep_thumb(src, e, alt="", eager=False, sizes="(min-width: 64rem) 30rem, 94vw"):
    if (ROOT / "static" / "img" / f"ep-{e['slug']}-800.webp").exists():
        return img(src, f"ep-{e['slug']}.webp", alt, eager=eager, sizes=sizes)
    return f'<div class="titlecard"><strong>{esc(e["title"])}</strong></div>'


def ep_card(src, e, latest=False):
    href = rel(src, f"episodes/{e['slug']}/")
    sizes = "(min-width: 56rem) 40rem, 94vw" if latest else "(min-width: 64rem) 30rem, 94vw"
    return (f'<article class="card{" latest" if latest else ""}"><a class="thumb" href="{href}" tabindex="-1" aria-hidden="true">{ep_thumb(src, e, sizes=sizes)}</a>'
            f'<div><p class="kicker">{ep_date(e)}</p><h3><a href="{href}">{esc(e["title"])}</a></h3><p>{esc(ep_teaser(e))}</p></div></article>')


def coming_soon(src):
    return (f'<div class="empty"><h3>The first episode is on its way.</h3>'
            f'<p>Episodes appear here as soon as they are published on YouTube. Subscribe and you will know when the first one lands.</p>{yt_buttons()}</div>')


def build_episodes():
    src = "episodes/"
    body = [f'<h1>Episodes</h1>'
            f'<p class="dek">Each episode is one story from history, told from beginning to end.</p>']
    body.append(f'<div class="grid">{"".join(ep_card(src, e) for e in EPISODES)}</div>' if EPISODES else still(src, "sparta-lineup", eager=True) + coming_soon(src))
    page(src, "Episodes", f"Every published episode of {SITE['name']}: true stories from history, animated in full color.", "\n".join(body), nav=src,
         jsonld=[crumbs([("", "Home"), (src, "Episodes")])])
    for e in ALL_EPISODES:
        build_episode(e)


def build_episode(e):
    src, vid = f"episodes/{e['slug']}/", e["youtube_id"]
    watch = f"https://www.youtube.com/watch?v={vid}"
    chapters = e.get("chapters") or []
    intro = e.get("intro") or "".join(f"<p>{esc(p)}</p>" for p in e.get("description") or [])
    parts = [f'<p class="kicker"><a href="{rel(src, "episodes/")}">Episodes</a> &middot; {ep_date(e)}</p>',
             f'<h1 class="ep-title">{esc(e["title"])}</h1>',
             f'<div class="video" data-yt="{esc(vid)}"><button type="button" aria-label="Play {esc(e["title"])} (loads YouTube)">'
             f'{ep_thumb(src, e, eager=True, sizes="(min-width: 72rem) 70rem, 94vw")}<span>Play the episode</span></button></div>'
             f'<p class="small">The player loads from YouTube only when you press play. <a href="{watch}" rel="noopener">Watch on YouTube instead</a></p>',
             f'<div class="ep-body"><div class="measure">{intro}']
    if e.get("sources"):
        parts.append('<h2>Sources</h2><ul class="sources">' + "".join(f"<li>{s}</li>" for s in e["sources"]) + "</ul>")
    parts.append(f'{yt_buttons()}</div>')
    if chapters:
        parts.append('<nav class="chapters" aria-labelledby="ch-h"><h2 id="ch-h">Chapters</h2><ol>' + "".join(
            f'<li><a href="{watch}&amp;t={seconds(c["t"])}s" data-t="{seconds(c["t"])}"><span>{esc(c["t"])}</span> {esc(c["title"])}</a></li>' for c in chapters) + "</ol></nav>")
    parts.append(f"</div>{YT_JS}")
    card = f"static/img/ep-{e['slug']}-card.jpg"
    has_card = (ROOT / card).exists()
    desc = ep_teaser(e) or f"{e['title']}: a true story from history, animated in full color."
    video = {"@context": "https://schema.org", "@type": "VideoObject", "name": e["title"], "description": desc,
             "thumbnailUrl": absolute(card) if has_card else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "uploadDate": e.get("published_at"),
             "embedUrl": f"https://www.youtube-nocookie.com/embed/{vid}", "publisher": org_ld()}
    if chapters:
        video["hasPart"] = [{"@type": "Clip", "name": c["title"], "startOffset": seconds(c["t"]), "url": f"{watch}&t={seconds(c['t'])}s"} for c in chapters]
    page(src, e["title"], desc, "\n".join(parts), nav="episodes/", jsonld=[crumbs([("", "Home"), ("episodes/", "Episodes"), (src, e["title"])]), video],
         og_type="video.other", **({"og_image": card, "og_alt": f"Thumbnail of the episode {e['title']}"} if has_card else {}))


# ------------------------------------------------------------------------------------------------ pages
WORLDS = [("rome-neighbor", "Ancient Rome", "Noisy streets, crowded apartment blocks, long dinners, and neighbors with opinions. A city of a million people, all trying to get through the day."),
          ("sparta-lie", "Sparta", "Growing up in the toughest classroom in Greece, where boys were kept hungry and expected to steal their supper without getting caught."),
          ("knight-flowers", "Medieval Europe", "Courtship, work, school, feasts and feuds, and the ordinary people who had to live through all of it."),
          ("knight-home", "Knights", "The glory, the armor and the tournaments. Then the walk home, and whoever is waiting at the door.")]


def build_home():
    src = ""
    eps = f"""<section class="wrap" aria-labelledby="eps-h">
  <h2 id="eps-h">{("Latest episode" if EPISODES[0] is ALL_EPISODES[0] else "Featured episode") if EPISODES else "Episodes"}</h2>
  {ep_card(src, EPISODES[0], latest=True) if EPISODES else coming_soon(src)}
  {f'<div class="grid">{"".join(ep_card(src, e) for e in EPISODES[1:4])}</div>' if EPISODES[1:] else ''}
  {'<p class="more"><a href="episodes/">All episodes</a></p>' if EPISODES[1:] else ''}
</section>"""                                                       # sits right under the opening once there is something to watch
    worlds = "".join(f'<li>{still(src, s, sizes="(min-width: 56rem) 34rem, 94vw")}<h3>{esc(t)}</h3><p>{esc(d)}</p></li>' for s, t, d in WORLDS)
    body = f"""<section class="hero" aria-labelledby="hero-h">
  <div class="hero-art">{img(src, 'rome-bargain.webp', STILLS['rome-bargain'], eager=True)}</div>
  <div class="hero-text">
    <h1 id="hero-h">True stories from history.</h1>
    <div><p class="lede">What was life really like in ancient Rome, medieval Europe or Sparta? We find someone who lived it and tell you what happened to them, start to finish.</p>
    {yt_buttons()}</div>
  </div>
</section>
{eps if EPISODES else ""}
<section class="wrap" aria-labelledby="worlds-h">
  <h2 id="worlds-h">Where the stories come from</h2>
  <ul class="worlds">{worlds}</ul>
</section>
{"" if EPISODES else eps}
<section class="wrap split" aria-labelledby="meet-h">
  <div class="still">{img(src, 'analyzer-portrait.webp', 'The Animated Analyzer, smiling in a black hoodie, with the rooftops of ancient Rome behind him.', sizes='(min-width: 56rem) 24rem, 90vw')}</div>
  <div>
    <h2 id="meet-h">Meet the Analyzer</h2>
    <p class="lede">Hey, I'm Will! Welcome to The Animated Analyzer!</p>
    <p><a href="analyzer/">Read the full introduction</a></p>
  </div>
</section>"""
    ld = [dict(org_ld(), **{"description": SITE["description"]}),
          {"@context": "https://schema.org", "@type": "WebSite", "name": SITE["name"], "url": absolute(""), "publisher": {"@id": absolute("#org")}}]
    page(src, SITE["name"], SITE["description"], body, nav="", jsonld=ld)


def build_pages():
    for p in PAGES:
        src = p["path"]
        body = (f'<h1>{esc(p["title"])}</h1>'
                + (f'<p class="dek">{esc(p["dek"])}</p>' if p.get("dek") else "") + (expand(src, p["body"]) if p.get("wide") else f'<div class="measure">{expand(src, p["body"])}</div>'))
        ld = [crumbs([("", "Home"), (src, p["title"])])]
        if p.get("ld_type"):
            ld.append({"@context": "https://schema.org", "@type": p["ld_type"], "name": p["title"], "url": absolute(src), "about": org_ld()})
        page(src, p["title"], p["description"], body, nav=p.get("nav", "-"), jsonld=ld)


def build_404():
    body = f"""<h1>This page got away.</h1>
{still("404.html", "sparta-fox", eager=True)}
<div class="measure"><p>It may have moved, or it may never have existed.</p>
<p><a href="{SITE['base_path']}">Back to the home page</a></p></div>"""
    page("404.html", "Page not found", "This page could not be found.", body, noindex=True)


def build_sitemap():
    dates = {f"episodes/{e['slug']}/": e["published_at"] for e in ALL_EPISODES}
    if ALL_EPISODES:
        dates.update({"": ALL_EPISODES[0]["published_at"], "episodes/": ALL_EPISODES[0]["published_at"]})
    urls = "".join(f"<url><loc>{absolute(p)}</loc>{f'<lastmod>{dates[p]}</lastmod>' if p in dates else ''}</url>" for p in SITEMAP)
    (OUT / "sitemap.xml").write_text(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n', encoding="utf-8", newline="\n")
    (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {absolute('sitemap.xml')}\n", encoding="utf-8", newline="\n")


# ------------------------------------------------------------------------------------------------ images


def optimise_images():
    from PIL import Image
    src, dst = ROOT / "assets-src", ROOT / "static" / "img"
    dst.mkdir(parents=True, exist_ok=True)
    for name in STILLS:                                            # 1920x1080 frames from the three approved style clips
        im = Image.open(src / "stills" / f"{name}.jpg").convert("RGB")
        for w in (800, 1600):
            im.resize((w, w * 9 // 16), Image.LANCZOS).save(dst / f"{name}-{w}.webp", quality=84, method=6)
    host = Image.open(src / "host" / "host-open-hands.png")        # the host as drawn in the approved Rome clip
    bg = Image.open(src / "host" / "rome-rooftops.png").convert("RGBA")
    bg = bg.resize((round(bg.width * 1080 / bg.height), 1080), Image.LANCZOS)
    card = bg.crop((400, 0, 1264, 1080))
    card.alpha_composite(host.crop((899, 0, 1763, 1080)))
    card.convert("RGB").save(dst / "analyzer-portrait.webp", quality=88, method=6)
    prof = Image.open(src / "brand" / "ANALYZER_PROFILE.png").convert("RGB")      # the channel's current YouTube avatar
    prof.resize((160, 160), Image.LANCZOS).save(dst / "analyzer-logo.webp", quality=90, method=6)
    prof.resize((400, 400), Image.LANCZOS).save(dst / "analyzer-profile.png", optimize=True)
    og = Image.open(src / "stills" / "rome-bargain.jpg").convert("RGB")
    og.resize((1200, 675), Image.LANCZOS).crop((0, 0, 1200, 630)).save(dst / "og-card.jpg", quality=88, optimize=True)
    for name, size in (("favicon.png", 64), ("apple-touch-icon.png", 180)):
        prof.resize((size, size), Image.LANCZOS).save(dst / name, optimize=True)


def episode_images():
    """Web sizes and the sharing card for each published episode's thumbnail. Remade only when the thumbnail itself changes."""
    from PIL import Image, ImageOps
    dst, book = ROOT / "static" / "img", ROOT / "data" / "thumbnails.json"
    done = json.loads(book.read_text(encoding="utf-8")) if book.exists() else {}
    keep = {}
    for old in dst.glob("ep-*"):
        if re.sub(r"-(800|1600|card)$", "", old.stem) not in APPROVED:
            old.unlink()
    for e in ALL_EPISODES:
        slug = e["slug"]
        made = [dst / f"ep-{slug}-800.webp", dst / f"ep-{slug}-1600.webp", dst / f"ep-{slug}-card.jpg"]
        srcs = [f for f in sorted((ROOT / "assets-src" / "thumbnails").glob(f"{slug}.*")) if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
        if len(srcs) > 1:
            sys.exit(f"two thumbnails for {slug}: " + ", ".join(f.name for f in srcs))
        if not srcs:
            if all(f.exists() for f in made):
                keep[slug] = done.get(slug, "")
            else:
                print(f"note: no thumbnail for {slug}; a title card is shown")
            continue
        keep[slug] = hashlib.sha1(srcs[0].read_bytes()).hexdigest()
        if keep[slug] == done.get(slug) and all(f.exists() for f in made):
            continue
        im = Image.open(srcs[0]).convert("RGB")
        for f, w in zip(made, (800, 1600)):
            ImageOps.fit(im, (w, w * 9 // 16), Image.LANCZOS).save(f, quality=84, method=6)
        ImageOps.fit(im, (1200, 675), Image.LANCZOS).save(made[2], quality=86, optimize=True)
    book.write_text(json.dumps(keep, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def measure_images():
    from PIL import Image
    for p in (ROOT / "static" / "img").glob("*"):
        with Image.open(p) as im:
            IMG_DIMS[p.name] = im.size


def verify():
    """Every link, picture and stylesheet the pages use must exist in docs."""
    bad = set()
    for f in OUT.rglob("*.html"):
        for u in re.findall(r'(?:src|href)="([^"]+)"', f.read_text(encoding="utf-8")) + [
                x.split()[0] for s in re.findall(r'srcset="([^"]+)"', f.read_text(encoding="utf-8")) for x in s.split(",")]:
            u = html.unescape(u).split("?")[0].split("#")[0]
            if not u or re.match(r"https?:|data:", u):
                continue
            target = OUT / u.lstrip("/") if u.startswith("/") else f.parent / u
            if not (target / "index.html" if target.is_dir() or u.endswith("/") else target).is_file():
                bad.add(f"{f.relative_to(OUT).as_posix()} -> {u}")
    if bad:
        sys.exit("missing files:\n - " + "\n - ".join(sorted(bad)))


def main():
    if "--images" in sys.argv:
        optimise_images()
    episode_images()
    measure_images()
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    shutil.copytree(ROOT / "static", OUT / "static")
    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    build_home()
    build_episodes()
    build_pages()
    build_404()
    build_sitemap()
    verify()
    print(f"built {len(SITEMAP)} pages into {OUT}")


if __name__ == "__main__":
    main()
