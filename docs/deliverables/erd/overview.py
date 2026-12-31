"""전체 관계도 1장: 영역 11개, 영역 사이 FK 수(실선), DB 제약 없는 논리 참조(점선)."""
from model import *
import collections,subprocess
n=collections.Counter(area(t) for t in T); X=collections.Counter(); O=collections.Counter(); B=collections.Counter()
for t in T:
    for f in T[t]['fk']:
        a,b=area(t),area(f['ref'])
        if a==b: continue
        if b=='공통·계정': B[a]+=1
        elif a=='공통·계정': O[b]+=1  # 공통에서 업무 쪽으로 나가는 FK
        else: X[(a,b)]+=1
S='서비스 운영';C='문제·변경·릴리스';L='서비스 수준';A='자산·구성';P='구매·재고·계약';M='구성 플랫폼';W='워크플로우·자동화';I='연계·알림';R='기록·보고';Q='권한·보안';Z='공통·계정'
# 영역: x,y,w,h,색,대표 테이블
BOX={M:(60,70,390,190,'#6D5BA8',['metaobject','metaattribute','entitydefinition','entityrecord','policyvalue']),
W:(610,70,440,190,'#6D5BA8',['processdefinition','processversion','processrun','processtask','approvalround']),
R:(1210,70,390,190,'#6B7280',['auditevent','outboxevent','reportdefinition','destructionbatch','retentionhold']),
L:(110,345,340,200,'#1F6FB2',['slacontract','slaevaluation','slapolicy','slainstance','timelinesspolicy']),
S:(610,345,440,455,'#1F6FB2',['ticket','incident','servicerequest','catalogitem','catalogversion','requestapproval','workassignment','statushistory','processlink','knowledgearticle','document','recordcomment']),
P:(1210,345,340,200,'#1F6FB2',['supplier','contract','purchaserequisition','purchaseorder','stockitem']),
C:(110,600,340,200,'#1F6FB2',['problem','changerequest','changeapproval','changeworkorder','release']),
A:(1210,600,340,200,'#1F6FB2',['asset','configurationitem','cirelation','discoverysource','softwareproduct']),
I:(110,885,1440,125,'#B45309',['integrationdefinition','integrationjob','externalsystem','intakechannel','intakemessage','notification','notificationchannel','groupwareapproval','pipelinerun','pluginbinding']),
Q:(110,1075,400,150,'#0F766E',['rolegrant','roledefinition','loginsession']),
Z:(610,1075,940,150,'#0F766E',['organization','tenant','person','department','group','membership','userprofile','businesscalendar'][:7]+['auth_user'])}
o=[]; e=lambda s:s.replace('&','&amp;').replace('<','&lt;')
def box(a):
    x,y,w,h,c,ts=BOX[a]; assert all((t if '_' in t else 'desk_'+t) in T for t in ts),a
    o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="#fff" stroke="{c}" stroke-width="2.5"/><path d="M{x} {y+42}V{y+6}q0 -6 6 -6H{x+w-6}q6 0 6 6V{y+42}Z" fill="{c}"/>')
    o.append(f'<text x="{x+14}" y="{y+29}" class="h">{a}</text><text x="{x+w-14}" y="{y+29}" class="n" text-anchor="end">테이블 {n[a]}개</text>')
    cols=1 if w<=400 else (2 if w<=460 else (5 if a==I else 4)); 
    rows=-(-len(ts)//cols)
    if a==S: cols,rows=1,len(ts)
    if w<=440 and a!=S: cols,rows=1,len(ts)
    if a==Q: cols,rows=1,3
    lh=(h-42-(26 if a!=Z else 8)-8)/rows; lh=min(lh,29)
    for i,t in enumerate(ts):
        k=t if '_' in t else 'desk_'+t; cx=x+14+(i//rows)*((w-20)/cols); cy=y+42+(i%rows)*lh+lh*.8
        s=name(k).split('(')[0]; o.append(f'<text x="{cx:.0f}" y="{cy:.0f}" class="t">{e(s)} <tspan class="i">{t}</tspan></text>')
    if a!=Z: o.append(f'<text x="{x+w-12}" y="{y+h-9}" class="b" text-anchor="end">공통·계정 참조 FK {B[a]}개{f", 공통에서 옴 {O[a]}개" if O[a] else ""}</text>')
# 영역 사이 FK: 꺾은선 경로와 숫자 위치
ROUTE={(M,W):([(450,160),(610,160)],(530,160)),(W,S):([(830,260),(830,345)],(858,322)),(L,S):([(450,420),(610,420)],(505,420)),(P,S):([(1210,420),(1050,420)],(1155,420)),
(C,S):([(450,680),(610,680)],(505,680)),(A,S):([(1210,680),(1050,680)],(1155,680)),(C,L):([(280,600),(280,545)],(308,573)),(A,P):([(1380,600),(1380,545)],(1408,573)),
(C,A):([(400,800),(400,845),(1260,845),(1260,800)],(700,845)),(I,S):([(830,885),(830,800)],(858,866)),(I,C):([(220,885),(220,800)],(248,866)),(I,A):([(1440,885),(1440,800)],(1468,866)),
(I,L):([(555,885),(555,500),(450,500)],(555,740)),(I,W):([(1100,885),(1100,160),(1050,160)],(1100,740)),(I,M):([(110,930),(35,930),(35,220),(60,220)],(35,740)),(I,R):([(1550,930),(1625,930),(1625,220),(1600,220)],(1625,740)),(M,C):([(80,260),(80,700),(110,700)],(80,470))}
pairs={frozenset(k) for k in X}; have={frozenset(k) for k in ROUTE}
if pairs!=have: raise SystemExit(f'경로 확인: 빠짐 {pairs-have}, 남음 {have-pairs}')
lab=[]
for (a,b),(pt,(lx,ly)) in ROUTE.items():
    ab,ba=X[(a,b)],X[(b,a)]
    o.append(f'<path d="M'+'L'.join(f'{x} {y}' for x,y in pt)+f'" class="f" {"marker-end=\'url(#a)\'" if ab else ""} {"marker-start=\'url(#a)\'" if ba else ""}/>')
    t=str(ab+ba); lab.append(f'<circle cx="{lx}" cy="{ly}" r="15" fill="#fff" stroke="#111827" stroke-width="1.8"/><text x="{lx}" y="{ly+6}" class="c" text-anchor="middle">{t}</text>')
frame='<rect x="92" y="303" width="1476" height="513" rx="10" fill="#EFF6FC" stroke="#1F6FB2" stroke-width="1.6" stroke-dasharray="3 5"/><text x="560" y="0"/>'
D=[[(200,260),(200,303)],[(960,260),(960,303)],[(1400,260),(1400,303)],[(960,885),(960,816)]]
for pt in D: o.append('<path d="M'+'L'.join(f'{x} {y}' for x,y in pt)+'" class="g" marker-end="url(#o)"/>')
for a in BOX: box(a)
o.append('<path d="M510 1150H610" class="f" marker-end="url(#a)"/>'); lab.append(f'<circle cx="560" cy="1150" r="19" fill="#fff" stroke="#111827" stroke-width="1.8"/><text x="560" y="1156" class="c" text-anchor="middle">{B[Q]}</text>')
o+=lab
o.append('<text x="112" y="331" class="fr">업무 영역</text>')
ly=1262
o.append(f'<path d="M112 {ly}h60" class="f" marker-end="url(#a)"/><text x="184" y="{ly+6}" class="l">FK 제약이 있는 관계. 화살표는 참조되는 쪽, 숫자는 FK 개수(양쪽 화살표는 두 방향의 합)</text>')
o.append(f'<path d="M930 {ly}h60" class="g" marker-end="url(#o)"/><text x="1002" y="{ly+6}" class="l">논리 참조. 객체 종류(object_key)와 ID로 업무 건을 가리키며 FK 제약은 없음</text>')
org=sum(f['ref']=='desk_organization' for t in T for f in T[t]['fk']); per=sum(f['ref']=='desk_person' for t in T for f in T[t]['fk']); ten=sum(f['ref']=='desk_tenant' for t in T for f in T[t]['fk'])
o.append(f'<text x="112" y="{ly+34}" class="l">모든 영역이 공통·계정을 참조하므로 선 대신 각 상자 아래에 FK 개수로 적음. 전체 FK {sum(len(t["fk"]) for t in T.values())}개 중 조직 {org}개, 사용자 {per}개, 고객사 {ten}개. 영문은 테이블 ID이며 앞의 desk_는 생략</text>')
svg=f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1660 1310" width="1660" height="1310"><style>text{{font-family:NanumGothic,'Malgun Gothic',sans-serif;fill:#111827}}.h{{font-size:21px;font-weight:700;fill:#fff}}.n{{font-size:16px;fill:#fff}}.t{{font-size:17px}}.i{{font-size:14px;fill:#4B5563}}.b{{font-size:14px;fill:#0F766E;font-weight:700}}.c{{font-size:16px;font-weight:700}}.l{{font-size:16px}}.fr{{font-size:17px;font-weight:700;fill:#1F6FB2}}.ti{{font-size:24px;font-weight:700}}.f{{fill:none;stroke:#111827;stroke-width:2}}.g{{fill:none;stroke:#B91C1C;stroke-width:2;stroke-dasharray:7 5}}</style>
<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#111827"/></marker><marker id="o" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M1 1L9 5L1 9" fill="none" stroke="#B91C1C" stroke-width="1.6"/></marker></defs>
<rect width="1660" height="1310" fill="#fff"/><text x="60" y="42" class="ti">Studio 전체 관계도 (테이블 {len(T)}개, 업무 영역 11개)</text>{frame}{''.join(o)}</svg>'''
open(OUT+'/00_전체관계도.svg','w').write(svg)
json.dump(dict(count=n,cross={f'{a} → {b}':v for (a,b),v in X.items()},base=B,out=O),open(OUT+'/overview.json','w'),ensure_ascii=False,indent=1)
