"""Render an offline P4 explorer from independently recalculated trial files."""
import csv
import json
from pathlib import Path
import sys


def build(folder):
    def load(name):
        with (folder/name).open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    summary=json.loads((folder/"summary.json").read_text(encoding="utf8"))
    trials=load("trials.csv")
    requests=load("requests.csv")
    samples=load("samples.csv")
    data=dict(summary=summary,trials=trials,requests=requests,samples=samples)
    page=Path(__file__).with_name("p4_view.html").read_text(encoding="utf8")
    page=page.replace("/*DATA*/",json.dumps(data,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c"))
    (folder/"H20.html").write_text(page,encoding="utf8",newline="\n")


if __name__=="__main__":
    build(Path(sys.argv[1]))
