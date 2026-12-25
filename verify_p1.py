"""Verify a single-card archive without executing code from it. Export P2 smoke references."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

from campaign import fingerprint
from workload import summarize


def require(condition, context):
    if not condition:
        raise ValueError(context)


def verify(archive, output):
    output.mkdir(parents=True, exist_ok=True)
    smoke = {}
    checks = {}
    totals = {}
    incomplete = []
    with ZipFile(archive) as z:
        require(z.testzip() is None, "CRC mismatch")
        require(len(z.namelist()) == len(set(z.namelist())), "duplicate paths")
        def load(p):
            return json.loads(z.read(p))

        def check(prefix, files):
            for name, digest in files.items():
                data = z.read(prefix + name)
                require(hashlib.sha256(data).hexdigest() == digest, prefix + name)

        csv_bytes = z.read("single.csv")
        rows = list(csv.DictReader(io.StringIO(csv_bytes.decode())))
        summary = {(r["run"], r["trace"]): r for r in rows}
        require(len(summary) == len(rows), "expected one row per run and trace")
        for path in sorted(n for n in z.namelist() if n.startswith("runs/") and n.endswith("/plan.json")):
            plan = load(path)
            root = path.removesuffix("plan.json")
            name = root.split("/")[1]
            require(name.isalnum() and plan["preset"] == "single", path)
            check("", plan["files"])
            results = []
            completed = 0
            for task in plan["tasks"]:
                receipt = root + "receipts/" + task["id"] + ".json"
                if receipt not in z.namelist():
                    attempt = z.read(root + "current").decode().strip()
                    directory = root + "attempts/" + attempt + "/"
                    require(load(directory + "status.json")["state"] == "FAILED", receipt)
                    d = directory + task["id"] + "/result/"
                    data = load(d + "summary.json")
                    records = [json.loads(line) for line in z.read(d + "requests.jsonl").splitlines()]
                    trace = load("traces/" + task["trace"] + ".json")
                    require(not data["complete"] and load(d + "trace.json") == trace, d)
                    require(summarize(trace, records, load(d + "params.json")["slo"]) == data["metrics"], d)
                    incomplete.append(dict(run=name, trace=task["trace"],
                                           states=data["metrics"]["all"]["states"], accepted=False))
                    continue
                proof = load(receipt)
                require(fingerprint(plan) == proof["fingerprint"], receipt)
                folder = root + "attempts/" + proof["attempt"] + "/" + task["id"] + "/"
                check(folder, proof["artifacts"])
                d = folder + "result/"
                records = [json.loads(line) for line in z.read(d + "requests.jsonl").splitlines()]
                trace = load("traces/" + task["trace"] + ".json")
                require(trace == load(d + "trace.json"), d)
                ids = {r["id"]: r for r in trace["requests"]}
                for r in records:
                    request = ids[r["id"]]
                    require(r["status"] == "ok" and len(r["tokens"]) == request["output"], d)
                    require(r["ttft_ms"] == r["first_ms"] - request["at_ms"], d)
                    require(r["tpot_ms"] == (r["last_ms"] - r["first_ms"]) / (request["output"] - 1), d)
                stats = summarize(trace, records, load(d + "params.json")["slo"])
                saved = load(d + "summary.json")
                require(saved["complete"] and stats == saved["metrics"], d)
                row = summary.pop((name, task["trace"]))
                require(int(row["passed"]) == stats["all"]["slo_pass"], d)
                results.extend(records)
                completed += 1
                if task["trace"] == "smoke":
                    smoke[name] = {r["id"]: r["tokens"] for r in records}
                    warm_dir = root + "attempts/" + proof["attempt"] + "/single/warm/"
                    warm = {r["id"]: r["tokens"] for r in map(json.loads, z.read(warm_dir + "requests.jsonl").splitlines())}
                    require(load(warm_dir + "trace.json") == trace and warm.keys() == smoke[name].keys(), warm_dir)
                    checks[name] = dict(seqs=plan["config"]["seqs"], batch=plan["batch"],
                                        plan_hash=proof["fingerprint"], attempt=proof["attempt"],
                                        warm_vs_formal=[rid for rid in warm if warm[rid] != smoke[name][rid]])
                    ref = output / name / "smoke"
                    ref.mkdir(parents=True, exist_ok=True)
                    (ref / "reference.json").write_text(json.dumps(checks[name], indent=2), encoding="utf8")
                    for file in ["summary.json", "params.json", "requests.jsonl", "trace.json"]:
                        (ref / file).write_bytes(z.read(d + file))
            totals[name] = dict(trials=completed, requests=len(results),
                                output_tokens=sum(len(r["tokens"]) for r in results))
        require(not summary and totals, "summary coverage mismatch")
        (output / "single.csv").write_bytes(csv_bytes)
    print("Verified", totals)
    if incomplete:
        print("FAILED, excluded from verified totals:", incomplete)
        (output / "excluded.json").write_text(json.dumps(incomplete, indent=2), encoding="utf8")
    if len(smoke) == 2:
        a, b = smoke.values()
        require(a.keys() == b.keys(), "different smoke request IDs")
        differences = {}
        for key in a:
            if a[key] != b[key]:
                pos = next(i for i, pair in enumerate(zip(a[key], b[key])) if pair[0] != pair[1])
                differences[key] = dict(offset=pos, tokens={n: data[key][pos] for n, data in smoke.items()})
        checks["between_runs"] = differences
    (output / "smoke-checks.json").write_text(json.dumps(checks, indent=2), encoding="utf8")
    print("Smoke comparisons", checks)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    verify(args.archive, args.output)
