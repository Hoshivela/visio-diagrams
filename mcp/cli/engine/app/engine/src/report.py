"""Offline I0.6 reporting. Crops are selected from the sealed page and never drawn from expectations."""
from collections import Counter
import html
import json
import math
from pathlib import Path
from urllib.parse import quote


def _data(p):
    return json.loads(p.read_bytes()) if p.is_file() else {}


def _points(shape):
    return [c["p"] for path in shape.get("paths", []) for c in path]


def _spots(facts):
    """Return centers and extents in page inches, with the bottom left as origin."""
    ordered = []
    shapes = facts["shapes"]
    by_id = {s["id"]: s for s in shapes}
    roles = {k: [s for s in shapes if s["role"] == k] for k in ("label", "node", "lane", "group", "title", "edge")}
    page = facts["page"]
    def add(reason, s, at, w, h, priority):
        ordered.append((priority, reason, s["id"], at, w, h))
    def text_spot(reason, s, priority):
        cx, cy, w, h = s["box"] or (s["pin"] + [s["width"], s["height"]])
        add(reason, s, (cx, cy), w + .36, h + .30, priority)
    for s in roles["title"]:
        if s["box"] and s["box"][2] > 2 * len(s["text"]) * float(s["char"].get("Size", 0.2)):
            em = float(s["char"].get("Size", 0.2))
            add("图题", s, s["box"][:2], max(1.6, (len(s["text"]) + 2) * em), s["box"][3] + .3, 1)
        else:
            text_spot("图题", s, 1)
    for i, s in enumerate(roles["group"]):
        text_spot("分区标题", s, 1.5 + i / 100)
    for i, s in enumerate(roles["lane"]):
        text_spot("泳道标题", s, 3 + i / 100)
    for event in facts.get("intersections", []):
        if event.get("kind") == "cross" and event.get("point"):
            key = (event.get("arcs") or event["ids"])[0]
            add("交叉和跳弧" if event.get("arcs") else "交叉处无跳弧", by_id[key], event["point"], .82, .58, 1)
    for s in sorted(roles["node"], key=lambda s: -len(s["text"])):
        if s["vertical"]:
            text_spot("纵向文字", s, 2)
            break
    for s in roles["node"]:
        vertices = _points(s)
        if vertices and all(abs(v[0]-s["pin"][0]) < .001 or abs(v[1]-s["pin"][1]) < .001 for v in vertices):
            add("判断出口", s, s["pin"], s["width"]+.6, s["height"]+.5, 5)
            break
    tree = any(len(s["paths"]) > 1 for s in roles["edge"])
    if tree:
        for s in roles["edge"]:
            strokes = s.get("strokes", [])
            for p in strokes:
                a, b = p["a"], p["b"]
                if min(abs(x-y) for x, y in zip(a, b)) > .001:
                    add("非正交线段", s, tuple((x+y)/2 for x, y in zip(a, b)),
                        abs(a[0]-b[0])+.25, abs(a[1]-b[1])+.25, 0)
            if len(strokes) > 1:
                add("父干和横梁", s, strokes[0]["b"], 2, 1.16, 4)
    for i, s in enumerate(sorted(roles["label"], key=lambda s: -len(s["text"]))):
        text_spot("独立标签", s, 2 if not i else 7 + i / 100)
    for s in roles["edge"]:
        endpoints = s.get("glue", {})
        for end, x in endpoints.items():
            if not x.get("records") or "port" not in x or x.get("distance", 0) > .001:
                add("待查线端", s, x["cached"], 1.7, 1.03, 0)
        if "End" in endpoints:
            add("子节点入口" if tree else "目标端箭头", s, endpoints["End"]["cached"], 1.85, 1.15, 6)
    # Use the nearest actual stroked point to show line proximity to the page boundary.
    distances = [(min(x,y,page["width"]-x,page["height"]-y), s, (x, y))
                 for s in roles["edge"] for x, y in _points(s)]
    if distances:
        gap, s, at = min(distances, key=lambda r: r[0])
        if gap <= float(s["values"].get("LineWeight", 0)) * 2:
            add("线条与页边", s, at, 1.6, .9, 1)
    if roles["node"]:
        text_spot("节点文字", max(roles["node"], key=lambda t: len(t["text"])), 9)
    if not ordered:
        return [("页面", None, (page["width"]/2, page["height"]/2), page["width"], page["height"])]
    chosen = []
    counts = Counter()
    for priority, reason, ident, center, w, h in sorted(ordered, key=lambda x: x[0]):
        if counts[reason] >= (4 if reason in ("父干和横梁", "泳道标题", "交叉和跳弧") else 2 if reason == "目标端箭头" else 3):
            continue
        if any(math.dist(other[2], center) < .14 for other in chosen):
            continue
        chosen.append((reason, ident, center, w, h))
        counts[reason] += 1
        if len(chosen) >= 10:
            break
    return chosen


def _crop(d, facts, diagnostic):
    """Keep the original PNG unchanged. All captions sit outside the clipped image."""
    import io
    import os
    from PIL import Image, ImageDraw, ImageFont
    with Image.open(d/"read"/"preview.png") as f:
        im = f.convert("RGB")
    dpi = diagnostic["render"]["dpi"]
    height = facts["page"]["height"]
    spots = _spots(facts)
    across = min(2, len(spots))
    width, tall, bar, gap = 736, 365, 53, 18
    canvas = Image.new("RGB", (gap+across*(width+gap), gap+math.ceil(len(spots)/across)*(tall+bar+gap)), "#e8eff2")
    draw = ImageDraw.Draw(canvas)
    import fontset
    face=fontset.select(' · Sheet 0123456789,/×px'+''.join(r[0] for r in spots),explicit=diagnostic['font']['family'])
    if face['regular']!=diagnostic['font']['regular']:raise RuntimeError('report font identity mismatch')
    text=fontset.font(22)
    for i, (reason, sid, (cx, cy), w, h) in enumerate(spots):
        x = round(cx*dpi)
        y = round((height-cy)*dpi)
        # Shift one window at the page edge; never move or extend diagram objects.
        rw = min(im.width, math.ceil(max(w, h*width/tall)*dpi))
        rh = min(im.height, math.ceil(max(h, w*tall/width)*dpi))
        x0 = max(0, min(im.width-rw, x-rw//2))
        y0 = max(0, min(im.height-rh, y-rh//2))
        tile = im.crop((x0, y0, x0+rw, y0+rh))
        scale = min((width-8)/rw, (tall-8)/rh)
        tile = tile.resize((round(rw*scale),round(rh*scale)),Image.Resampling.LANCZOS)
        ox = gap+(i%across)*(width+gap)
        oy = gap+(i//across)*(tall+bar+gap)
        draw.rectangle((ox, oy, ox+width-1, oy+bar-1), fill="#15374a")
        draw.rectangle((ox, oy+bar, ox+width-1, oy+bar+tall-1), fill="#f8fbfc")
        label = reason + (("    ·    Sheet "+str(sid)) if sid is not None else "")
        draw.text((ox+16,oy+bar//2), label, anchor="lm", fill="#ffffff", font=text)
        draw.text((ox+width-16,oy+bar//2), f"{x0}, {y0}    /    {rw} × {rh} px", anchor="rm", fill="#b6e3df",font=text)
        canvas.paste(tile,(ox+(width-tile.width)//2,oy+bar+(tall-tile.height)//2))
    canvas.save(d/"focus.png", format="PNG")
    return spots


CSS = """
*{box-sizing:border-box}
:root{color-scheme:light;--ink:#142d40;--teal:#006756;--line:#d5e0e5;--gray:#506676;--paper:#fff}
body{margin:0;color:var(--ink);background:#f1f5f7;font:16px/1.75 "Microsoft YaHei","PingFang SC",sans-serif}
.wrap{max-width:1320px;margin:auto;padding:0 clamp(14px,4vw,56px)}
header{background:#102c3f;padding:32px 0 30px;border-top:5px solid #39bfa5;color:#fff}
header p{max-width:890px;color:#d8e5ee;margin:10px 0 0}
small,.muted,figcaption{font-size:14px;color:var(--gray)}
.eyebrow,.tag,samp{font:600 14px/1.7 Consolas,monospace;letter-spacing:.03em}
.eyebrow{color:#89e5d6;letter-spacing:.14em}
h1,h2,h3{line-height:1.35;margin:9px 0;font-weight:700}
h1{font-size:clamp(26px,3vw,40px)}h2{font-size:25px;margin-top:36px}h3{font-size:21px}
.tag{color:var(--teal);margin-right:14px}
a{color:#006478;text-underline-offset:4px;text-decoration-thickness:1px}
a:hover{color:#994c1d}a:focus-visible,summary:focus-visible{outline:3px solid #d8712d;outline-offset:4px}
nav,.links,.row,.stages,.timings,.counts{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
nav{margin:20px 0}.links{margin-top:16px}
nav a,.links a{font-size:14px;background:white;text-decoration:none;border-radius:6px;padding:6px 12px;border:1px solid #cbdce3}
nav a:hover,.links a:hover{background:#e5f3f4}
.row{justify-content:space-between}.counts{margin-top:16px;gap:12px}
.counts span{display:inline-block;font-size:15px;color:#ecf5f7;border-left:2px solid #55bfae;padding-left:12px;margin-right:14px}
.counts b{font-size:21px;margin-left:10px;color:white}
article,.note{margin:20px 0;border:1px solid var(--line);border-radius:12px;background:var(--paper);padding:clamp(16px,2.6vw,32px);overflow-wrap:anywhere}
article:target{outline:3px solid #208975;outline-offset:2px}
.stages{margin:15px 0}
.pill{font:600 13px/1.7 Consolas,"Microsoft YaHei",monospace;background:#edf1f5;color:#445969;padding:3px 9px;border-radius:5px}
.ok{background:#dff4ee;color:#005c4c}.fail{background:#fce5df;color:#ac361e}.stop{background:#fcefcf;color:#784207}
.timings{padding:12px 14px;gap:7px 18px;border-radius:7px;background:#eef4f6;color:#476073;font-size:14px}
.timings b{color:var(--ink);font-family:Consolas,monospace}
p{margin:10px 0}
.evidence{display:grid;grid-template-columns:minmax(0,1.4fr) minmax(0,1fr);gap:18px;margin:18px 0}
.wide{grid-template-columns:1fr}.wide .detail{max-width:950px;margin:auto;width:100%}
figure{margin:0;min-width:0}figcaption{margin-bottom:8px}.shot{display:block;background:#fff;border:1px solid var(--line);overflow:hidden;border-radius:6px}
img{display:block;width:100%;height:auto;max-height:860px;object-fit:contain}
.attention{padding:12px 16px;background:#fff4e1;border-left:3px solid #d7963f}
details{margin:12px 0}summary{cursor:pointer;color:#00646b;font-weight:600}
ul{padding-left:22px;margin:8px 0}
footer{margin:30px 0 60px;color:var(--gray)}
@media(max-width:860px){.evidence{grid-template-columns:1fr}.row{align-items:start}.timings{font-size:13px}body{font-size:15px}}
@media print{header{background:white;color:#132f43}header p,.counts span,.counts b,.eyebrow{color:#132f43}nav,.links{display:none}article{break-before:page}figure{break-inside:avoid}}
"""


def _e(value):
    return html.escape(str(value),quote=True)


def _badge(label, status):
    status = status or "UNKNOWN"
    tone = {"PASS":"ok", "FAIL":"fail", "BLOCKED":"stop"}.get(status, "")
    return '<span class="pill '+tone+'">'+_e(label)+' · '+_e(status)+'</span>'


def _url(root, item):
    return quote(item.resolve().relative_to(root.resolve()).as_posix(),safe="/-._~")


def _links(root, choices):
    return '<div class="links">'+''.join('<a href="'+_url(root,p)+'">'+_e(label)+'</a>' for p,label in choices if p.is_file())+'</div>'


def _diagram(root, path, name):
    loc = _url(root,path)
    return ('<figure><figcaption>'+_e(name)+'</figcaption><a class="shot" href="'+loc+
            '"><img loading="lazy" src="'+loc+'" alt="'+_e(name)+'"></a></figure>')


def _head(title, counts=""):
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' file:; style-src \'unsafe-inline\'">'
            '<title>'+_e(title)+' · I0.6</title><style>'+CSS+'</style></head><body id="top"><header>'
            '<div class="wrap"><div class="eyebrow">VISIO-DIAGRAMS　/　I0.6　实验审核</div><h1>'+_e(title)+'</h1>'
            '<p>所有全图均由本轮封存的 VSDX 独立回读。局部取自同次 PNG，点击图片可查看原尺寸。'
            '本次未启动 Visio，未执行原生兼容验证或正式交付。</p>'+counts+'</div></header><main class="wrap">')


def _summary(req):
    c=req.get("content",{})
    typ={"architecture":"架构图","flow":"流程图","swimlane":"泳道图","tree":"树形图"}.get(req.get("diagram_type"),"请求")
    nodes,edges=c.get("nodes",[]),c.get("edges",[])
    examples=[str(t.get("text") or t.get("id") or "") for t in nodes]
    head=c.get("title") or ("、".join(examples[:3])+("等" if len(examples)>3 else "")) or typ
    counts=[typ,f"{len(nodes)} 个节点",f"{len(edges)} 条边",str(sum(bool(t.get("label")) for t in edges))+" 个边标签"]
    if c.get("lanes"):
        counts.append("泳道 "+'、'.join(str(t.get("title","")) for t in c["lanes"]))
    if c.get("groups"):
        counts.append("视觉分区 "+"、".join(t["title"] for t in c["groups"]))
    return head,"　·　".join(counts)


def _card(root,d,record,anchor,single=False):
    req=_data(d/"request.json")
    diag=_data(d/"read"/"diagnostics.json")
    comp=_data(d/"comparison.json")
    title,summary=_summary(req)
    group=record.get("group")
    control=group=="控制" or (d/"variant.vsdx").exists()
    ref=record.get("case", "")
    head=('<div class="row"><h3><span class="tag">'+_e(ref)+'</span>'+_e(title)+'</h3>'+
          _badge("检测结果" if control else "实验总判定",record.get("outcome"))+'</div>')
    content=['<article id="'+anchor+'">',head,'<p>'+_e(summary)+'</p>']
    if record.get("run_id"):
        content.append('<small>运行编号　'+_e(record["run_id"])+'</small>')
    if control:
        content.append('<p class="attention">控制实验仅供程序核查。检测结果表示是否符合故障或无害对照的预期，不能作为试验副本可用的依据。</p>')
    stages=[("generation","生成"),("readback","回读"),("business","需求"),("geometry","几何"),("structure","结构"),("visual","目视")]
    badges=[]
    for k,label in stages:
        status=record.get(k,comp.get(k))
        if not single or status:
            badges.append(_badge(label,status))
    content.append('<div class="stages">'+''.join(badges)+'</div>')
    times=record.get("times") or {}
    spans=[]
    for key,label in (("layout_ms","布局"),("write_ms","写出"),("read_ms","解析"),("render_ms","渲染"),("compare_ms","对照"),("report_ms","报告"),("wall_ms","总耗时")):
        v=times.get(key)
        if isinstance(v,(int,float)) and math.isfinite(v):
            spans.append(f'<span>{label} <b>{v:,.1f}</b> ms</span>')
    if spans:
        content.append('<div class="timings">'+''.join(spans)+'</div>')
    if record.get("note"):
        content.append('<p>'+_e(record['note'])+'</p>')
    if record.get("error"):
        content.append('<p class="attention">'+_e(record['error'])+'</p>')
    for warning in comp.get('details',{}).get('stroke_boundary',[]):
        content.append('<p class="attention">'+_e('描边触及页界 · '+warning['edge']+' / '+warning['side']+' · 中心线净距 %.6f 英寸，名义半线宽 %.6f 英寸。请核对页边的线段是否可辨。'%(warning['clearance_in'],warning['half_width_in']))+'</p>')
    issues=diag.get("issues",[])
    differences=comp.get("differences",[])
    if differences or issues:
        details=[]
        for x in issues:
            details.append(_e(x.get("code","诊断"))+"　Sheet "+_e(x.get("shape","—")))
        for x in differences:
            details.append(_e(x.get("code","差异"))+"　"+_e(x.get("object","—"))+"　期望 "+_e(x.get("expected","—"))+"　实读 "+_e(x.get("actual","—")))
        content.append('<details><summary>文件诊断 '+str(len(issues))+' 项 · 对照差异 '+str(len(differences))+' 项</summary><ul>'+
                       ''.join('<li>'+x+'</li>' for x in details[:16])+'</ul><small>完整字段见诊断与对照文件。</small></details>')
    render=diag.get("render",{})
    full=d/"read"/"preview.png"
    if full.is_file():
        wide=render.get("width",0)>1.8*render.get("height",1)
        content.append('<div class="evidence'+(' wide' if wide else '')+'">')
        content.append(_diagram(root,full,'独立回读全图 · '+str(render.get("width","—"))+' × '+str(render.get("height","—"))+' px'))
        if (d/"focus.png").is_file():
            content.append('<div class="detail">'+_diagram(root,d/"focus.png","关键局部 · 位置自左上角计，尺寸单位为像素")+'</div>')
        content.append('</div>')
    else:
        content.append('<p class="muted">此轮没有可显示的回读全图。请检查失败阶段与运行记录。</p>')
    choices=[(d/name,label) for name,label in (
        ("request.json","原始请求"),("geometry.json","本次布局"),("map.json","身份映射"),
        ("read/preview.svg","矢量预览"),("read/facts.json","文件事实"),("read/diagnostics.json","文件诊断"),
        ("read/access.json","回读访问"),("comparison.json","对照明细"),("chain.json","封存链"),
        ("injection/change.json","变更记录"),("injection/diff.txt","部件差异"),("injection.json","传递异常"),("control.json","控制结论"),("failure.json","失败证据"),("result.json","运行回执"),("generate-access.json","生成访问"),("read-seal.json","回读封存"))]
    if not single:
        choices.append((d/"review.html","单题页"))
    content.append(_links(root,choices))
    if not single:
        content.append('<small><a href="#top">返回总览</a></small>')
    content.append('</article>')
    return "".join(content)


def _finish(root,parts):
    parts.append('<footer>仅限本工具自产单页文件 · 不替代 Visio 原生交互测试及产品交付门禁</footer></main></body></html>')
    (root/"review.html").write_text("\n".join(parts),encoding="utf8")


def make(run_dir):
    """Create one report from this run's sealed preview; the outer verdict may still be pending."""
    d=Path(run_dir)
    diag=_data(d/"read"/"diagnostics.json")
    facts=_data(d/"read"/"facts.json")
    if (d/"read"/"preview.png").is_file() and facts:
        _crop(d,facts,diag)
    timing=diag.get('timing') or {}
    record={"times":{"read_ms":timing.get("parse_ms"),"render_ms":timing.get("render_ms")},
            "note":"此页随本次回读生成。文件自检为 "+str(diag.get("status","UNKNOWN"))+"。完整耗时、目视记录及实验结论见外层汇总。"}
    _finish(d,[_head("单题文件审核"),_card(d,d,record,"single",True)])


def index(root,entries):
    """Link the current experiment runs. Grouping and scope come from the outer verifier."""
    root=Path(root).resolve()
    groups={}
    for number,entry in enumerate(entries,1):
        path=Path(entry['path'])
        d=(root/path).resolve()
        if not d.is_relative_to(root) or not d.is_dir():
            raise ValueError("Report run path must be inside its output directory")
        groups.setdefault(entry.get('group') or '实验',[]).append((d,entry,'run-'+str(number)))
    priority=['回归','新增','控制','首轮','复测']
    ordered=[g for g in priority if g in groups]+[g for g in groups if g not in priority]
    names={'回归':'回归请求','新增':'新增请求','控制':'故障与无害对照','首轮':'首轮记录','复测':'独立复测'}
    counts=[];nav=[];sections=[]
    for i,k in enumerate(ordered,1):
        group_id='section-'+str(i)
        label=names.get(k,k)
        rows=groups[k]
        states=Counter(e.get('outcome') or 'UNKNOWN' for d,e,ident in rows)
        counts.append('<span>'+_e(label)+'<b>'+str(states["PASS"])+' / '+str(len(rows))+'</b></span>')
        nav.append('<a href="#'+group_id+'">'+_e(label)+'</a>')
        sections.append('<h2 id="'+group_id+'">'+_e(label)+'</h2>')
        sections.append('<p class="muted">'+_e("　·　".join(str(key)+' '+str(v) for key,v in sorted(states.items())))+'</p>')
        if k=='控制':
            sections.append('<div class="note"><strong>图面相同也可能缺失关系</strong><p>删除连接端的 Connect 或单侧成员声明时，可见几何仍可能完全一样。请同时检查记录中的原始诊断、对照差异以及预览字节是否有变化。</p></div>')
        sections.append('<nav>'+''.join('<a href="#'+ident+'">'+_e(e.get('case') or e.get('run_id') or ident)+' · '+_e(e.get('outcome') or 'UNKNOWN')+'</a>' for d,e,ident in rows)+'</nav>')
        sections.extend(_card(root,d,e,ident) for d,e,ident in rows)
    title='自主制图与文件审核'
    top=_head(title,'<div class="counts">'+''.join(counts)+'</div>')
    links=_links(root,[(root/n,label) for n,label in (
        ('README.md','阶段报告'),('runs.csv','逐次记录'),('faults.csv','故障记录'),('acceptance.csv','验收矩阵'))])
    text=('<div class="note"><strong>如何核对结果</strong><p>页首数字为各组满足实验预期的次数与记录总数。'
          '先看需求、几何及文件关系，再检查图面。标签、箭头、连接点、交叉或泳道成员可能需要分别核实。'
          '关键局部的位置按整张 PNG 的左上角记录，未重排图形。'
          '阶段时间与总耗时有包含关系。未记录的时间不作为零值显示。</p>'+links+'</div>')
    _finish(root,[top,'<nav>'+''.join(nav)+'</nav>',text,*sections])

