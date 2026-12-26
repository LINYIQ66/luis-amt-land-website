#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
inject_seo_and_sitemap.py — SEO / social-share post-processor for the
multi-language US Market Daily (美股日报) static pages on jialu.amt.land.

Run it at the END of the daily generator, after all language files for the day
have been written into the web root:

    python3 inject_seo_and_sitemap.py /var/www/jialu.amt.land

What it does (idempotent — safe to run any number of times):
  1. For every  us-market-YYYYMMDD.html (Chinese)  and
     us-market-YYYYMMDD-<lang>.html (en ja ko es id th vi):
       - <link rel="canonical">
       - <link rel="alternate" hreflang="..."> for every language version that
         exists for that date, plus hreflang="x-default"
       - <meta name="description">  (from the page's own .dek summary)
       - Open Graph: og:title og:description og:url og:type og:image
         og:image:width/height og:site_name og:locale (+ og:locale:alternate)
       - Twitter: twitter:card=summary_large_image, twitter:title/description/image
       - NewsArticle JSON-LD
     All injected tags live inside one marked block:
         <!-- seo-inject:start --> ... <!-- seo-inject:end -->
     On re-runs the block is replaced, never duplicated. Nothing else in the
     page (AdSense, styles, scripts, language bar) is modified. Tags that the
     generator itself already emits outside the block are not duplicated.
  2. Optionally (--archive) adds canonical/description/OG to us-market.html.
  3. Writes robots.txt (keeps an existing robots.txt, only adds the Sitemap line)
     and sitemap.xml with xhtml:link hreflang alternates.
  4. Writes fixed "latest" entry pages:
         us-market-latest.html (Chinese)  us-market-latest-<lang>.html
     Each is a tiny redirect page (meta refresh + JS + link) to the newest issue
     in that language (falls back to Chinese if that language is missing).
  5. Renders a 1200x630 OG preview card  og-us-market-YYYYMMDD.png  per date
     with Pillow (skipped with a warning if Pillow is missing, or if the PNG
     already exists, unless --force-og).

Only Python 3 standard library is required (Pillow optional, for the OG card).
Exit code 0 = success, 1 = error, 2 = finished but with validation warnings.
"""

import argparse
import datetime as dt
import glob
import html
import json
import os
import re
import sys
from html.parser import HTMLParser
from xml.sax.saxutils import escape as xml_escape

DEFAULT_BASE = "https://jialu.amt.land"
SITE_NAME = "US Equity Daily"
MARK_START = "<!-- seo-inject:start -->"
MARK_END = "<!-- seo-inject:end -->"
LATEST_MARK = "<!-- seo-latest-page -->"
ROBOTS_MARK = "# added by inject_seo_and_sitemap.py"

# suffix -> (hreflang, og:locale, label)
LANGS = [
    ("", "zh-CN", "zh_CN", "中文"),
    ("en", "en", "en_US", "English"),
    ("ja", "ja", "ja_JP", "日本語"),
    ("ko", "ko", "ko_KR", "한국어"),
    ("es", "es", "es_ES", "Español"),
    ("id", "id", "id_ID", "Bahasa Indonesia"),
    ("th", "th", "th_TH", "ไทย"),
    ("vi", "vi", "vi_VN", "Tiếng Việt"),
]
SUFFIXES = [s for s, _, _, _ in LANGS]
INFO = {s: (hl, loc, label) for s, hl, loc, label in LANGS}

ISSUE_RE = re.compile(r"^us-market-(\d{8})(?:-(en|ja|ko|es|id|th|vi))?\.html$")

ARCHIVE_TEXT = {
    "": ("美股日报 · 归档", "美股日报全部往期归档：每日美股收盘回顾，含三大指数、板块、跨资产与亚洲市场数据。"),
    "en": ("US Equity Daily · Archive", "Archive of every US Equity Daily issue: daily US market close review with major indexes, sectors, cross-asset and Asia market data."),
}


def log(msg):
    print(msg, flush=True)


def fname(date, suffix):
    return "us-market-%s%s.html" % (date, ("-" + suffix) if suffix else "")


def url_for(base, date, suffix):
    return "%s/%s" % (base, fname(date, suffix))


def attr(s):
    return html.escape(s or "", quote=True)


def clean_text(fragment):
    fragment = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", fragment)
    fragment = re.sub(r"(?i)<br\s*/?>", " ", fragment)
    # inline tags (<span>, <em>, <b>) must not introduce spaces, e.g. "+0.71%</span>;"
    fragment = re.sub(r"(?s)<[^>]+>", "", fragment)
    return re.sub(r"\s+", " ", html.unescape(fragment)).strip()


def truncate(text, limit):
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    # prefer ending on a sentence boundary if one is reasonably close
    best = max(cut.rfind(p) for p in ["。", "．", ". ", "! ", "? ", "！", "？"])
    if best >= int(limit * 0.6):
        return cut[: best + 1].strip()
    sp = cut.rfind(" ")
    if sp >= int(limit * 0.6):
        cut = cut[:sp]
    return cut.rstrip(" ,;:，、") + "…"


class _HeadCheck(HTMLParser):
    """Minimal well-formedness check of the tags we care about."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.head_open = self.head_close = 0
        self.html_lang = None
        self.errors = []

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.head_open += 1
        if tag == "html":
            self.html_lang = dict(attrs).get("lang")


def scan_issues(root):
    issues = {}  # date -> {suffix: filename}
    for path in glob.glob(os.path.join(root, "us-market-*.html")):
        name = os.path.basename(path)
        m = ISSUE_RE.match(name)
        if not m:
            continue
        date, suffix = m.group(1), m.group(2) or ""
        try:
            dt.datetime.strptime(date, "%Y%m%d")
        except ValueError:
            continue
        issues.setdefault(date, {})[suffix] = name
    return issues


def read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def write_if_changed(path, content, dry):
    old = None
    if os.path.exists(path):
        try:
            old = read(path)
        except UnicodeDecodeError:
            old = None
    if old == content:
        return False
    if not dry:
        tmp = path + ".tmp-seo"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    return True


def split_block(doc):
    """Return (doc_without_block, had_block)."""
    pat = re.compile(re.escape(MARK_START) + r".*?" + re.escape(MARK_END) + r"\n?", re.S)
    new, n = pat.subn("", doc)
    return new, n > 0


def page_meta(doc, suffix):
    t = re.search(r"(?is)<title[^>]*>(.*?)</title>", doc)
    title = clean_text(t.group(1)) if t else SITE_NAME
    h = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", doc)
    headline = clean_text(h.group(1)) if h else title
    if len(headline) > 110:
        headline = truncate(headline, 110)
    d = re.search(r'(?is)<p[^>]*class="[^"]*\bdek\b[^"]*"[^>]*>(.*?)</p>', doc)
    desc = clean_text(d.group(1)) if d else ""
    if not desc:
        md = re.search(r'(?is)<meta\s+name="description"\s+content="([^"]*)"', doc)
        desc = html.unescape(md.group(1)) if md else headline
    limit = 110 if suffix == "" else (120 if suffix in ("ja", "ko") else (160 if suffix == "th" else 200))
    return title, headline, truncate(desc, limit)


def extract_kpis(doc):
    """Pull index closes from the page's own embedded tape data (tapeItems).
    Older issues use single quotes and 3-tuples, newer ones double quotes."""
    out = {}
    m = re.search(r"tapeItems\s*=\s*\[(.*?)\]\s*;", doc, re.S)
    src = m.group(1) if m else doc
    num = r"-?(?:\d+\.?\d*|\.\d+)"
    pat = r"""\[\s*(?:'([^']+)'|"([^"]+)")\s*,\s*(%s)\s*,\s*(%s)\s*(?:,\s*(%s)\s*)?(?:\s*,\s*['"][^'"]*['"])?\s*\]""" % (num, num, num)
    for mm in re.finditer(pat, src):
        key = (mm.group(1) or mm.group(2)).upper().strip()
        # 4-tuples are [name, close, point_change, pct]; 3-tuples are [name, close, pct]
        pct = mm.group(5) if mm.group(5) is not None else mm.group(4)
        if key not in out:
            out[key] = (float(mm.group(3)), float(pct))
    return out


def build_block(base, date, suffix, versions, title, headline, desc, og_image, outside):
    hl, locale, _ = INFO[suffix]
    canon = url_for(base, date, suffix)
    lines = [MARK_START]
    low = outside.lower()

    def has(pattern):
        return re.search(pattern, low) is not None

    if not has(r'rel=["\']canonical["\']'):
        lines.append('<link rel="canonical" href="%s">' % attr(canon))
    if not has(r"hreflang="):
        for s in SUFFIXES:
            if s in versions:
                lines.append('<link rel="alternate" hreflang="%s" href="%s">' % (INFO[s][0], attr(url_for(base, date, s))))
        xd = "en" if "en" in versions else ("" if "" in versions else sorted(versions)[0])
        lines.append('<link rel="alternate" hreflang="x-default" href="%s">' % attr(url_for(base, date, xd)))
    if not has(r'name=["\']description["\']'):
        lines.append('<meta name="description" content="%s">' % attr(desc))
    if not has(r'name=["\']robots["\']'):
        lines.append('<meta name="robots" content="index,follow,max-image-preview:large">')

    og_title = headline or title
    og = [
        ("og:type", "article"),
        ("og:site_name", SITE_NAME),
        ("og:title", og_title),
        ("og:description", desc),
        ("og:url", canon),
        ("og:locale", locale),
    ]
    if og_image:
        og += [("og:image", og_image), ("og:image:width", "1200"), ("og:image:height", "630"),
               ("og:image:alt", "%s · %s-%s-%s" % (SITE_NAME, date[:4], date[4:6], date[6:]))]
    if not has(r'property=["\']og:'):
        for k, v in og:
            lines.append('<meta property="%s" content="%s">' % (k, attr(v)))
        for s in SUFFIXES:
            if s in versions and s != suffix:
                lines.append('<meta property="og:locale:alternate" content="%s">' % INFO[s][1])
    if not has(r'(name|property)=["\']twitter:'):
        lines.append('<meta name="twitter:card" content="%s">' % ("summary_large_image" if og_image else "summary"))
        lines.append('<meta name="twitter:title" content="%s">' % attr(og_title))
        lines.append('<meta name="twitter:description" content="%s">' % attr(desc))
        if og_image:
            lines.append('<meta name="twitter:image" content="%s">' % attr(og_image))

    if not has(r"application/ld\+json"):
        iso = "%s-%s-%s" % (date[:4], date[4:6], date[6:])
        ld = {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": headline,
            "description": desc,
            "inLanguage": hl,
            "datePublished": iso,
            "dateModified": iso,
            "mainEntityOfPage": {"@type": "WebPage", "@id": canon},
            "url": canon,
            "isAccessibleForFree": True,
            "author": {"@type": "Organization", "name": SITE_NAME, "url": base + "/"},
            "publisher": {"@type": "Organization", "name": SITE_NAME, "url": base + "/"},
        }
        if og_image:
            ld["image"] = [og_image]
        js = json.dumps(ld, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        lines.append('<script type="application/ld+json">%s</script>' % js)
    lines.append(MARK_END)
    return "\n".join(lines) + "\n"


def inject_issue(path, base, date, suffix, versions, og_image, dry, warnings):
    doc = read(path)
    body, _ = split_block(doc)
    if len(re.findall(r"(?i)</head\s*>", body)) != 1:
        warnings.append("%s: expected exactly one </head>, skipped" % os.path.basename(path))
        return False
    title, headline, desc = page_meta(body, suffix)
    block = build_block(base, date, suffix, versions, title, headline, desc, og_image, body)
    new = re.sub(r"(?i)</head\s*>", lambda m: block + m.group(0), body, count=1)
    # sanity: AdSense must be untouched
    ads_before = re.findall(r"(?is)<script[^>]*adsbygoogle[^>]*>.*?</script>", doc)
    ads_after = re.findall(r"(?is)<script[^>]*adsbygoogle[^>]*>.*?</script>", new)
    if ads_before != ads_after:
        warnings.append("%s: AdSense markup would change, skipped" % os.path.basename(path))
        return False
    return write_if_changed(path, new, dry)


def inject_archive(path, base, dry):
    doc = read(path)
    body, _ = split_block(doc)
    if len(re.findall(r"(?i)</head\s*>", body)) != 1:
        return False
    lang = re.search(r'(?i)<html[^>]*lang="([^"]+)"', body)
    lang = (lang.group(1) if lang else "zh-CN").lower()
    key = "en" if lang.startswith("en") else ""
    t = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    title = clean_text(t.group(1)) if t else ARCHIVE_TEXT[key][0]
    desc = ARCHIVE_TEXT[key][1]
    canon = base + "/us-market.html"
    lines = [MARK_START,
             '<link rel="canonical" href="%s">' % attr(canon),
             '<meta name="description" content="%s">' % attr(desc),
             '<meta property="og:type" content="website">',
             '<meta property="og:site_name" content="%s">' % SITE_NAME,
             '<meta property="og:title" content="%s">' % attr(title),
             '<meta property="og:description" content="%s">' % attr(desc),
             '<meta property="og:url" content="%s">' % attr(canon),
             '<meta name="twitter:card" content="summary">',
             MARK_END]
    block = "\n".join(lines) + "\n"
    new = re.sub(r"(?i)</head\s*>", lambda m: block + m.group(0), body, count=1)
    return write_if_changed(path, new, dry)


# ---------------------------------------------------------------- OG card
def _font(paths, size):
    from PIL import ImageFont
    for p in paths:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


SANS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]
SANS_B = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
          "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
MONO = ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]
MONO_B = ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"]


def make_og(path, date, kpis, headline, latin=True):
    from PIL import Image, ImageDraw
    W, H = 1200, 630
    navy, navy2, gs, ink_l = (11, 35, 65), (18, 50, 90), (115, 153, 198), (197, 211, 228)
    up, dn, gold = (88, 196, 138), (240, 110, 100), (168, 138, 74)
    img = Image.new("RGB", (W, H), navy)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 10], fill=gs)
    d.ellipse([W - 420, -300, W + 220, 340], outline=navy2, width=3)
    f_brand = _font(SANS_B, 30)
    f_date = _font(SANS, 28)
    f_lab = _font(SANS_B, 26)
    f_val = _font(MONO_B, 60)
    f_chg = _font(MONO_B, 34)
    f_small = _font(SANS, 24)
    f_head = _font(SANS, 27) if latin else _font(
        ["/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
         "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
         "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf"] + SANS, 27)

    d.rectangle([70, 62, 84, 76], fill=gs)
    d.text((98, 52), "US EQUITY DAILY", font=f_brand, fill=(255, 255, 255))
    iso = dt.datetime.strptime(date, "%Y%m%d")
    ds = iso.strftime("%B ") + str(iso.day) + iso.strftime(", %Y") + "  ·  Close"
    tw = d.textlength(ds, font=f_date)
    d.text((W - 70 - tw, 54), ds, font=f_date, fill=ink_l)
    d.line([70, 112, W - 70, 112], fill=navy2, width=2)

    cells = [("S&P 500", "S&P 500"), ("DOW", "DOW JONES"), ("NASDAQ", "NASDAQ"),
             ("SOX", "PHLX SEMIS"), ("VIX", "VIX"), ("UST 10Y", "UST 10Y")]
    cw, ch = 340, 176
    x0, y0 = 70, 132
    for i, (key, label) in enumerate(cells):
        cx = x0 + (i % 3) * (cw + 20)
        cy = y0 + (i // 3) * (ch + 16)
        d.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=14, fill=navy2)
        d.text((cx + 24, cy + 18), label, font=f_lab, fill=gs)
        if key in kpis:
            v, c = kpis[key]
            if key == "UST 10Y":
                val = "%.2f%%" % v
                chg = "yield"
                col = ink_l
            else:
                val = "{:,.2f}".format(v)
                chg = "%+.2f%%" % c
                col = up if c > 0 else (dn if c < 0 else ink_l)
            d.text((cx + 24, cy + 52), val, font=f_val, fill=(255, 255, 255))
            d.text((cx + 24, cy + 126), chg, font=f_chg, fill=col)
        else:
            d.text((cx + 24, cy + 70), "—", font=f_val, fill=ink_l)

    # headline (English if available), wrapped to 2 lines
    head = headline or ""
    lines, cur = [], ""
    if " " in head.strip():
        units, joiner = head.split(), " "
    else:
        units, joiner = list(head), ""
    for w in units:
        t = (cur + joiner + w) if cur else w
        if d.textlength(t, font=f_head) <= W - 140:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > 2:
        lines = lines[:2]
        lines[-1] = lines[-1].rstrip(" ,;:") + "…"
    yy = 532 if len(lines) <= 1 else 516
    for ln in lines:
        d.text((70, yy), ln, font=f_head, fill=ink_l)
        yy += 36
    foot = "jialu.amt.land   ·   ZH · EN · JA · KO · ES · ID · TH · VI"
    f_foot = _font(SANS, 22)
    d.text((70, 594), foot, font=f_foot, fill=gold)
    img.save(path, "PNG", optimize=True)


# ---------------------------------------------------------------- sitemap / robots / latest
def build_sitemap(base, issues, has_archive):
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"',
           '        xmlns:xhtml="http://www.w3.org/1999/xhtml">']
    if has_archive:
        out += ["  <url>", "    <loc>%s/us-market.html</loc>" % xml_escape(base), "  </url>"]
    for date in sorted(issues):
        versions = issues[date]
        iso = "%s-%s-%s" % (date[:4], date[4:6], date[6:])
        present = [s for s in SUFFIXES if s in versions]
        xd = "en" if "en" in versions else ("" if "" in versions else present[0])
        for s in present:
            out.append("  <url>")
            out.append("    <loc>%s</loc>" % xml_escape(url_for(base, date, s)))
            out.append("    <lastmod>%s</lastmod>" % iso)
            if len(present) > 1:
                for a in present:
                    out.append('    <xhtml:link rel="alternate" hreflang="%s" href="%s"/>' % (INFO[a][0], xml_escape(url_for(base, date, a))))
                out.append('    <xhtml:link rel="alternate" hreflang="x-default" href="%s"/>' % xml_escape(url_for(base, date, xd)))
            out.append("  </url>")
    out.append("</urlset>")
    return "\n".join(out) + "\n"


def build_robots(base, existing):
    sitemap_line = "Sitemap: %s/sitemap.xml" % base
    if existing is None:
        return "User-agent: *\nAllow: /\n\n%s\n%s\n" % (ROBOTS_MARK, sitemap_line)
    if re.search(r"(?im)^\s*sitemap:\s*%s\s*$" % re.escape(base + "/sitemap.xml"), existing):
        return existing
    sep = "" if existing.endswith("\n") or not existing else "\n"
    return existing + sep + "\n" + ROBOTS_MARK + "\n" + sitemap_line + "\n"


LATEST_LABEL = {
    "": ("最新一期美股日报", "正在跳转到最新一期美股日报…", "如果没有自动跳转，请点击这里"),
    "en": ("Latest US Equity Daily", "Redirecting to the latest US Equity Daily…", "If you are not redirected, click here"),
    "ja": ("最新の米国株日報", "最新の米国株日報へ移動しています…", "自動的に移動しない場合はこちらをクリック"),
    "ko": ("최신 미국 증시 일일 리포트", "최신 미국 증시 일일 리포트로 이동 중…", "자동으로 이동하지 않으면 여기를 클릭하세요"),
    "es": ("Último resumen diario de Wall Street", "Redirigiendo al último resumen diario…", "Si no se redirige, haga clic aquí"),
    "id": ("Laporan Harian Saham AS terbaru", "Mengalihkan ke laporan terbaru…", "Jika tidak dialihkan, klik di sini"),
    "th": ("รายงานตลาดหุ้นสหรัฐรายวันล่าสุด", "กำลังไปยังรายงานล่าสุด…", "หากไม่เปลี่ยนหน้าอัตโนมัติ คลิกที่นี่"),
    "vi": ("Báo cáo chứng khoán Mỹ mới nhất", "Đang chuyển đến báo cáo mới nhất…", "Nếu không tự chuyển, hãy nhấp vào đây"),
}


def build_latest(base, suffix, target_name, target_suffix):
    hl = INFO[target_suffix][0]
    label, msg, link = LATEST_LABEL[target_suffix]
    target = base + "/" + target_name
    return """<!doctype html>
<html lang="%(hl)s">
<head>
%(mark)s
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%(label)s | %(site)s</title>
<meta name="robots" content="noindex,follow">
<link rel="canonical" href="%(target)s">
<meta http-equiv="refresh" content="0; url=/%(tname)s">
<script>location.replace("/%(tname)s" + location.search + location.hash);</script>
<style>body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:#0b2341;color:#c5d3e4;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}a{color:#fff}</style>
</head>
<body><p>%(msg)s <a href="/%(tname)s">%(link)s</a></p></body>
</html>
""" % {"hl": hl, "mark": LATEST_MARK, "label": attr(label), "site": SITE_NAME, "target": attr(target),
       "tname": target_name, "msg": html.escape(msg), "link": html.escape(link)}


# ---------------------------------------------------------------- validation
def validate(root, issues, base, warnings):
    try:
        import xml.etree.ElementTree as ET
    except ImportError:
        return
    sm = os.path.join(root, "sitemap.xml")
    if os.path.exists(sm):
        try:
            ET.parse(sm)
        except ET.ParseError as e:
            warnings.append("sitemap.xml is not well-formed: %s" % e)
    for date, versions in issues.items():
        for s, name in versions.items():
            doc = read(os.path.join(root, name))
            if doc.count(MARK_START) != 1 or doc.count(MARK_END) != 1:
                warnings.append("%s: seo block count != 1" % name)
            for needle in ['rel="canonical"', 'name="description"', 'property="og:title"',
                           'property="og:image"', 'name="twitter:card"', "hreflang=", "application/ld+json"]:
                if needle not in doc:
                    warnings.append("%s: missing %s" % (name, needle))
            m = re.search(r'(?s)<script type="application/ld\+json">(.*?)</script>', doc)
            if m:
                try:
                    json.loads(m.group(1))
                except ValueError as e:
                    warnings.append("%s: JSON-LD invalid: %s" % (name, e))
            chk = _HeadCheck()
            try:
                chk.feed(doc)
            except Exception as e:  # pragma: no cover
                warnings.append("%s: parser error %s" % (name, e))
            if "adsbygoogle" not in doc:
                warnings.append("%s: AdSense script not found (was it there before?)" % name)


def main():
    ap = argparse.ArgumentParser(description="Inject SEO/OG tags, sitemap, robots, latest pages and OG cards for the US Market Daily.")
    ap.add_argument("webroot", help="directory that contains us-market-YYYYMMDD*.html")
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--archive", action="store_true", help="also add canonical/description/OG to us-market.html")
    ap.add_argument("--no-og", action="store_true", help="do not render OG card PNGs")
    ap.add_argument("--force-og", action="store_true", help="re-render OG cards even if they exist")
    ap.add_argument("--og-days", type=int, default=0, help="only render OG cards for the newest N dates (0 = all)")
    ap.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    a = ap.parse_args()

    root = os.path.abspath(a.webroot)
    base = a.base_url.rstrip("/")
    if not os.path.isdir(root):
        log("ERROR: webroot not found: %s" % root)
        return 1
    issues = scan_issues(root)
    if not issues:
        log("ERROR: no us-market-YYYYMMDD*.html files in %s" % root)
        return 1
    warnings = []
    dry = a.dry_run

    # OG cards first so pages can reference an image that exists
    og_ok = {}
    try:
        import PIL  # noqa: F401
        pil = True
    except ImportError:
        pil = False
    dates = sorted(issues)
    og_dates = dates[-a.og_days:] if a.og_days > 0 else dates
    for date in dates:
        png = os.path.join(root, "og-us-market-%s.png" % date)
        if not a.no_og and pil and date in og_dates and (a.force_og or not os.path.exists(png)):
            versions = issues[date]
            src_suffix = "en" if "en" in versions else ("" if "" in versions else sorted(versions)[0])
            src = read(os.path.join(root, versions[src_suffix]))
            zh = read(os.path.join(root, versions[""])) if "" in versions else src
            _, headline, _ = page_meta(src, src_suffix)
            kpis = extract_kpis(src) or extract_kpis(zh)
            try:
                if not dry:
                    make_og(png, date, kpis, headline, latin=(src_suffix not in ("", "ja", "ko", "th")))
                log("og card: og-us-market-%s.png" % date)
            except Exception as e:
                warnings.append("OG card for %s failed: %s" % (date, e))
        og_ok[date] = os.path.exists(png) or (dry and not a.no_og and pil)
    if not pil and not a.no_og:
        log("note: Pillow not installed; OG cards skipped (pip install pillow). Pages will use twitter:card=summary until a card exists.")

    changed = 0
    total = 0
    for date in dates:
        versions = issues[date]
        og_image = "%s/og-us-market-%s.png" % (base, date) if og_ok[date] else None
        for s, name in sorted(versions.items()):
            total += 1
            if inject_issue(os.path.join(root, name), base, date, s, versions, og_image, dry, warnings):
                changed += 1
    log("issues: %d dates, %d pages, %d updated" % (len(dates), total, changed))

    archive = os.path.join(root, "us-market.html")
    has_archive = os.path.exists(archive)
    if a.archive and has_archive and inject_archive(archive, base, dry):
        log("archive: us-market.html updated")

    # sitemap + robots
    if write_if_changed(os.path.join(root, "sitemap.xml"), build_sitemap(base, issues, has_archive), dry):
        log("sitemap.xml written")
    rp = os.path.join(root, "robots.txt")
    existing = read(rp) if os.path.exists(rp) else None
    if write_if_changed(rp, build_robots(base, existing), dry):
        log("robots.txt written")

    # latest pages
    newest = dates[-1]
    versions = issues[newest]
    n_latest = 0
    for s in SUFFIXES:
        ts = s if s in versions else ("" if "" in versions else sorted(versions)[0])
        target = versions[ts]
        out = os.path.join(root, "us-market-latest%s.html" % (("-" + s) if s else ""))
        if os.path.exists(out) and LATEST_MARK not in read(out):
            warnings.append("%s exists and was not generated by this script; left untouched" % os.path.basename(out))
            continue
        if write_if_changed(out, build_latest(base, s, target, ts), dry):
            n_latest += 1
    log("latest pages: newest issue %s, %d updated" % (newest, n_latest))

    if not dry:
        validate(root, issues, base, warnings)
    for w in warnings:
        log("WARNING: " + w)
    log("done%s" % (" (dry run)" if dry else ""))
    return 2 if warnings else 0


if __name__ == "__main__":
    sys.exit(main())
