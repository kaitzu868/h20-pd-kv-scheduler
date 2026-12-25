"""Build a standalone, offline view of verified H20 trial data."""
import csv
import json
import sys
from pathlib import Path

PAGE = r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>四张 H20 · 推理实测</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#18344a;background:#f5f7f6;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
header{background:#122e40;color:white}main,.wrap{max-width:1160px;margin:auto;padding:26px 4%}
header p{color:#c2d5de;margin:6px 0 0}h1{font-size:clamp(25px,4vw,37px);margin:8px 0 0;line-height:1.35}
small{color:#71dacc;letter-spacing:.13em;font-weight:600}h2{font-size:20px;margin:0 0 12px}
.card{background:white;border:1px solid #dce4e9;border-radius:14px;margin:0 0 22px;padding:22px}
.row{display:flex;gap:12px 20px;align-items:center;flex-wrap:wrap;justify-content:space-between}
select{font:inherit;padding:5px 12px;background:white;color:#18344a;border-radius:6px;border:1px solid #aac0cc}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap;font-size:14px}
td,th{padding:9px 10px;text-align:right;border-bottom:1px solid #e4ebed}td:first-child,th:first-child{text-align:left}
th{font-weight:600;color:#526c78;background:#f2f6f7}tr:hover{background:#f3fbf8}
svg{display:block;min-width:645px;width:100%;font-family:inherit;font-size:13px}
.key{display:flex;flex-wrap:wrap;gap:5px 16px;margin:14px 0}.key b{padding-left:9px;border-left:5px solid;font-size:14px}
.note{color:#536d7d;font-size:14px}strong{color:#02736c}.num{color:#fff;font-weight:bold}
#cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:20px}
#cards div{padding:13px 16px;border-left:3px solid #10887c;background:white}#cards b{display:block;font-size:23px}
</style>
<header><div class="wrap"><small>H20 × 4　 /　 QWEN3-32B-FP8　 /　 VLLM V1</small>
<h1>混布与预填充、解码分离的实测对照</h1><p id="subtitle"></p></div></header>
<main><div id="cards"></div>
<section class="card"><div class="row"><h2>混布负载标定</h2><span class="note">固定种子 731　·　40 秒 / 档</span></div>
<p class="note" id="calnote"></p><div class="scroll" id="cal"></div></section>
<section class="card" id="screen"><div class="row"><h2>相同策略下的布局差异</h2><select id="metric" aria-label="比较指标">
<option value="goodput">有效吞吐量 · 请求/秒</option><option value="short_slo_fraction">短请求达标率 · %</option>
<option value="long_slo_fraction">长请求达标率 · %</option><option value="all_ttft_p99_ms">P99 首 token 延迟 · 毫秒</option>
<option value="short_p99_tpot_ms">短请求 P99 TPOT · 毫秒</option></select></div>
<div class="key" id="legend"></div><div class="scroll" id="chart"></div>
<p class="note">粗扫只在此图中对比最短队列策略。每个点为种子 42 的一组试验，不能当成多次重复的均值。</p></section>
<section class="card" id="confirm"><div class="row"><h2>精测 · 同一种子配对对照</h2>
<select id="burst" aria-label="流量类型"><option value="False">临界稳态</option><option value="True">中段双倍突发</option></select></div>
<div class="scroll" id="fine"></div><p class="note">前三个数值列为各个种子的有效吞吐量，单位为请求/秒。最后一列先逐种子减去混布，再取中位数。</p></section>
<section class="card" id="detail"><div class="row"><h2>逐组记录</h2><div><select id="stage" aria-label="阶段"></select>
<select id="layout" aria-label="布局"></select></div></div>
<div class="scroll" id="trials"></div><p class="note">分段耗时取成功请求的中位数。P 段包含派发、排队与预填充，后段包含 KV 读取和 D 端排队及首 token 返回。两项的中位数不可直接相加。KV 峰值取混布或 D 端的最高采样值。</p></section>
<section class="card"><h2>读数口径</h2>
<p>输入包含 80% 短请求和 20% 长请求。短请求为 512 输入、256 输出，长请求为 8,192 输入、128 输出。首 token 延迟从计划到达时刻计算，阈值分别为 1,000 和 4,000 毫秒。两类请求都要求 TPOT ≤ 80 毫秒。</p>
<p>有效吞吐量等于同时达到首 token 延迟和 TPOT 目标的请求数除以发流窗口秒数。拒绝和排队超时计入总数。P99 取最近秩，小样本时可能等于最大值。采样周期 500 毫秒，采样峰值是观测值。</p>
<p class="note">本页只读取本地已经核验的阶段。未完成阶段不计入。各策略以固定输入轨迹对比，不能从单个种子归因。表内横线表示不适用或缺测。</p></section></main>
<script>
const db=__DATA__,rows=db.rows,info=db.info,$=id=>document.getElementById(id);
const names={mixed:'混布','1p3d':'1P3D','2p2d':'2P2D','3p1d':'3P1D'}, colors=['#154665','#d67827','#00877d','#8257a0'];
const policies={shortest:'最短队列',route:'KV 选路',admit:'FIFO 准入',both:'KV + FIFO',backfill:'KV + 回填保护'};
const phases={calibrate:'标定',coarse:'粗扫',fine:'精测'};
const fmt=(x,n=2)=>x==null||x===''?'—':Number(x).toFixed(n),pct=x=>x==null||x===''?'—':fmt(x*100,1)+'%';
function table(id,labels,body){$(id).innerHTML='<table><thead><tr>'+labels.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+body.map(r=>'<tr>'+r.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>'}
const base=info.stages.calibrate?.selection?.base_rps;
$('subtitle').textContent=(info.simulation?'仅供本地模拟验证，不能作性能证据':'2026-12-24　·　已核验阶段快照')+'　/　'+Object.keys(info.stages).map(x=>phases[x]).join('、');
$('cards').innerHTML=[['核验组数',info.trials],['发出请求',info.offered.toLocaleString()],['成功返回',info.ok.toLocaleString()],['混布基准',base?base+' RPS':'—']].map(([k,v])=>'<div>'+k+'<b>'+v+'</b></div>').join('');
$('calnote').textContent='选档要求长短达标率均至少 95%，每张卡的末段平均等待数不高于中段。选定基准为 '+(base||'待定')+' 请求/秒。';
table('cal',['到达率','达标 / 发出','有效吞吐量','短达标','长达标','P99 TTFT · ms','KV 峰值'],rows.filter(x=>x.stage==='calibrate').map(r=>[+r.base_rate===base?'<strong>'+base+' ← 基准</strong>':r.base_rate,r.passed+' / '+r.offered,fmt(r.goodput,3),pct(r.short_slo_fraction),pct(r.long_slo_fraction),fmt(r.all_ttft_p99_ms,0),pct(r.M_peak)]));
const screenRows=rows.filter(r=>r.stage==='coarse'&&r.policy==='shortest');
function plot(){
 if(!screenRows.length){$('screen').hidden=true;return}
 const m=$('metric').value,per=m.endsWith('fraction'),v=r=>Number(r[m])*(per?100:1),rates=[...new Set(screenRows.map(r=>+r.base_rate))].sort((a,b)=>a-b);
 const max=per?100:Math.max(.01,...screenRows.map(v))*1.12, width=920,gh=222,step=800/rates.length;
 let s='<svg viewBox="0 0 920 310" role="img" aria-label="粗扫各布局分组柱状图">';
 for(let i=0;i<=4;i++){let y=260-gh*i/4;s+='<path stroke="#dfe7eb" d="M70 '+y+'H894"/><text x="60" y="'+(y+5)+'" text-anchor="end" fill="#536d7d">'+fmt(max*i/4,max<10?2:0)+'</text>'}
 $('legend').innerHTML=Object.keys(names).map((l,i)=>'<b style="border-color:'+colors[i]+'">'+names[l]+'</b>').join('');
 rates.forEach((rate,j)=>{let cx=82+(j+.5)*step;
 s+='<text x="'+cx+'" y="291" text-anchor="middle" fill="#193248">'+rate+' RPS</text>';
 Object.keys(names).forEach((layout,i)=>{let r=screenRows.find(r=>+r.base_rate===rate&&r.layout===layout);if(!r)return;
 let value=v(r),h=gh*value/max,x=cx+(i-1.5)*44;
 s+='<rect x="'+(x-18)+'" y="'+(260-h)+'" width="36" height="'+h+'" fill="'+colors[i]+'"><title>'+names[layout]+' · '+fmt(value,3)+'</title></rect><text x="'+x+'" y="'+(252-h)+'" text-anchor="middle" fill="#173449" font-size="11">'+fmt(value,per?1:max<10?2:0)+'</text>'})});
 $('chart').innerHTML=s+'</svg>';
}
function fine(){
 if(!info.paired.length){$('confirm').hidden=true;return}
 table('fine',['布局','策略','101','202','303','中位数','与混布配对差'],info.paired.filter(p=>p.burst===($('burst').value==='True')).map(p=>[names[p.layout],policies[p.policy],...p.goodput.map(x=>fmt(x,3)),fmt(p.median,3),(p.median_delta>0?'+':'')+fmt(p.median_delta,3)]));
}
function detail(){
 const show=rows.filter(r=>r.stage===$('stage').value&&(!$('layout').value||r.layout===$('layout').value));
 table('trials',['布局','策略','轨迹','达标 / 发出','有效吞吐','短达标','长达标','P 段 ms','后段 ms','KV 峰值','抢占','回填','采样错误'],show.map(r=>[names[r.layout],policies[r.policy],r.trace,r.passed+' / '+r.offered,fmt(r.goodput,3),pct(r.short_slo_fraction),pct(r.long_slo_fraction),fmt(r.all_dispatch_to_p_median_ms,0),fmt(r.all_p_to_first_median_ms,0),pct(r.M_peak||r.D_peak),r.M_preemptions||r.D_preemptions||'—',r.backfills,r.sample_errors]));
}
$('stage').innerHTML=Object.keys(info.stages).reverse().map(k=>'<option value="'+k+'">'+phases[k]+'</option>').join('');
$('layout').innerHTML='<option value="">全部布局</option>'+Object.keys(names).map(k=>'<option value="'+k+'">'+names[k]+'</option>').join('');
$('metric').onchange=plot;$('burst').onchange=fine;$('stage').onchange=detail;$('layout').onchange=detail;plot();fine();detail();
</script></html>"""

def build(folder, dest):
    with (folder/'trials.csv').open(encoding='utf-8-sig') as stream:
        rows=list(csv.DictReader(stream))
    info=json.loads((folder/'verified.json').read_text(encoding='utf8'))
    if len(rows)!=info['trials']:
        raise ValueError("mismatched trial count")
    doc=PAGE.replace('__DATA__',json.dumps(dict(rows=rows,info=info)).replace('<','\\u003c'))
    dest.write_text(doc,encoding='utf8')

if __name__=='__main__':
    build(Path(sys.argv[1]),Path(sys.argv[2]))
