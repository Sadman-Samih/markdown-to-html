#!/usr/bin/env python3
"""
Markdown to HTML - paste Markdown on the left, copy the HTML on the right.

Run the window:        python markdown_to_html.py
Convert from terminal: python markdown_to_html.py post.md            (HTML fragment)
                       python markdown_to_html.py post.md --full     (complete page)
                       cat post.md | python markdown_to_html.py -    (read stdin)

Publish a post to the static site, or delete one again (also in the window: "Publish to site..."):
                       python site_publisher.py post.md --dry-run     (see docs in site_publisher.py)
                       python site_publisher.py --list
                       python site_publisher.py --delete my-post --dry-run

Dependencies (Arch):   sudo pacman -S tk python-markdown-it-py
                       (python-markdown also works as a fallback, but is stricter about nested lists)
Optional:              sudo pacman -S wl-clipboard   (Wayland) or xclip (X11), so the
                       copied HTML stays in the clipboard after you close the window.

Keep markdown_to_html.py, md_render.py and site_publisher.py in the same folder.
"""
import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import webbrowser
from pathlib import Path

from md_render import render_markdown

FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>{style}
</head>
<body>
{body}
</body>
</html>
"""

PREVIEW_STYLE = """
<style>
  body { max-width: 44rem; margin: 2rem auto; padding: 0 1rem; font: 16px/1.65 system-ui, sans-serif; }
  pre { background: #f4f4f4; padding: 1em; overflow: auto; border-radius: 6px; }
  code { background: #f4f4f4; padding: .1em .3em; border-radius: 4px; }
  pre code { padding: 0; background: none; }
  table { border-collapse: collapse; }
  th, td { border: 1px solid #ccc; padding: .4em .8em; }
  blockquote { margin-left: 0; padding-left: 1em; border-left: 4px solid #ccc; color: #555; }
  img { max-width: 100%; }
</style>"""


def convert(text, full_page=False, line_breaks=False, style=""):
    """Markdown text -> HTML string. Front matter (--- ... ---) is dropped, and its title is used."""
    title = ""
    m = FRONT_MATTER.match(text)
    if m:
        for line in m.group(1).splitlines():
            key, _, value = line.partition(":")
            if key.strip().lower() == "title":
                title = value.strip().strip("\"'")
        text = text[m.end():]

    body = render_markdown(text, line_breaks)

    if not full_page:
        return body
    if not title:
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.S)
        title = html.unescape(re.sub(r"<[^>]+>", "", h1.group(1))).strip() if h1 else "Untitled"
    return PAGE.format(title=html.escape(title), style=style, body=body)


def copy_to_clipboard(widget, text):
    """Put text on the clipboard. Uses wl-copy/xclip when present so it survives closing the app."""
    widget.clipboard_clear()
    widget.clipboard_append(text)
    widget.update()  # lets Tk hand the data to the clipboard manager, if there is one
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        cmd = ["wl-copy"]
    elif os.environ.get("DISPLAY") and shutil.which("xclip"):
        cmd = ["xclip", "-selection", "clipboard"]
    else:
        return
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p.communicate(text.encode("utf-8"), timeout=3)
    except Exception:
        pass  # Tk's own clipboard is already set


def run_gui():
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import filedialog, messagebox, ttk

    CONFIG = Path.home() / ".config" / "markdown-to-html" / "size"
    DEFAULT_SIZE, MIN_SIZE, MAX_SIZE = 14, 9, 30  # UI font size in points; editors are 2 larger

    class PublishDialog(tk.Toplevel):
        """Publish the post or project in the editor to the static site, or delete a published one again.
        Dry run first; it never runs git push."""

        def __init__(self, app, sp):
            super().__init__(app)
            self.app, self.sp, self.commands = app, sp, ""
            self.title("Publish to site")
            self.geometry("1000x760")
            self.minsize(700, 520)
            self.transient(app)
            if hasattr(app, "icon_image"):
                self.iconphoto(False, app.icon_image)

            saved = sp.load_settings()
            self.var_site = tk.StringVar(value=saved.get("site_dir") or str(sp.DEFAULT_SITE_DIR))
            self.var_force = tk.BooleanVar(value=bool(saved.get("force", False)))
            self.var_rss = tk.BooleanVar(value=bool(saved.get("rss", False)))
            self.var_sitemap = tk.BooleanVar(value=bool(saved.get("sitemap", False)))
            self.var_home = tk.BooleanVar(value=bool(saved.get("home", False)))
            self.var_keep_tags = tk.BooleanVar(value=bool(saved.get("keep_empty_tags", False)))
            kind = saved.get("kind", "auto")
            self.var_kind = tk.StringVar(value=kind if kind in ("auto", "post", "project") else "auto")

            top = ttk.Frame(self, padding=(12, 12, 12, 4))
            top.pack(fill="x")
            top.columnconfigure(1, weight=1)
            ttk.Label(top, text="Site folder").grid(row=0, column=0, sticky="w")
            entry = ttk.Entry(top, textvariable=self.var_site)
            entry.grid(row=0, column=1, sticky="ew", padx=8)
            entry.bind("<Return>", lambda e: self.refresh_posts())
            ttk.Button(top, text="Browse…", command=self.browse).grid(row=0, column=2)
            kinds = ttk.Frame(top)
            kinds.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
            ttk.Label(kinds, text="Publish as").pack(side="left", padx=(0, 10))
            for value, label in (("auto", "From front matter (type:)"), ("post", "Blog post"), ("project", "Project")):
                ttk.Radiobutton(kinds, text=label, value=value, variable=self.var_kind).pack(side="left", padx=(0, 14))
            # Two columns, so nothing is cut off when the window is narrow.
            opts = ttk.Frame(top)
            opts.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
            for i, (text, var) in enumerate((
                    ("Force (overwrite / delete extras)", self.var_force),
                    ("Keep empty tag pages", self.var_keep_tags),
                    ("Add to RSS feeds", self.var_rss),
                    ("Add to sitemap", self.var_sitemap),
                    ("Update home page list", self.var_home))):
                ttk.Checkbutton(opts, text=text, variable=var).grid(row=i // 2, column=i % 2, sticky="w",
                                                                      padx=(0, 24))

            btns = ttk.Frame(self, padding=(12, 8, 12, 6))
            btns.pack(fill="x")
            ttk.Button(btns, text="Dry run (preview)", command=lambda: self.go(True)).pack(side="left")
            ttk.Button(btns, text="Publish (write files)", command=lambda: self.go(False)).pack(side="left", padx=8)
            ttk.Button(btns, text="Copy git commands", command=self.copy_commands).pack(side="left")

            # ---- published posts (delete) ----
            posts = ttk.LabelFrame(self, text="Published posts and projects", padding=8)
            posts.pack(fill="x", padx=12, pady=(2, 6))
            holder = ttk.Frame(posts)
            holder.pack(fill="x")
            self.tree = ttk.Treeview(holder, columns=("kind", "date", "slug", "title", "note"), show="headings",
                                     height=5, selectmode="browse")
            for col, label, width, stretch in (("kind", "Type", 100, False), ("date", "Date", 135, False),
                                               ("slug", "Folder", 210, False), ("title", "Title", 250, True),
                                               ("note", "", 150, False)):
                self.tree.heading(col, text=label)
                self.tree.column(col, width=width, minwidth=60, stretch=stretch)
            tsb = ttk.Scrollbar(holder, command=self.tree.yview)
            self.tree.configure(yscrollcommand=tsb.set)
            tsb.pack(side="right", fill="y")
            self.tree.pack(side="left", fill="x", expand=True)
            row = ttk.Frame(posts)
            row.pack(fill="x", pady=(6, 0))
            ttk.Button(row, text="Refresh list", command=self.refresh_posts).pack(side="left")
            ttk.Button(row, text="Preview delete (dry run)", command=lambda: self.delete_post(True)).pack(
                side="left", padx=8)
            ttk.Button(row, text="Delete selected…", command=lambda: self.delete_post(False)).pack(side="left")

            box = ttk.Frame(self, padding=(12, 0, 12, 12))
            box.pack(fill="both", expand=True)
            self.log = tk.Text(box, wrap="word", font=app.mono, padx=8, pady=8, state="disabled", height=8)
            ys = ttk.Scrollbar(box, command=self.log.yview)
            self.log.configure(yscrollcommand=ys.set)
            ys.pack(side="right", fill="y")
            self.log.pack(side="left", fill="both", expand=True)
            self.log.tag_configure("add", foreground="#1a7f37")
            self.log.tag_configure("del", foreground="#cf222e")
            self.log.tag_configure("hunk", foreground="#0550ae")
            self.log.tag_configure("err", foreground="#cf222e")
            self.show("Publish: fill in the front matter (title, description, ...) in the editor, then click\n"
                      "'Dry run' to see exactly what would change. Nothing is written until you click 'Publish'.\n"
                      "Blog post or project? 'From front matter' reads a 'type: project' line (no line = blog post).\n"
                      "Projects also take: status (active | paused | completed), icon (e.g. code), accent (e.g. pink).\n\n"
                      "Delete: pick a post or project in the list and use 'Preview delete'. Nothing is pushed either "
                      "way, and until you commit, git can undo it.")
            self.refresh_posts(quiet=True)

        # ---- helpers ----
        def site_dir(self):
            return Path(self.var_site.get().strip()).expanduser()

        def settings(self, dry_run):
            return self.sp.Settings(site_dir=self.site_dir(), force=self.var_force.get(), dry_run=dry_run,
                                    rss=self.var_rss.get(), sitemap=self.var_sitemap.get(),
                                    home=self.var_home.get(), keep_empty_tags=self.var_keep_tags.get(),
                                    kind=self.var_kind.get())

        def remember(self):
            self.sp.save_settings({"site_dir": str(self.site_dir()), "force": self.var_force.get(),
                                   "rss": self.var_rss.get(), "sitemap": self.var_sitemap.get(),
                                   "home": self.var_home.get(), "keep_empty_tags": self.var_keep_tags.get(),
                                   "kind": self.var_kind.get()})

        def browse(self):
            path = filedialog.askdirectory(parent=self, initialdir=self.var_site.get() or str(Path.home()),
                                           title="Choose the site folder")
            if path:
                self.var_site.set(path)
                self.refresh_posts(quiet=True)

        def show(self, text, error=False):
            self.log.configure(state="normal")
            self.log.delete("1.0", "end")
            for line in text.split("\n"):
                tag = "err" if error else ("add" if line.startswith("+") and not line.startswith("+++")
                                           else "del" if line.startswith("-") and not line.startswith("---")
                                           else "hunk" if line.startswith("@@") else "")
                self.log.insert("end", line + "\n", tag)
            self.log.configure(state="disabled")
            self.log.see("1.0")

        def refresh_posts(self, quiet=False):
            self.tree.delete(*self.tree.get_children())
            try:
                rows = self.sp.list_posts(self.settings(True), "all")
            except self.sp.PublishError as exc:
                if not quiet:
                    self.show(f"Error: {exc}", error=True)
                return
            except Exception as exc:
                if not quiet:
                    self.show(f"Unexpected error: {exc!r}", error=True)
                return
            for r in rows:
                note = "unfilled template" if r["placeholder"] else ("" if r["listed"] else "not in list")
                self.tree.insert("", "end", iid=f"{r['section']}/{r['slug']}",
                                 values=("project" if r["kind"] == "project" else "blog post", r["date"], r["slug"],
                                         r["title"], note))

        # ---- publish ----
        def go(self, dry_run):
            text = self.app.source()
            if not text.strip():
                self.show("The editor is empty. Paste a post with front matter first.", error=True)
                return
            site = self.site_dir()
            if not dry_run and not messagebox.askyesno(
                    "Publish", f"Write the changes into\n{site}\n\nNothing is pushed; you run git yourself.\n"
                               "Tip: do a dry run first.", parent=self):
                return
            settings = self.settings(dry_run)
            try:
                result = self.sp.publish(text, settings)
            except self.sp.PublishError as exc:
                self.show(f"Error: {exc}\n\nNothing was written.", error=True)
                return
            except Exception as exc:  # keep the window alive whatever happens
                self.show(f"Unexpected error: {exc!r}\n\nNothing was written (or it was rolled back).", error=True)
                return
            self.remember()
            self.commands = "\n".join(l.strip() for l in result.commit_commands.splitlines()) if result.written else ""
            self.show(result.report(show_diff=dry_run))
            self.app.var_status.set("Published to the site folder (not pushed)." if result.written
                                    else "Dry run finished - nothing was written.")
            if result.written:
                self.refresh_posts(quiet=True)

        # ---- delete ----
        def delete_post(self, dry_run):
            chosen = self.tree.selection()
            if not chosen:
                self.show("Select a post or project in the 'Published posts and projects' list first.", error=True)
                return
            slug = chosen[0]                       # "posts/<folder>" or "projects/<folder>"
            title = self.tree.set(slug, "title")
            what = ("its list card, feeds, sitemap and home page entries" if slug.startswith("projects/")
                    else "its entries (list card, counts, tag pages, feeds, sitemap, home page)")
            if not dry_run and not messagebox.askyesno(
                    "Delete", f"Delete \u201c{title}\u201d?\n\nThis removes {slug}/ and {what} in\n"
                              f"{self.site_dir()}\n\nNothing is pushed. Until you commit, git can undo it.\n"
                              "Tip: use 'Preview delete' first.", icon="warning", parent=self):
                return
            try:
                removal = self.sp.unpublish(slug, self.settings(dry_run))
            except self.sp.PublishError as exc:
                self.show(f"Error: {exc}\n\nNothing was changed.", error=True)
                return
            except Exception as exc:
                self.show(f"Unexpected error: {exc!r}\n\nNothing was changed (or it was rolled back).", error=True)
                return
            self.remember()
            self.commands = "\n".join(l.strip() for l in removal.commit_commands.splitlines()) if removal.written else ""
            self.show(removal.report(show_diff=dry_run))
            self.app.var_status.set("Deleted from the site folder (not pushed)." if removal.written
                                    else "Delete preview finished - nothing was changed.")
            if removal.written:
                self.refresh_posts(quiet=True)

        def copy_commands(self):
            if not self.commands:
                self.show("Publish or delete first - the git commands are shown (and copied from here) after a "
                          "real run.", error=True)
                return
            copy_to_clipboard(self, self.commands)
            self.app.var_status.set("Git commands copied to the clipboard.")

    class App(tk.Tk):
        def __init__(self):
            super().__init__(className="Markdown-to-html")  # window class, matched by the .desktop launcher
            self.title("Markdown to HTML")
            icon_file = Path(__file__).resolve().parent / "markdown-to-html.png"
            if icon_file.exists():
                try:
                    self.icon_image = tk.PhotoImage(file=str(icon_file))  # keep a reference
                    self.iconphoto(True, self.icon_image)
                except tk.TclError:
                    pass
            self.geometry("1400x860")
            self.minsize(1100, 560)
            self.job = None
            self.last_dir = str(Path.home())
            self.var_full = tk.BooleanVar(value=False)
            self.var_breaks = tk.BooleanVar(value=False)
            self.var_status = tk.StringVar(value="Paste or type Markdown on the left.")

            # Some displays report 72 dpi, which makes every font tiny. Use the usual 96 dpi instead.
            if float(self.tk.call("tk", "scaling")) < 1.3:
                self.tk.call("tk", "scaling", 4 / 3)

            self.style = ttk.Style(self)
            try:
                self.style.theme_use("clam")
            except tk.TclError:
                pass
            self.size = self.load_size()
            self.mono = tkfont.Font(family="monospace", size=self.size + 2)
            self.apply_size()

            bar = ttk.Frame(self, padding=(10, 10, 10, 6))
            bar.pack(fill="x")
            ttk.Button(bar, text="Open .md", command=self.open_file).pack(side="left")
            ttk.Button(bar, text="Paste clipboard", command=self.paste).pack(side="left", padx=6)
            ttk.Button(bar, text="Clear", command=self.clear).pack(side="left")
            ttk.Button(bar, text="Copy HTML", command=self.copy_html).pack(side="right")
            ttk.Button(bar, text="Preview in browser", command=self.preview).pack(side="right", padx=6)
            ttk.Button(bar, text="Save .html", command=self.save_file).pack(side="right")
            ttk.Button(bar, text="Publish to site…", command=self.open_publish).pack(side="right", padx=(0, 6))

            panes = ttk.PanedWindow(self, orient="horizontal")
            panes.pack(fill="both", expand=True, padx=8, pady=4)
            self.src = self._text_pane(panes, "Markdown")
            self.out = self._text_pane(panes, "HTML", readonly=True, header=self._output_options)

            ttk.Label(self, textvariable=self.var_status, padding=(10, 2, 10, 8)).pack(fill="x")

            self.src.bind("<<Modified>>", self.on_modified)
            self.bind_all("<Control-Shift-C>", lambda e: self.copy_html())
            self.bind_all("<Control-Shift-c>", lambda e: self.copy_html())
            # zoom: Ctrl + / Ctrl - / Ctrl 0, or Ctrl + mouse wheel
            for key in ("<Control-equal>", "<Control-plus>", "<Control-KP_Add>"):
                self.bind_all(key, lambda e: self.zoom(+1))
            for key in ("<Control-minus>", "<Control-KP_Subtract>"):
                self.bind_all(key, lambda e: self.zoom(-1))
            self.bind_all("<Control-Key-0>", lambda e: self.zoom(0))
            for widget in (self.src, self.out):
                widget.bind("<Control-Button-4>", lambda e: self.zoom(+1) or "break")
                widget.bind("<Control-Button-5>", lambda e: self.zoom(-1) or "break")
                widget.bind("<Control-MouseWheel>", lambda e: self.zoom(1 if e.delta > 0 else -1) or "break")
            self.src.focus_set()

        def _output_options(self, header):
            ttk.Checkbutton(header, text="Full page", variable=self.var_full,
                            command=self.render).pack(side="left", padx=(18, 8))
            ttk.Checkbutton(header, text="Line breaks as <br>", variable=self.var_breaks,
                            command=self.render).pack(side="left")

        def _text_pane(self, panes, label, readonly=False, header=None):
            frame = ttk.Frame(panes)
            panes.add(frame, weight=1)
            head = ttk.Frame(frame)
            head.pack(fill="x", pady=(0, 2))
            ttk.Label(head, text=label).pack(side="left")
            if header:
                header(head)
            box = ttk.Frame(frame)
            box.pack(fill="both", expand=True)
            text = tk.Text(box, wrap="word", undo=not readonly, font=self.mono,
                           padx=8, pady=8, state="disabled" if readonly else "normal")
            sb = ttk.Scrollbar(box, command=text.yview)
            text.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            text.pack(side="left", fill="both", expand=True)
            return text

        # ---- size / zoom -------------------------------------------------------
        def load_size(self):
            try:
                return max(MIN_SIZE, min(MAX_SIZE, int(CONFIG.read_text().strip())))
            except (OSError, ValueError):
                return DEFAULT_SIZE

        def apply_size(self):
            for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                         "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont", "TkTooltipFont"):
                try:
                    tkfont.nametofont(name).configure(size=self.size)
                except tk.TclError:
                    pass
            self.mono.configure(size=self.size + 2)
            # width=0: buttons are as wide as their label (ttk's default is a 9-character minimum)
            self.style.configure("TButton", padding=(self.size // 2 + 6, self.size // 3 + 3), width=0)
            self.style.configure("TCheckbutton", padding=4)
            self.style.configure("Treeview", rowheight=tkfont.nametofont("TkDefaultFont").metrics("linespace") + 8)
            try:
                self.style.configure("TCheckbutton", indicatorsize=self.size + 4)
                self.style.configure("TScrollbar", arrowsize=self.size + 6)
            except tk.TclError:
                pass

        def zoom(self, step):
            new = DEFAULT_SIZE if step == 0 else self.size + step
            self.size = max(MIN_SIZE, min(MAX_SIZE, new))
            self.apply_size()
            try:
                CONFIG.parent.mkdir(parents=True, exist_ok=True)
                CONFIG.write_text(str(self.size))
            except OSError:
                pass  # not being able to remember the size is harmless

        # ---- conversion --------------------------------------------------------
        def source(self):
            return self.src.get("1.0", "end-1c")

        def html_text(self, style=""):
            return convert(self.source(), self.var_full.get(), self.var_breaks.get(), style)

        def on_modified(self, _event=None):
            if not self.src.edit_modified():
                return
            self.src.edit_modified(False)
            if self.job:
                self.after_cancel(self.job)
            self.job = self.after(150, self.render)

        def render(self):
            self.job = None
            try:
                result = self.html_text()
            except Exception as exc:
                self.var_status.set(f"Conversion error: {exc}")
                return
            self.out.configure(state="normal")
            self.out.delete("1.0", "end")
            self.out.insert("1.0", result)
            self.out.configure(state="disabled")
            self.var_status.set(f"{len(self.source()):,} characters of Markdown  ->  {len(result):,} of HTML")

        # ---- actions -----------------------------------------------------------
        def copy_html(self):
            if not self.source().strip():
                self.var_status.set("Nothing to copy yet.")
                return
            copy_to_clipboard(self, self.html_text())
            self.var_status.set("HTML copied to the clipboard.")

        def paste(self):
            try:
                text = self.clipboard_get()
            except tk.TclError:
                self.var_status.set("The clipboard is empty or doesn't contain text.")
                return
            self.src.delete("1.0", "end")
            self.src.insert("1.0", text)

        def clear(self):
            self.src.delete("1.0", "end")

        def open_file(self):
            path = filedialog.askopenfilename(
                initialdir=self.last_dir, title="Open Markdown file",
                filetypes=[("Markdown / text", "*.md *.markdown *.txt"), ("All files", "*")])
            if not path:
                return
            try:
                text = Path(path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                messagebox.showerror("Can't open file", str(exc))
                return
            self.last_dir = str(Path(path).parent)
            self.src.delete("1.0", "end")
            self.src.insert("1.0", text)
            self.var_status.set(f"Opened {Path(path).name}")

        def save_file(self):
            if not self.source().strip():
                self.var_status.set("Nothing to save yet.")
                return
            path = filedialog.asksaveasfilename(
                initialdir=self.last_dir, title="Save HTML", defaultextension=".html",
                filetypes=[("HTML", "*.html"), ("All files", "*")])
            if not path:
                return
            try:
                Path(path).write_text(self.html_text(), encoding="utf-8")
            except OSError as exc:
                messagebox.showerror("Can't save file", str(exc))
                return
            self.last_dir = str(Path(path).parent)
            self.var_status.set(f"Saved {path}")

        def open_publish(self):
            dialog = getattr(self, "publish_dialog", None)
            if dialog is not None and dialog.winfo_exists():
                dialog.lift()
                return
            try:
                import site_publisher
            except ImportError as exc:
                messagebox.showerror("Can't publish", f"site_publisher.py must be in the same folder as this "
                                                      f"script.\n\n{exc}")
                return
            self.publish_dialog = PublishDialog(self, site_publisher)

        def preview(self):
            if not self.source().strip():
                self.var_status.set("Nothing to preview yet.")
                return
            page = convert(self.source(), full_page=True, line_breaks=self.var_breaks.get(),
                           style=PREVIEW_STYLE)
            with tempfile.NamedTemporaryFile("w", suffix=".html", prefix="md-preview-",
                                             delete=False, encoding="utf-8") as f:
                f.write(page)
            webbrowser.open(Path(f.name).as_uri())
            self.var_status.set("Opened a preview in your browser.")

    App().mainloop()


def main():
    parser = argparse.ArgumentParser(description="Convert Markdown to HTML (no file argument opens the window).")
    parser.add_argument("file", nargs="?", help="Markdown file to convert, or - for stdin")
    parser.add_argument("--full", action="store_true", help="output a complete HTML page, not just a fragment")
    parser.add_argument("--breaks", action="store_true", help="turn single line breaks into <br>")
    args = parser.parse_args()

    if args.file is None:
        run_gui()
        return
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        sys.exit(f"Can't read {args.file}: {exc}")
    result = convert(text, args.full, args.breaks)
    sys.stdout.write(result if result.endswith("\n") else result + "\n")


if __name__ == "__main__":
    main()
