"""Recompute token differences and NVLink/KV deltas from the Phase 2 raw ZIPs."""
import collections
import hashlib
import json
from pathlib import Path
import re
import zipfile
import audit


def check(ok, message):
    if not ok:
        raise ValueError(message)


def links(blob):
    counters = collections.Counter()
    for line in blob.decode().splitlines():
        if line.startswith("GPU "):
            gpu = line.split(":")[0]
        m = re.search(r"Link (\d+): Data (Tx|Rx): (\d+) KiB", line)
        if m:
            counters[gpu+" "+m[2]] += int(m[3])
    return counters


def delta(z, prefix):
    values = {}
    for phase in ["before", "after"]:
        values[phase] = [audit.parse(z.read(prefix+f"{phase}/worker-{i}.prom").decode()) for i in range(2)]
    pre, post = values.values()
    tx = post[1][audit.BYTES] - pre[1][audit.BYTES]
    for i in range(2):
        check(all(post[i][k] == 0 for k in audit.GAUGES), prefix + " not idle")
        for key in [audit.FAIL, audit.EXPIRED, audit.LATE]:
            check(post[i][key] == pre[i][key], prefix + key)
    start, end = [links(z.read(prefix+f"nvlink-{side}.txt")) for side in ("before","after")]
    return {"bytes":int(tx), "nvlink_KiB":{key:end[key]-start[key] for key in start}}


def diff(a, b):
    check(a.keys() == b.keys(), "request IDs differ")
    result = {}
    for key in a:
        values = [(i,x,y) for i,(x,y) in enumerate(zip(a[key],b[key],strict=True)) if x != y]
        if values:
            result[key] = dict(first_offset=values[0][0], left=values[0][1],
                               right=values[0][2], positions=len(values))
    return result


def verify_bi(single, pair):
    """Check the independent reference, the final receipt and the transfer path."""
    with zipfile.ZipFile(single) as s, zipfile.ZipFile(pair) as z:
        ref = json.loads(z.read("reference/reference.json"))
        source = "bisingle2/attempts/" + ref["attempt"] + "/"
        check(b"VLLM_BATCH_INVARIANT=1" in s.read(source+"guard-env.txt"), "single env")
        argv = json.loads(s.read(source+"single/launch-0.json"))["argv"]
        check("--kv-transfer-config" not in argv, "single used transfer")
        manifest = json.loads(z.read("pair_manifest.json"))["reference"]
        check(set(manifest) == {"params.json","requests.jsonl","summary.json","trace.json","reference.json"}, "manifest")
        for key, digest in manifest.items():
            data = z.read("reference/"+key)
            check(hashlib.sha256(data).hexdigest() == digest, key)
            if key != "reference.json":
                check(data == s.read(source+"single_smoke_shortest_01/result/"+key), key)
        r = json.loads(z.read("runs/pairbi/receipts/pair_smoke_shortest_01.json"))
        root = "runs/pairbi/attempts/" + r["attempt"] + "/"
        case = root + "pair_smoke_shortest_01/"
        check(len(r["artifacts"]) == 37, "incomplete receipt")
        for key,digest in r["artifacts"].items():
            check(hashlib.sha256(z.read(case+key)).hexdigest() == digest, key)
        for i in range(2):
            cfg = json.loads(z.read(root+f"pair/launch-{i}.json"))
            check(cfg["env"]["VLLM_BATCH_INVARIANT"] == "1", "pair env")
            check("--kv-transfer-config" in cfg["argv"], "missing transfer")
        log = z.read(root+"pair/worker-1.log").decode(errors="replace")
        check(re.search(r"remote memory read by ucp_get.*into cuda.*from cuda[\s\S]{0,900}zero-copy\s*\| cuda_ipc/cuda", log), "UCX protocol")
        for probe in ("cancel_decode","orphan_prefill","recovery"):
            for i in range(2):
                pre,post = [audit.parse(z.read(case+f"recovery/{probe}/{side}-{i}.prom").decode())
                            for side in ("before","after")]
                check(pre["process_start_time_seconds"] == post["process_start_time_seconds"], "restart")
                check(all(post[k] == 0 for k in audit.GAUGES), probe+" busy")
                for k in (audit.FAIL,audit.LATE,audit.EXPIRED):
                    expected = int(k == audit.EXPIRED and probe == "orphan_prefill" and not i)
                    check(post[k] - pre[k] == expected, probe+" "+k)
        return dict(single=ref["attempt"], pair=r["attempt"], receipt_files=len(r["artifacts"]),
                    reference_files=len(manifest)-1, ucx="cuda_ipc/cuda", recovery_checked=True)


def review(files):
    seqs, report = {}, {}
    for file in files:
        with zipfile.ZipFile(file) as z:
            check(z.testzip() is None, str(file))
            report[file.name] = dict(sha256=hashlib.sha256(file.read_bytes()).hexdigest())
            for name in z.namelist():
                if not name.endswith("/requests.jsonl"):
                    continue
                prefix = name.removesuffix("requests.jsonl")
                if prefix.startswith("bisingle2/"):
                    key = "bisingle/warm" if "/warm/" in prefix else "bisingle/formal"
                elif prefix == "reference/" and file.name.startswith("evidence-pairbi-"):
                    key = "pairbi/reference"
                elif prefix.startswith("runs/pairbi/"):
                    key = "pairbi/warm" if "/warm/" in prefix else "pairbi/pull"
                elif prefix == "reference/":
                    key = "reference"
                elif prefix.startswith("runs/p2/"):
                    key = "p2/warm" if "/warm/" in prefix else "p2/pull"
                else:
                    key = "/".join(prefix.split("/")[1:3])
                rows = [json.loads(line) for line in z.read(name).splitlines()]
                if prefix+"trace.json" in z.namelist():
                    inputs = json.loads(z.read(prefix+"trace.json"))["requests"]
                else:
                    inputs = json.loads(z.read(prefix+"inputs.json"))
                if not seqs:
                    reference_inputs = inputs
                check(inputs == reference_inputs and len(rows) == len(inputs) == 5, key)
                seqs[key] = {r["id"]:r["tokens"] for r in rows if r["status"] == "ok"}
                check(all(len(seqs[key][r["id"]]) == r["output"] for r in inputs), key)
                parent = prefix.removesuffix("result/")
                if parent+"nvlink-before.txt" in z.namelist():
                    d = delta(z, parent)
                    expected = 0 if "local" in key or "direct" in key else sum(r["prompt"] for r in inputs)*262144
                    check(d["bytes"] == expected, f"{key} {d}")
                    report[key] = d
                if key in ("p2/pull","pairbi/pull"):
                    events = [json.loads(x) for x in z.read(parent+"recovery/events.jsonl").splitlines()]
                    report[key]["verified_recovery"] = [r["case"] for r in events if r["event"] == "verified"]
                    check(report[key]["verified_recovery"] == ["cancel_decode","orphan_prefill","recovery"], "probe")
                    report[key]["recovery_seconds"] = {case:round(r["elapsed_s"] - next(
                        e["elapsed_s"] for e in events if e["case"] == case and e["event"] == "injected"), 3)
                        for r in events if r["event"] == "verified" for case in [r["case"]]}
    report["mismatches"] = {a+" vs "+b:diff(seqs[a],seqs[b]) for a,b in (
        ("reference","p2/pull"), ("p2/warm","p2/pull"), ("reference","iso1/direct"),
        ("iso1/direct","iso1/pull"), ("iso1/pull","iso1/pull_repeat"),
        ("bi1/local","bi1/local_repeat"), ("bi1/local","bi1/pull"),
        ("bi1/pull","bi1/pull_repeat"), ("bi1/warm","bi1/pull"),
        ("reference","bi1/pull"), ("bisingle/warm","bisingle/formal"),
        ("bisingle/formal","bi1/pull"), ("bisingle/formal","pairbi/reference"),
        ("bisingle/formal","pairbi/pull"), ("pairbi/warm","pairbi/pull")
        ) if a in seqs and b in seqs}
    by_name = {p.name:p for p in files}
    if "pairbi/pull" in seqs and "bisingle/formal" in seqs:
        report["verification"] = verify_bi(by_name["p2-single-bi.zip"],
            next(p for p in files if p.name.startswith("evidence-pairbi-")))
        for key in ("bisingle/warm vs bisingle/formal","bisingle/formal vs pairbi/reference",
                    "bisingle/formal vs pairbi/pull","pairbi/warm vs pairbi/pull"):
            check(not report["mismatches"][key], key)
    return report


if __name__ == "__main__":
    import sys
    print(json.dumps(review([Path(arg) for arg in sys.argv[1:]]), indent=2))
