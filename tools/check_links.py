"""Check local Markdown links and images against the tracked, case-sensitive file list."""
from pathlib import Path
from posixpath import dirname, normpath, join
import subprocess
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]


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
        for token in parser.parse((ROOT / name).read_text(encoding="utf8")):
            for node in token.children or []:
                if node.type not in ("link_open", "image"):
                    continue
                url = urlsplit(node.attrGet("href") or node.attrGet("src") or "")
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
