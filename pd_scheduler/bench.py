"""Command-line trace builder, fault simulator and loopback-only vLLM benchmark."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

from simulate import simulate
from workload import make_trace, validate


def read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def compare(left, right):
    left, right = Path(left), Path(right)
    trace = read(left / "trace.json")
    validate(trace)
    if trace != read(right / "trace.json"):
        raise ValueError("traces differ")
    if read(left / "params.json")["model"] != read(right / "params.json")["model"]:
        raise ValueError("model aliases differ")

    def load(directory):
        lines = (directory / "requests.jsonl").read_text(encoding="utf8").splitlines()
        records = [json.loads(line) for line in lines]
        ids = {r["id"]: r["output"] for r in trace["requests"]}
        if (len(records) != len(ids) or set(ids) != {r["id"] for r in records}
                or not read(directory / "summary.json")["complete"]
                or any(r["status"] != "ok" or len(r["tokens"]) != ids[r["id"]] for r in records)):
            raise ValueError(f"{directory}: need complete, successful runs for accuracy comparison")
        return {r["id"]: r["tokens"] for r in records}

    a, b = load(left), load(right)
    differing = [rid for rid in a if a[rid] != b[rid]]
    first = None
    if differing:
        rid = differing[0]
        pos = next(i for i, pair in enumerate(zip(a[rid], b[rid])) if pair[0] != pair[1])
        first = dict(id=rid, offset=pos, left=a[rid][pos], right=b[rid][pos])
    return dict(requests=len(a), mismatches=len(differing), first=first)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("trace")
    t.add_argument("path", type=Path)
    t.add_argument("--seconds", type=int, default=60)
    t.add_argument("--rate", type=float, default=2)
    t.add_argument("--seed", type=int, default=42)
    t.add_argument("--mix", choices=["mixed", "short", "long"], default="mixed")
    t.add_argument("--steady", action="store_true")
    t.add_argument("--long-prompt", type=int, choices=[8192, 12288, 15360], default=8192)
    sim = sub.add_parser("simulate")
    sim.add_argument("trace")
    sim.add_argument("out", type=Path)
    sim.add_argument("--clean", action="store_true")
    comp = sub.add_parser("compare")
    comp.add_argument("left")
    comp.add_argument("right")
    run = sub.add_parser("run")
    run.add_argument("trace")
    run.add_argument("out", type=Path)
    run.add_argument("--model", default="qwen32-fp8")
    run.add_argument("--prefills", nargs="+", type=int, default=[])
    run.add_argument("--decoders", nargs="+", type=int, default=[8000])
    run.add_argument("--kv-tokens", nargs="+", type=int, required=True,
                     help="Measured GPU KV capacity in tokens for each decoder")
    run.add_argument("--reserve-pct", type=int, default=10)
    run.add_argument("--block-size", type=int, default=16)
    run.add_argument("--policy", choices=["round_robin", "shortest", "kv"], default="shortest")
    run.add_argument("--admission", action="store_true")
    run.add_argument("--global-protect", action="store_true")
    run.add_argument("--backfill", action="store_true")
    run.add_argument("--scan", type=int, default=8)
    run.add_argument("--bypass-limit", type=int, default=4)
    run.add_argument("--aging-ms", type=int, default=500)
    run.add_argument("--sample-ms", type=int, default=500, help="0 disables periodic metrics")
    run.add_argument("--sample-timeout-ms", type=int, default=300)
    run.add_argument("--timeout-ms", type=int, default=90000)
    run.add_argument("--queue-ms", type=int, default=3000)
    run.add_argument("--queue-limit", type=int, default=256)
    run.add_argument("--slo", nargs=4, type=int, default=[1000, 80, 4000, 80],
                     metavar=("SHORT_TTFT", "SHORT_TPOT", "LONG_TTFT", "LONG_TPOT"))
    a = cli.parse_args()
    if a.cmd == "trace":
        trace = make_trace(a.seconds, a.rate, a.seed, a.mix, not a.steady, a.long_prompt)
        validate(trace)
        a.path.parent.mkdir(exist_ok=True, parents=True)
        with a.path.open("x", encoding="utf8") as f:
            json.dump(trace, f, indent=2)
        print(a.path, len(trace["requests"]), "requests")
    elif a.cmd == "compare":
        report = compare(a.left, a.right)
        print(json.dumps(report, indent=2))
        return int(bool(report["mismatches"]))
    elif a.cmd == "simulate":
        stats, events = simulate(read(a.trace), faults=not a.clean)
        a.out.mkdir(parents=True, exist_ok=False)
        (a.out / "summary.json").write_text(json.dumps(stats, indent=2), encoding="utf8")
        with (a.out / "events.jsonl").open("x", encoding="utf8") as f:
            for event in events:
                print(json.dumps(event), file=f)
        print(json.dumps(stats))
    else:
        import replay
        if a.sample_ms < 0 or a.sample_timeout_ms <= 0 or (a.sample_ms and a.sample_timeout_ms >= a.sample_ms):
            cli.error("use 0 to disable sampling or a positive timeout shorter than the period")
        if a.global_protect and not a.backfill:
            cli.error("--global-protect requires --backfill")
        if a.backfill and (not a.admission or a.policy != "kv"):
            cli.error("C2 needs --policy kv --admission --backfill")
        if min(a.scan, a.bypass_limit, a.aging_ms) <= 0:
            cli.error("backfill limits must be positive")
        ports = a.prefills + a.decoders
        if len(set(ports)) != len(ports) or min(ports) < 1 or max(ports) > 65535:
            cli.error("each worker must have a distinct local port in 1..65535")
        if (not 0 <= a.reserve_pct < 100 or min(a.slo) <= 0 or a.block_size <= 0
                or len(a.kv_tokens) != len(a.decoders)):
            cli.error("check KV capacities, block size, safety margin and SLO")
        caps = [x * (100 - a.reserve_pct) // (100 * a.block_size) for x in a.kv_tokens]
        trace = read(a.trace)
        validate(trace)
        max_tokens = max(r["prompt"] + r["output"] for r in trace["requests"])
        if min(caps) * a.block_size < max_tokens:
            cli.error("one request cannot fit on the smallest D after the safety margin")
        params = vars(a).copy()
        for key in ("out", "trace", "cmd"):
            params.pop(key)
        for key in ("prefills", "decoders"):
            params[key] = [f"http://127.0.0.1:{port}" for port in params[key]]
        params.update(capacities=caps, slo=dict(short=a.slo[:2], long=a.slo[2:]))
        summary = asyncio.run(replay.run(trace, params, a.out))
        print(json.dumps(summary, indent=2))
        return int(not summary["complete"] or "ok" not in summary["metrics"]["all"]["states"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(str(error))
