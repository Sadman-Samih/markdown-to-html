"""
Markdown -> HTML, shared by the converter window and the site publisher.

Uses markdown-it-py (CommonMark, the same flavour as Hugo's goldmark) when it is installed, so posts
render the way they did on Hugo: nested lists indented by 2 spaces, a list straight after a paragraph,
and so on. Falls back to python-markdown, which is stricter about list indentation.

    Arch:  sudo pacman -S python-markdown-it-py      (recommended)
           sudo pacman -S python-markdown            (fallback)
"""
import re
import sys

try:
    from markdown_it import MarkdownIt
    ENGINE = "markdown-it-py"
except ImportError:
    MarkdownIt = None
    try:
        import markdown as _pymd
        ENGINE = "python-markdown"
    except ImportError:
        sys.exit("Missing dependency. Install a Markdown library with:\n"
                 "  sudo pacman -S python-markdown-it-py     (recommended)\n"
                 "  sudo pacman -S python-markdown")

_PYMD_EXTENSIONS = ["fenced_code", "tables", "footnotes", "sane_lists", "attr_list", "md_in_html"]
_VOID = re.compile(r"<(hr|br|img)\b([^<>]*?)\s*/>")   # <hr /> -> <hr>, like the rest of the site


def render_markdown(text: str, line_breaks: bool = False) -> str:
    """Render Markdown (without front matter) to an HTML fragment."""
    if MarkdownIt is not None:
        md = MarkdownIt("commonmark", {"html": True, "breaks": line_breaks}).enable(["table", "strikethrough"])
        out = md.render(text)
    else:
        extensions = _PYMD_EXTENSIONS + (["nl2br"] if line_breaks else [])
        out = _pymd.Markdown(extensions=extensions).convert(text)
    return _VOID.sub(r"<\1\2>", out)
