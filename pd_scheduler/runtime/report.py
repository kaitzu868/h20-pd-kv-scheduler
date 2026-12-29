"""Print accepted trials and a reproducible shortlist without starting workers."""
import argparse
import csv
import sys
from pathlib import Path
from audit import PREEMPT, parse
from campaign import accepted, fingerprint, load, read
from h20 import LAYOUTS


def records(root):
    plan = load(root / "plan.json")
    fp = fingerprint(plan)
    if plan["preset"] == "offline":
        raise ValueError("offline simulation has no serving metrics")
    for task in plan["tasks"]:
        if not accepted(root, task, fp):
            raise ValueError(f"missing or invalid receipt: {task['id']}")
        receipt = load(root / "receipts" / (task["id"] + ".json"))
        folder = root / "attempts" / receipt["attempt"] / task["id"]
        summary = load(folder / "result/summary.json")
        spec = plan["specs"].get(task["trace"], {})
        data = summary["metrics"]
        sample = summary["sampling"]
        wrks = sample["workers"]
        row = dict(layout=task["layout"], variant=task["variant"], trace=task["trace"],
                   kv_gib=plan["config"]["kv_gib"], seqs=plan["config"]["seqs"],
                   rps=spec.get("rate"), seed=spec.get("seed"), burst=spec.get("burst"),
                   goodput=data["all"]["goodput_rps"], **summary["queue"],
                   sampling_errors=sample["errors"], skipped_ticks=sample["skipped_ticks"],
                   sampling_failure=sample.get("failure"))
        for kind in ("short", "long"):
            for metric in ("offered", "slo_fraction", "p99_queue_ms", "p99_ttft_ms",
                           "p99_tpot_ms", "queue_timeout_fraction"):
                row[kind+"_"+metric] = data.get(kind, {}).get(metric)
        for role in ("P", "D", "M"):
            group = [w for k, w in wrks.items() if k.startswith(role)]
            row[role+"_peak"] = max((w["peak_kv"] for w in group if w["valid"]), default=None)
            row[role+"_gap_pp"] = max((w["mean_abs_gap_pp"] for w in group
                                       if "mean_abs_gap_pp" in w), default=None)
        row["valid_samples"] = sum(w["valid"] for w in wrks.values())
        for role in ("P", "D", "M"):
            row[role+"_preemptions"] = None
        row["missing_preemptions"] = sum(w.get("missing_preemptions", 0) for w in wrks.values())
        row["counter_reset"] = any(w.get("counter_reset") for w in wrks.values())
        for role in set(LAYOUTS[task["layout"]]):
            deltas = []
            for i, r in enumerate(LAYOUTS[task["layout"]]):
                if role != r:
                    continue
                a, b = [parse(read(folder / phase / f"worker-{i}.prom")).get(PREEMPT)
                        for phase in ("before", "after")]
                if a is None or b is None or b < a:
                    break
                deltas.append(b-a)
            else:
                row[role+"_preemptions"] = sum(deltas)
        yield row


def shortlist(rows, pct=100):
    # All layouts use the same baseline policy and the same trace.
    valid = [r for r in rows if r["variant"] == "shortest"
             and r["trace"] == f"steady{pct}_seed42" and r["layout"] != "mixed"]
    if {r["layout"] for r in valid} != {"1p3d", "2p2d", "3p1d"}:
        raise ValueError("need a complete coarse screen")
    valid.sort(key=lambda r: (-r["goodput"], -min(r["long_slo_fraction"],
               r["short_slo_fraction"]), r["layout"]))
    winner = valid[0]["layout"]
    multi = " --multi " + valid[1]["layout"] if winner == "3p1d" else ""
    return f"--winner {winner}{multi} --critical-pct {pct}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--select-pct", type=int, choices=[50, 80, 100, 120])
    args = parser.parse_args()
    rows = list(records(args.root))
    if args.select_pct:
        print(shortlist(rows, args.select_pct))
    else:
        writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
