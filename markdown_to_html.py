#!/usr/bin/env python3
"""
Markdown to HTML - paste Markdown on the left, copy the HTML on the right.

Run the window:        python markdown_to_html.py
Convert from terminal: python markdown_to_html.py post.md            (HTML fragment)
                       python markdown_to_html.py post.md --full     (complete page)
                       cat post.md | python markdown_to_html.py -    (read stdin)

Dependencies (Arch):   sudo pacman -S tk python-markdown
Optional:              sudo pacman -S wl-clipboard   (Wayland) or xclip (X11), so the
                       copied HTML stays in the clipboard after you close the window.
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

try:
    import markdown
except ImportError:
    sys.exit("Missing dependency. Install it with:  sudo pacman -S python-markdown")

EXTENSIONS = ["fenced_code", "tables", "footnotes", "sane_lists", "attr_list", "md_in_html"]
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

    exts = EXTENSIONS + (["nl2br"] if line_breaks else [])
    body = markdown.Markdown(extensions=exts).convert(text)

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
            self.minsize(900, 560)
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
            ttk.Checkbutton(bar, text="Full page", variable=self.var_full,
                            command=self.render).pack(side="left", padx=(18, 8))
            ttk.Checkbutton(bar, text="Line breaks as <br>", variable=self.var_breaks,
                            command=self.render).pack(side="left")
            ttk.Button(bar, text="Copy HTML", command=self.copy_html).pack(side="right")
            ttk.Button(bar, text="Preview in browser", command=self.preview).pack(side="right", padx=6)
            ttk.Button(bar, text="Save .html", command=self.save_file).pack(side="right")

            panes = ttk.PanedWindow(self, orient="horizontal")
            panes.pack(fill="both", expand=True, padx=8, pady=4)
            self.src = self._text_pane(panes, "Markdown")
            self.out = self._text_pane(panes, "HTML", readonly=True)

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

        def _text_pane(self, panes, label, readonly=False):
            frame = ttk.Frame(panes)
            panes.add(frame, weight=1)
            ttk.Label(frame, text=label).pack(anchor="w", pady=(0, 2))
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
            self.style.configure("TButton", padding=(self.size // 2 + 6, self.size // 3 + 3))
            self.style.configure("TCheckbutton", padding=4)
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
