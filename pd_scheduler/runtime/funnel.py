"""Controlled four-card screening and independent confirmation traces."""
import math
from workload import make_trace, validate

MULTI = ("1p3d", "2p2d")
LOADS = (50, 80, 100, 120)


def options(parser):
    parser.add_argument("--seqs", type=int, choices=[64, 128, 256], default=64)
    parser.add_argument("--kv-gib", type=int, choices=[0, 8, 16, 24], default=0)
    parser.add_argument("--base-rps", type=float, help="measured mixed sustainable request rate")
    parser.add_argument("--winner", choices=[*MULTI, "3p1d"])
    parser.add_argument("--multi", choices=MULTI, help="additional layout when 3p1d wins")
    parser.add_argument("--critical-pct", type=int, choices=LOADS, default=100)
    parser.add_argument("--long-prompt", type=int, choices=[8192, 12288, 15360], default=8192)
    parser.add_argument("--c2", action="store_true", help="include bounded backfill in confirmation")


def arguments(a):
    return {k: getattr(a, k) for k in ("seqs", "kv_gib", "base_rps", "winner",
            "multi", "critical_pct", "long_prompt", "c2")}


def design(stage, cfg):
    base = cfg["base_rps"]
    if base is None or not math.isfinite(base) or not 0 < base <= 1000:
        raise ValueError("set --base-rps from a calibrated mixed run (0,1000]")
    layout = cfg["winner"]
    if stage == "coarse":
        if layout or cfg["multi"] or cfg["c2"] or cfg["critical_pct"] != 100:
            raise ValueError("winner, multi, critical load and C2 belong to fine")
        layouts = ["mixed", *MULTI, "3p1d"]
        settings = [(pct, False, 42) for pct in LOADS]
    else:
        if layout not in (*MULTI, "3p1d") or (layout == "3p1d") != bool(cfg["multi"]):
            raise ValueError("select --winner and supply --multi only for a 3p1d winner")
        layouts = ["mixed", layout] + ([cfg["multi"]] if cfg["multi"] else [])
        settings = [(pct, burst, seed) for seed in (101, 202, 303)
                    for pct, burst in [(cfg["critical_pct"], False), (80, True)]]
    specs = {}
    for pct, burst, seed in settings:
        name = f"{'burst' if burst else 'steady'}{pct}_seed{seed}"
        spec = dict(seconds=60 if stage == "coarse" else 120, rate=base*pct/100,
                    seed=seed, burst=burst, long_prompt=cfg["long_prompt"])
        trace = make_trace(**spec)
        validate(trace)
        if len(trace["requests"]) < 5:
            raise ValueError("too few arrivals for a 4:1 mixed comparison")
        specs[name] = spec
    return layouts, specs


def variants(layout, c2=False):
    if layout == "mixed":
        return ["shortest"]
    result = (["shortest", "admit"] if layout == "3p1d"
              else ["shortest", "route", "admit", "both"])
    return result + (["backfill"] if c2 else [])


def preview(plan):
    seconds = sum(plan["specs"][t["trace"]]["seconds"] for t in plan["tasks"])
    return dict(stage=plan["preset"], settings=plan["config"], groups=len(plan["tasks"]),
                specs=plan["specs"], variants={layout: sorted({
                    t["variant"] for t in plan["tasks"] if t["layout"] == layout})
                    for layout in sorted({t["layout"] for t in plan["tasks"]})},
                trace_seconds=seconds, estimated_seconds_plus_30_each=seconds+30*len(plan["tasks"]))


if __name__ == "__main__":
    import argparse
    import json
    from campaign import recipe
    parser = argparse.ArgumentParser(description="Offline preview. No models or workers started.")
    parser.add_argument("stage", choices=["coarse", "fine"])
    options(parser)
    args = parser.parse_args()
    try:
        plan = recipe(args.stage, [], 1, 4096, "/model", config=arguments(args))
        print(json.dumps(preview(plan), indent=2))
    except ValueError as exc:
        parser.error(str(exc))
