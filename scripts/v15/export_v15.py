"""Extract clean, shareable v1.5 summary tables from local verified ZIP bundles."""

import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IN_DIR = ROOT / "out" / "v15"
OUT_DIR = ROOT / "docs" / "benchmarks" / "v15_optimization"

BUNDLES = [
    ("base01", "2p2d default LBHNC descriptor probe"),
    ("pack01", "2p2d unpatched BLHNC descriptor probe"),
    ("time01", "2p2d default LBHNC un-instrumented Nsight timeline"),
    ("tpdiag01", "tp2-mixed and tp2-pd default un-instrumented Nsight timeline"),
    ("row02", "2p2d patched blhnc_row whole-row GQA descriptor probe"),
    ("rowtime01", "2p2d and tp2-pd patched blhnc_row un-instrumented Nsight timeline"),
    ("mix01", "3p1d, tp2-mixed, tp2-pd mixed workload sweep (default)"),
    ("mixrow01", "tp2-pd mixed workload sweep (patched blhnc_row)"),
    ("scan02", "mixed, 3p1d, 1p3d normal-KV saturation sweep (8K->128 & 512->2K)"),
]


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        raise ValueError(f"Empty table: {path}")
    with path.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def verify_zip(name: str) -> tuple[zipfile.ZipFile, str, int]:
    zp = IN_DIR / f"{name}.zip"
    sp = IN_DIR / f"{name}.zip.sha256"
    expected = sp.read_text(encoding="utf8").split()[0]
    actual = hashlib.sha256(zp.read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {zp}")
    return zipfile.ZipFile(zp), actual, zp.stat().st_size


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bundle_meta = []
    desc_rows = []
    timeline_rows = []
    probe_points = []
    tp_rows = []
    sat_rows = []

    for name, desc in BUNDLES:
        z, digest, size = verify_zip(name)
        status = json.loads(z.read("status.json").decode("utf8"))
        plan = json.loads(z.read("plan.json").decode("utf8"))
        report = json.loads(z.read("report.json").decode("utf8"))
        if status["status"] != "complete":
            raise ValueError(f"Incomplete bundle: {name}")
        bundle_meta.append(
            {
                "id": name,
                "description": desc,
                "suite": plan["suite"],
                "cache": plan["cache"],
                "layouts": list(plan["groups"]),
                "hook": plan["hook"],
                "profile": plan["profile"],
                "points": report["points"],
                "valid": report["valid"],
                "duration_s": round(status["end"] - status["start"], 2),
                "zip_bytes": size,
                "zip_sha256": digest,
                "brackets": report.get("brackets", {}),
            }
        )

        pts = list(csv.DictReader(io.StringIO(z.read("points.csv").decode("utf8"))))
        for r in pts:
            row = {"run_id": name, "cache": plan["cache"], **r}
            if plan["suite"] == "probe":
                probe_points.append(row)
            elif plan["suite"] == "tp":
                tp_rows.append(row)
            elif plan["suite"] == "sweep":
                sat_rows.append(row)

        if name in ("base01", "pack01", "row02"):
            mname = [n for n in z.namelist() if n.endswith("hooks/matched.csv")][0]
            for r in csv.DictReader(io.StringIO(z.read(mname).decode("utf8"))):
                desc_rows.append(
                    {
                        "run_id": name,
                        "cache": plan["cache"],
                        "stage": r["stage"],
                        "client_id": r["client_id"],
                        "bytes": int(r["bytes"]),
                        "source_runs": int(r["source_runs"]),
                        "target_runs": int(r["target_runs"]),
                        "pre_descs": int(r["pre"]),
                        "candidate_runs": int(r["candidate_runs"]),
                        "reported_descs": int(r["reported"]),
                        "descriptor_us": round(int(r["descriptor_ns"]) / 1e3, 2),
                        "prepare_us": round(int(r["prepare_ns"]) / 1e3, 2),
                        "post_ms": round(int(r["post_ns"]) / 1e6, 4),
                        "done_ms": round(int(r["to_observed_done_ns"]) / 1e6, 4),
                    }
                )

        if name in ("time01", "tpdiag01", "rowtime01"):
            for n in sorted(z.namelist()):
                if not n.endswith(".timeline.json"):
                    continue
                parts = n.split("/")
                layout = parts[1].rsplit("-", 1)[0]
                stage = parts[2].removesuffix(".timeline.json")
                data = json.loads(z.read(n).decode("utf8"))
                for idx, proc in enumerate(data):
                    segs = proc["segments"]
                    max_seg = max(segs, key=lambda s: s["elapsed_ns"]) if segs else None
                    timeline_rows.append(
                        {
                            "run_id": name,
                            "cache": plan["cache"],
                            "layout": layout,
                            "stage": stage,
                            "proc_idx": idx,
                            "nccl_named_kernels": proc["nccl_named_kernels"],
                            "nccl_ms": round(proc["nccl_ns"] / 1e6, 4),
                            "peer_ms": round(proc["peer_ns"] / 1e6, 4),
                            "overlap_ms": round(proc["overlap_ns"] / 1e6, 4),
                            "num_segments": len(segs),
                            "max_seg_copies": max_seg["copies"] if max_seg else 0,
                            "max_seg_bytes": max_seg["bytes"] if max_seg else 0,
                            "max_seg_elapsed_ms": round(max_seg["elapsed_ns"] / 1e6, 4)
                            if max_seg
                            else 0.0,
                            "max_seg_active_ms": round(max_seg["active_ns"] / 1e6, 4)
                            if max_seg
                            else 0.0,
                            "max_seg_gap_ms": round(max_seg["gap_ns"] / 1e6, 4)
                            if max_seg
                            else 0.0,
                        }
                    )
        z.close()

    (OUT_DIR / "bundles.json").write_text(
        json.dumps(bundle_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    write_csv(OUT_DIR / "descriptors.csv", desc_rows)
    write_csv(OUT_DIR / "timelines.csv", timeline_rows)
    write_csv(OUT_DIR / "probe_points.csv", probe_points)
    write_csv(OUT_DIR / "tp_sweep.csv", tp_rows)
    write_csv(OUT_DIR / "saturation_sweep.csv", sat_rows)
    print(
        f"Exported to {OUT_DIR}: bundles={len(bundle_meta)}, "
        f"descriptors={len(desc_rows)}, timelines={len(timeline_rows)}, "
        f"probe_points={len(probe_points)}, tp={len(tp_rows)}, saturation={len(sat_rows)}"
    )


if __name__ == "__main__":
    main()
