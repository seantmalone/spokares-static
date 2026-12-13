#!/usr/bin/env python3
"""Checks the built site.

Usage: check_site.py <public-dir> [--base /prefix] [--preview | --live]
                     [--facts path/to/facts.yaml] [--stage N]

--base     the path prefix the site was built for (GitHub Pages preview:
           /spokares-static). Every internal address must start with it.
--preview  (the default) every page must carry <meta name="robots" content="noindex">.
--live     no page may carry it (the build for spokares.org itself).
--facts    the facts file the site was built from (default: site/data/facts.yaml
           beside this script). The checker reads the contact address, the
           hosted files and their versions from it.
--repoint  a redirect table (site/tools/redirects/repoint.csv): every
           new_target in it must exist in the built site. build.sh passes it.
--stage    only for building the site task by task: which of the named PAGES
           must exist yet (1 shell 2 facts 3 home 4 how 5 about 6 members
           7 resources, the default).

Every other check runs on every *.html file (and every *.css file, and every
hosted file under files/) under <public-dir>. Standard library only. Prints
one line per problem and exits 1 if there are any.

Self-test: python3 site/tools/test_check_site.py
"""
import csv
import datetime
import html
import io
import os
import re
import sys
import zipfile
import zlib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_data  # noqa: E402  (same folder; standard library only)

USAGE = ("usage: check_site.py <public-dir> [--base /prefix] [--preview | --live] "
         "[--facts facts.yaml] [--repoint repoint.csv] [--stage 1-7]")
PAGES = {
    "index.html": 3,
    "how-it-works/index.html": 4,
    "about/index.html": 5,
    "members/index.html": 6,
    "resources/index.html": 7,
    "404.html": 1,
}
# Where each page's words come from, for the messages about page text.
SOURCES = {
    "index.html": "site/content/_index.md or site/data/facts.yaml",
    "how-it-works/index.html": "site/content/how-it-works.md or site/data/facts.yaml",
    "about/index.html": "site/content/about.md or site/data/facts.yaml",
    "members/index.html": "site/content/members.md or site/data/facts.yaml",
    "resources/index.html": "site/content/resources.md or site/data/resources.yaml",
    "404.html": "site/layouts/404.html",
}
REMOVED_PATHS = ["members/exercises", "members/documents", "docs", "search"]
SITE_DOMAIN = check_data.SITE_DOMAIN
FILES_AUTHOR = "Spokane County ARES-ACS"

STALE = ("goes out of date: the site is edited about once a year, so it must not say "
         "when something will happen or when it was last checked; say what is true all year, or leave it out")
EMPTY_ROLE = "leave an empty position out of facts.yaml instead of announcing it"
SCHEDULE = "schedules are kept on the members' group, not on the site"
# Removed wording, matched as whole words, ignoring case, against the page's
# text with all whitespace folded to one space and tags removed.
FORBIDDEN = {
    "schedule as of": STALE, "last reviewed": STALE, "being recovered": STALE,
    "new website": STALE, "this week": STALE, "next up": STALE,
    "later this season": STALE, "not posted yet": STALE, "coming soon": STALE,
    "posted soon": STALE, "available soon": STALE, "ready soon": STALE,
    "volunteer needed": EMPTY_ROLE, "open position": EMPTY_ROLE, "position open": EMPTY_ROLE,
    "position is vacant": EMPTY_ROLE, "vacant position": EMPTY_ROLE, "position available": EMPTY_ROLE,
    "vacancy": EMPTY_ROLE,
    "net control schedule": SCHEDULE,
}
FORBIDDEN_RE = [(re.compile(r"(?<![\w-])" + re.escape(k).replace(r"\ ", r"\s+") + r"(?![\w-])", re.I), k, why)
                for k, why in FORBIDDEN.items()]
# "Next:" as a label, and "Soon" as a label on its own ("Soon", "(soon)", "Soon:").
LABELS = [(re.compile(r"(?i)\bnext:\s"), "Next:", STALE),
          (re.compile(r"(?i)\(soon\)"), "Soon", STALE)]
# Class and path tokens, matched in the raw HTML.
FORBIDDEN_RAW = ["needs-verify", "data-verify", "wp-block-navigation", "wp-content", "wp-includes"]
# Words that mark an unfilled position, inside the leadership tables.
PLACEHOLDER = check_data.PLACEHOLDER
FACTCHECK = ["147.300", "100 Hz", "8:00 PM", "Second Saturday", "Third Thursday",
             "1121 W Gardner Ave", "W7TSC", "info@spokares.org"]
# Elements and attributes the site never uses; any of them is a sign of
# pasted or injected HTML.
BANNED_TAGS = {"base", "form", "iframe", "object", "embed", "animate", "set", "frame", "frameset",
               "applet", "portal"}
# Files that are documents: only the listed hosted files may ship.
DOC_EXT = {".doc", ".docx", ".pdf", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf", ".zip"}
DANGEROUS_SCHEME = re.compile(r"^(?:javascript|vbscript|data):", re.I)

DASH = "\\-\u2010‑‒–—−"
SEP = f"[{DASH}.\\s]"
# North American numbers: area code and exchange start 2-9. (509) 555-1234,
# 509-555-1234, 509.555.1234, 509 555 1234, 509–555–1234, +1 509 555 1234,
# 5095551234 and 555-1234. Frequencies, offsets, times, years, ZIPs, form
# numbers and FCC Registration Numbers (0012345678) do not have these shapes.
PHONE = re.compile(
    rf"(?<![\d.])(?:\+?1{SEP}?)?(?:\([2-9]\d\d\)\s?|[2-9]\d\d{SEP})[2-9]\d\d{SEP}\d{{4}}(?![\d])"
    rf"|(?<![\d.])1?[2-9]\d\d[2-9]\d{{6}}(?!\d)"
    rf"|(?<![\d.{DASH}])[2-9]\d\d[{DASH}]\d{{4}}(?![\d{DASH}])"
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NOT_EMAIL_TLDS = {"png", "jpg", "jpeg", "gif", "webp", "avif", "svg", "ico"}
# For the best-effort scan of PDF bytes: only addresses with a real-looking ending.
PDF_EMAIL = re.compile(rb"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*"
                       rb"\.(?:com|org|net|gov|edu|mil|us|io|info|biz|co)\b")

_MONTHS_BUT_MAY = (r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|June?|July?"
                   r"|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?")
MONTH = rf"(?:{_MONTHS_BUT_MAY}|May)"
WEEKDAY = (r"(?:Mon(?:day)?|Tue(?:s(?:day)?)?|Wed(?:nesday)?|Thu(?:r(?:s(?:day)?)?)?|Fri(?:day)?"
           r"|Sat(?:urday)?|Sun(?:day)?)")
ORD = r"\d{1,2}(?:st|nd|rd|th)"
# Day ordinals in words ("eighteenth", "twenty-first"), matched with a month.
_ORDW1 = (r"first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|thirteenth"
          r"|fourteenth|fifteenth|sixteenth|seventeenth|eighteenth|nineteenth|twentieth|thirtieth")
ORDW = rf"(?:(?:twenty|thirty)[-\s](?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)|{_ORDW1})"
# Printed dates, a safety net for the common forms: a month and a day in any
# capitals ("November 7", "nov 7", "NOV. 7", "Dec-18", "18-Dec", "27 June"), a
# weekday with a date ("Sat, Oct 10", "Thursday the 18th"), an ordinal near a
# month ("the 21st this December"), a day in words ("December the
# eighteenth"), and numbers only with a year (11/14/2026, 12.18.26,
# 2026-11-14). A bare 1/2 or 3-4 is a fraction, ratio or size, not a date.
# Month + past year ("August 2023") and bare years are history, not dates.
# A month in any capitals, except that "may" in lower case is the verb.
_MI = f"(?:(?i:{_MONTHS_BUT_MAY})|May|MAY)"
DATE = re.compile(
    rf"\b{WEEKDAY},?\s+{_MI}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b"
    rf"|\b{WEEKDAY},?\s+\d{{1,2}}/\d{{1,2}}\b"
    rf"|\b{_MI}\.?(?:\s+|-)\d{{1,2}}(?:st|nd|rd|th)?(?![\d:])"
    rf"|(?<![\d.-])\b\d{{1,2}}(?:st|nd|rd|th)?(?:\s+of\s+|\s+|-){_MI}\b"
    rf"|\b{WEEKDAY}\s+(?:the\s+)?{ORD}\b"
    rf"|\b{ORD}\b[^.;!?|]{{0,25}}?\b{MONTH}\b"
    rf"|\b{MONTH}\b[^.;!?|]{{0,25}}?\b{ORD}\b"
    rf"|\b{MONTH}\.?\s+(?:the\s+)?(?i:{ORDW})\b"
    rf"|\b(?i:{ORDW})\s+(?:day\s+)?of\s+{MONTH}\b"
    r"|\b\d{4}([-/.])\d{1,2}\1\d{1,2}\b"
    r"|(?<![\w/.-])(?:0?[1-9]|[12]\d|3[01])([-/.])(?:0?[1-9]|[12]\d|3[01])\2(?:\d{4}|\d{2})(?![\d/.-]?\d)"
)
# A rule, not a date: an ordinal, a weekday (or weekend, week), "in" or "of",
# and a month: "the 1st Sunday in May", "4th full weekend of June".
RULE = re.compile(rf"\b(?:{ORD}|(?i:first|second|third|fourth|fifth|last))\s+(?:full\s+)?"
                  rf"(?:{WEEKDAY}|weekend|week)s?\s+(?:in|of)\s+(?:the\s+month\s+of\s+)?{MONTH}\b")
MONTH_YEAR = re.compile(rf"\b{MONTH}\.?,?\s+((?:19|20)\d\d)\b")
# A date is allowed only as a hosted file's version, written exactly as in
# facts.yaml, in the same block (list item, paragraph, table cell…) as a link
# to that file under /files/.
DATE_BLOCKS = {"li", "p", "td", "th", "dd", "dt", "figcaption", "caption",
               "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "div", "section",
               "main", "body"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
        "source", "track", "wbr"}
TEXT_ATTRS = ("alt", "title", "aria-label", "placeholder", "data-copy-text")
CSS_URL = re.compile(r"""url\(\s*(['"]?)(.*?)\1\s*\)|@import\s+(['"])(.*?)\3""", re.S)


def norm(s):
    return re.sub(r"\s+", " ", s)


def context(text, m, width=45):
    a, b = max(0, m.start() - width), min(len(text), m.end() + width)
    return ("…" if a else "") + text[a:b].strip() + ("…" if b < len(text) else "")


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids, self.dup_ids, self.links, self.loads, self.text = set(), [], [], [], []
        self.attr_text = []   # attribute values people read or copy
        self.attr_all = []    # every attribute value (for the e-mail check)
        self.attr_phone = []  # attributes that could carry a phone number (not SVG geometry)
        self.banned = []      # (what, detail)
        self.styles = 0
        self.h1 = 0
        self.title = ""
        self.lang = None
        self.description = None
        self.robots = []
        self._in_title = False
        self._skip = 0
        self._stack = []          # open elements: [tag, block_id, is_roles]
        self._block = 0
        self.block_links = {}     # block_id -> hrefs inside it
        self.block_text = {}      # block_id -> its own text, for the date check
        self.roles_text = []      # text inside the leadership tables (figure.roles)

    def _blocks(self):
        return [b for _, b, _ in self._stack if b is not None]

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if a.get("id"):
            if a["id"] in self.ids:
                self.dup_ids.append(a["id"])
            self.ids.add(a["id"])
        if "style" in a:
            self.styles += 1
        if tag in BANNED_TAGS:
            self.banned.append((f"<{tag}>", ""))
        # A JSON-LD block is data for search engines, not code; any other
        # script must come from a file.
        if tag == "script" and not a.get("src") and a.get("type", "").lower() != "application/ld+json":
            self.banned.append(("an inline <script> (without src)", ""))
        if tag in ("image", "use"):
            ref = a.get("href") or a.get("xlink:href") or ""
            u = urlparse(ref.strip())
            if u.scheme or u.netloc:
                self.banned.append((f"an outside address on an SVG <{tag}>", ref[:60]))
        if "ping" in a:
            self.banned.append(("the ping= attribute", a["ping"][:60]))
        if tag == "meta" and "http-equiv" in a:
            self.banned.append(("<meta http-equiv>", a["http-equiv"]))
        for k, v in a.items():
            self.attr_all.append(v)
            if k.startswith("on"):
                self.banned.append((f"the event handler {k}=", v[:40]))
            clean = re.sub(r"[\s\x00-\x1f]", "", v)
            if DANGEROUS_SCHEME.match(clean) and not (k == "content" and tag == "meta"):
                self.banned.append((f"a {clean.split(':')[0].lower()}: value in {k}=", v[:40]))
            if k in TEXT_ATTRS:
                self.attr_text.append(v)
            if k in TEXT_ATTRS + ("href", "content", "value"):
                self.attr_phone.append(v)
        if tag == "html":
            self.lang = a.get("lang")
        if tag == "h1":
            self.h1 += 1
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            name = a.get("name", "").lower()
            if name == "description":
                self.description = a.get("content", "")
                self.attr_text.append(self.description)
            if name == "robots":
                self.robots.append(a.get("content", "").lower())
        if tag == "style":
            self.styles += 1
        if tag in ("script", "style"):
            self._skip += 1
        if tag in ("a", "area") and "href" in a:
            self.links.append(a["href"])
            for b in self._blocks():
                self.block_links.setdefault(b, []).append(a["href"])
        if a.get("src") and tag in ("script", "img", "source", "iframe", "video",
                                    "audio", "track", "embed", "input"):
            self.loads.append(a["src"])
        if a.get("poster") and tag == "video":
            self.loads.append(a["poster"])
        if a.get("data") and tag == "object":
            self.loads.append(a["data"])
        if "srcset" in a or "imagesrcset" in a:
            for part in (a.get("srcset", "") + "," + a.get("imagesrcset", "")).split(","):
                url = part.strip().split(" ")[0] if part.strip() else ""
                if url:
                    self.loads.append(url)
        # rel="canonical" names the page's own address; the browser never loads it.
        if tag == "link" and a.get("href") and a.get("rel", "").lower() != "canonical":
            self.loads.append(a["href"])
        if tag in VOID:
            return
        roles = "roles" in a.get("class", "").split() or any(r for _, _, r in self._stack)
        self._block += 1
        self._stack.append([tag, self._block if tag in DATE_BLOCKS else None, roles])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self._stack:
            self._stack.pop()

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in ("script", "style"):
            self._skip -= 1
        if tag in VOID:
            return
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                del self._stack[i:]
                break

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.text.append(data)
            blocks = self._blocks()
            b = blocks[-1] if blocks else 0
            self.block_text[b] = self.block_text.get(b, "") + data
            if self._stack and self._stack[-1][2]:
                self.roles_text.append(data)


def parse_args(argv):
    opts = {"root": None, "stage": 7, "base": "", "mode": "preview", "facts": None, "repoint": None}
    it = iter(argv)
    for a in it:
        if a in ("--stage", "--base", "--facts", "--repoint"):
            v = next(it, None)
            if v is None:
                sys.exit(f"check_site.py: {a} needs a value. {USAGE}")
            if a == "--stage":
                if not (v.isdigit() and 1 <= int(v) <= 7):
                    sys.exit(f"check_site.py: --stage must be a number from 1 to 7, not {v!r}. {USAGE}")
                opts["stage"] = int(v)
            elif a == "--base":
                if v and not v.startswith("/"):
                    sys.exit(f"check_site.py: --base must start with a slash, like /spokares-static. {USAGE}")
                opts["base"] = v.rstrip("/")
            elif a == "--repoint":
                opts["repoint"] = Path(v)
                if not opts["repoint"].is_file():
                    sys.exit(f"check_site.py: {v} is not a file. {USAGE}")
            else:
                opts["facts"] = Path(v)
        elif a in ("--preview", "--live"):
            opts["mode"] = a[2:]
        elif a.startswith("-"):
            sys.exit(f"check_site.py: unknown option {a}. {USAGE}")
        elif opts["root"] is None:
            opts["root"] = Path(a)
        else:
            sys.exit(f"check_site.py: give one folder to check. {USAGE}")
    if opts["root"] is None:
        sys.exit(USAGE)
    if not opts["root"].is_dir():
        sys.exit(f"check_site.py: {opts['root']} is not a folder; build the site first. {USAGE}")
    if opts["facts"] is None:
        opts["facts"] = Path(__file__).resolve().parent.parent / "data" / "facts.yaml"
    return opts


def read_facts(path):
    """Returns (allowed e-mail addresses, {file name: version}, the members'
    group address, problems)."""
    try:
        facts = check_data.strip(check_data.load(path))
    except check_data.DataError as e:
        return set(), None, "", [f"cannot read the facts file: {e}"]
    problems, emails, files = [], set(), {}
    email = (facts.get("contact") or {}).get("email") if isinstance(facts.get("contact"), dict) else None
    if not isinstance(email, str) or not re.fullmatch(rf"[a-z0-9._%+-]+@{re.escape(SITE_DOMAIN)}", email):
        problems.append(f"{path}: contact.email must be an address at {SITE_DOMAIN}, not {email!r}")
    else:
        emails.add(email)
    for item in facts.get("files") or []:
        if isinstance(item, dict) and isinstance(item.get("file"), str):
            files[item["file"]] = item.get("version") if isinstance(item.get("version"), str) else ""
    group = facts.get("groupsio") if isinstance(facts.get("groupsio"), str) else ""
    return emails, files, group, problems


CLEAN_WORD = ("in Word accept all changes, delete all comments, and remove personal information from the file's "
              "properties (Word for Windows: File › Info › Check for Issues › Inspect Document; Word for Mac: "
              "Tools › Protect Document › Remove personal information on save), then save and upload again")
# Names that are not a person: the group's own, and what Word writes in place
# of a name after "remove personal information".
ANONYMOUS = ("", FILES_AUTHOR, "Author")


def docx_people(z):
    """Problems with names a Word file carries: tracked changes, comments,
    authors of either, the people list, Company and Manager."""
    out, names = [], set()
    for n in z.namelist():
        if not n.endswith(".xml"):
            continue
        t = z.read(n).decode("utf-8", "replace")
        for k, v in re.findall(r'\b(w:author|w15:author|w15:userId|w:initials)="([^"]*)"', t):
            v = html.unescape(v).strip()
            if v not in ANONYMOUS and k != "w:initials":
                names.add(v)
        if re.search(r"<w:(?:ins|del|moveFrom|moveTo)\b", t):
            out.append(f"has tracked changes; {CLEAN_WORD}")
        # A comment itself; the parts that list comments may stay behind empty.
        if re.search(r"<w:comment[\s>/]", t):
            out.append(f"has comments; {CLEAN_WORD}")
        if n == "docProps/app.xml":
            for k in ("Company", "Manager"):
                m = re.search(rf"<{k}>([^<]*)</{k}>", t)
                if m and html.unescape(m.group(1)).strip():
                    out.append(f"the document's {k} is {html.unescape(m.group(1)).strip()!r}; {CLEAN_WORD}")
    if names:
        out.append(f"names a person ({', '.join(sorted(names))}); {CLEAN_WORD}")
    return sorted(set(out), key=out.index)


TEXT_PART = re.compile(r"word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml"
                       r"|word/_rels/[^/]+\.rels|docProps/[^/]+\.xml")


def docx_text(path, depth=0):
    """Text and metadata of a Word file: (text, {creator, lastModifiedBy}, error).
    The text includes the properties (title, keywords, description, custom
    ones), image alt text, link targets and any Word file embedded in it."""
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        return "", {}, "is not a readable Word document"
    out, meta = [], {"people": docx_people(z)}
    for n in z.namelist():
        if re.fullmatch(r"word/embeddings/[^/]+\.docx", n) and depth < 2:
            out.append(docx_text(io.BytesIO(z.read(n)), depth + 1)[0])
            continue
        if not TEXT_PART.fullmatch(n):
            continue
        t = z.read(n).decode("utf-8", "replace")
        if n == "docProps/core.xml":
            for k in ("dc:creator", "cp:lastModifiedBy"):
                m = re.search(rf"<{k}>([^<]*)</{k}>", t)
                meta[k] = html.unescape(m.group(1)).strip() if m else ""
        if n.endswith(".rels"):
            out.append(" ".join(unquote(x) for x in re.findall(r'Target="([^"]*)"', t)))
            continue
        out.append(html.unescape(" ".join(re.findall(r'\b(?:descr|title)="([^"]*)"', t))))
        t = re.sub(r"</w:p>|<w:br/>|<w:tab/>", "\n", t)
        # In the document a word may be split over several runs, so tags join
        # with nothing; in the properties each field is its own value.
        out.append(html.unescape(re.sub(r"<[^>]+>", " " if n.startswith("docProps/") else "", t)))
    return "\n".join(out), (meta if depth == 0 else {}), None


# Streams that are not page text: embedded fonts and images.
PDF_NOT_TEXT = re.compile(rb"/Length[123]\b|/Subtype\s*/(?:Type1C|CIDFontType0C|OpenType|Image|XML)\b")


def pdf_parts(path, text_only=False):
    """The whole file, then each stream: Flate streams decompressed, unfiltered
    ones as they are. Other filters (ASCII85, LZW...) and encryption are not
    read; that is why every PDF gets a notice. text_only leaves out the
    streams that cannot hold page text (fonts, images, XMP)."""
    b = path.read_bytes()
    parts = [b]
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", b, re.S):
        head = b[max(0, m.start() - 400):m.start()]
        head = head[head.rfind(b" obj") + 1:]
        if text_only and PDF_NOT_TEXT.search(head):
            continue
        try:
            parts.append(zlib.decompress(m.group(1)))
        except zlib.error:
            if b"/Filter" not in head:
                parts.append(m.group(1))
    return parts


def pdf_emails(parts):
    """Best effort: e-mail addresses in a PDF's bytes and its deflated streams."""
    found = set()
    for p in parts:
        found |= {e.decode("ascii", "replace").lower() for e in PDF_EMAIL.findall(p)}
    return found


PDF_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


def pdf_literal(raw):
    """The bytes of a PDF (literal string) body: escapes and line continuations undone."""
    def sub(m):
        e = m.group(1)
        if e[:1].isdigit():
            return bytes([int(e, 8) & 0xFF])
        if e in (b"\r\n", b"\r", b"\n"):
            return b""
        return PDF_ESCAPES.get(e, e)
    return re.sub(rb"\\([0-7]{1,3}|\r\n|.)", sub, raw, flags=re.S)


def pdf_page_text(parts):
    """Best effort: the text a page shows with plain (literal) strings, from
    the Tj, ' , " and TJ operators of the streams. Text kept as glyph numbers
    (<hex> strings with an embedded font) cannot be read this way."""
    out = []
    for p in parts[1:]:
        for m in re.finditer(rb"\(((?:\\.|[^\\)])*)\)\s*(?:Tj|'|\")|\[((?:\\.|[^\]\\])*)\]\s*TJ", p, re.S):
            if m.group(1) is not None:
                out.append(pdf_literal(m.group(1)))
            else:
                out.append(b"".join(pdf_literal(x) for x in re.findall(rb"\(((?:\\.|[^\\)])*)\)", m.group(2), re.S)))
    return b" ".join(out).decode("latin-1")


def pdf_text_string(raw):
    """A PDF string: (literal) or <hex>, UTF-16BE when it starts with a byte-order mark."""
    if raw.startswith(b"<"):
        try:
            data = bytes.fromhex(raw[1:-1].decode("ascii"))
        except ValueError:
            return ""
    else:
        data = pdf_literal(raw[1:-1])
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", "replace")
    return data.decode("latin-1")


PDF_STRING = rb"\((?:\\.|[^\\)])*\)|<[0-9A-Fa-f\s]*>"


def pdf_authors(parts):
    """Best effort: the Author of the Info dictionary (written in place or as
    a reference to another object) and the XMP creators, as elements or as
    attributes."""
    found = set()
    whole = parts[0]
    for p in parts:
        for m in re.finditer(rb"/Author\s*(" + PDF_STRING + rb"|(\d+)\s+(\d+)\s+R)", p):
            if m.group(2):
                obj = re.search(rb"(?<!\d)" + m.group(2) + rb"\s+" + m.group(3) + rb"\s+obj\s*(" + PDF_STRING + rb")",
                                whole)
                if obj:
                    found.add(pdf_text_string(obj.group(1)).strip())
            else:
                found.add(pdf_text_string(m.group(1)).strip())
        for m in re.finditer(rb"<(dc:creator|pdf:Author)>(.*?)</\1>", p, re.S):
            for li in re.findall(rb"<rdf:li[^>]*>(.*?)</rdf:li>", m.group(2), re.S) or [m.group(2)]:
                found.add(html.unescape(li.decode("utf-8", "replace")).strip())
        for m in re.finditer(rb"\b(?:dc:creator|pdf:Author)\s*=\s*([\"'])(.*?)\1", p, re.S):
            found.add(html.unescape(m.group(2).decode("utf-8", "replace")).strip())
    return {a for a in found if a not in ANONYMOUS}


PDF_NOTE = ("only a PDF's author fields can be checked; open it and make sure it holds no personal contact "
            "details")


def main():
    o = parse_args(sys.argv[1:])
    root, stage, base, mode = o["root"], o["stage"], o["base"], o["mode"]
    problems, notes = [], []
    pages = {}
    allowed_emails, files_listed, groups_io, fp = read_facts(o["facts"])
    problems += fp
    versions = sorted({v for v in (files_listed or {}).values() if v}, key=len, reverse=True)
    this_year = datetime.date.today().year

    def local(path, where, what):
        """Strip the base path from an internal address; complain if it is missing."""
        if not base or not path.startswith("/"):
            return path
        if path == base or path.startswith(base + "/"):
            return path[len(base):] or "/"
        problems.append(f"{where}: {what} is not under {base}/: {path}")
        return path

    def own_file_link(href):
        u = urlparse(href.strip())
        if u.scheme or u.netloc or not u.path.startswith("/"):
            return False
        p = u.path[len(base):] if base and u.path.startswith(base + "/") else u.path
        return p.startswith("/files/")

    missing_pages = set()
    for rel, need in PAGES.items():
        if not (root / rel).is_file() and stage >= need:
            missing_pages.add(rel)
            src = SOURCES.get(rel, "").split(" or ")[0]
            problems.append(f"missing page: {rel} (from {src}); put that file back" if src else f"missing page: {rel}")

    for f in sorted(root.rglob("*.html")):
        rel = f.relative_to(root).as_posix()
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            problems.append(f"{rel}: is not UTF-8 text")
            continue
        p = Page()
        p.feed(text)
        p.close()
        pages[rel] = p

    for rel in REMOVED_PATHS:
        if (root / rel).exists():
            problems.append(f"removed path is present: {rel}")
    if mode != "live":
        for f in root.glob("sitemap*.xml"):
            problems.append(f"sitemap must not ship in a preview build: {f.name}")

    def target_ok(path, frag):
        path = unquote(path)
        f = root / path.lstrip("/")
        if f.is_dir():
            f = f / "index.html"
        if not f.is_file():
            return False
        if not frag:
            return True
        key = f.relative_to(root).as_posix()
        if key not in pages:
            return f.suffix != ".html"
        if stage < PAGES.get(key, 0):
            return True  # that page's sections arrive in a later task
        return frag in pages[key].ids

    def emails(s):
        out = set()
        for e in EMAIL.findall(s):
            e = e.rstrip(".")
            if e.rsplit(".", 1)[-1].lower() in NOT_EMAIL_TLDS:
                continue
            out.add(e.lower())
        return out

    def relative(addr):
        """An internal address that a browser resolves against the page's own URL."""
        u = urlparse(addr)
        return not (u.scheme or u.netloc or addr.startswith("/") or addr.startswith("#")
                    or addr == "")

    def dates_in(chunk):
        chunk = RULE.sub(lambda r: " " * len(r.group(0)), chunk)
        m = DATE.search(chunk)
        if m:
            return m
        for m in MONTH_YEAR.finditer(chunk):
            if int(m.group(1)) >= this_year:
                return m
        return None

    def page_key(path):
        """The built file a site address points at (about/index.html)."""
        key = unquote(path).lstrip("/")
        return key + "index.html" if key == "" or key.endswith("/") else key

    group_links = 0
    lost_sections = {}  # (linking page, page linked to, id) -> True, for one line each
    for rel, p in pages.items():
        raw = (root / rel).read_text(encoding="utf-8")
        hint = f" (from {SOURCES[rel]})" if rel in SOURCES else ""
        text = norm(" ".join(p.text) + " | " + " | ".join(p.attr_text))
        if p.lang != "en-US":
            problems.append(f"{rel}: <html lang> is not en-US")
        if p.h1 != 1:
            problems.append(f"{rel}: expected one h1, found {p.h1}")
        if not p.title.strip():
            problems.append(f"{rel}: empty <title>")
        if not (p.description or "").strip():
            problems.append(f"{rel}: empty or missing meta description")
        noindex = any("noindex" in r for r in p.robots)
        if mode == "preview" and not noindex:
            problems.append(f'{rel}: missing <meta name="robots" content="noindex"> (this is a preview build)')
        if mode == "live" and noindex:
            problems.append(f"{rel}: has noindex, but this is the live build; build with HUGO_PARAMS_PREVIEW=false")
        if p.styles:
            problems.append(f"{rel}: inline style (style= or <style>) found {p.styles} time(s)")
        for d in sorted(set(p.dup_ids)):
            problems.append(f'{rel}: the id "{d}" is used more than once on the page; ids must be unique')
        for what, detail in p.banned:
            problems.append(f"{rel}: {what} is not allowed on this site" + (f" ({detail})" if detail else ""))
        for rx, phrase, why in FORBIDDEN_RE + LABELS:
            m = rx.search(text)
            if m:
                problems.append(f'{rel}: "{context(text, m)}": "{m.group(0).strip(" |")}" {why}{hint}')
        if "raw html omitted" in raw.lower():
            problems.append(f"{rel}: raw HTML was dropped from the page (\"raw HTML omitted\"); remove the HTML tags "
                            f"from the page text{hint}")
        for token in FORBIDDEN_RAW:
            if token in raw.lower():
                problems.append(f"{rel}: forbidden class or path {token!r} in the HTML")
        roles = norm(" ".join(p.roles_text))
        m = PLACEHOLDER.search(roles)
        if m:
            problems.append(f'{rel}: the leadership table says "{m.group(0)}"; {EMPTY_ROLE}{hint}')
        tels = [unquote(h[4:]) for h in p.links if h.lower().startswith("tel:")]
        for s in [norm(" ".join(p.text))] + p.attr_phone + tels:
            m = PHONE.search(s)
            if m:
                problems.append(f"{rel}: something that looks like a phone number: {m.group(0)!r}{hint}")
                break
        found = emails(html.unescape(raw)) | emails(" ".join(p.attr_all))
        for h in p.links:
            found |= emails(unquote(h))
        for e in sorted(found - allowed_emails):
            problems.append(f"{rel}: e-mail address not allowed: {e}{hint}")
        for block, chunk in p.block_text.items():
            chunk = norm(chunk)
            if re.fullmatch(r"\W*soon\W*", chunk, re.I):
                problems.append(f'{rel}: "{chunk.strip()}" as a label {STALE}')
            if any(own_file_link(h) for h in p.block_links.get(block, [])):
                for v in versions:
                    chunk = chunk.replace(v, " ")
            m = dates_in(chunk)
            if m:
                problems.append(f"{rel}: printed date {m.group(0)!r} in \"{context(chunk, m)}\"; write the rule, "
                                "not the date: 'Third Thursday of each month' (a date may appear only as a hosted "
                                f"file's version){hint}")
        m = dates_in(norm(" ".join(p.attr_text)))
        if m:
            problems.append(f"{rel}: printed date {m.group(0)!r} in an attribute{hint}")
        for src in p.loads:
            u = urlparse(src)
            if u.scheme or u.netloc:
                if u.scheme != "data":
                    problems.append(f"{rel}: third-party load {src}{hint}")
            elif relative(src):
                problems.append(f"{rel}: relative address {src} (write it root-relative){hint}")
            elif not (root / unquote(local(u.path, rel, "asset")).lstrip("/")).is_file():
                problems.append(f"{rel}: missing asset {src}{hint}")
        for href in p.links:
            u = urlparse(href.strip())
            scheme = u.scheme.lower()
            if scheme in ("mailto", "tel"):
                continue
            if scheme not in ("", "http", "https"):
                problems.append(f"{rel}: {scheme}: link not allowed: {href}{hint}")
                continue
            if scheme or u.netloc:
                host = (u.hostname or "").lower()
                if host == "groups.io" or host.endswith(".groups.io"):
                    # The one link allowed: the members' group named in facts.yaml (groupsio), on /members/.
                    g = urlparse(groups_io)
                    same = (scheme == "https" and host == (g.hostname or "").lower()
                            and u.path.rstrip("/") == g.path.rstrip("/")
                            and not u.query and not u.fragment)
                    if rel == "members/index.html" and same:
                        group_links += 1
                    else:
                        problems.append(f"{rel}: {check_data.SIGN_IN} (only For members links to the members' "
                                        f"group on groups.io): {href}{hint}")
                elif check_data.needs_sign_in(href):
                    problems.append(f"{rel}: {check_data.SIGN_IN}: {href}{hint}")
                if (host == "ag7qp.com" or host.endswith(".ag7qp.com")) and rel != "resources/index.html":
                    problems.append(f"{rel}: ag7qp.com link outside Resources: {href}{hint}")
                continue
            if relative(href):
                problems.append(f"{rel}: relative link {href} (write it root-relative, e.g. /about/){hint}")
                continue
            path = local(u.path, rel, "link") if u.path else "/" + rel.replace("index.html", "")
            if target_ok(path, u.fragment):
                continue
            key = page_key(path)
            if key in missing_pages:
                continue  # said once, as "missing page"
            if u.fragment and target_ok(path, ""):
                if (rel, key, u.fragment) not in lost_sections:
                    lost_sections[(rel, key, u.fragment)] = True
                    where = SOURCES.get(key, f"site/content/{key.replace('/index.html', '')}.md")
                    problems.append(f"{rel}: links to the section #{u.fragment} on {key.replace('index.html', '') or '/'}, "
                                    f"which is not there; put that id back (in {where}) or change the link")
                continue
            problems.append(f"{rel}: broken internal link {href}{hint}")
    if stage >= 6 and "members/index.html" in pages and group_links != 1:
        problems.append(f"members/index.html: expected one link to the members' group (groupsio in facts.yaml), "
                        f"found {group_links}")

    # Hosted files: exactly the ones listed in facts.yaml, and no other
    # document anywhere in the build; nothing personal in any of them.
    fdir = root / "files"
    shipped = {f.name for f in fdir.iterdir() if f.is_file()} if fdir.is_dir() else set()
    if files_listed is not None:
        listed = ", ".join(sorted(files_listed)) or "none"
        for name in sorted(shipped - set(files_listed)):
            problems.append(f"files/{name} is not listed under files in facts.yaml; give it the listed name "
                            f"({listed}) or list it in facts.yaml, or delete the upload")
        for name in sorted(set(files_listed) - shipped):
            problems.append(f"files/{name} is listed in facts.yaml but missing from site/static/files/; "
                            "upload it with exactly that name")
    docs = sorted(f for f in root.rglob("*") if f.is_file() and f.suffix.lower() in DOC_EXT)
    for f in docs:
        rel = f.relative_to(root).as_posix()
        if f.parent != fdir:
            problems.append(f"site/static/{rel} is a document that is not one of the files listed in facts.yaml; documents go "
                            "only in site/static/files/ under a listed name, so move or delete it")
        name = f.name
        if name.lower().endswith(".docx"):
            text, meta, err = docx_text(f)
            if err:
                problems.append(f"{rel}: {err}")
                continue
            for e in sorted(emails(text) - allowed_emails):
                if e.endswith("@" + SITE_DOMAIN):
                    now = ", ".join(sorted(allowed_emails)) or "the contact address"
                    problems.append(f"{rel}: the file gives {e}, facts.yaml (contact.email) gives {now}; "
                                    "make them match")
                else:
                    problems.append(f"{rel}: e-mail address not allowed: {e}")
            m = PHONE.search(norm(text))
            if m:
                problems.append(f"{rel}: something that looks like a phone number: {m.group(0)!r}")
            for p in meta.pop("people", []):
                problems.append(f"{rel}: {p}")
            for k, v in meta.items():
                if v not in ANONYMOUS:
                    problems.append(f"{rel}: the document's {k} is {v!r}; set it to {FILES_AUTHOR!r} "
                                    f"or empty ({CLEAN_WORD})")
        elif name.lower().endswith(".pdf"):
            notes.append(f"note: {rel}: {PDF_NOTE}")
            parts = pdf_parts(f)
            text = pdf_page_text(pdf_parts(f, text_only=True))
            for e in sorted((pdf_emails(parts) | emails(text)) - allowed_emails):
                problems.append(f"{rel}: e-mail address not allowed: {e}")
            m = PHONE.search(norm(text))
            if m:
                problems.append(f"{rel}: something that looks like a phone number: {m.group(0)!r}")
            # A PDF from outside (ARRL) may name its staff; the editor cannot change that, so it is a note.
            for a in sorted(pdf_authors(parts)):
                notes.append(f'note: {rel} names "{a}" as its author; if that is a private person, export the PDF '
                             "again without it")

    for f in sorted(root.rglob("*.css")):
        rel = f.relative_to(root).as_posix()
        css = re.sub(r"/\*.*?\*/", "", f.read_text(encoding="utf-8", errors="replace"), flags=re.S)
        for m in CSS_URL.finditer(css):
            addr = (m.group(2) if m.group(2) is not None else m.group(4)).strip()
            u = urlparse(addr)
            if u.scheme == "data" or addr.startswith("#") or not addr:
                continue
            if u.scheme or u.netloc:
                problems.append(f"{rel}: third-party load {addr}")
            elif addr.startswith("/"):
                problems.append(f"{rel}: root-relative address {addr} breaks under a base path; use ../")
            elif not (f.parent / unquote(u.path)).resolve().is_file():
                problems.append(f"{rel}: missing asset {addr}")

    repoint = o["repoint"]
    if stage >= 7 and repoint is not None:
        for row in csv.DictReader(repoint.open(encoding="utf-8")):
            u = urlparse(row["new_target"])
            if not target_ok(u.path, u.fragment):
                problems.append(f"repoint.csv: target does not exist: {row['new_target']}")

    fc = root / "factcheck" / "index.html"
    if stage == 2:
        body = fc.read_text(encoding="utf-8") if fc.is_file() else ""
        for needle in FACTCHECK:
            if needle not in body:
                problems.append(f"factcheck: {needle!r} not rendered")
    elif fc.exists():
        problems.append("factcheck page must not ship")

    # Notes say what could not be checked; they do not stop the build.
    ci = os.environ.get("GITHUB_ACTIONS") == "true"
    for line in notes:
        print(("::notice::" if ci else "") + line)
    for line in problems:
        print(line)
    print(f"{len(problems)} problem(s)" if problems else "all checks passed")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
