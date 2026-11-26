# Handoff: Markdown-to-HTML app + static-site publisher (for Sadman)

Written 2026-11-25 for another Claude (or a later session) picking this up. Everything here is true as of
the last verified state: **115/115 scenario checks (Python 3.12 and 3.13), 18/18 GUI checks (Xvfb, 72 dpi),
real-markup comparison "ALL GOOD"**. Nothing has been pushed anywhere by Claude, and none of it has been run
on the user's real Arch machine by Claude (only on copies of his site inside a Linux sandbox) — the user
has run the GUI and one real **dry run** against his real site folder, which worked.

---------------------------------------------------------------------------------------------------

## 1. The user

- **Sadman**, 27, Bangladesh. Beginner programmer: CS50x (C, ~week 3). Arch Linux (Python 3.14.x),
  VS Code / JetBrains, Git + GitHub. Also wants to write a novel and make music (not relevant here).
- **How he wants answers:** direct, respectful, never patronising; comprehensive, beginner-friendly,
  well-formatted guides with clear steps; **Arch-compatible commands** (`sudo pacman -S ...`);
  for CS50 homework: hints/concepts, not full solutions (honesty policy).
- **Observed style:** short messages, lots of screenshots and raw terminal pastes, "Continue" when he wants
  you to keep going. He wants things *done*, then explained. He asked "tell me how the app even works"
  (so explanations of internals are welcome, in plain words).
- He is on the **free Claude plan** (no scheduled tasks, no browser/computer control).
- He **rejected an `add_repo` tool call** once (GitHub repo attach). Do not retry it; give him local
  commands to run instead.

## 2. Environment and paths (his machine)

| Thing | Path / fact |
|---|---|
| App folder | `/mnt/data/Markdown-to-html` (Data drive) — GitHub `Sadman-Samih/markdown-to-html` |
| App files | `markdown_to_html.py`, `site_publisher.py`, `md_render.py`, `markdown-to-html.png`, `markdown-to-html.svg`, `.gitignore` |
| Launcher | `~/.local/share/applications/markdown-to-html.desktop`, `Exec=python /mnt/data/Markdown-to-html/markdown_to_html.py` (confirmed), `StartupWMClass=Markdown-to-html` |
| Real site repo | **`/mnt/data/CODING/sudosadman-static`** (found with `find`) — GitHub `Sadman-Samih/sudosadman-static`, deploys to Vercel on `git push` to `main` |
| Duplicate | `/mnt/data/CODING/sudosadman-static (Copy)` — a copy he zipped for Claude; avoid publishing into it by accident |
| Hugo backup | GitHub `Sadman-Samih/enxity-hugo` (old Hugo site; site is `sudosadman.dpdns.org`) |
| Default site path in code | `~/sudosadman-static` (**does not exist on his machine**). He picks the real folder with **Browse…**; it is remembered in `~/.config/markdown-to-html/publish.json`. For the CLI use `--site /mnt/data/CODING/sudosadman-static`, or `ln -s /mnt/data/CODING/sudosadman-static ~/sudosadman-static`. Possible improvement: change `DEFAULT_SITE_DIR` in `site_publisher.py`. |
| Config/size file | `~/.config/markdown-to-html/size` (UI zoom, default 14pt) |

**Claude-side sandbox limits:** the shell can only reach package registries/GitHub via an allowlist (his live
site returned 403), so everything was tested on **copies of his site** unzipped in the scratchpad. The user
runs all git commands himself. Deliver files with `SendUserFile`; scratchpad files may vanish between sessions.

## 3. What the user provided to Claude

1. A first handoff attachment/context: Hugo site migrated to a plain-HTML site, Vercel deploy on push, two repos.
2. A long task spec ("add static-site publishing to my Markdown-to-HTML converter") — requirements in §6;
   it arrived truncated once and was resent whole.
3. Two zips: **`sudosadman-static (Copy)`** (the full site incl. `.git`; 28 tracked files + an untracked `.gitignore`) and
   **`Markdown-to-html (Copy)`** (his app: 336-line `markdown_to_html.py`, PNG, SVG, `.gitignore`).
4. Screenshots: the Data-drive folder, the first tiny app window ("make it a bit bigger"), the app-grid
   icon, the Publish dialog (site-folder-not-found error → no-front-matter error → a successful dry run).
5. Terminal pastes: a failed `git push` (PNG hadn't been `git mv`'d), `grep '^Exec'` on the launcher, `find` for
   the site folder.
6. Instructions this session: update/use/install guide for v1 → v2; "how to automate a test" (pytest suggestion
   given); "how the app works" (explained); **"add an option to delete any published files"** (done, §7);
   and this handoff.

## 4. Timeline in one paragraph

Hugo → static migration (done before this chat). Chat: how to write posts in the new format (3 options) →
`mdsite.py`/`mdsite_gui.py` (superseded) → standalone Tkinter app `markdown_to_html.py` in
`Markdown-to-html` → icon → UI too small (72 dpi scaling bug fixed) → GitHub upload help → **publisher
feature** (`site_publisher.py`, `md_render.py`, GUI "Publish to site…") → v1→v2 update/usage/install guides →
fixing his site path → **delete/unpublish feature + layout fix** → this handoff.

## 5. Architecture (three files, keep together)

- **`md_render.py`** — `render_markdown(text, line_breaks=False)`. markdown-it-py (CommonMark, like Hugo's
  goldmark) with `table` + `strikethrough`; falls back to python-markdown (stricter: 4-space nested lists,
  blank line before lists; no footnotes/attr_list in the primary engine). Post-processes `<hr />` → `<hr>`.
  Exposes `ENGINE`. Exits with an install hint if neither library exists.
- **`site_publisher.py`** (~1.6k lines) — all site logic; importable and a CLI.
  Config block at top: `DEFAULT_SITE_DIR`, `TEMPLATE_FILE="post-template.html"`, `POSTS_DIR`, `TAGS_DIR`,
  **`FAVICON_HREF="/images/favicon.png"`** (single config value, as required), `SITE_URL`,
  `HOME_POSTS_LIMIT=5` (assumption), `WORDS_PER_MINUTE=200`, `SETTINGS_FILE`.
  Key pieces: `parse_front_matter/parse_post` → `Post`; `render_body` → `Body` (ids, TOC headings, word count,
  inline-style stripping); `fill_template`; `Stage` (in-memory write/delete set, diff, atomic apply, rollback,
  path confinement); block generators (`blog_card`, `term_card`, `home_row`, `rss_item`, `taxonomy_row`,
  `year_block`); regexes (`BLOG_CARD`, `TERM_CARD`, `POST_ROW`, `RSS_ITEM`, `TAX_ROW`, `YEAR_LI`, `CLOUD_TAG`);
  `upsert()` / `remove_block()` / `remove_span()` (inverse operations); `Publisher` (`run`, `unpublish`,
  `list_posts`, `update_*`, `remove_*`, read-only `git_status`); `publish()`, `unpublish()`, `list_posts()`;
  `main()` CLI.
- **`markdown_to_html.py`** — Tkinter/ttk (clam) GUI: two panes (Markdown ⇄ HTML), Open/Paste/Clear,
  Copy HTML / Preview in browser / Save .html, **Publish to site…** dialog (`PublishDialog`), zoom
  (Ctrl +/−/0, Ctrl+wheel), tk-scaling fix (72→96 dpi), icon via `iconphoto` + `className="Markdown-to-html"`,
  clipboard via `wl-copy`/`xclip` with Tk fallback, small CLI (`file`, `-`, `--full`, `--breaks`).

Dependencies on Arch: `sudo pacman -S --needed tk python-markdown-it-py` (+ optional `wl-clipboard`/`xclip`).

## 6. The publishing spec (what must stay true)

Input: Markdown with front matter — `title` (required), `description` (required), `date` (YYYY-MM-DD, default
today), `tags` (list, optional), `toc` (bool; default true if 3+ `##`), optional `slug`.

Outputs (all implemented):
1. `posts/<slug>/index.html` from `post-template.html`: slug lowercase/hyphenated/ASCII; `POST TITLE` replaced in
   `<title>` (`{title} · Sadman Samih — Software Developer`) and `<h1 class="page__title">`; meta description;
   `<time datetime="{date}T00:00:00+00:00">{date}</time>`; `N words`; `ceil(words/200)` as `N min`; body inside
   `<div class="page__content">` starting at `##` (no `<h1>`, nothing demoted); unique heading `id`s; no inline
   styles; `<aside class="page-toc">` with nested `<ul>` only when enabled; tags `<section class="terms">`
   linking `/tags/<slug>/` or the whole `<footer class="page__footer">` removed; all HTML comments removed;
   `& < > "` escaped, `&#39;` for apostrophes in attributes. Head, nav, footer of the template untouched.
2. New `<article class="blog-card">` directly above the first existing card in `posts/index.html` (by date,
   newest first); `data-search="{title lower}  {tags lower}  {year}"` (two spaces); re-runnable (same href skipped).
3. "all years"/year counts recomputed (year entry created if missing); new tags added to the sidebar cloud.
4. Every tag link has a page: existing page gets the post; new tag → page cloned from an existing tag page;
   if impossible → warning and the link is omitted (never a 404 link).
5. Optional flags: `--rss` (posts/index.xml + index.xml), `--sitemap`, `--home` (latest-writings list).

Safety rules (from the spec, verbatim in spirit): work only inside the configured repo path; never overwrite an
existing post folder without `--force`; keep dry-run (`-n`); **never run `git push`** — print `git status` and
a suggested commit command; favicon path is one config value; do not alter head/nav/footer.

## 7. Delete / unpublish (added this session)

- CLI: `--list`, `--delete SLUG` (`-n` to preview, `--force` to also remove extra files in the folder,
  `--keep-empty-tags`). GUI: dialog section **"Published posts"** (Refresh list / Preview delete (dry run) /
  Delete selected… with a confirmation box). List shows date, folder, title and flags
  (`not in list`, `unfilled template`).
- It reverses everything publishing did: deletes `posts/<slug>/index.html` (+folder if empty), removes the blog
  card, recounts "all years"/year counts (drops a now-empty year entry), removes the post from every tag page,
  **deletes tag pages that become empty** (and their `index.xml`, overview row, cloud entry, sitemap `<url>`)
  unless still linked from another post (then kept + warning) or `--keep-empty-tags`, removes feed items
  (posts, home, tags feeds), restores `lastBuildDate` if the removed post had bumped it, removes sitemap
  entries, removes the home "latest writings" row and refills it from the next newest posts up to the limit.
- **Round-trip property (tested): publish → delete yields a byte-identical tree**, with and without
  `--rss/--sitemap/--home`, for new/existing tags, new year, backdated, apostrophes/ampersands, absolute-URL
  feeds/sitemap, CRLF sites, and either delete order.
- Guard rails: slug must be a plain folder name (no `/`, `..`, leading dot); target must contain
  `class="page__title"` (so `posts/page/` etc. are refused); symlinks refused; extra files need `--force`
  (those are `rmtree`d after the text changes succeed — not diffable/rollbackable); all text edits are staged
  and applied atomically with rollback; the suggested `git add -A -- <paths>` names only paths git tracks
  (otherwise `git add` would fail), and it never pushes. Undo until commit: `git restore .` + `git clean -fd`.

## 8. Testing (how to re-verify)

Files (shipped as `markdown-to-html-dev-tests.tar.gz`, unpack into the app folder so `tests/` sits next to
`site_publisher.py`; **don't ship them to the user's site repo**):

```bash
SITE=/path/to/a/COPY/of/sudosadman-static          # never the real one
python -I tests/scenarios.py  "$SITE" "$PWD/runs"   # 115 checks; scratch dir MUST be absolute
python -I tests/check_real.py "$SITE"                # generated blocks vs real Hugo markup -> "ALL GOOD"
python -I tests/run_cli.py --site "$SITE" --list     # launcher for -I runs
# GUI (needs python3.12 with tk + xvfb + imagemagick `import`):
HOME=$PWD/fakehome xvfb-run -a -s "-screen 0 1600x1000x24 -dpi 72" env HOME=$PWD/fakehome \
  /usr/bin/python3.12 -I tests/gui_publish_test.py "$SITE-copy" shots tests/sample-post.md   # 18 checks
```

Traps already hit: a **relative** scratch dir makes `os.symlink` tests dangle (false failures); hashing must
**exclude `.git`** (`git status` rewrites `.git/index`); the GUI test needs a *fresh* site copy each run
(re-publishing the same post correctly errors); run Python with `-I` on extracted/untrusted data and use a
launcher script (`run_cli.py`) because `-I` drops the script dir from `sys.path`; Python 3.13 in the sandbox
had no tkinter → GUI tests use `/usr/bin/python3.12`.

## 9. Facts about his real site that drive the code

- Hugo-generated markup with odd indentation: `posts/index.html` uses **spaces**, tag pages/feeds use
  **tabs**, `<li>` for years is nested 2 deeper than "all years". Generators copy the real indentation and were
  compared line-by-line (only intended difference: Hugo emits `&amp;#39;` in `data-search`, the tool emits `&#39;`).
- Counts are recomputed from the cards (not incremented); tag overview counts from tag pages.
- Existing tag pages: `creative-writing`, `game-development`, `retrospectives`, `welcome` (each has `index.xml`).
  Tags keep the capitalisation written in front matter; lowercase input is title-cased for *new* tags.
- Tag feeds (`tags/*/index.xml`) are not **added to** by publish (known gap). Delete also strips the post from
  them (code path in `remove_from_feeds`; **not covered by a test**, since publish never adds there).
- `posts/launch/` is the only real post; `posts/migration/index.html` is the unfilled template.
- Vercel serves every committed file; `.gitignore` doesn't untrack already-tracked files.

## 10. Open issues in HIS repo (not fixed by Claude; he has the commands)

1. `post-template.html` is **tracked → publicly served**. Fix: `git rm --cached post-template.html`, commit
   `.gitignore` (it contains only `post-template.html`, currently untracked).
2. `posts/migration/index.html` is the raw template (`POST TITLE` ×2); HEAD still has `posts/Migration/` (a staged
   rename). Fill it with the tool (`--force`) or delete it (the new delete feature can do it:
   `--delete migration`).
3. 13 pages use the broken favicon path `/static/images/favicon.png` (real: `/images/favicon.png`).
   `grep -rl '/static/images/favicon.png' --include='*.html' . | xargs sed -i 's#/static/images/favicon.png#/images/favicon.png#g'`
4. `sitemap.xml` uses relative `<loc>` URLs (invalid for crawlers); the tool follows the file's style and warns.
5. The launch card's `data-search` contains `&amp;#39;`, so searching "we're" won't match.
6. `HOME_POSTS_LIMIT=5` is an assumption; "Published on" line isn't generated; tag feeds not updated on publish.

## 11. State at handoff and suggested next steps

- He ran a **dry run** of a "Test post" against `/mnt/data/CODING/sudosadman-static`: planned a new page,
  card (counts → 2), tag `Test`, tag overview update. He had not (as far as the chat shows) published for real.
- He has not yet received/applied the delete + layout-fix version unless he installs the three files delivered
  with this handoff (steps: copy `markdown_to_html.py`, `site_publisher.py`, `md_render.py` into
  `/mnt/data/Markdown-to-html/`; launcher needs no change).
- Reasonable next steps: help him do the §10 repo fixes safely (commit them separately from posts); a real first
  post; set `DEFAULT_SITE_DIR` to his real path; optionally add RSS to tag feeds; optionally the `pytest` file
  from the chat (`tests/test_publish.py`, CLI-based, copies the real site to a tmp dir) — suggested, not verified.
- When he pastes an error, ask for the full text; the launcher hides stderr (tell him to run
  `python /mnt/data/Markdown-to-html/markdown_to_html.py` in a terminal).

## 12. Working notes for the next Claude

- Keep replies concise and Arch-specific; never push for him; show a dry run before any write; say plainly
  that tests ran on copies, not on his machine.
- Don't re-derive the markup: use `tests/check_real.py` when touching generators.
- Any change to publish logic needs a matching inverse in `unpublish` and a round-trip scenario (S13/S14/S17).
- Memory: a project-scoped note exists at `/projects/<id>/areas/markdown-to-html-app.md`; account-level site
  notes at `/areas/sudosadman-site.md`.
