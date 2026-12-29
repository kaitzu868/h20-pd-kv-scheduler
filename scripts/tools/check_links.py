"""Check local Markdown links and images against the tracked, case-sensitive file list."""
from html.parser import HTMLParser
from pathlib import Path
from posixpath import dirname, normpath, join
import subprocess
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[2]


class HtmlLinks(HTMLParser):
    """Track language switches and images embedded in raw HTML blocks."""

    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag in ("a", "img"):
            self.urls.append(dict(attrs).get("href" if tag == "a" else "src"))


def references(tokens):
    html = HtmlLinks()
    for token in tokens:
        if token.type in ("html_inline", "html_block"):
            html.feed(token.content)
        elif token.type in ("link_open", "image"):
            yield token.attrGet("href") or token.attrGet("src")
        if token.children:
            yield from references(token.children)
    html.close()
    yield from html.urls


def main():
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    files = set(tracked.decode("utf8").rstrip("\0").split("\0"))
    directories = {p.as_posix() for f in files for p in Path(f).parents}
    parser = MarkdownIt().enable("table")
    count = 0
    missing = []
    for name in sorted(files):
        if not name.endswith(".md"):
            continue
        tokens = parser.parse((ROOT / name).read_text(encoding="utf8"))
        for ref in references(tokens):
            url = urlsplit(ref or "")
            if url.scheme or url.netloc or not url.path:
                continue
            path = normpath(join(dirname(name), unquote(url.path)))
            count += 1
            if path not in files and path not in directories:
                missing.append(f"{name} -> {path}")
    if missing:
        raise SystemExit("\n".join(missing))
    print(f"Verified {count} local paths in Markdown")


if __name__ == "__main__":
    main()
