"""Static site generator for The Animated Analyzer (Python 3 stdlib + Pillow for images).

    python build.py            # builds ./docs (what GitHub Pages serves)
    python build.py --images   # also re-makes the web images from assets-src/brand/

Content:
  site.json               site settings (name, base_url, YouTube channel)
  data/episodes.json      published episodes only (an episode appears once it has a youtube_id and status "published")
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
TODAY = SITE.get("build_date") or date.today().isoformat()
esc = html.escape

NAV = [("", "Home"), ("episodes/", "Episodes"), ("analyzer/", "Meet the Analyzer"), ("how-we-work/", "How we work"), ("about/", "About")]
YT_SVG = ('<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path fill="currentColor" d="M23 7.2a3 3 0 0 0-2.1-2.1C19 4.6 12 4.6 12 4.6s-7 0-8.9.5A3 3 0 0 0 1 7.2 '
          '31 31 0 0 0 .5 12a31 31 0 0 0 .5 4.8 3 3 0 0 0 2.1 2.1c1.9.5 8.9.5 8.9.5s7 0 8.9-.5a3 3 0 0 0 2.1-2.1 31 31 0 0 0 .5-4.8 31 31 0 0 0-.5-4.8ZM9.7 15.1V8.9l5.8 3.1-5.8 3.1Z"/></svg>')
# Only the channel's own branding ships: the banner, the profile picture and what is cut from them.
APPROVED = {"banner", "analyzer-logo", "analyzer-profile", "analyzer-welcome", "og-card", "favicon", "apple-touch-icon"} | set(SITE.get("approved_images", []))


def load(path: Path) -> dict:
    head, _, body = path.read_text(encoding="utf-8").partition("\n---\n")
    meta = json.loads(head)
    meta["body"] = body.strip()
    meta.setdefault("slug", path.stem)
    return meta


PAGES = [p for p in (load(f) for f in sorted((ROOT / "content" / "pages").glob("*.html"))) if not p.get("draft")]
EPISODES = [e for e in json.loads((ROOT / "data" / "episodes.json").read_text(encoding="utf-8"))["episodes"]
            if e.get("status") == "published" and e.get("youtube_id")]          # unpublished work is never listed
SITEMAP: list[str] = []
IMG_DIMS: dict[str, tuple[int, int]] = {}
CSS_V = hashlib.sha1((ROOT / "static" / "site.css").read_bytes()).hexdigest()[:8]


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
    body = body.replace("{{welcome}}", img(src, "analyzer-welcome.webp", "Will, drawn as the Animated Analyzer: smiling, in his black hoodie, with his hands open in welcome.", sizes="(min-width: 56rem) 26rem, 80vw"))
    body = body.replace("{{host}}", img(src, "analyzer-profile.webp", "Will, drawn as the Animated Analyzer: a cartoon host in a dark hoodie, smiling and holding up a yellow magnifying glass.", sizes="16rem"))
    body = body.replace("{{yt_buttons}}", yt_buttons())
    body = body.replace("{{yt}}", SITE["youtube_url"]).replace("{{root}}", rel(src, ""))
    return body


ORG = {"@context": "https://schema.org", "@type": "Organization", "name": SITE["name"], "slogan": SITE["tagline"]}


def org_ld():
    return dict(ORG, **{"@id": absolute("#org"), "url": absolute(""), "logo": absolute("static/img/analyzer-profile.png"), "sameAs": [SITE["youtube_url"]]})


def crumbs(items):
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": absolute(p)} for i, (p, n) in enumerate(items)]}


def page(path: str, title: str, description: str, body: str, nav: str = "-", jsonld: list | None = None, noindex=False,
         og_image="static/img/og-card.png", og_type="website") -> None:
    full = title if title == SITE["name"] else f"{title} | {SITE['name']}"
    canon = absolute(path)
    ld = "".join(f'<script type="application/ld+json">{json.dumps(j, ensure_ascii=False)}</script>' for j in (jsonld or []))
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
<meta name="theme-color" content="#ffffff">
<meta property="og:site_name" content="{esc(SITE['name'])}">
<meta property="og:type" content="{og_type}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:url" content="{canon}">
<meta property="og:image" content="{absolute(og_image)}">
<meta property="og:image:alt" content="The Animated Analyzer: a cartoon host with a yellow magnifying glass, and the tagline Big questions. Simple animations.">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="{rel(path, 'static/img/favicon.png')}" type="image/png">
<link rel="apple-touch-icon" href="{rel(path, 'static/img/apple-touch-icon.png')}">
<link rel="stylesheet" href="{rel(path, 'static/site.css')}?v={CSS_V}">
{ld}
</head>
<body>
<a class="skip" href="#main">Skip to the content</a>
<header class="top">
  <a class="brand" href="{rel(path, '')}" aria-label="{esc(SITE['name'])}, home">
    {img(path, 'analyzer-logo.webp', '', eager=True)}
    <span class="name"><span>The Animated</span> <span>Analyzer</span></span>
  </a>
  <nav aria-label="Main"><ul>{nav_html}</ul></nav>
</header>
<main id="main">
{body}
</main>
<footer class="site">
  <div class="cols">
    <div>
      <p class="f-name">{esc(SITE['name'])}</p>
      <p>{esc(SITE['tagline'])} Curiosity-driven animated explainers on YouTube.</p>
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
  <p class="fine">&copy; {TODAY[:4]} {esc(SITE['name'])}. {esc(SITE['tagline'])} Stay curious.</p>
</footer>
</body>
</html>
"""
    out = OUT / path / "index.html" if (path == "" or path.endswith("/")) else OUT / path
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    if not noindex:
        SITEMAP.append(path)


# ------------------------------------------------------------------------------------------------ episodes
YT_JS = """<script>
document.querySelectorAll('.video[data-yt]').forEach(function (box) {
  var b = box.querySelector('button');
  b.addEventListener('click', function () {
    var f = document.createElement('iframe');
    f.src = 'https://www.youtube-nocookie.com/embed/' + encodeURIComponent(box.dataset.yt) + '?autoplay=1&rel=0';
    f.title = b.getAttribute('aria-label').replace(' (loads YouTube)', '');
    f.allow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture';
    f.allowFullscreen = true; f.referrerPolicy = 'strict-origin-when-cross-origin';
    box.replaceChildren(f); f.focus();
  });
});
</script>"""


def ep_thumb(src, e):
    if e.get("thumbnail") and Path(e["thumbnail"]).stem in APPROVED:
        return img(src, e["thumbnail"], f"Illustration for {e['title']}", sizes="(min-width: 64rem) 30rem, 90vw")
    return f'<div class="titlecard"><strong>{esc(e["title"])}</strong></div>'


def ep_card(src, e):
    href = rel(src, f"episodes/{e['slug']}/")
    return (f'<article class="card"><a class="thumb" href="{href}" tabindex="-1" aria-hidden="true">{ep_thumb(src, e)}</a>'
            f'<p class="kicker">{esc(e.get("published_label", ""))}</p><h3><a href="{href}">{esc(e["title"])}</a></h3><p>{e.get("teaser", "")}</p></article>')


def coming_soon(src):
    return (f'<div class="empty"><div class="q" aria-hidden="true">?</div><div><h3>The first episode is on its way.</h3>'
            f'<p>Episodes appear here as soon as they are published on YouTube. Subscribe to hear about it first.</p>{yt_buttons()}</div></div>')


def build_episodes():
    src = "episodes/"
    body = [f'<p class="kicker">The episodes</p><h1>Episodes</h1>'
            f'<p class="dek">Each episode takes one big question and answers it with simple drawings and real evidence.</p>']
    body.append(f'<div class="grid">{"".join(ep_card(src, e) for e in EPISODES)}</div>' if EPISODES else coming_soon(src))
    page(src, "Episodes", f"Every published episode of {SITE['name']}: big questions, simple animations.", "\n".join(body), nav=src,
         jsonld=[crumbs([("", "Home"), (src, "Episodes")])])
    for e in EPISODES:
        build_episode(e)


def build_episode(e):
    src = f"episodes/{e['slug']}/"
    parts = [f'<p class="kicker"><a href="{rel(src, "episodes/")}">Episodes</a> &middot; {esc(e.get("published_label", ""))}</p>',
             f'<h1>{esc(e["title"])}</h1>',
             f'<div class="video" data-yt="{esc(e["youtube_id"])}"><button type="button" aria-label="Play {esc(e["title"])} (loads YouTube)">'
             f'{ep_thumb(src, e)}<span>Play the episode</span></button></div>'
             f'<noscript><p><a href="https://www.youtube.com/watch?v={esc(e["youtube_id"])}">Watch on YouTube</a></p></noscript>'
             f'<p class="small">The player loads from YouTube (privacy-enhanced mode) only when you press play.</p>',
             f'<div class="measure">{e.get("intro", "")}']
    if e.get("sources"):
        parts.append('<h2>Sources</h2><ul class="sources">' + "".join(f"<li>{s}</li>" for s in e["sources"]) + "</ul>")
    parts.append(f'{yt_buttons()}</div>{YT_JS}')
    ld = [crumbs([("", "Home"), ("episodes/", "Episodes"), (src, e["title"])]),
          {"@context": "https://schema.org", "@type": "VideoObject", "name": e["title"], "description": re.sub("<[^>]+>", "", e.get("teaser", ""))[:300],
           "thumbnailUrl": f"https://i.ytimg.com/vi/{e['youtube_id']}/hqdefault.jpg", "uploadDate": e.get("published_at"),
           "embedUrl": f"https://www.youtube-nocookie.com/embed/{e['youtube_id']}", "publisher": org_ld()}]
    page(src, e["title"], re.sub("<[^>]+>", "", e.get("teaser", "")), "\n".join(parts), nav="episodes/", jsonld=ld, og_type="video.other")


# ------------------------------------------------------------------------------------------------ pages
TOPICS = [("Prehistoric survival", "How early humans hunted, sheltered and stayed alive."),
          ("Forgotten civilizations", "The peoples and places that rarely make the textbooks."),
          ("Science", "Fascinating questions about how the world works."),
          ("What-ifs", "Realistic hypotheticals, worked through with real evidence.")]


def build_home():
    src = ""
    latest = (f'<div class="grid">{"".join(ep_card(src, e) for e in EPISODES[:3])}</div>'
              f'<p class="more"><a href="episodes/">All episodes</a></p>') if EPISODES else coming_soon(src)
    topics = "".join(f'<li><h3>{esc(t)}</h3><p>{esc(d)}</p></li>' for t, d in TOPICS)
    body = f"""<section class="hero" aria-labelledby="hero-h">
  <div class="hero-text">
    <h1 id="hero-h">Big questions.<br><span class="hl">Simple animations.</span></h1>
    <p class="lede">From prehistoric survival and forgotten civilizations to science and fascinating what-ifs, we explore the things you've always wondered about.</p>
    <p class="lede"><strong>Stay curious.</strong></p>
    {yt_buttons()}
  </div>
  <div class="hero-art">{img(src, 'analyzer-profile.webp', 'The Animated Analyzer: a cartoon host in a dark hoodie, smiling and holding up a yellow magnifying glass.', eager=True, sizes='(min-width: 56rem) 26rem, 80vw')}</div>
</section>
<section class="band" aria-labelledby="explore-h">
  <h2 id="explore-h">What we explore</h2>
  <ul class="topics">{topics}</ul>
</section>
<section aria-labelledby="eps-h">
  <h2 id="eps-h">Episodes</h2>
  {latest}
</section>
<section class="band split" aria-labelledby="meet-h">
  <div>{img(src, 'banner.webp', 'The channel banner: a woolly mammoth, the Analyzer with his magnifying glass, the channel name, and a column, a jar, a flask and a telescope.', sizes='(min-width: 56rem) 34rem, 90vw')}</div>
  <div>
    <h2 id="meet-h">Meet the Analyzer</h2>
    <p>Hey, I'm Will! Welcome to The Animated Analyzer!</p>
    <p><a href="analyzer/">Meet the Analyzer</a> &middot; <a href="how-we-work/">How we work</a></p>
  </div>
</section>"""
    ld = [dict(org_ld(), **{"description": SITE["description"]}),
          {"@context": "https://schema.org", "@type": "WebSite", "name": SITE["name"], "url": absolute(""), "publisher": {"@id": absolute("#org")}}]
    page(src, SITE["name"], SITE["description"], body, nav="", jsonld=ld)


def build_pages():
    for p in PAGES:
        src = p["path"]
        body = (f'<p class="kicker">{esc(p.get("kicker", SITE["name"]))}</p><h1>{esc(p["title"])}</h1>'
                + (f'<p class="dek">{esc(p["dek"])}</p>' if p.get("dek") else "") + (expand(src, p["body"]) if p.get("wide") else f'<div class="measure">{expand(src, p["body"])}</div>'))
        ld = [crumbs([("", "Home"), (src, p["title"])])]
        if p.get("ld_type"):
            ld.append({"@context": "https://schema.org", "@type": p["ld_type"], "name": p["title"], "url": absolute(src), "about": org_ld()})
        page(src, p["title"], p["description"], body, nav=p.get("nav", "-"), jsonld=ld)


def build_404():
    body = f"""<div class="measure center"><p class="kicker">Error 404</p><h1>We looked everywhere for this page.</h1>
<p>Even with the magnifying glass. It may have moved, or it may never have existed.</p>
<p><a href="{SITE['base_path']}">Back to the home page</a></p></div>"""
    page("404.html", "Page not found", "This page could not be found.", body, noindex=True)


def build_sitemap():
    urls = "".join(f"<url><loc>{absolute(p)}</loc><lastmod>{TODAY}</lastmod></url>" for p in SITEMAP)
    (OUT / "sitemap.xml").write_text(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n', encoding="utf-8")
    (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {absolute('sitemap.xml')}\n", encoding="utf-8")


# ------------------------------------------------------------------------------------------------ images


def optimise_images():
    from PIL import Image
    src, dst = ROOT / "assets-src" / "brand", ROOT / "static" / "img"
    dst.mkdir(parents=True, exist_ok=True)
    banner = Image.open(src / "ANALYZER_BANNER.png").convert("RGB")
    strip = banner.crop((0, 500, 2560, 940))                       # the drawn band; the rest of the banner is white margin
    for w in (800, 1600):
        strip.resize((w, round(strip.height * w / strip.width)), Image.LANCZOS).save(dst / f"banner-{w}.webp", quality=88, method=6)
    prof = Image.open(src / "ANALYZER_PROFILE.png").convert("RGB")      # the channel avatar (the org's profile picture)
    prof.resize((160, 160), Image.LANCZOS).save(dst / "analyzer-logo.webp", quality=90, method=6)
    for w in (800,):
        prof.save(dst / "analyzer-profile.webp", quality=88, method=6)
    prof.resize((400, 400), Image.LANCZOS).save(dst / "analyzer-profile.png", optimize=True)
    wel = Image.open(src / "ANALYZER_WELCOME.png").convert("RGB")     # the Meet page still, drawn from the ep1 host rig (open eyes, no glass)
    wel.save(dst / "analyzer-welcome.webp", quality=88, method=6)
    og = Image.new("RGB", (1200, 630), (255, 255, 255))
    band = banner.crop((0, 470, 2560, 960)); band = band.resize((1200, round(band.height * 1200 / band.width)), Image.LANCZOS)
    og.paste(band, (0, (630 - band.height) // 2))
    og.save(dst / "og-card.png", optimize=True)
    for name, size in (("favicon.png", 64), ("apple-touch-icon.png", 180)):
        prof.resize((size, size), Image.LANCZOS).save(dst / name, optimize=True)


def measure_images():
    from PIL import Image
    for p in (ROOT / "static" / "img").glob("*"):
        with Image.open(p) as im:
            IMG_DIMS[p.name] = im.size


def main():
    if "--images" in sys.argv:
        optimise_images()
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
    print(f"built {len(SITEMAP)} pages into {OUT}")


if __name__ == "__main__":
    main()
