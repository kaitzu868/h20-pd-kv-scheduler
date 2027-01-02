"""Deterministic offline deployment archive. No upstream source, results or weights."""

import hashlib
import zipfile

from design import HERE, ROOT, sha
from safety import files


def pack():
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    target = out / "H20-v1.5-ready.zip"
    entries = {
        p.relative_to(ROOT).as_posix(): p.read_bytes()
        for p in files()
        + [HERE / "start.sh", HERE / "offline.sh", ROOT / "docs/v15.md"]
    }
    wheels = [f for f in entries if f.endswith(".whl")]
    if len(wheels) != 8 or any(not f.endswith("-py3-none-any.whl") for f in wheels):
        raise ValueError("check offline wheels")
    entries["SHA256SUMS"] = "".join(
        hashlib.sha256(v).hexdigest() + "  " + k + "\n"
        for k, v in sorted(entries.items())
    ).encode()
    with zipfile.ZipFile(target.with_suffix(".part"), "w") as z:
        for name, raw in sorted(entries.items()):
            z.writestr(zipfile.ZipInfo(name), raw, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(target.with_suffix(".part")) as z:
        if z.testzip() or set(z.namelist()) != set(entries):
            raise ValueError("archive verification failed")
    target.with_suffix(".part").replace(target)
    digest = sha(target)
    target.with_suffix(".zip.sha256").write_bytes(
        (digest + "  " + target.name + "\n").encode()
    )
    print(target, len(entries), digest)


if __name__ == "__main__":
    pack()
