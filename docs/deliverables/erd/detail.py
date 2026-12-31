"""영역별 상세 ERD. graphviz로 배치를 여러 가지 시험해 A4 세로 한 쪽에서 글자가 가장 큰 것을 쓴다."""
from model import *; import groups as GR; from groups import G,full
import subprocess,itertools,re,concurrent.futures as cf
COLOR={'공통·계정':'#0F766E','권한·보안':'#0F766E','구성 플랫폼':'#6D5BA8','워크플로우·자동화':'#6D5BA8','연계·알림':'#B45309','기록·보고':'#4B5563'}
WMM,HMM,PT=170,200,8  # 그림 최대 크기(mm)와 기본 글자 크기
seen=[full(t) for _,_,ts in G for t in ts.split()]
bad=set(T)^set(seen); assert not bad and len(seen)==len(set(seen)),bad
for a,_,ts in G:
    for t in ts.split(): assert area(full(t))==a,(t,a,area(full(t)))
LOG={}  # table -> [(cols, label, [targets])]
for t,c,k,_ in GR.A: LOG.setdefault(full(t),[]).append((c.split(', '),'바뀐 행' if t in('auditevent','outboxevent') else '업무 건',[]))
for t,c,k,_ in GR.B: LOG.setdefault(full(t),[]).append((c.split(', '),None,[full(x) for x in k.split()]))
for t in GR.C: LOG.setdefault(full(t),[]).append((['object_key'],'객체 카탈로그',['desk_metaobject']))
for t,ls in LOG.items():
    names={c[0] for c in T[t]['cols']}
    for cs,_,tg in ls: assert set(cs)<=names and all(x in T for x in tg),(t,cs,tg)
fkof={t:{f['col'][0]:f['ref'] for f in T[t]['fk']} for t in T}
def one(t,c): return T[t]['pk']==[c] or [c] in T[t]['uk']
null={t:{c[0]:c[2] for c in T[t]['cols']} for t in T}
esc=lambda s:s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
fname=lambda t,c:FN[t,c]
short=lambda t:t.replace('desk_','')
FIRST='number code key name title type kind status version value label event_type action'.split()
def rows(t):
    cols=[c[0] for c in T[t]['cols']]; fk=fkof[t]; uk={c for u in T[t]['uk'] for c in u}|{c for u,_ in T[t].get('uix',[]) for c in u}
    lg={c for cs,_,_ in LOG.get(t,[]) for c in cs}; out=[]
    com=[c for c in cols if c in('organization_id','tenant_id') and c in fk and t!='desk_tenantmember']
    for c in cols:
        if c in com: continue
        k=[]
        if c in T[t]['pk']: k.append('PK')
        if c in fk: k.append('FK')
        if c in lg: k.append('L')
        if c in uk and 'PK' not in k: k.append('U')
        if k: out.append((c,' '.join(k),fname(t,c)))
    out.sort(key=lambda r:(0 if 'PK' in r[1] else 1 if r[1].startswith('FK') else 2 if 'L' in r[1] else 3))
    have={r[0] for r in out}|set(com); rest=[c for c in cols if c not in have and c not in('created_at','updated_at','row_version')]
    rest.sort(key=lambda c:FIRST.index(c) if c in FIRST else 99); pick=rest[:max(2,min(5,10-len(out)))]
    out+=[(c,'',fname(t,c)) for c in cols if c in pick]
    return out,com,len(cols)-len(out)-len(com)
def node(t,color):
    r,com,more=rows(t); F=lambda s,x='':f'<FONT {x}>{s}</FONT>'
    h=f'<TR><TD COLSPAN="3" BGCOLOR="{color}" ALIGN="LEFT" CELLPADDING="2.5">{F("<B>"+esc(name(t).split("(")[0])+"</B>","COLOR=\"white\" POINT-SIZE=\"9\"")}</TD></TR><TR><TD COLSPAN="3" BGCOLOR="{color}" ALIGN="LEFT">{F(t,"COLOR=\"white\" POINT-SIZE=\"7.5\"")}</TD></TR>'
    for c,k,n in r:
        ref=fkof[t].get(c); col={'P':'#111827','F':'#1D4ED8','L':'#B91C1C','U':'#111827','':'#374151'}[k[:1]]
        lr=next((lb or (short(tg[0]) if len(tg)==1 else f'테이블 {len(tg)}종 중 하나') for cs,lb,tg in LOG.get(t,[]) if c==cs[-1]),None)
        tx=n+(f' → {short(ref)}' if ref else f' → {lr}(논리)' if lr else '')
        tx=tx if len(tx)<34 else tx[:33]+'…'
        h+=f'<TR><TD ALIGN="LEFT">{F(k or " ",f"COLOR=\"{col}\" POINT-SIZE=\"6.8\"")}</TD><TD ALIGN="LEFT">{F(c,f"COLOR=\"{col}\"")}</TD><TD ALIGN="LEFT">{F(esc(tx)+'&#160;',"COLOR=\"#374151\" POINT-SIZE=\"7.5\"")}</TD></TR>'
    tail=' · '.join([c+' FK' for c in com]+([f'외 {more}개 컬럼'] if more else []))
    if tail: h+=f'<TR><TD COLSPAN="3" ALIGN="LEFT">{F(esc(tail),"COLOR=\"#6B7280\" POINT-SIZE=\"6.8\"")}</TD></TR>'
    return f'"{t}" [label=<<TABLE BORDER="1" COLOR="{color}" CELLBORDER="0" CELLSPACING="0" CELLPADDING="1.8" BGCOLOR="white">{h}</TABLE>>];'
def build(i,cfg):
    a,title,ts=G[i]; ts=[full(t) for t in ts.split()]; color=COLOR.get(a,'#1F6FB2'); rank,ncol,ranks,nodes,stg=cfg
    E=[];stub={};deg={t:0 for t in ts}
    for t in ts:
        cnt={}
        for f in T[t]['fk']: cnt[f['ref']]=cnt.get(f['ref'],0)+1
        for f in T[t]['fk']:
            c,r=f['col'][0],f['ref']
            if r in COMMON and r not in ts: continue
            if r in('desk_organization','desk_tenant','desk_person') and c in('organization_id','tenant_id') and t!='desk_tenantmember' and len(ts)>9: continue
            if r not in ts: stub[r]=name(r).split('(')[0]
            else: deg[r]+=1
            deg[t]+=1
            lab=f', label="  {c}  "' if cnt[r]>1 else ''
            E.append((t,r,f'arrowtail={"teeodot" if one(t,c) else "crowodot"}, arrowhead={"teeodot" if null[t][c] else "teetee"}{lab}'))
        for cs,lb,tg in LOG.get(t,[]):
            for x in tg if len(tg)<=2 else []:
                if x in COMMON or (x=='desk_metaobject' and x not in ts): continue
                if x in ts: deg[x]+=1
                else: stub[x]=name(x).split('(')[0]
                deg[t]+=1; E.append((t,x,'style=dashed, color="#B91C1C", arrowtail=none, arrowhead=vee'))
    iso=[t for t in ts if not deg[t]]
    inv=[]
    for c in range(ncol):
        ch=iso[c::ncol]; inv+=[f'"{x}" -> "{y}" [style=invis];' for x,y in zip(ch,ch[1:])]
    s=f'digraph G {{ graph [rankdir={rank}, ranksep={ranks}, nodesep={nodes}, splines=spline, pad=0.05, bgcolor=white]; node [shape=plain, fontname="NanumGothic", fontsize={PT}]; edge [dir=both, arrowsize=0.65, color="#374151", penwidth=0.9, fontname="NanumGothic", fontsize=7, fontcolor="#1D4ED8"];'
    s+=''.join(node(t,color) for t in ts)
    for x,l in stub.items():
        s+=f'"{x}" [shape=box, style="filled", fillcolor="#F3F4F6", color="#9CA3AF", fontsize=8, margin="0.08,0.05", label="{l}\\n{x}"];'
    n={}
    for t,r,at in E:
        ml=1
        if stg>1 and deg.get(t)==1 and t!=r: ml=1+n.get(r,0)%stg; n[r]=n.get(r,0)+1
        s+=f'"{t}" -> "{r}" [{at}, minlen={ml}];'
    return s+''.join(inv)+'}'
def size(i,cfg):
    p=subprocess.run(['dot','-Tplain'],input=build(i,cfg),capture_output=True,text=True,timeout=40).stdout.split()
    w,h=float(p[2])*25.4,float(p[3])*25.4; return min(WMM/w,HMM/h),w,h
def best(i):
    res=[]
    for cfg in itertools.product(('TB','LR','BT','RL'),(1,2,3,4),(0.32,),(0.13,),(1,2,4)):
        try: res.append((size(i,cfg)[0],cfg))
        except (subprocess.TimeoutExpired,IndexError): pass
    k,cfg=max(res); 
    svg=subprocess.run(['dot','-Tsvg'],input=build(i,cfg),capture_output=True,text=True).stdout
    fn=f'{OUT}/{i+1:02d}_{re.sub("[^가-힣A-Za-z0-9]+","_",G[i][1]).strip("_")}.svg'
    open(fn,'w').write(svg); k=min(k,1.25)
    subprocess.run(['dot','-Tpng',f'-Gdpi={int(300*k)}','-o',fn[:-3]+'png'],input=build(i,cfg),text=True,capture_output=True); return i,k,cfg,fn,round(k*6.8,1)
if __name__=='__main__':
    import glob
    want=[int(x)-1 for x in sys.argv[1:]] or range(len(G))
    if not sys.argv[1:]:
        for f in glob.glob(OUT+'/[0-9][0-9]_*'): 
            if '/00_' not in f: os.remove(f)
    with cf.ThreadPoolExecutor(os.cpu_count()) as ex: R=list(ex.map(best,want))
    for i,k,cfg,fn,pt in R: print(f'{i+1:02d} 배율 {k:.2f} 본문 {k*PT:.1f}pt 최소 {pt}pt {cfg} {G[i][1]}')
    p=OUT+'/detail.json'; d=json.load(open(p)) if os.path.exists(p) else {}
    d.update({str(i+1):dict(scale=k,file=fn,minpt=pt) for i,k,cfg,fn,pt in R}); json.dump(d,open(p,'w'),ensure_ascii=False,indent=1)
