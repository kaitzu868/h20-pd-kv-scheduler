"""Render comparable time series from verified Phase 1 archives. No external assets."""
import argparse
import csv
import io
import json
import math
from pathlib import Path
from zipfile import ZipFile

from verify_p1 import verify

LABELS = {"smoke": "一致性基准", "short": "纯短请求 · 2 RPS", "long": "纯长请求 · 0.5 RPS",
          **{f"p1mix{i}": f"混合 · {i} RPS" for i in (1, 2, 4, 6)},
          **{f"p1fan{i}": f"短请求突发 · 1 秒内 {i} 条" for i in (96, 128)}}


def load(z, row):
    base = "runs/" + row["run"] + "/"
    task = "single_" + row["trace"] + "_shortest_01"
    proof = json.loads(z.read(base + "receipts/" + task + ".json"))
    path = base + "attempts/" + proof["attempt"] + "/" + task + "/result/"
    return [json.loads(line) for line in z.read(path + "samples.jsonl").splitlines()]


def graph(series, stop, metric, limit, scale, unit):
    left, width, top, height = 42, 400, 14, 142
    def x(t):
        return left + width * t / stop
    def y(v):
        return top + (1 - v / limit) * height
    out = ['<svg viewBox="0 0 466 190" aria-hidden="true">']
    for i in range(5):
        v = limit * i / 4
        t = stop * i / 4
        out.append(f'<path d="M42 {y(v)}h400" stroke="#dae3e7"/>'
                   f'<text x="36" y="{y(v)+4}" text-anchor="end">{v:g}{unit}</text>'
                   f'<text x="{x(t)}" y="176" text-anchor="middle">{t:g}s</text>')
    for row, samples in series:
        color = "#036f74" if row["seqs"] == "64" else "#cb5721"
        points = []
        prev = -1
        for s in samples:
            if metric not in s:
                continue
            t = s["at_ms"]/1000
            op = "M" if prev < 0 or t-prev > .8 else "L"
            points.append(f'{op}{x(t):.1f} {y(s[metric]*scale):.1f}')
            prev = t
        out.append(f'<path d="{" ".join(points)}" stroke="{color}" stroke-width="2.2" fill="none"/>')
    return "".join(out) + "</svg>"


def section(trace, series):
    stop = 4 * math.ceil(max(max(float(row["duration"]), samples[-1]["at_ms"]/1000)
                             for row, samples in series)/4)
    peak = max(float(r["waiting"]) for r, _ in series)
    kv = graph(series, stop, "vllm:kv_cache_usage_perc", 100, 100, "%")
    queue = graph(series, stop, "vllm:num_requests_waiting", max(4, 4*math.ceil(peak/4)), 1, "")
    rows = []
    for r, _ in series:
        if r.get("failed"):
            rows.append(f"""<tr><th>{r['seqs']} 路</th><td colspan="3">{r['note']}</td>
            <td>{int(r['waiting'])}</td><td>{r['kv_peak']:.1%}</td><td>{r['preempt']}</td>
            <td colspan="2">未通过验收</td></tr>""")
            continue
        rows.append(f"""<tr><th>{r['seqs']} 路</th><td>{r['passed']} / {r['n']}</td>
        <td>{float(r['ttft99'])/1000:.2f} s</td><td>{float(r['tpot99']):.1f} ms</td>
        <td>{float(r['waiting']):.0f}</td><td>{float(r['kv_peak']):.1%}</td>
        <td>{float(r['preempt']):.0f}</td><td>{r['duration']} s</td><td>{float(r['output_tps']):.1f}</td></tr>""")
    opened = " open" if trace in ("p1mix4", "p1mix6", "p1fan128") else ""
    return f"""<details{opened}><summary>{LABELS[trace]}<small>发流 {float(series[0][0]['window']):g} 秒</small></summary>
    <div class="scroll"><table><thead><tr><th>上限</th><th>达标 / 总数</th><th>TTFT P99</th><th>TPOT P99</th>
    <th>排队峰值</th><th>KV 峰值</th><th>抢占</th><th>总耗时</th><th>输出 tok/s</th></tr></thead>
    <tbody>{''.join(rows)}</tbody></table></div>
    <div class="charts"><div>引擎 KV 使用率{kv}</div><div>引擎等待请求数{queue}</div></div></details>"""


def render(archive, dest, extra=None):
    verify(archive, dest)
    with ZipFile(archive) as z:
        rows = list(csv.DictReader(io.StringIO(z.read("single.csv").decode())))
        groups = {key: sorted([(r, load(z, r)) for r in rows if r["trace"] == key],
                              key=lambda p: int(p[0]["seqs"])) for key in LABELS}
        for item in z.namelist():
            if not item.endswith("/single_p1mix6_shortest_01/result/summary.json"):
                continue
            d = item.removesuffix("summary.json")
            base = item.split("attempts/")[0]
            s = json.loads(z.read(item))
            if s["complete"]:
                continue
            samples = [json.loads(line) for line in z.read(d + "samples.jsonl").splitlines()]
            stats = s["metrics"]["all"]["states"]
            seqs = json.loads(z.read(base+"plan.json"))["config"]["seqs"]
            row = dict(seqs=str(seqs), failed=True, duration=samples[-1]["at_ms"]/1000, window=20,
                       waiting=max(t["vllm:num_requests_waiting"] for t in samples if "error" not in t),
                       kv_peak=s["sampling"]["workers"]["M0"]["peak_kv"],
                       preempt="采样 +" + str(int(samples[-1]["vllm:num_preemptions"]-samples[0]["vllm:num_preemptions"])),
                       note=f'{stats.get("ok",0)} 完成，{stats.get("timeout",0)} 超时')
            groups["p1mix6"].append((row, samples))
    supplement = ""
    if extra:
        verify(extra, dest / "supplement")
        with ZipFile(extra) as z:
            r = next(csv.DictReader(io.StringIO(z.read("single.csv").decode())))
            if r["trace"] != "p1mix6" or r["seqs"] != "128":
                raise ValueError("expected 128-sequence supplemental trial")
            supplement = '<h2>单独补测 · 客户端超时放宽至 150 秒</h2><p>该组保留原有延迟达标条件，单独启动服务并预热。未替换上方 90 秒超时的结果。</p>' + section("p1mix6", [(r, load(z, r))])
    content = "".join(section(key, groups[key]) for key in
                      ("p1mix4", "p1mix6", "p1fan128", "p1fan96", "p1mix1", "p1mix2", "short", "long", "smoke")
                      if groups[key])
    legend = "　".join(f'<b class="s{n}">━ {n} 路</b>' for n in ("64", "128")
                       if any(r["seqs"] == n for r in rows))
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>H20 单卡标定</title>
    <style>
    *{box-sizing:border-box}body{background:#f2f5f7;color:#142d40;margin:auto;padding:2vw;max-width:1100px;
    font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
    h1{font-size:clamp(23px,4vw,34px);margin:5px 0}p,small,footer{font-size:14px;color:#465e6a}
    header{padding:18px 0 6px}nav{position:sticky;top:0;background:#f2f5f7;padding:10px 0;z-index:1}
    details{background:white;border-radius:12px;border:1px solid #d7e2e6;margin:0 0 14px;padding:14px 2%}
    summary{font-weight:680;cursor:pointer;font-size:17px}small{float:right;font-weight:400}
    .s64{color:#036f74}.s128{color:#ba4814}.scroll{overflow-x:auto;margin:16px 0}
    table{width:100%;border-collapse:collapse;text-align:right;white-space:nowrap;font-size:14px}
    thead{background:#edf3f6}th,td{padding:6px 9px;border-bottom:1px solid #e1e9eb}th:first-child{text-align:left}
    .charts{display:grid;gap:18px;grid-template-columns:1fr 1fr;font-size:14px;font-weight:600}
    svg{display:block;width:100%;margin-top:5px}text{fill:#516771;font:12px system-ui}
    @media(max-width:730px){.charts{grid-template-columns:1fr}body{padding:12px}small{float:none;display:block}}
    </style><header><b>PHASE 1　 /　 Qwen3-32B-FP8　 /　 1 × H20</b>
    <h1>并发上限如何影响排队与 KV 占用</h1>
    <p>每组使用相同的输入轨迹，横轴从发流开始计时。展开任一负载查看实测曲线。每 500 毫秒采样，空白表示该段没有观测值。</p></header>
    <nav>""" + legend + """　 ·　 max_num_seqs</nav>""" + content + supplement + """
    <footer>短请求输入 512、输出 256 tokens，长请求输入 8192、输出 128 tokens。混合组按 4∶1 发流。
    短、长请求的 TTFT 上限分别为 1 秒和 4 秒，TPOT 上限均为 80 毫秒。
    TTFT 从计划到达时刻计算。TPOT 为单请求首尾 token 间平均间隔。输出吞吐包含排空时间。
    每档只跑一遍，P99 取最近秩，少于 100 条时即为最大值。峰值来自采样，抢占为引擎计数器前后差值。
    超时组缺少结束快照，只列采样期间的计数增量。</footer></html>"""
    (dest / "H20.html").write_text(html, encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--supplement", type=Path)
    args = parser.parse_args()
    render(args.archive, args.output, args.supplement)
