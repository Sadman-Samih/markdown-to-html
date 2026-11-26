#!/usr/bin/env python3
"""
site_publisher - turn a Markdown post into a finished page on the static site and
update the site's index files (blog list, sidebar counts, tag pages, ...).

    python site_publisher.py post.md --dry-run            # show what would change
    python site_publisher.py post.md                      # write the files
    python site_publisher.py post.md --rss --sitemap --home

    python site_publisher.py --list                       # published posts and projects
    python site_publisher.py --delete my-post --dry-run   # show what removing a post would change
    python site_publisher.py --delete my-post             # remove it again (page, list card, counts, tags, ...)

Projects work the same way (page in projects/<slug>/, card on the /projects page):

    python site_publisher.py project.md --type project -n # or put "type: project" in the front matter
    python site_publisher.py --delete projects/my-tool    # "projects/" prefix (or --type project) picks the project

It never runs `git push`. After writing, it prints `git status` and a suggested commit.
Deleting is undoable with git (`git restore .` / `git checkout -- .`) until you commit.

Front matter (required block at the top of the Markdown file):

    ---
    title: My post title                 # required
    description: One or two sentences.   # required
    date: 2026-11-24                     # optional, default today (YYYY-MM-DD)
    tags: [Welcome, Python Tips]         # optional (inline list, "- item" lines, or "a, b")
    toc: true                            # optional, default: true when the post has 3+ '##' headings
    slug: my-post-title                  # optional, default: derived from the title
    type: post                           # optional: post (default) or project
    ---

Extra front matter for projects (all optional):

    status: active                       # active | paused | completed   (drives the dot and the filter buttons)
    icon: cube                           # a Font Awesome solid icon name (fa-solid fa-<icon>), default cube
    accent: purple                       # purple | pink | cyan | green | orange | red | yellow
    tags: [Python, CLI]                  # shown as small chips on the project card (no tag pages)

Dependency (Arch):  sudo pacman -S python-markdown-it-py     (python-markdown also works, but is stricter
                    about nested lists)
"""
from __future__ import annotations

import argparse
import difflib
import html
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import types
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from md_render import ENGINE, render_markdown

# ============================================================================
# Configuration - everything you may want to change is in this block
# ============================================================================
DEFAULT_SITE_DIR = Path.home() / "sudosadman-static"   # the site repo (override with --site)
TEMPLATE_FILE = "post-template.html"                    # page skeleton, relative to the site
POSTS_DIR = "posts"
TAGS_DIR = "tags"
PROJECTS_DIR = "projects"

# Projects. The status values match the filter buttons on /projects; the accents are the colour
# variables defined in css/rewired.css.
PROJECT_STATUSES = ("active", "paused", "completed")
PROJECT_ACCENTS = ("purple", "pink", "cyan", "green", "orange", "red", "yellow")
DEFAULT_ICON = "cube"
DEFAULT_ACCENT = "purple"
HOME_PROJECTS_LIMIT = 5                     # rows kept in the home page's projects list (--home); an assumption

# The one place the favicon path lives. The template says /static/images/favicon.png, but the
# site only has /images/favicon.png (and /favicon.ico), so the template's path is replaced.
FAVICON_HREF = "/images/favicon.png"

SITE_URL = "https://sudosadman.dpdns.org"   # only used when a feed/sitemap already uses absolute URLs
HOME_POSTS_LIMIT = 5                        # rows kept in "latest writings" on the home page (--home)
WORDS_PER_MINUTE = 200
SETTINGS_FILE = Path.home() / ".config" / "markdown-to-html" / "publish.json"
# ============================================================================


class PublishError(Exception):
    """Something the user can fix. Nothing has been written when this is raised."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def esc(text: str) -> str:
    """Escape text for HTML/XML text and attribute values (apostrophes become &#39;)."""
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def slugify(text: str) -> str:
    """lowercase, hyphenated, ASCII. Apostrophes vanish (We're -> were), like Hugo's slugs."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    text = text.replace("'", "").replace("`", "")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def collapse(text: str) -> str:
    return " ".join(text.split())


def plain(fragment: str) -> str:
    """HTML fragment -> plain text."""
    return collapse(html.unescape(re.sub(r"<[^>]+>", "", fragment)))


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def rfc822(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]}, {d.day:02d} {MONTHS[d.month - 1]} {d.year} 00:00:00 +0000"


def parse_iso(text: str) -> date:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", text or "")
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else date.min
    except ValueError:
        return date.min


def parse_rfc822(text: str) -> date:
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", text or "")
    if not m or m.group(2).title() not in MONTHS:
        return date.min
    try:
        return date(int(m.group(3)), MONTHS.index(m.group(2).title()) + 1, int(m.group(1)))
    except ValueError:
        return date.min


def unit(base: str) -> str:
    """One indentation step that matches the style of `base` (tabs or spaces)."""
    return "\t" if "\t" in base or not base else "  "


# ---------------------------------------------------------------------------
# Front matter
# ---------------------------------------------------------------------------
FRONT = re.compile(r"\A﻿?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


def _unquote(value: str):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return re.sub(r"\s+#.*$", "", value).strip()   # trailing "# comment" on a plain value


def _split_inline_list(inner: str) -> list[str]:
    items, cur, quote = [], "", ""
    for ch in inner:
        if quote:
            cur += ch
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            cur += ch
        elif ch == ",":
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    return [_unquote(i) for i in items if i.strip()]


def parse_front_matter(text: str) -> tuple[dict, str]:
    m = FRONT.match(text)
    if not m:
        raise PublishError("The file has no front matter. Start it with a block like:\n"
                           "---\ntitle: My post\ndescription: One or two sentences.\n---")
    lines = m.group(1).splitlines()
    meta: dict = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        km = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if not km:
            raise PublishError(f"Front matter line {i} isn't 'key: value': {line!r}")
        key, value = km.group(1).lower(), km.group(2).strip()
        if value in (">", "|", ">-", "|-", ">+", "|+"):           # block scalar
            parts = []
            while i < len(lines) and (not lines[i].strip() or lines[i][:1] in " \t"):
                parts.append(lines[i].strip())
                i += 1
            meta[key] = " ".join(p for p in parts if p)
        elif value == "":                                            # block list or empty
            items = []
            while i < len(lines) and re.match(r"^\s*-(\s|$)", lines[i]):
                items.append(_unquote(re.sub(r"^\s*-\s*", "", lines[i])))
                i += 1
            meta[key] = items if items else ""
        elif value.startswith("[") and value.endswith("]"):
            meta[key] = _split_inline_list(value[1:-1])
        else:
            meta[key] = _unquote(value)
    return meta, text[m.end():]


def _parse_bool(value, key: str):
    s = str(value).strip().lower()
    if s in ("true", "yes", "on", "1"):
        return True
    if s in ("false", "no", "off", "0"):
        return False
    raise PublishError(f"Front matter '{key}' must be true or false, not {value!r}.")


@dataclass
class Post:
    title: str
    description: str
    date: date
    tags: list[str]
    toc: bool | None
    slug: str
    body_md: str
    warnings: list[str] = field(default_factory=list)
    kind: str = "post"


@dataclass
class Project(Post):
    status: str = "active"
    icon: str = DEFAULT_ICON
    accent: str = DEFAULT_ACCENT
    kind: str = "project"


KINDS = ("auto", "post", "project")
SECTION_OF = {"post": POSTS_DIR, "project": PROJECTS_DIR}


def parse_post(text: str, today: date | None = None, kind: str = "auto") -> Post:
    """Parse a Markdown file with front matter into a Post or a Project.
    kind: 'auto' follows the front matter's `type:` (default post); 'post'/'project' force it and
    must not contradict a `type:` line."""
    meta, body = parse_front_matter(text)
    warnings: list[str] = []
    if kind not in KINDS:
        raise PublishError(f"Unknown type {kind!r}; use one of: {', '.join(KINDS)}.")
    declared = collapse(str(meta.get("type", ""))).lower()
    declared = {"blog": "post", "posts": "post", "projects": "project"}.get(declared, declared)
    if declared and declared not in ("post", "project"):
        raise PublishError(f"Front matter 'type' must be post or project, not {meta.get('type')!r}.")
    if kind != "auto" and declared and declared != kind:
        raise PublishError(f"The front matter says 'type: {declared}' but you are publishing as a {kind}. "
                           "Change the front matter or the 'Publish as' choice so they agree.")
    kind = kind if kind != "auto" else (declared or "post")

    def scalar(key: str) -> str:
        v = meta.get(key, "")
        if isinstance(v, list):
            raise PublishError(f"Front matter '{key}' must be a single value, not a list.")
        return collapse(str(v))

    title = scalar("title")
    if not title:
        raise PublishError("Front matter needs a 'title'.")
    description = scalar("description")
    if not description:
        raise PublishError("Front matter needs a 'description' (one or two sentences).")
    if "draft" in meta and _parse_bool(meta["draft"], "draft"):
        raise PublishError("Front matter says 'draft: true'. Set it to false (or remove it) to publish.")

    raw_date = scalar("date")
    if raw_date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
            raise PublishError(f"Front matter 'date' must look like 2026-11-24, not {raw_date!r}.")
        try:
            post_date = date(*map(int, raw_date.split("-")))
        except ValueError:
            raise PublishError(f"Front matter 'date' {raw_date!r} isn't a real calendar date.") from None
    else:
        post_date = today or date.today()

    raw_tags = meta.get("tags", [])
    if isinstance(raw_tags, str):
        raw_tags = [t for t in re.split(r",", raw_tags) if t.strip()]
    tags, seen = [], set()
    for t in raw_tags:
        t = collapse(str(t))
        if not t:
            continue
        slug = slugify(t)
        if not slug and kind == "post":
            raise PublishError(f"Tag {t!r} has no ASCII letters or digits, so it can't become a /tags/ URL.")
        key = slug or t.lower()          # project tags are only labels on the card, so any text will do
        if key not in seen:
            seen.add(key)
            tags.append(t)

    toc = _parse_bool(meta["toc"], "toc") if scalar("toc") else None

    wanted = scalar("slug")
    slug = slugify(wanted) if wanted else slugify(title)
    if wanted and slug != wanted:
        warnings.append(f"slug {wanted!r} was normalised to {slug!r} (lowercase, hyphenated, ASCII).")
    if not slug:
        raise PublishError("Can't derive a URL slug from the title (no ASCII letters or digits). "
                           "Add a 'slug: some-words' line to the front matter.")
    if kind == "post":
        return Post(title, description, post_date, tags, toc, slug, body, warnings)

    status = scalar("status").lower() or "active"
    if status not in PROJECT_STATUSES:
        raise PublishError(f"Front matter 'status' must be one of {', '.join(PROJECT_STATUSES)}, not {status!r}.")
    icon = scalar("icon").lower() or DEFAULT_ICON
    icon = re.sub(r"^(?:fa-solid\s+)?fa-", "", icon)                  # accept 'fa-solid fa-code' or 'fa-code'
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", icon):
        raise PublishError(f"Front matter 'icon' must be a Font Awesome icon name like cube or code, not {icon!r}.")
    accent = scalar("accent").lower() or DEFAULT_ACCENT
    if accent not in PROJECT_ACCENTS:
        raise PublishError(f"Front matter 'accent' must be one of {', '.join(PROJECT_ACCENTS)}, not {accent!r}.")
    return Project(title, description, post_date, tags, toc, slug, body, warnings,
                   status=status, icon=icon, accent=accent)


# ---------------------------------------------------------------------------
# Markdown body -> HTML (+ heading ids, TOC data, word count)
# ---------------------------------------------------------------------------
HEADING = re.compile(r"<h([2-6])((?:\s[^>]*)?)>(.*?)</h\1>", re.S)
RESERVED_IDS = {"main-content", "page-toc-title", "tableofcontents"}


@dataclass
class Body:
    html: str
    headings: list[tuple[int, str, str]]   # (level, id, text)
    words: int
    minutes: int
    notes: list[str]


def render_body(post: Post) -> Body:
    notes: list[str] = []
    out = render_markdown(post.body_md)

    # The page header already shows the title, so a matching leading '# Title' is dropped.
    m = re.match(r"\s*<h1(?:\s[^>]*)?>(.*?)</h1>\s*", out, re.S)
    if m and plain(m.group(1)).lower() == post.title.lower():
        out = out[m.end():]
        notes.append("Dropped the leading '# " + post.title + "' heading (the page header shows the title).")
    if re.search(r"<h1[\s>]", out):
        raise PublishError("The post body contains a '# ' (H1) heading. The page header already shows the "
                           "title and headings shouldn't be demoted automatically, so change it to '## ' "
                           "(or remove it) and run again.")

    # No inline styles in the body.
    stripped, n = re.subn(r"(<[A-Za-z][^<>]*?)\sstyle\s*=\s*(?:\"[^\"]*\"|'[^']*')", r"\1", out)
    if n:
        out = stripped
        notes.append(f"Removed {n} inline style attribute(s) from the body.")

    # Every heading gets a unique, slugified id.
    used = set(RESERVED_IDS)
    headings: list[tuple[int, str, str]] = []

    def add_id(mm):
        level, attrs, inner = int(mm.group(1)), mm.group(2) or "", mm.group(3)
        text = plain(inner)
        idm = re.search(r'\sid="([^"]*)"', attrs)
        base = (idm.group(1) if idm else slugify(text)) or "section"
        hid, n = base, 1
        while hid.lower() in used:
            n += 1
            hid = f"{base}-{n}"
        used.add(hid.lower())
        attrs = re.sub(r'\sid="[^"]*"', "", attrs)
        headings.append((level, hid, text))
        return f'<h{level} id="{hid}"{attrs}>{inner}</h{level}>'

    out = HEADING.sub(add_id, out)

    out = out.strip("\n")
    words = len(html.unescape(re.sub(r"<[^>]+>", " ", out)).split())
    return Body(out, headings, words, max(1, math.ceil(words / WORDS_PER_MINUTE)), notes)


def build_toc(headings, ind: str) -> str:
    """Nested <ul> inside the template's <aside class="page-toc"> block."""
    root: list[dict] = []
    stack: list[tuple[int, dict]] = []
    for level, hid, text in headings:
        node = {"id": hid, "text": text, "kids": []}
        while stack and stack[-1][0] >= level:
            stack.pop()
        (stack[-1][1]["kids"] if stack else root).append(node)
        stack.append((level, node))

    def render(nodes, pad):
        lines = [f"{pad}<ul>"]
        for n in nodes:
            link = f'<a href="#{n["id"]}">{esc(n["text"])}</a>'
            if n["kids"]:
                lines.append(f"{pad}\t<li>{link}")
                lines += render(n["kids"], pad + "\t\t")
                lines.append(f"{pad}\t</li>")
            else:
                lines.append(f"{pad}\t<li>{link}</li>")
        lines.append(f"{pad}</ul>")
        return lines

    lines = [f'{ind}<aside class="page-toc" aria-labelledby="page-toc-title">',
             f'{ind}\t<h2 id="page-toc-title" class="page-toc__title">Contents</h2>',
             f'{ind}\t<nav id="TableOfContents">']
    lines += render(root, ind + "\t\t")
    lines += [f"{ind}\t</nav>", f"{ind}</aside>"]
    return "\n".join(lines)


def build_terms(tags: list["Tag"], ind: str) -> str:
    lines = [f'{ind}<footer class="page__footer">',
             f'{ind}\t<section class="terms" aria-label="tags">',
             f'{ind}\t\t<span class="terms__label">tags</span>',
             "",
             f'{ind}\t\t<ul class="terms__list">']
    for t in tags:
        lines += [f'{ind}\t\t\t<li class="terms__item">',
                  f'{ind}\t\t\t\t<a class="terms__link" href="/tags/{t.slug}/">',
                  f"{ind}\t\t\t\t\t{esc(t.name)}",
                  f"{ind}\t\t\t\t</a>",
                  f"{ind}\t\t\t</li>"]
    lines += [f"{ind}\t\t</ul>", f"{ind}\t</section>", f"{ind}</footer>"]
    return "\n".join(lines)


@dataclass
class Tag:
    name: str
    slug: str


# ---------------------------------------------------------------------------
# Post page from post-template.html
# ---------------------------------------------------------------------------
BODY_TOKEN = "@@POST_BODY_TOKEN@@"


def _sub1(pattern, repl, s, what, flags=re.S | re.M):
    new, n = re.subn(pattern, repl, s, count=1, flags=flags)
    if n != 1:
        raise PublishError(f"{TEMPLATE_FILE} doesn't have {what}, so the page can't be filled in.\n"
                           f"Restore it, or change the matching pattern in site_publisher.py.")
    return new


def make_project_page(s: str) -> str:
    """The template is a blog post page. For a project: highlight /projects in the menu instead of
    /blog, and point the 'back' link at /projects/. Everything else stays as in the template."""
    s = _sub1(r'(<a\s+class="topbar__link\s*)is-active("\s+href="/posts/")\s+aria-current="page"',
              lambda m: m.group(1).rstrip() + " " + m.group(2),
              s, 'the active "blog" menu link (class="topbar__link is-active" href="/posts/")')
    s = _sub1(r'(<a\s+class="topbar__link\s*)("\s+href="/projects/")',
              lambda m: m.group(1).rstrip() + " is-active" + m.group(2) + ' aria-current="page"',
              s, 'the "projects" menu link')
    s = _sub1(r'(<a\s+class="page__back"\s+href=")/posts/(">\s*)← back to blog(\s*</a>)',
              lambda m: m.group(1) + "/projects/" + m.group(2) + "← back to projects" + m.group(3),
              s, 'the "← back to blog" link')
    s = _sub1(r'(<article\s+class="page\s+page--)post(")', lambda m: m.group(1) + "project" + m.group(2),
              s, '<article class="page page--post">')
    return s


def fill_template(tpl: str, post: Post, body: Body, tags: list[Tag], favicon: str) -> str:
    if '"' in favicon or "<" in favicon:
        raise PublishError(f"FAVICON_HREF {favicon!r} contains characters that aren't allowed in a URL.")
    iso = post.date.isoformat()

    s = re.sub(r"^[ \t]*<!--.*?-->[ \t]*\r?\n", "", tpl, flags=re.S | re.M)   # comment-only lines
    s = re.sub(r"<!--.*?-->", "", s, flags=re.S)                               # any other comments

    if getattr(post, "kind", "post") == "project":
        s = make_project_page(s)

    s = _sub1(r"(<title>[^<]*?)POST TITLE([^<]*</title>)",
              lambda m: m.group(1) + esc(post.title) + m.group(2), s, "'POST TITLE' inside <title>")
    s = _sub1(r'(<h1\s+class="page__title">\s*)POST TITLE(\s*</h1>)',
              lambda m: m.group(1) + esc(post.title) + m.group(2), s, "'POST TITLE' inside <h1 class=\"page__title\">")
    s = _sub1(r'(<meta\s+name="description"\s+content=")[^"]*(")',
              lambda m: m.group(1) + esc(post.description) + m.group(2), s, '<meta name="description">')
    s = _sub1(r'(<link\s+rel="icon"[^>]*?\shref=")[^"]*(")',
              lambda m: m.group(1) + favicon + m.group(2), s, '<link rel="icon">')
    s = _sub1(r'(<time\s+datetime=")[^"]*(">)[^<]*(</time>)',
              lambda m: f"{m.group(1)}{iso}T00:00:00+00:00{m.group(2)}{iso}{m.group(3)}", s, "the <time> element")
    for literal, new in (("<span>N words</span>", f"<span>{body.words} words</span>"),
                         ("<span>N min</span>", f"<span>{body.minutes} min</span>")):
        if literal not in s:
            raise PublishError(f"{TEMPLATE_FILE} doesn't contain {literal}.")
        s = s.replace(literal, new, 1)

    # Body: keep only the container, the generated HTML goes in last (it must not be re-indented).
    s = _sub1(r'^([ \t]*)<div\s+class="page__content">.*?</div>(?=\s*(?:<footer\s+class="page__footer">|</article>))',
              lambda m: f'{m.group(1)}<div class="page__content">\n{BODY_TOKEN}\n{m.group(1)}</div>',
              s, '<div class="page__content">')

    # TOC block.
    want_toc = post.toc if post.toc is not None else sum(1 for h in body.headings if h[0] == 2) >= 3
    toc_re = r'^([ \t]*)<aside\s+class="page-toc"[^>]*>.*?</aside>[ \t]*\n?'
    if want_toc and body.headings:
        s = _sub1(toc_re, lambda m: build_toc(body.headings, m.group(1)) + "\n", s,
                  '<aside class="page-toc"> (needed for the table of contents)')
    else:
        s = re.sub(toc_re, "", s, count=1, flags=re.S | re.M)

    # Tags block.
    foot_re = r'^([ \t]*)<footer\s+class="page__footer">.*?</footer>[ \t]*\n?'
    if tags:
        s = _sub1(foot_re, lambda m: build_terms(tags, m.group(1)) + "\n", s,
                  '<footer class="page__footer"> (needed for tags)')
    else:
        s = re.sub(foot_re, "", s, count=1, flags=re.S | re.M)

    # Tidy only inside <article>: head, nav and footer stay byte-for-byte as in the template.
    a, b = s.find("<article"), s.find("</article>")
    if a != -1 and b > a:
        region = re.sub(r"[ \t]+\n", "\n", s[a:b])
        region = re.sub(r"\n{3,}", "\n\n", region)
        s = s[:a] + region + s[b:]

    for left in ("POST TITLE", "ONE-SENTENCE SUMMARY", "YYYY-MM-DD", "MONTH DD", "N words", "N min"):
        if left in s:
            raise PublishError(f"{TEMPLATE_FILE} still has the placeholder {left!r} after filling it in; "
                               "it has a place this tool doesn't know about.")
    return s.replace(BODY_TOKEN, body.html)


# ---------------------------------------------------------------------------
# Staged file changes (nothing touches the disk until apply())
# ---------------------------------------------------------------------------
class Stage:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.orig: dict[str, str | None] = {}
        self.new: dict[str, str] = {}
        self.gone: dict[str, str] = {}      # files to delete -> their original text (for diff and rollback)

    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if p != self.root and not p.is_relative_to(self.root):
            raise PublishError(f"Refusing to touch {rel!r}: it is outside the site folder.")
        return p

    def exists(self, rel: str) -> bool:
        if rel in self.gone:
            return False
        return rel in self.new or self.path(rel).exists()

    def read(self, rel: str) -> str:
        if rel in self.gone:
            raise FileNotFoundError(rel)
        if rel in self.new:
            return self.new[rel]
        with open(self.path(rel), encoding="utf-8", newline="") as f:
            return f.read()

    def delete(self, rel: str) -> None:
        """Mark a text file for deletion (it must exist on disk)."""
        p = self.path(rel)
        if rel in self.gone:
            return
        if rel in self.orig and self.orig[rel] is not None:
            original = self.orig[rel]
        else:
            if not p.is_file() or p.is_symlink():
                raise PublishError(f"Can't delete {rel}: it isn't a regular file.")
            with open(p, encoding="utf-8", newline="") as f:
                original = f.read()
        self.new.pop(rel, None)
        self.gone[rel] = original

    def write(self, rel: str, text: str) -> None:
        if rel not in self.orig:
            p = self.path(rel)
            self.orig[rel] = open(p, encoding="utf-8", newline="").read() if p.exists() else None
        old = self.orig[rel]
        if old is not None and "\r\n" in old:
            text = re.sub(r"\r?\n", "\r\n", text)      # keep the file's line endings
        if text == old:
            self.new.pop(rel, None)
        else:
            self.new[rel] = text

    def changes(self) -> list[tuple[str, str]]:
        return ([("create" if self.orig[r] is None else "modify", r) for r in sorted(self.new)]
                + [("delete", r) for r in sorted(self.gone)])

    def diff(self) -> str:
        out = []
        for action, rel in self.changes():
            if action == "delete":
                out += difflib.unified_diff(self.gone[rel].splitlines(True), [], fromfile=f"a/{rel}",
                                            tofile="/dev/null")
            else:
                old = self.orig[rel] or ""
                out += difflib.unified_diff(old.splitlines(True), self.new[rel].splitlines(True),
                                            fromfile="/dev/null" if action == "create" else f"a/{rel}",
                                            tofile=f"b/{rel}")
            out.append("\n")
        return "".join(out)

    def _apply_deletes(self, removed: list[tuple[str, str]]) -> None:
        """Delete the marked files, then any folders that became empty. `removed` records what to restore."""
        for rel in sorted(self.gone):
            p = self.path(rel)
            p.unlink()
            removed.append((rel, self.gone[rel]))
            parent = p.parent
            while parent != self.root and parent.is_relative_to(self.root) and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent

    def apply(self) -> None:
        done: list[str] = []
        removed: list[tuple[str, str]] = []
        try:
            for rel in sorted(self.new):
                p = self.path(rel)
                p.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".publish-", suffix=".tmp")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                        f.write(self.new[rel])
                    if p.exists():
                        os.chmod(tmp, p.stat().st_mode & 0o7777)
                    os.replace(tmp, p)
                except BaseException:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                    raise
                done.append(rel)
            self._apply_deletes(removed)
        except BaseException:
            for rel, text in removed:              # roll back deletions first ...
                p = self.path(rel)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8", newline="")
            for rel in done:                       # ... then the writes
                p = self.path(rel)
                if self.orig[rel] is None:
                    p.unlink(missing_ok=True)
                    parent = p.parent
                    while parent != self.root and parent.is_relative_to(self.root) and not any(parent.iterdir()):
                        parent.rmdir()
                        parent = parent.parent
                else:
                    p.write_text(self.orig[rel], encoding="utf-8", newline="")
            raise


# ---------------------------------------------------------------------------
# Blocks in the index files. Each generator copies the real markup (including its odd
# indentation); test_site_publisher.py checks them against the cards that are on the site.
# ---------------------------------------------------------------------------
def blog_card(base: str, post: Post, tags: list[Tag], minutes: int) -> str:
    I = lambda n: base + " " * n   # noqa: E731
    search = f"{post.title.lower()}  {' '.join(t.name.lower() for t in tags)}  {post.date.year}"
    d = post.date.isoformat()
    L = [I(0) + "<article", I(2) + 'class="blog-card"', I(2) + "data-blog-card", I(2) + 'data-categories=""',
         I(2) + f'data-year="{post.date.year}"', I(2) + f'data-search="{esc(search)}"', I(0) + ">",
         I(2) + f'<a class="blog-card__link" href="/posts/{post.slug}/">',
         I(4) + f'<time class="blog-card__date" datetime="{d}">', I(6) + d, I(4) + "</time>", "",
         I(4) + '<span class="blog-card__main">',
         I(6) + f'<span class="blog-card__title">{esc(post.title)}</span>', "",
         I(6) + '<span class="blog-card__description">', I(10) + esc(post.description), I(6) + "</span>", ""]
    if tags:
        L += [I(8) + '<span class="blog-card__tags">']
        L += [I(12) + f'<span class="blog-card__tag">{esc(t.name)}</span>' for t in tags]
        L += [I(8) + "</span>"]
    L += [I(4) + "</span>", "", I(4) + '<span class="blog-card__reading">', I(6) + f"{minutes} min", I(4) + "</span>", "",
          I(4) + '<span class="blog-card__arrow" aria-hidden="true">→</span>', I(2) + "</a>", I(0) + "</article>"]
    return "\n".join(L)


def term_card(base: str, post: Post, minutes: int) -> str:
    t = lambda n: base + "\t" * n   # noqa: E731
    d = post.date.isoformat()
    return "\n".join([
        t(0) + '<article class="term-card">', t(1) + f'<a class="term-card__link" href="/posts/{post.slug}/">',
        t(2) + f'<time class="term-card__date" datetime="{d}">', t(3) + d, t(2) + "</time>", "",
        t(2) + '<span class="term-card__main">',
        t(3) + f'<span class="term-card__title">{esc(post.title)}</span>', "",
        t(3) + '<span class="term-card__description">', t(5) + esc(post.description), t(3) + "</span>",
        t(2) + "</span>", "",
        t(2) + '<span class="term-card__reading">', t(3) + f"{minutes} min", t(2) + "</span>", "",
        t(2) + '<span class="term-card__arrow" aria-hidden="true">→</span>', t(1) + "</a>", t(0) + "</article>"])


def home_row(base: str, post: Post) -> str:
    u, d = unit(base), post.date.isoformat()
    return "\n".join([
        f'{base}<a class="post-row" href="/posts/{post.slug}/">',
        f'{base}{u}<time class="post-row__date" datetime="{d}">', f"{base}{u}{u}{d}", f"{base}{u}</time>",
        f'{base}{u}<span class="post-row__separator" aria-hidden="true">|</span>',
        f'{base}{u}<span class="post-row__title">{esc(post.title)}</span>',
        f'{base}{u}<span class="post-row__arrow" aria-hidden="true">→</span>', f"{base}</a>"])


def rss_item(base: str, post: Post, url: str) -> str:
    u = unit(base)
    return "\n".join([f"{base}<item>", f"{base}{u}<title>{esc(post.title)}</title>", f"{base}{u}<link>{url}</link>",
                      f"{base}{u}<pubDate>{rfc822(post.date)}</pubDate>", f"{base}{u}<guid>{url}</guid>",
                      f"{base}{u}<description>{esc(post.description)}</description>", f"{base}</item>"])


def taxonomy_row(base: str, tag: Tag, count: int) -> str:
    u = unit(base)
    return "\n".join([f'{base}<a class="taxonomy-row" href="/tags/{tag.slug}/">',
                      f'{base}{u}<span class="taxonomy-row__marker" aria-hidden="true">#</span>',
                      f'{base}{u}<span class="taxonomy-row__name">{esc(tag.name)}</span>',
                      f'{base}{u}<span class="taxonomy-row__count">{count}</span>',
                      f'{base}{u}<span class="taxonomy-row__arrow" aria-hidden="true">→</span>', f"{base}</a>"])


def project_card(base: str, p) -> str:
    """A card on /projects (same structure as the Hugo-made one, one span per line)."""
    I = lambda n: base + " " * n   # noqa: E731
    d = p.date.isoformat()
    L = [I(0) + "<article", I(2) + 'class="projects-card"', I(2) + "data-project-card",
         I(2) + f'data-status="{p.status}"', I(2) + f'style="--project-accent: var(--{p.accent});"', I(0) + ">",
         I(2) + "<a", I(4) + 'class="projects-card__link"', I(4) + f'href="/{PROJECTS_DIR}/{p.slug}/"', I(2) + ">",
         I(4) + '<span class="projects-card__icon" aria-hidden="true">',
         I(6) + f'<i class="fa-solid fa-{p.icon}"></i>', I(4) + "</span>", "",
         I(4) + '<span class="projects-card__main">',
         I(6) + f'<span class="projects-card__title">{esc(p.title)}</span>', "",
         I(6) + '<span class="projects-card__description">', I(8) + esc(p.description), I(6) + "</span>"]
    if p.tags:
        L += ["", I(6) + '<span class="projects-card__tags">']
        L += [I(8) + f'<span class="projects-card__tag">{esc(t)}</span>' for t in p.tags]
        L += [I(6) + "</span>"]
    L += [I(4) + "</span>", "",
          I(4) + '<span class="projects-card__meta">',
          I(6) + f'<span class="projects-card__status projects-card__status--{p.status}">',
          I(8) + '<span class="projects-card__dot" aria-hidden="true"></span>', I(8) + p.status, I(6) + "</span>", "",
          I(6) + f'<time datetime="{d}">', I(8) + d, I(6) + "</time>", I(4) + "</span>", "",
          I(4) + '<span class="projects-card__arrow" aria-hidden="true">→</span>', I(2) + "</a>", I(0) + "</article>"]
    return "\n".join(L)


def home_project_row(base: str, p) -> str:
    """A row in the home page's projects list."""
    u = unit(base)
    return "\n".join([
        f"{base}<a", f'{base}{u}class="project-row"', f'{base}{u}href="/{PROJECTS_DIR}/{p.slug}/"',
        f'{base}{u}style="--project-accent: var(--{p.accent});"', f"{base}>",
        f'{base}{u}<span class="project-row__icon" aria-hidden="true">',
        f'{base}{u}{u}<i class="fa-solid fa-{p.icon}"></i>', f"{base}{u}</span>", "",
        f'{base}{u}<span class="project-row__name">{esc(p.title)}</span>', "",
        f'{base}{u}<span class="project-row__separator" aria-hidden="true">|</span>', "",
        f'{base}{u}<span class="project-row__description">', f"{base}{u}{u}{esc(p.description)}",
        f"{base}{u}</span>", "",
        f'{base}{u}<span class="project-row__arrow" aria-hidden="true">→</span>', f"{base}</a>"])


PROJECT_CARD = re.compile(r'^([ \t]*)<article\s+class="projects-card"[^>]*>.*?</article>', re.S | re.M)
PROJECT_ROW = re.compile(r'^([ \t]*)<a\s+class="project-row"[^>]*>.*?</a>', re.S | re.M)
BLOG_CARD = re.compile(r'^([ \t]*)<article\s+class="blog-card"[^>]*>.*?</article>', re.S | re.M)
TERM_CARD = re.compile(r'^([ \t]*)<article\s+class="term-card">.*?</article>', re.S | re.M)
POST_ROW = re.compile(r'^([ \t]*)<a\s+class="post-row"\s+href="[^"]*">.*?</a>', re.S | re.M)
RSS_ITEM = re.compile(r"^([ \t]*)<item>.*?</item>", re.S | re.M)
TAX_ROW = re.compile(r'^([ \t]*)<a\s+class="taxonomy-row"\s+href="/tags/([^"/]+)/">.*?</a>', re.S | re.M)
YEAR_LI = re.compile(r'^([ \t]*)<li>\s*<button\b[^>]*?data-blog-year-filter="([^"]*)"[^>]*>.*?</button>\s*</li>',
                     re.S | re.M)
CLOUD_TAG = re.compile(r'^([ \t]*)<a\s+class="blog-tag-cloud__tag"\s+href="/tags/([^"/]+)/">\s*(.*?)\s*</a>',
                       re.S | re.M)


def year_block(all_block: str, all_indent: str, year_indent: str, year: str) -> str:
    """A /archive entry for `year`, cloned from the 'all years' entry (Hugo nests year entries deeper)."""
    new = all_block.replace("blog-tax-button is-active", "blog-tax-button")
    new = new.replace('data-blog-year-filter="all"', f'data-blog-year-filter="{year}"')
    new = new.replace('aria-pressed="true"', 'aria-pressed="false"')
    new = new.replace("<span>all years</span>", f"<span>{year}</span>")
    return "\n".join(year_indent + ln[len(all_indent):] if ln.startswith(all_indent) else ln
                     for ln in new.split("\n"))


def _href(block: str) -> str:
    m = re.search(r'href="([^"]*)"', block) or re.search(r"<link>([^<]*)</link>", block)
    return m.group(1) if m else ""


def _block_date(block: str) -> date:
    m = re.search(r'datetime="(\d{4}-\d{2}-\d{2})', block)
    if m:
        return parse_iso(m.group(1))
    m = re.search(r"<pubDate>([^<]*)</pubDate>", block)
    return parse_rfc822(m.group(1)) if m else date.min


def upsert(text: str, matches: list, href: str, new_block: str, when: date, force: bool, sep: str):
    """Add `new_block` among `matches` (newest first) or replace the entry for `href` when `force`.
    Returns (text, 'added' | 'replaced' | 'present' | 'no-blocks')."""
    if not matches:
        return text, "no-blocks"
    for m in matches:
        if _href(m.group(0)) == href:
            if force:
                return text[:m.start()] + new_block + text[m.end():], "replaced"
            return text, "present"
    for m in matches:
        if _block_date(m.group(0)) <= when:
            return text[:m.start()] + new_block + sep + text[m.start():], "added"
    last = matches[-1]
    return text[:last.end()] + sep + new_block + text[last.end():], "added"


def _insert_after_line(text: str, opener_re: str, build_block):
    """Insert a block just after the line containing the opener; build_block(opener_indent)."""
    m = re.search(rf"^([ \t]*){opener_re}[^\n]*\n", text, re.M)
    if not m:
        raise PublishError(f"Couldn't find the list container matching {opener_re!r}; the page layout changed.")
    return text[:m.end()] + build_block(m.group(1)) + "\n" + text[m.end():]


def remove_block(text: str, m: re.Match, newlines: int) -> str:
    """Remove the block matched by `m` together with one separator (`newlines` line breaks), the inverse of upsert().
    Prefers the separator after the block, then the one before it; a lone block loses its trailing line break."""
    start, end = m.start(), m.end()
    sep = re.compile(r"(?:\r?\n){%d}" % newlines)
    after = sep.match(text, end)
    if after:
        return text[:start] + text[after.end():]
    before = re.search(r"(?:\r?\n){%d}\Z" % newlines, text[:start])
    if before:
        return text[:before.start()] + text[end:]
    tail = re.compile(r"\r?\n").match(text, end)
    return text[:start] + text[tail.end() if tail else end:]


def remove_span(text: str, start: int, end: int) -> str:
    """Remove text[start:end]; when it fills whole lines, remove those lines (no blank line left behind)."""
    line_start = text.rfind("\n", 0, start) + 1
    if text[line_start:start].strip() == "":
        tail = re.compile(r"[ \t]*\r?\n").match(text, end)
        if tail:
            return text[:line_start] + text[tail.end():]
    return text[:start] + text[end:]


# ---------------------------------------------------------------------------
# The publisher
# ---------------------------------------------------------------------------
@dataclass
class Settings:
    site_dir: Path = field(default_factory=lambda: DEFAULT_SITE_DIR)
    favicon_href: str = FAVICON_HREF
    force: bool = False
    dry_run: bool = False
    rss: bool = False
    sitemap: bool = False
    home: bool = False
    keep_empty_tags: bool = False   # unpublish: keep a tag page that has no posts left
    site_url: str = SITE_URL
    home_limit: int = HOME_POSTS_LIMIT
    home_projects_limit: int = HOME_PROJECTS_LIMIT
    kind: str = "auto"              # publish/delete: 'post', 'project', or 'auto' (front matter / look in both)


@dataclass
class Result:
    post: Post
    slug: str
    words: int
    minutes: int
    changes: list[tuple[str, str]]
    notes: dict[str, list[str]]
    warnings: list[str]
    diff: str
    written: bool
    git_status: str | None = None
    commit_commands: str = ""

    def report(self, show_diff: bool = False) -> str:
        L = ["DRY RUN - nothing was written." if not self.written else "Done.", ""]
        what = "Project" if self.post.kind == "project" else "Post"
        L.append(f"{what + ':':<{7 if what == 'Post' else 9}}{self.post.title}")
        L.append(f"URL:   /{SECTION_OF[self.post.kind]}/{self.slug}/")
        if self.post.kind == "project":
            L.append(f"Card:  status {self.post.status}, icon {self.post.icon}, accent {self.post.accent}")
        L.append(f"Info:  {self.words} words, {self.minutes} min read, dated {self.post.date.isoformat()}")
        L.append("")
        L.append("Files that " + ("would change:" if not self.written else "changed:"))
        width = max((len(r) for _, r in self.changes), default=0)
        for action, rel in self.changes:
            L.append(f"  {action}  {rel:<{width}}  {'; '.join(self.notes.get(rel, []))}".rstrip())
        extra = [n for rel, ns in self.notes.items() if rel not in {r for _, r in self.changes} for n in ns]
        for n in extra:
            L.append(f"  (no change)  {n}")
        if self.warnings:
            L += ["", "Notes and warnings:"] + [f"  - {w}" for w in self.warnings]
        if show_diff:
            L += ["", "Changes:", self.diff.rstrip()]
        if self.written:
            L += ["", "git status:", self.git_status.rstrip() if self.git_status else "  (git status unavailable)",
                  "", "Nothing was pushed. To publish, review the changes and run:", self.commit_commands]
        return "\n".join(L)


@dataclass
class Removal:
    title: str
    slug: str
    changes: list[tuple[str, str]]
    notes: dict[str, list[str]]
    warnings: list[str]
    diff: str
    written: bool
    git_status: str | None = None
    commit_commands: str = ""
    kind: str = "post"

    def report(self, show_diff: bool = False) -> str:
        L = ["DRY RUN - nothing was deleted or changed." if not self.written else "Done.", ""]
        w = 16 if self.kind == "post" else 19
        L.append(f"{'Removing ' + self.kind + ':':<{w}}{self.title}")
        L.append(f"{'URL:':<{w}}/{SECTION_OF[self.kind]}/{self.slug}/")
        L.append("")
        L.append("Files that " + ("would change:" if not self.written else "changed:"))
        width = max((len(r) for _, r in self.changes), default=0)
        for action, rel in self.changes:
            L.append(f"  {action}  {rel:<{width}}  {'; '.join(self.notes.get(rel, []))}".rstrip())
        listed = {r for _, r in self.changes}
        for rel, ns in self.notes.items():
            if rel not in listed:
                L += [f"  note  {rel}: {n}" for n in ns]
        if self.warnings:
            L += ["", "Notes and warnings:"] + [f"  - {w}" for w in self.warnings]
        if show_diff:
            L += ["", "Changes:", self.diff.rstrip()]
        if self.written:
            L += ["", "git status:", self.git_status.rstrip() if self.git_status else "  (git status unavailable)",
                  "", "Nothing was pushed. This is undoable until you commit: `git restore .` (and `git clean -fd` for new files).",
                  "To make the removal live, review and run:", self.commit_commands]
        return "\n".join(L)


class Publisher:
    def __init__(self, st: Settings):
        self.st = st
        self.root = Path(st.site_dir).expanduser().resolve()
        self.stage = Stage(self.root)
        self.notes: dict[str, list[str]] = {}
        self.warnings: list[str] = []

    def note(self, rel: str, text: str) -> None:
        self.notes.setdefault(rel, []).append(text)

    # ---- site checks -------------------------------------------------------
    def check_site(self, kind: str = "post") -> None:
        """kind 'post'/'project': that section's list page must exist; 'any': only the folder and template."""
        if not self.root.is_dir():
            raise PublishError(f"Site folder not found: {self.root}")
        needed = [TEMPLATE_FILE] + ([f"{SECTION_OF[kind]}/index.html"] if kind in SECTION_OF else [])
        for rel in needed:
            if not (self.root / rel).is_file():
                raise PublishError(f"{self.root} doesn't look like the site: missing {rel}.")

    def existing_tags(self) -> dict[str, str]:
        found = {}
        for p in sorted((self.root / TAGS_DIR).glob("*/index.html")):
            m = re.search(r"<title>(.*?)\s·\s", p.read_text(encoding="utf-8"), re.S)
            if m:
                found[p.parent.name] = html.unescape(m.group(1).strip())
        return found

    @staticmethod
    def display_name(raw: str) -> str:
        if any(c.isupper() or c.isspace() for c in raw):
            return collapse(raw)
        return " ".join(w.capitalize() for w in re.split(r"[-_]+", raw) if w)

    # ---- main --------------------------------------------------------------
    def run(self, md_text: str) -> Result:
        st = self.st
        self.check_site("any")
        post = parse_post(md_text, kind=st.kind)
        self.check_site(post.kind)
        self.warnings += post.warnings
        body = render_body(post)
        for n in body.notes:
            self.warnings.append(n)
        if post.toc and not body.headings:
            self.warnings.append("'toc: true' was set but the post has no headings, so there is no table of contents.")
        if ENGINE != "markdown-it-py":
            self.warnings.append("Using the python-markdown fallback: nested lists need 4-space indentation and a "
                                 "list needs a blank line before it. For Hugo-like (CommonMark) rendering install "
                                 "python-markdown-it-py.")

        # Refuse to overwrite a post/project folder (case-insensitively) unless --force.
        section = SECTION_OF[post.kind]
        posts_root = self.root / section
        for entry in posts_root.iterdir() if posts_root.is_dir() else []:
            if entry.is_dir() and entry.name.lower() == post.slug:
                if entry.name != post.slug:
                    raise PublishError(f"{section}/{entry.name}/ already exists with different capitalisation. "
                                       "Rename it to lowercase first.")
                if not st.force:
                    raise PublishError(f"{section}/{post.slug}/ already exists. "
                                       "Use --force to overwrite its index.html.")

        if post.kind == "project":
            return self.publish_project(post, body)

        # Tags: every tag link must point at a page that exists or that this run creates.
        known = self.existing_tags()
        skeleton = next(iter(sorted(self.root.glob(f"{TAGS_DIR}/*/index.html"))), None)
        tags: list[Tag] = []
        new_tag_slugs: list[str] = []
        for raw in post.tags:
            slug = slugify(raw)
            if slug in known:
                tags.append(Tag(known[slug], slug))
            elif skeleton is not None:
                tags.append(Tag(self.display_name(raw), slug))
                new_tag_slugs.append(slug)
            else:
                self.warnings.append(f"Tag {raw!r} has no page under {TAGS_DIR}/ and there is no existing tag page "
                                     "to copy, so it was left out (a link would 404).")

        page_rel = f"{POSTS_DIR}/{post.slug}/index.html"
        tpl = (self.root / TEMPLATE_FILE).read_text(encoding="utf-8")
        page = fill_template(tpl, post, body, tags, st.favicon_href)
        self.stage.write(page_rel, page)
        self.note(page_rel, ("replaced (--force)" if (self.root / page_rel).exists() else "new post page")
                  + f"; {len(body.headings)} heading(s)")

        self.update_blog_index(post, tags, body.minutes)
        for tag in tags:
            self.update_tag_page(tag, post, body.minutes, skeleton, is_new=tag.slug in new_tag_slugs)
        self.update_tags_index(tags)
        if st.rss:
            self.update_feeds(post)
        if st.sitemap:
            self.update_sitemap(post, new_tag_slugs)
        if st.home:
            self.update_home(post)

        changes = self.stage.changes()
        written = not st.dry_run
        if written:
            self.stage.apply()
        result = Result(post, post.slug, body.words, body.minutes, changes, self.notes, self.warnings,
                        self.stage.diff(), written)
        if written:
            result.git_status = self.git_status()
            result.commit_commands = self.commit_commands(post, [r for _, r in changes])
        return result

    # ---- projects ----------------------------------------------------------
    def publish_project(self, project: Project, body: Body) -> Result:
        st = self.st
        if project.tags:
            self.warnings.append("Project tags are shown as chips on the project card only; no /tags/ pages are "
                                 "created or linked for projects.")
        page_rel = f"{PROJECTS_DIR}/{project.slug}/index.html"
        tpl = (self.root / TEMPLATE_FILE).read_text(encoding="utf-8")
        page = fill_template(tpl, project, body, [], st.favicon_href)     # no tag links: /tags/ lists posts only
        self.stage.write(page_rel, page)
        self.note(page_rel, ("replaced (--force)" if (self.root / page_rel).exists() else "new project page")
                  + f"; {len(body.headings)} heading(s)")

        self.update_projects_index(project)
        feeds = (f"{PROJECTS_DIR}/index.xml", "index.xml")
        if st.rss:
            self.update_feeds(project, PROJECTS_DIR, feeds)
        if st.sitemap:
            self.update_sitemap(project, [], PROJECTS_DIR)
        if st.home:
            self.update_home_projects(project)

        changes = self.stage.changes()
        written = not st.dry_run
        if written:
            self.stage.apply()
        result = Result(project, project.slug, body.words, body.minutes, changes, self.notes, self.warnings,
                        self.stage.diff(), written)
        if written:
            result.git_status = self.git_status()
            result.commit_commands = self.commit_commands(project, [r for _, r in changes])
        return result

    def update_projects_index(self, p: Project) -> None:
        rel = f"{PROJECTS_DIR}/index.html"
        text = self.stage.read(rel)
        cards = list(PROJECT_CARD.finditer(text))
        opener_re = r'<div\s+class="projects-list"[^>]*>'
        base = cards[0].group(1) if cards else None
        if base is None:
            opener = re.search(rf"^([ \t]*){opener_re}", text, re.M)
            if not opener:
                raise PublishError(f"Couldn't find the project list (<div class=\"projects-list\">) in {rel}. "
                                   "If you have no projects yet it may be missing; add an empty list div first.")
            base = opener.group(1) + "  "
        card = project_card(base, p)
        href = f"/{PROJECTS_DIR}/{p.slug}/"
        text, action = upsert(text, cards, href, card, p.date, self.st.force, "\n\n")
        if action == "no-blocks":
            text = _insert_after_line(text, opener_re, lambda _i: card)
            action = "added"
        self.note(rel, {"added": "project card added", "replaced": "project card replaced (--force)",
                        "present": "project card already there, left as is"}[action])
        self.stage.write(rel, text)

    def update_home_projects(self, p: Project) -> None:
        rel = "index.html"
        if not self.stage.exists(rel):
            self.warnings.append("index.html not found; home page not updated.")
            return
        text = self.stage.read(rel)
        rows = list(PROJECT_ROW.finditer(text))
        opener_re = r'<div\s+class="project-list">'
        opener = re.search(rf"^([ \t]*){opener_re}", text, re.M)
        if not rows and not opener:
            self.warnings.append("No projects list found on the home page; not updated.")
            return
        base = rows[0].group(1) if rows else opener.group(1) + "\t\t"
        block = home_project_row(base, p)
        href = f"/{PROJECTS_DIR}/{p.slug}/"
        text, action = upsert(text, rows, href, block, p.date, self.st.force, "\n")
        if action == "no-blocks":
            text = _insert_after_line(text, opener_re, lambda _i: block)
            action = "added"
        rows = list(PROJECT_ROW.finditer(text))
        trimmed = 0
        for m in reversed(rows[self.st.home_projects_limit:]):
            end = m.end() + (1 if text[m.end():m.end() + 1] == "\n" else 0)
            text = text[:m.start()] + text[end:]
            trimmed += 1
        self.note(rel, {"added": "added to the home page's projects", "replaced": "row replaced (--force)",
                        "present": "already in the home page's projects"}[action]
                  + (f"; dropped {trimmed} older row(s) (limit {self.st.home_projects_limit})" if trimmed else ""))
        self.stage.write(rel, text)

    # ---- posts/index.html --------------------------------------------------
    def update_blog_index(self, post: Post, tags: list[Tag], minutes: int) -> None:
        rel = f"{POSTS_DIR}/index.html"
        text = self.stage.read(rel)
        cards = list(BLOG_CARD.finditer(text))
        base = cards[0].group(1) if cards else None
        if base is None:
            opener = re.search(r"^([ \t]*)<div\s+class=\"blog-list\"[^>]*data-blog-list[^>]*>", text, re.M)
            if not opener:
                raise PublishError(f"Couldn't find the blog list (data-blog-list) in {rel}.")
            base = opener.group(1) + "  "
        card = blog_card(base, post, tags, minutes)
        href = f"/{POSTS_DIR}/{post.slug}/"
        text, action = upsert(text, cards, href, card, post.date, self.st.force, "\n\n")
        if action == "no-blocks":
            text = _insert_after_line(text, r'<div\s+class="blog-list"[^>]*data-blog-list[^>]*>', lambda _i: card)
            action = "added"
        self.note(rel, {"added": "card added", "replaced": "card replaced (--force)",
                        "present": "card already there, left as is"}[action])

        # Sidebar counts come from the cards themselves, so they can't drift.
        years = Counter()
        total = 0
        for m in BLOG_CARD.finditer(text):
            ym = re.search(r'data-year="(\d{4})"', m.group(0))
            years[ym.group(1) if ym else str(_block_date(m.group(0)).year)] += 1
            total += 1
        text = self.fix_archive(text, total, years)
        text = self.fix_tag_cloud(text, tags)
        self.stage.write(rel, text)

    def fix_archive(self, text: str, total: int, years: Counter, drop_years: tuple = ()) -> str:
        blocks = list(YEAR_LI.finditer(text))
        all_block = next((m for m in blocks if m.group(2) == "all"), None)
        if not all_block:
            self.warnings.append(f"The /archive widget wasn't found in {POSTS_DIR}/index.html; counts not updated.")
            return text
        for year in sorted(set(years) - {m.group(2) for m in blocks}, reverse=True):
            blocks = list(YEAR_LI.finditer(text))
            year_blocks = [m for m in blocks if m.group(2) != "all"]
            year_indent = year_blocks[0].group(1) if year_blocks else all_block.group(1) + unit(all_block.group(1))
            new = year_block(all_block.group(0), all_block.group(1), year_indent, year)
            target = next((m for m in year_blocks if m.group(2).isdigit() and int(m.group(2)) < int(year)), None)
            if target:
                text = text[:target.start()] + new + "\n\n" + text[target.start():]
            else:
                anchor = (year_blocks or [all_block])[-1]
                text = text[:anchor.end()] + "\n\n" + new + text[anchor.end():]
            self.note(f"{POSTS_DIR}/index.html", f"new year {year} in /archive")

        def set_count(m):
            n = total if m.group(2) == "all" else years.get(m.group(2), 0)
            block = m.group(0)
            spans = list(re.finditer(r"<span>(\d+)</span>", block))
            if not spans:
                return block
            last = spans[-1]
            return block[:last.start()] + f"<span>{n}</span>" + block[last.end():]

        text = YEAR_LI.sub(set_count, text)
        for year in drop_years:
            hit = next((m for m in YEAR_LI.finditer(text) if m.group(2) == year), None)
            if hit:
                text = remove_block(text, hit, 2)
                self.note(f"{POSTS_DIR}/index.html", f"year {year} removed from /archive (no posts left)")
        self.note(f"{POSTS_DIR}/index.html",
                  "counts: all=" + str(total) + (", " if years else "")
                  + ", ".join(f"{y}={n}" for y, n in sorted(years.items(), reverse=True)))
        return text

    def fix_tag_cloud(self, text: str, tags: list[Tag]) -> str:
        entries = list(CLOUD_TAG.finditer(text))
        present = {m.group(2) for m in entries}
        missing = [t for t in tags if t.slug not in present]
        if not missing:
            return text
        if not entries and not re.search(r'class="blog-tag-cloud"', text):
            self.warnings.append(f"The /tags widget wasn't found in {POSTS_DIR}/index.html; new tags not added to it.")
            return text

        def block(ind, tag):
            return f'{ind}<a class="blog-tag-cloud__tag" href="/tags/{tag.slug}/">\n{ind}  {esc(tag.name)}\n{ind}</a>'

        for tag in missing:
            entries = list(CLOUD_TAG.finditer(text))
            if not entries:
                text = _insert_after_line(text, r'<div\s+class="blog-tag-cloud">', lambda i, t=tag: block(i + "  ", t))
            else:
                target = next((m for m in entries if html.unescape(m.group(3)).lower() > tag.name.lower()), None)
                ind = entries[0].group(1)
                if target:
                    text = text[:target.start()] + block(ind, tag) + "\n" + text[target.start():]
                else:
                    text = text[:entries[-1].end()] + "\n" + block(ind, tag) + text[entries[-1].end():]
            self.note(f"{POSTS_DIR}/index.html", f"tag {tag.name!r} added to the /tags widget")
        return text

    # ---- tags/<slug>/index.html and tags/index.html ------------------------
    def update_tag_page(self, tag: Tag, post: Post, minutes: int, skeleton: Path | None, is_new: bool) -> None:
        rel = f"{TAGS_DIR}/{tag.slug}/index.html"
        if is_new:
            text = skeleton.read_text(encoding="utf-8")
            text = re.sub(r"(<title>)[^<]*?(\s·\s[^<]*</title>)",
                          lambda m: m.group(1) + esc(tag.name) + m.group(2), text, count=1)
            text = re.sub(r'(<h1\s+id="term-title"[^>]*>\s*)/#[^<]*(<span)',
                          lambda m: m.group(1) + "/#" + esc(tag.name.lower()) + m.group(2), text, count=1)
            text = re.sub(r'(<link\s+rel="icon"[^>]*?\shref=")[^"]*(")',
                          lambda m: m.group(1) + self.st.favicon_href + m.group(2), text, count=1)
            first = TERM_CARD.search(text)
            base = first.group(1) if first else None
            text = re.sub(TERM_CARD.pattern + r"[ \t]*\n?", "", text, flags=TERM_CARD.flags)
            opener = re.search(r'^([ \t]*)<div\s+class="term-list">', text, re.M)
            if not opener:
                self.warnings.append(f"The tag page template {skeleton.name} has no term-list; "
                                     f"tag {tag.name!r} was NOT created.")
                return
            base = base if base is not None else opener.group(1) + "\t\t"
            text = _insert_after_line(text, r'<div\s+class="term-list">', lambda _i: term_card(base, post, minutes))
            self.note(rel, f"new tag page {tag.name!r}")
            self.stage.write(rel, text)
            return

        text = self.stage.read(rel)
        cards = list(TERM_CARD.finditer(text))
        opener = re.search(r'^([ \t]*)<div\s+class="term-list">', text, re.M)
        base = cards[0].group(1) if cards else (opener.group(1) + "\t\t" if opener else None)
        if base is None:
            self.warnings.append(f"{rel} has no term-list; the post isn't listed there.")
            return
        card = term_card(base, post, minutes)
        text, action = upsert(text, cards, f"/{POSTS_DIR}/{post.slug}/", card, post.date, self.st.force, "\n\n")
        if action == "no-blocks":
            text = _insert_after_line(text, r'<div\s+class="term-list">', lambda _i: card)
            action = "added"
        self.note(rel, {"added": "post listed", "replaced": "post entry replaced (--force)",
                        "present": "already listed"}[action])
        self.stage.write(rel, text)

    def update_tags_index(self, tags: list[Tag]) -> None:
        rel = f"{TAGS_DIR}/index.html"
        if not self.stage.exists(rel):
            if tags:
                self.warnings.append(f"{rel} doesn't exist, so the tag overview wasn't updated.")
            return
        text = self.stage.read(rel)

        def count_for(slug: str, fallback: int | None) -> int | None:
            page = f"{TAGS_DIR}/{slug}/index.html"
            return len(TERM_CARD.findall(self.stage.read(page))) if self.stage.exists(page) else fallback

        rows = list(TAX_ROW.finditer(text))
        present = {m.group(2) for m in rows}
        for tag in tags:
            if tag.slug in present:
                continue
            rows = list(TAX_ROW.finditer(text))
            n = count_for(tag.slug, 1)
            if not rows:
                text = _insert_after_line(text, r'<div\s+class="taxonomy-list">',
                                          lambda i, t=tag, n=n: taxonomy_row(i + "\t\t", t, n))
            else:
                name_of = lambda m: html.unescape(re.search(r'taxonomy-row__name">([^<]*)<', m.group(0)).group(1))
                target = next((m for m in rows if name_of(m).lower() > tag.name.lower()), None)
                ind = rows[0].group(1)
                if target:
                    text = text[:target.start()] + taxonomy_row(ind, tag, n) + "\n" + text[target.start():]
                else:
                    text = text[:rows[-1].end()] + "\n" + taxonomy_row(ind, tag, n) + text[rows[-1].end():]
            self.note(rel, f"tag {tag.name!r} added")

        def fix(m):
            n = count_for(m.group(2), None)
            if n is None:
                return m.group(0)
            return re.sub(r'(taxonomy-row__count">)\d+(<)', lambda c: f"{c.group(1)}{n}{c.group(2)}", m.group(0))

        before = text
        text = TAX_ROW.sub(fix, text)
        if text != before or rel in self.notes:
            self.note(rel, "counts updated")
        self.stage.write(rel, text)

    # ---- optional outputs --------------------------------------------------
    def update_feeds(self, post: Post, section: str = POSTS_DIR, feeds: tuple | None = None) -> None:
        path = f"/{section}/{post.slug}/"
        for rel in feeds or (f"{POSTS_DIR}/index.xml", "index.xml"):
            if not self.stage.exists(rel):
                self.warnings.append(f"{rel} not found; feed not updated.")
                continue
            text = self.stage.read(rel)
            items = list(RSS_ITEM.finditer(text))
            absolute = any(re.search(r"<link>https?://", m.group(0)) for m in items)
            url = (self.st.site_url.rstrip("/") + path) if absolute else path
            base = items[0].group(1) if items else "\t\t\t"
            block = rss_item(base, post, url)
            if items:
                text, action = upsert(text, items, url, block, post.date, self.st.force, "\n")
            else:
                text = text.replace("</channel>", block + "\n\t</channel>", 1)
                action = "added"
            build = re.search(r"<lastBuildDate>([^<]*)</lastBuildDate>", text)
            if build and post.date > parse_rfc822(build.group(1)):
                text = text[:build.start(1)] + rfc822(post.date) + text[build.end(1):]
            self.note(rel, {"added": "feed item added", "replaced": "feed item replaced (--force)",
                            "present": "feed item already there"}[action])
            self.stage.write(rel, text)

    def update_sitemap(self, post: Post, new_tag_slugs: list[str], section: str = POSTS_DIR) -> None:
        rel = "sitemap.xml"
        if not self.stage.exists(rel):
            self.warnings.append("sitemap.xml not found; not updated.")
            return
        text = self.stage.read(rel)
        absolute = bool(re.search(r"<loc>https?://", text))
        if not absolute and "<loc>" in text:
            self.warnings.append("sitemap.xml uses relative <loc> URLs. The sitemap protocol needs absolute ones "
                                 "(https://...), so search engines will ignore it. New entries follow the file's "
                                 "existing style.")
        added = []
        for path, when in [(f"/{section}/{post.slug}/", post.date)] + [(f"/{TAGS_DIR}/{s}/", post.date) for s in new_tag_slugs]:
            loc = (self.st.site_url.rstrip("/") + path) if absolute else path
            if f"<loc>{loc}</loc>" in text:
                continue
            entry = f"<url>\n    <loc>{loc}</loc>\n    <lastmod>{when.isoformat()}T00:00:00+00:00</lastmod>\n  </url>"
            end = text.rfind("</url>")
            if end != -1:
                text = text[:end + 6] + entry + text[end + 6:]
            else:
                text = text.replace("</urlset>", "  " + entry + "\n</urlset>", 1)
            added.append(path)
        self.note(rel, ("added " + ", ".join(added)) if added else "entries already there")
        self.stage.write(rel, text)

    def update_home(self, post: Post) -> None:
        rel = "index.html"
        if not self.stage.exists(rel):
            self.warnings.append("index.html not found; home page not updated.")
            return
        text = self.stage.read(rel)
        rows = list(POST_ROW.finditer(text))
        opener = re.search(r'^([ \t]*)<div\s+class="post-list">', text, re.M)
        if not rows and not opener:
            self.warnings.append("No 'latest writings' list found on the home page; not updated.")
            return
        base = rows[0].group(1) if rows else opener.group(1) + "\t\t"
        block = home_row(base, post)
        href = f"/{POSTS_DIR}/{post.slug}/"
        text, action = upsert(text, rows, href, block, post.date, self.st.force, "\n")
        if action == "no-blocks":
            text = _insert_after_line(text, r'<div\s+class="post-list">', lambda _i: block)
            action = "added"
        rows = list(POST_ROW.finditer(text))
        trimmed = 0
        for m in reversed(rows[self.st.home_limit:]):
            end = m.end() + (1 if text[m.end():m.end() + 1] == "\n" else 0)
            text = text[:m.start()] + text[end:]
            trimmed += 1
        self.note(rel, {"added": "added to 'latest writings'", "replaced": "row replaced (--force)",
                        "present": "already in 'latest writings'"}[action]
                  + (f"; dropped {trimmed} older row(s) (limit {self.st.home_limit})" if trimmed else ""))
        self.stage.write(rel, text)

    # ---- unpublish (the inverse of run) ---------------------------------------
    def find_entry_dir(self, wanted: str, kind: str) -> Path:
        """The folder of a published post or project; refuses anything that isn't a generated page."""
        section = SECTION_OF[kind]
        if not wanted or "/" in wanted or "\\" in wanted or wanted.startswith("."):
            raise PublishError(f"{wanted!r} isn't a {kind} folder name. Use the slug, e.g. my-{kind} "
                               "(run with --list to see them).")
        root = self.root / section
        dirs = [e for e in root.iterdir() if e.is_dir()] if root.is_dir() else []
        match = [e for e in dirs if e.name == wanted] or [e for e in dirs if e.name.lower() == wanted.lower()]
        if not match:
            have = ", ".join(sorted(e.name for e in dirs)) or "none"
            raise PublishError(f"There is no {kind} folder {section}/{wanted}/. Folders found: {have}.")
        folder = match[0]
        if folder.is_symlink() or not folder.resolve().is_relative_to(root.resolve()):
            raise PublishError(f"{section}/{folder.name} is a symlink or points outside the site; refusing.")
        page = folder / "index.html"
        try:
            text = page.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if 'class="page__title"' not in text:
            raise PublishError(f"{section}/{folder.name}/ doesn't look like a {kind} page (no page__title), so it "
                               "will not be deleted. Remove it by hand if you are sure.")
        return folder

    def resolve_entry(self, wanted: str) -> tuple[str, Path]:
        """Turn 'slug', 'posts/slug' or 'projects/slug' into (kind, folder). A bare slug is looked up
        according to Settings.kind; with 'auto' it must exist in only one of posts/ and projects/."""
        wanted = wanted.strip().strip("/")
        kind = self.st.kind
        for k, section in SECTION_OF.items():
            if wanted.startswith(section + "/"):
                kind, wanted = k, wanted[len(section) + 1:].strip("/")
        if kind in SECTION_OF:
            return kind, self.find_entry_dir(wanted, kind)
        found, errors = [], []
        for k in SECTION_OF:
            try:
                found.append((k, self.find_entry_dir(wanted, k)))
            except PublishError as exc:
                errors.append(str(exc))
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise PublishError(f"{wanted!r} exists as both a post and a project. Say which one: "
                               f"posts/{wanted} or projects/{wanted} (or --type post / --type project).")
        if any("isn't" in e or "symlink" in e or "doesn't look like" in e for e in errors):
            raise PublishError(next(e for e in errors if "isn't" in e or "symlink" in e or "doesn't look like" in e))
        names = {k: sorted(e.name for e in (self.root / sec).iterdir() if e.is_dir())
                 for k, sec in SECTION_OF.items() if (self.root / sec).is_dir()}
        raise PublishError(f"There is no folder {wanted!r} under {POSTS_DIR}/ or {PROJECTS_DIR}/. "
                           f"Posts: {', '.join(names.get('post', [])) or 'none'}. "
                           f"Projects: {', '.join(names.get('project', [])) or 'none'}.")

    @staticmethod
    def page_info(text: str) -> dict:
        h1 = re.search(r'<h1\s+class="page__title">\s*(.*?)\s*</h1>', text, re.S)
        t = re.search(r"<title>(.*?)\s·\s", text, re.S)
        raw = (h1 or t).group(1) if (h1 or t) else ""
        d = re.search(r'<time[^>]*datetime="(\d{4}-\d{2}-\d{2})', text)
        title = html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()
        return {"title": title, "date": d.group(1) if d else "", "placeholder": "POST TITLE" in text}

    def list_posts(self, kind: str = "all") -> list[dict]:
        """Published posts and projects (kind: 'all', 'post' or 'project'); each row carries 'kind' and 'section'."""
        self.check_site("any")
        kinds = list(SECTION_OF) if kind == "all" else [kind]
        out: list[dict] = []
        for k in kinds:
            section = SECTION_OF[k]
            index_file = self.root / section / "index.html"
            if not index_file.is_file():
                if kind != "all":
                    raise PublishError(f"{self.root} doesn't look like the site: missing {section}/index.html.")
                continue
            index = index_file.read_text(encoding="utf-8")
            rows = []
            for d in sorted((self.root / section).iterdir()):
                page = d / "index.html"
                if not d.is_dir() or d.is_symlink() or not page.is_file():
                    continue
                text = page.read_text(encoding="utf-8", errors="replace")
                if 'class="page__title"' not in text:
                    continue
                info = self.page_info(text)
                rows.append({"slug": d.name, "title": info["title"] or d.name, "date": info["date"], "kind": k,
                             "section": section, "listed": f'href="/{section}/{d.name}/"' in index,
                             "placeholder": info["placeholder"]})
            rows.sort(key=lambda r: (r["date"], r["slug"]), reverse=True)
            out += rows
        if not out and kind == "all" and not any((self.root / s2 / "index.html").is_file() for s2 in SECTION_OF.values()):
            raise PublishError(f"{self.root} doesn't look like the site: missing {POSTS_DIR}/index.html.")
        return out

    def _tracked(self, rel: str) -> bool:
        """Is anything at `rel` known to git? (read-only; True when git can't tell)"""
        try:
            r = subprocess.run(["git", "-C", str(self.root), "ls-files", "--", rel], capture_output=True,
                               text=True, timeout=20)
            return bool(r.stdout.strip()) if r.returncode == 0 else True
        except (OSError, subprocess.SubprocessError):
            return True

    def unpublish(self, wanted: str) -> Removal:
        st = self.st
        self.check_site("any")
        kind, folder = self.resolve_entry(wanted)
        section = SECTION_OF[kind]
        self.check_site(kind)
        slug = folder.name
        href = f"/{section}/{slug}/"
        page_rel = f"{section}/{slug}/index.html"
        info = self.page_info((folder / "index.html").read_text(encoding="utf-8", errors="replace"))

        if any(e.is_symlink() for e in folder.rglob("*")):
            raise PublishError(f"{section}/{slug}/ contains a symlink; remove it by hand first.")
        extras = sorted(e for e in folder.iterdir() if e.name != "index.html")
        if extras and not st.force:
            names = ", ".join(e.name for e in extras)
            raise PublishError(f"{section}/{slug}/ contains more than index.html ({names}). "
                               "Use --force to delete those too (they can't be shown in a diff).")

        self.stage.delete(page_rel)
        self.note(page_rel, f"{kind} page deleted")
        if extras:
            self.note(f"{section}/{slug}/", "--force: also deletes " + ", ".join(e.name for e in extras))

        if kind == "post":
            dropped = self.remove_from_tags(href, slug)
            self.remove_from_blog_index(href, dropped)
            self.remove_tag_rows(dropped)
            self.update_tags_index([])
            self.remove_from_feeds(slug)
            self.remove_from_sitemap(slug, dropped)
            self.remove_from_home(href)
        else:
            self.remove_from_projects_index(href)
            self.remove_from_feeds(slug, PROJECTS_DIR, (f"{PROJECTS_DIR}/index.xml", "index.xml"))
            self.remove_from_sitemap(slug, [], PROJECTS_DIR)
            self.remove_from_home_projects(href)

        changes = self.stage.changes()
        written = not st.dry_run
        if written:
            self.stage.apply()
            if extras:
                try:
                    shutil.rmtree(folder)
                except OSError as exc:
                    self.warnings.append(f"Could not delete everything in {section}/{slug}/: {exc}")
        result = Removal(info["title"] or slug, slug, changes, self.notes, self.warnings, self.stage.diff(), written,
                         kind=kind)
        if written:
            result.git_status = self.git_status()
            paths = [rel for action, rel in changes if action != "delete" or self._tracked(rel)]
            if extras and self._tracked(f"{section}/{slug}"):
                paths.append(f"{section}/{slug}")
            add = " ".join(shlex.quote(x) for x in sorted(set(paths))) or "."
            result.commit_commands = "\n".join([
                f"  cd {shlex.quote(str(self.root))}", f"  git add -A -- {add}",
                f"  git commit -m {shlex.quote('Remove ' + kind + ': ' + (info['title'] or slug))}", "  git push"])
        return result

    def can_drop_tag(self, tag_slug: str, removed_slug: str) -> bool:
        folder = self.root / TAGS_DIR / tag_slug
        others = sorted(e.name for e in folder.iterdir() if e.name not in ("index.html", "index.xml"))
        if others:
            self.warnings.append(f"Tag page {TAGS_DIR}/{tag_slug}/ is empty now but also contains "
                                 f"{', '.join(others)}, so it was kept.")
            return False
        link = f'href="/{TAGS_DIR}/{tag_slug}/"'
        for q in sorted((self.root / POSTS_DIR).glob("*/index.html")):
            if q.parent.name == removed_slug:
                continue
            try:
                if link in q.read_text(encoding="utf-8", errors="replace"):
                    self.warnings.append(f"Tag page {TAGS_DIR}/{tag_slug}/ has no posts listed but "
                                         f"{POSTS_DIR}/{q.parent.name}/ still links to it, so it was kept.")
                    return False
            except OSError:
                continue
        return True

    def remove_from_tags(self, href: str, slug: str) -> list[str]:
        """Take the post out of every tag page; delete tag pages that end up empty. Returns the deleted tag slugs."""
        dropped: list[str] = []
        for page in sorted(self.root.glob(f"{TAGS_DIR}/*/index.html")):
            tag = page.parent.name
            rel = f"{TAGS_DIR}/{tag}/index.html"
            if not self.stage.exists(rel):
                continue
            text = self.stage.read(rel)
            cards = list(TERM_CARD.finditer(text))
            hit = next((m for m in cards if _href(m.group(0)) == href), None)
            if not hit:
                continue
            left = len(cards) - 1
            if left == 0 and not self.st.keep_empty_tags and self.can_drop_tag(tag, slug):
                self.stage.delete(rel)
                self.note(rel, "tag page deleted: no posts left")
                feed = f"{TAGS_DIR}/{tag}/index.xml"
                if (self.root / feed).is_file():
                    self.stage.delete(feed)
                    self.note(feed, "tag feed deleted")
                dropped.append(tag)
                continue
            self.stage.write(rel, remove_block(text, hit, 2))
            self.note(rel, "post removed from the list" + ("; no posts left (page kept)" if left == 0 else ""))
        return dropped

    def remove_from_blog_index(self, href: str, dropped_tags: list[str]) -> None:
        rel = f"{POSTS_DIR}/index.html"
        text = self.stage.read(rel)
        hit = next((m for m in BLOG_CARD.finditer(text) if _href(m.group(0)) == href), None)
        if not hit:
            self.warnings.append(f"{href} had no card in {rel} (it was not listed), so the list and counts were "
                                 "left alone.")
            return
        ym = re.search(r'data-year="(\d{4})"', hit.group(0))
        year = ym.group(1) if ym else str(_block_date(hit.group(0)).year)
        text = remove_block(text, hit, 2)
        self.note(rel, "card removed")
        years: Counter = Counter()
        total = 0
        for m in BLOG_CARD.finditer(text):
            y = re.search(r'data-year="(\d{4})"', m.group(0))
            years[y.group(1) if y else str(_block_date(m.group(0)).year)] += 1
            total += 1
        text = self.fix_archive(text, total, years, drop_years=(year,) if years.get(year, 0) == 0 else ())
        for tag in dropped_tags:
            entry = next((m for m in CLOUD_TAG.finditer(text) if m.group(2) == tag), None)
            if entry:
                text = remove_block(text, entry, 1)
                self.note(rel, f"tag {tag!r} removed from the /tags widget")
        self.stage.write(rel, text)

    def remove_tag_rows(self, dropped_tags: list[str]) -> None:
        rel = f"{TAGS_DIR}/index.html"
        if not dropped_tags or not self.stage.exists(rel):
            return
        text = self.stage.read(rel)
        for tag in dropped_tags:
            row = next((m for m in TAX_ROW.finditer(text) if m.group(2) == tag), None)
            if row:
                text = remove_block(text, row, 1)
                self.note(rel, f"tag {tag!r} removed")
        self.stage.write(rel, text)

    def remove_from_feeds(self, slug: str, section: str = POSTS_DIR, feed_files: tuple | None = None) -> None:
        path = f"/{section}/{slug}/"
        if feed_files:
            feeds = list(feed_files)
        else:
            feeds = [f"{POSTS_DIR}/index.xml", "index.xml", f"{TAGS_DIR}/index.xml"]
            feeds += [str(x.relative_to(self.root)) for x in sorted(self.root.glob(f"{TAGS_DIR}/*/index.xml"))]
        for rel in feeds:
            if not self.stage.exists(rel):
                continue
            text = self.stage.read(rel)
            item = next((m for m in RSS_ITEM.finditer(text)
                         if re.search(r"<link>[^<]*" + re.escape(path) + r"</link>", m.group(0))), None)
            if item:
                gone_date = _block_date(item.group(0))
                text = remove_block(text, item, 1)
                build = re.search(r"<lastBuildDate>([^<]*)</lastBuildDate>", text)
                if build:                                   # undo the bump that publishing made
                    try:
                        was_bumped = parse_rfc822(build.group(1)) == gone_date
                    except ValueError:
                        was_bumped = False
                    rest = [d for d in (_block_date(m.group(0)) for m in RSS_ITEM.finditer(text)) if d > date.min]
                    if was_bumped and rest:
                        text = text[:build.start(1)] + rfc822(max(rest)) + text[build.end(1):]
                self.stage.write(rel, text)
                self.note(rel, "feed item removed")

    def remove_from_sitemap(self, slug: str, dropped_tags: list[str], section: str = POSTS_DIR) -> None:
        rel = "sitemap.xml"
        if not self.stage.exists(rel):
            return
        text = self.stage.read(rel)
        removed = []
        for path in [f"/{section}/{slug}/"] + [f"/{TAGS_DIR}/{t}/" for t in dropped_tags]:
            m = re.search(r"<url>\s*<loc>(?:https?://[^/<]+)?" + re.escape(path) + r"</loc>.*?</url>", text, re.S)
            if m:
                text = remove_span(text, m.start(), m.end())
                removed.append(path)
        if removed:
            self.note(rel, "removed " + ", ".join(removed))
            self.stage.write(rel, text)

    def remove_from_home(self, href: str) -> None:
        rel = "index.html"
        if not self.stage.exists(rel):
            return
        text = self.stage.read(rel)
        rows = list(POST_ROW.finditer(text))
        hit = next((m for m in rows if _href(m.group(0)) == href), None)
        if not hit:
            return
        base = hit.group(1)
        text = remove_block(text, hit, 1)
        self.note(rel, "removed from 'latest writings'")
        rows = list(POST_ROW.finditer(text))
        have = {_href(m.group(0)) for m in rows}
        if len(rows) < self.st.home_limit:       # refill from the next newest posts so the list stays full
            index = self.stage.read(f"{POSTS_DIR}/index.html")
            fresh = []
            for card in BLOG_CARD.finditer(index):
                h = _href(card.group(0))
                title = re.search(r'blog-card__title">([^<]*)<', card.group(0))
                if h and h not in have and title:
                    fresh.append(types.SimpleNamespace(slug=h.strip("/").split("/")[-1],
                                                       title=html.unescape(title.group(1)),
                                                       date=_block_date(card.group(0))))
            for post in fresh[: self.st.home_limit - len(rows)]:
                rows = list(POST_ROW.finditer(text))
                block = home_row(rows[0].group(1) if rows else base, post)
                if rows:
                    text = text[:rows[-1].end()] + "\n" + block + text[rows[-1].end():]
                else:
                    text = _insert_after_line(text, r'<div\s+class="post-list">', lambda _i, b=block: b)
                self.note(rel, f"added {post.title!r} to keep the list full")
        self.stage.write(rel, text)

    def remove_from_projects_index(self, href: str) -> None:
        rel = f"{PROJECTS_DIR}/index.html"
        text = self.stage.read(rel)
        hit = next((m for m in PROJECT_CARD.finditer(text) if _href(m.group(0)) == href), None)
        if not hit:
            self.warnings.append(f"{href} had no card in {rel} (it was not listed), so the list was left alone.")
            return
        self.stage.write(rel, remove_block(text, hit, 2))
        self.note(rel, "project card removed")

    def remove_from_home_projects(self, href: str) -> None:
        rel = "index.html"
        if not self.stage.exists(rel):
            return
        text = self.stage.read(rel)
        hit = next((m for m in PROJECT_ROW.finditer(text) if _href(m.group(0)) == href), None)
        if not hit:
            return
        base = hit.group(1)
        text = remove_block(text, hit, 1)
        self.note(rel, "removed from the home page's projects")
        rows = list(PROJECT_ROW.finditer(text))
        have = {_href(m.group(0)) for m in rows}
        if len(rows) < self.st.home_projects_limit:      # refill from the next newest projects
            index = self.stage.read(f"{PROJECTS_DIR}/index.html")
            fresh = []
            for card in PROJECT_CARD.finditer(index):
                h = _href(card.group(0))
                c = card.group(0)
                title = re.search(r'projects-card__title">([^<]*)<', c)
                if h and h not in have and title:
                    desc = re.search(r'projects-card__description">(.*?)</span>', c, re.S)
                    icon = re.search(r'<i class="fa-solid fa-([a-z0-9-]+)"', c)
                    accent = re.search(r"--project-accent:\s*var\(--([a-z]+)\)", c)
                    fresh.append(types.SimpleNamespace(
                        slug=h.strip("/").split("/")[-1], title=html.unescape(title.group(1)),
                        description=html.unescape(collapse(desc.group(1))) if desc else "",
                        icon=icon.group(1) if icon else DEFAULT_ICON,
                        accent=accent.group(1) if accent else DEFAULT_ACCENT, date=_block_date(c)))
            for p in fresh[: self.st.home_projects_limit - len(rows)]:
                rows = list(PROJECT_ROW.finditer(text))
                block = home_project_row(rows[0].group(1) if rows else base, p)
                if rows:
                    text = text[:rows[-1].end()] + "\n" + block + text[rows[-1].end():]
                else:
                    text = _insert_after_line(text, r'<div\s+class="project-list">', lambda _i, b=block: b)
                self.note(rel, f"added {p.title!r} to keep the list full")
        self.stage.write(rel, text)

    # ---- git (read-only) ---------------------------------------------------
    def git_status(self) -> str | None:
        try:
            r = subprocess.run(["git", "-C", str(self.root), "status", "--short"], capture_output=True,
                               text=True, timeout=20)
            return r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None

    def commit_commands(self, post: Post, paths: list[str]) -> str:
        add = " ".join(shlex.quote(p) for p in paths)
        return "\n".join([f"  cd {shlex.quote(str(self.root))}", f"  git add {add}",
                          f"  git commit -m {shlex.quote('Add ' + post.kind + ': ' + post.title)}", "  git push"])


def publish(md_text: str, settings: Settings | None = None) -> Result:
    return Publisher(settings or Settings()).run(md_text)


def unpublish(slug: str, settings: Settings | None = None) -> Removal:
    """Remove a published post again: its page, list card, counts, tag entries, feed/sitemap/home entries."""
    return Publisher(settings or Settings()).unpublish(slug)


def list_posts(settings: Settings | None = None, kind: str = "all") -> list[dict]:
    """Published posts and projects (kind 'all', 'post' or 'project')."""
    return Publisher(settings or Settings()).list_posts(kind)


# ---------------------------------------------------------------------------
# Remembered settings (used by the GUI dialog)
# ---------------------------------------------------------------------------
def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(data: dict) -> None:
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="site_publisher.py",
                                 description="Publish a Markdown post or project to the static site, or remove one again.")
    ap.add_argument("file", nargs="?", help="Markdown file with front matter, or - to read stdin")
    ap.add_argument("--site", type=Path, default=DEFAULT_SITE_DIR, help=f"site folder (default {DEFAULT_SITE_DIR})")
    ap.add_argument("-n", "--dry-run", action="store_true", help="show the planned changes, write nothing")
    ap.add_argument("--diff", action="store_true", help="also print the full diff of every changed file")
    ap.add_argument("--force", action="store_true",
                    help="publish: overwrite an existing post folder's index.html; delete: also remove extra files in it")
    ap.add_argument("--rss", action="store_true", help="add the post/project to its feed and index.xml")
    ap.add_argument("--sitemap", action="store_true", help="add the post/project (and new tag pages) to sitemap.xml")
    ap.add_argument("--home", action="store_true",
                    help="add the post to 'latest writings' (or the project to the projects list) on the home page")
    ap.add_argument("--favicon", default=FAVICON_HREF, help=f"favicon path for new pages (default {FAVICON_HREF})")
    ap.add_argument("--type", choices=KINDS, default="auto", dest="kind",
                    help="publish: post or project (auto = the front matter's 'type:', default post); "
                         "delete/list: only look at that kind (auto = both)")
    ap.add_argument("--list", action="store_true", help="list the published posts and projects and exit")
    ap.add_argument("--delete", metavar="SLUG",
                    help="remove a published post or project: SLUG, posts/SLUG or projects/SLUG (use -n to preview)")
    ap.add_argument("--keep-empty-tags", action="store_true",
                    help="with --delete: keep tag pages that have no posts left instead of deleting them")
    args = ap.parse_args(argv)

    modes = [bool(args.file), bool(args.list), bool(args.delete)]
    if sum(modes) != 1:
        ap.print_usage(sys.stderr)
        print("Error: give exactly one of: a Markdown file to publish, --delete SLUG, or --list.", file=sys.stderr)
        return 2

    settings = Settings(site_dir=args.site, favicon_href=args.favicon, force=args.force, dry_run=args.dry_run,
                        rss=args.rss, sitemap=args.sitemap, home=args.home, keep_empty_tags=args.keep_empty_tags,
                        kind=args.kind)
    try:
        if args.list:
            rows = list_posts(settings, "all" if args.kind == "auto" else args.kind)
            if not rows:
                print("Nothing published yet.")
            for r in rows:
                flags = ("  [not in the list]" if not r["listed"] else "") + ("  [unfilled template]" if r["placeholder"] else "")
                print(f"{r['kind']:<8} {r['date'] or '----------'}  {r['slug']:<32} {r['title']}{flags}")
            return 0
        if args.delete:
            removal = unpublish(args.delete, settings)
            print(removal.report(show_diff=args.diff))
            return 0
        try:
            text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"Error: can't read {args.file}: {exc}", file=sys.stderr)
            return 2
        result = publish(text, settings)
    except PublishError as exc:
        print(f"Error: {exc}\n\nNothing was written.", file=sys.stderr)
        return 1
    print(result.report(show_diff=args.diff))
    return 0


if __name__ == "__main__":
    sys.exit(main())
