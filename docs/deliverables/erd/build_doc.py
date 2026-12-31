"""ERD 문서(Word, 회사 표준 양식). usage: build_doc.py <버전> <날짜> <커밋> <out.docx> [변경 내용]
/tmp/w 에 document-template/{conv,meta,nums,run}.py, t.docx 사본이 있어야 한다."""
import os,sys,subprocess,io,json,collections; sys.path.insert(0,'/tmp/w'); sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from detail import *; from groups import G,NOTE,A,B,C,KEY2TABLE,full
import docx; from docx.shared import Mm; from PIL import Image
from docx.oxml.ns import qn; from docx.oxml import OxmlElement
import conv; from conv import Conv; from run import pages_of
ver,date,commit,out=sys.argv[1:5]; chg=sys.argv[5] if len(sys.argv)>5 else '최초 작성'
PAST=[]  # 이전 판의 변경 이력 행을 여기에 더한다
DEMO=json.load(open(os.environ.get('ERD_DEMO',os.path.dirname(os.path.abspath(__file__))+'/demo.json')))['tables']
OV=json.load(open(OUT+'/overview.json')); DT=json.load(open(OUT+'/detail.json'))
_ni=Conv.numinfo
def ni(s,p):
    try: return _ni(s,p)
    except IndexError: return 0,1,'bullet',''
Conv.numinfo=ni
# 상세 ERD는 한 장이 한 쪽이다. 제목, 설명, 그림이 같은 쪽에 놓이도록 쪽을 나눈다
_hd=Conv.head
def head(s,p,lv):
    k=len(s.els); r=_hd(s,p,lv)
    if lv==1: s.fresh=True
    elif p.text.startswith('ERD-'):
        if not s.fresh:
            for e in s.els[k:]:
                pp=e.find(qn('w:pPr')) if hasattr(e,'find') else None
                if pp is not None: z=OxmlElement('w:pageBreakBefore'); pp.insert(1,z)
        s.fresh=False
    else: s.fresh=False
    return r
Conv.head=head
d=docx.Document(); BUL=d.styles['List Bullet'].element.pPr.numPr.numId.val
H=lambda t,l=1:d.add_paragraph(t,style=f'Heading {l}')
P=lambda t:d.add_paragraph(t)
def L(*x):
    for t in x:  # 번호 속성을 단락에 직접 넣어야 양식의 ○ 글머리표가 붙는다
        n=d.add_paragraph(t,style='List Bullet')._p.get_or_add_pPr().get_or_add_numPr(); n.get_or_add_ilvl().val=0; n.get_or_add_numId().val=BUL
def TB(head,rows):
    t=d.add_table(len(rows)+1,len(head)); 
    for i,r in enumerate([head]+rows):
        for c,v in zip(t.rows[i].cells,r): c.paragraphs[0].add_run(str(v))
def IMG(f,wmm=None,alt='',hmax=200):
    im=Image.open(f).convert('RGB'); 
    if wmm is None: wmm=im.width/300*25.4
    wmm*=min(1,170/wmm,hmax/(wmm*im.height/im.width))
    q=im.quantize(64,dither=0); b=io.BytesIO(); q.save(b,'PNG',optimize=True); b.seek(0)
    p=d.add_paragraph(); s=p.add_run().add_picture(b,width=Mm(wmm)); s._inline.docPr.set('descr',alt)
fks=[(t,f['col'][0],f['ref']) for t in T for f in T[t]['fk']]; nf=len(fks); cnt=collections.Counter(r for _,_,r in fks)
own=[x for x in fks if x[2] not in COMMON]
trig=os.environ.get('ERD_TRIG','306'); logn=len(A)+len(B)+len(C)
d.add_paragraph('ERD',style='Title')
H('문서 개요')
P(f'Studio 데이터베이스의 테이블 사이 관계를 그림으로 정리한 문서다. 전체 관계도 1장과 영역별 상세 ERD {len(G)}장으로 되어 있다. 컬럼의 자료형, 기본값, 제약은 테이블정의서(3HS-STU_ED504)에 있고, 이 문서의 테이블과 컬럼 이름은 그 문서와 같다.')
H('기준',2)
TB(['항목','내용'],[['소스',f'GitHub 3hs3624/studio main {commit[:7]}, 마이그레이션 0107까지'],['뽑은 방법',f'빈 PostgreSQL {J["pg"]}에 마이그레이션을 모두 적용한 뒤 DB 카탈로그에서 테이블, 컬럼, FK 제약을 읽음'],['규모',f'테이블 {len(T)}개, 컬럼 {sum(len(T[t]["cols"]) for t in T):,}개, FK 제약 {nf}개, 논리 참조 {logn}개'],['한글 이름','저장소의 data_glossary.py(테이블정의서와 같은 원본)'],['확인하지 않은 것','운영 기준인 PostgreSQL 19와 실제 설치본의 DB는 직접 읽지 않음. 마이그레이션이 같으면 테이블 구조는 같다.']])
H('그림 읽는 법',2)
TB(['표시','뜻'],[['PK, FK, U','기본 키, FK 제약이 있는 컬럼, 고유 제약에 들어가는 컬럼(여러 컬럼을 묶은 고유 제약 포함)'],['L (빨강)','논리 참조 컬럼. DB에 FK 제약이 없고 프로그램이 값을 맞춘다'],['검은 실선','FK 제약이 있는 관계'],['빨간 점선','논리 참조'],['까마귀발과 동그라미','0건 이상. 참조하는 쪽'],['세로줄 하나와 동그라미','0건 또는 1건'],['세로줄 둘','반드시 1건. 참조되는 쪽'],['회색 상자','다른 그림에 있는 테이블'],['→ person','참조하는 테이블. 앞의 desk_는 생략']])
P('상자에는 키 컬럼을 모두 적고 나머지 컬럼은 대표 항목만 적었다. 나머지는 "외 n개 컬럼"으로 표시했다. 조직, 고객사, 사용자를 가리키는 FK는 거의 모든 테이블에 있어서 첫 그림을 빼고는 선을 긋지 않고 상자 안에 글로 적었다.')
H('전체 관계도')
IMG(OUT+'/00_전체관계도.png',170,'업무 영역 11개 사이의 관계')
base=OV['base']; 
H('업무 영역',2)
TB(['업무 영역','테이블','상세 ERD','공통·계정을 가리키는 FK'],[[a,OV['count'][a],(lambda n:f'ERD-{n[0]:02d} ~ ERD-{n[-1]:02d}' if len(n)>1 else f'ERD-{n[0]:02d}')([i+1 for i,g_ in enumerate(G) if g_[0]==a]),base.get(a,'영역 안') if a!='공통·계정' else '영역 안'] for a in AREAS])
H('영역 사이의 FK',2)
P(f'공통·계정을 가리키는 FK를 뺀 영역 사이의 FK {sum(OV["cross"].values())}개와, 공통·계정에서 서비스 수준으로 나가는 1개(고객사의 업무 달력)다.')
cr={}
for t,c,r in fks:
    a,b=area(t),area(r)
    if a!=b and b!='공통·계정': cr.setdefault((a,b),[]).append(f'{t}.{c} → {r}')
TB(['참조하는 영역','참조되는 영역','FK'],[[a,b,'\n'.join(v)] for (a,b),v in sorted(cr.items(),key=lambda x:(AREAS.index(x[0][0]),AREAS.index(x[0][1])))])
H('모든 영역에 공통인 규칙',2)
noorg=[t for t in T if t not in('desk_organization',) and not any(f['ref']=='desk_organization' for f in T[t]['fk'])]
L(f'조직: 조직 FK를 갖는 테이블이 {len({t for t,_,r in fks if r=="desk_organization"}-{"desk_organization"})}개다. 갖지 않는 테이블은 {", ".join(noorg)}이다.',
 f'조직 경계: FK만으로는 다른 조직의 행을 가리키는 것을 막지 못한다. 그래서 트리거가 참조하는 행의 조직이 같은지 저장할 때 검사한다. DB의 트리거는 모두 {trig}개이며, 수정과 삭제를 막는 이력 보존 트리거도 여기에 들어 있다.',
 f'고객사: {cnt["desk_tenant"]}개 FK가 고객사를 가리킨다.',
 f'삭제: DB의 FK {nf}개는 모두 참조 중인 행의 삭제를 거부한다(NO ACTION). 테이블정의서의 "함께 삭제", "NULL로 변경"은 DB가 아니라 프로그램이 처리한다.',
 '기본 키: 업무 테이블은 UUID, Django 기본 테이블은 정수다.')
last=None
for i,(a,ti,ts) in enumerate(G):
    hm=200 if a==last else 184
    if a!=last: H(a); last=a
    H(f'ERD-{i+1:02d} {ti}',2); P(NOTE[ti]); IMG(DT[str(i+1)]['file'][:-3]+'png',alt=f'{a} 영역 상세 ERD: {ti}',hmax=hm)
H('논리 참조')
P('DB에 FK 제약이 없고 프로그램이 값을 맞추는 참조다. DB는 가리키는 행이 실제로 있는지 검사하지 않는다. 소스와 CHECK 제약에서 확인한 것만 적었다.')
H('객체 종류와 ID로 업무 건을 가리키는 참조',2)
lab=lambda k:' '.join(k.split()) if k.split()[0] in KEY2TABLE else k
TB(['테이블','컬럼','가리키는 대상','근거'],[[full(t),c,lab(k).replace(' ',', ') if k.split()[0] in KEY2TABLE else k,e] for t,c,k,e in A])
H('객체 종류와 테이블',2)
P('객체 종류 값이 어느 테이블을 뜻하는지는 desk/objects.py가 정한다.')
inv={}
for k,v in KEY2TABLE.items(): inv.setdefault(v,[]).append(k)
TB(['테이블','객체 종류 값'],[[t,', '.join(k)] for t,k in inv.items()]+[['desk_entityrecord와 x_ent_<코드>','ENT_<엔티티 코드>']])
H('특정 테이블의 값을 가리키는 참조',2)
TB(['테이블','컬럼','가리키는 테이블','근거'],[[full(t),c,', '.join(full(x) for x in k.split()),e] for t,c,k,e in B])
H('객체 카탈로그의 키를 가리키는 설정 테이블',2)
P(f'다음 {len(C)}개 테이블은 object_key에 desk_metaobject.key 값을 적어 어느 객체의 설정인지 나타낸다.'); P(', '.join(full(x) for x in C))
H('설치마다 달라지는 구조')
P('Studio는 운영자가 정의한 속성과 엔티티를 구성 적용 때 실제 DDL로 DB에 만든다. 그래서 제품 버전이 같아도 설치한 패키지와 운영자가 만든 항목에 따라 컬럼과 테이블이 늘어난다. 이 문서의 그림은 구성 적용 전의 기본 구조다.')
H('만들어지는 것',2)
TB(['구성','DB에 생기는 것','원본 값이 있는 곳'],[['제품 객체에 더한 확장 속성','그 객체의 테이블에 x_<속성 키> 컬럼. 항상 NULL 허용','desk_objectextension.values'],['사용자 엔티티','x_ent_<엔티티 코드> 테이블. id, organization_id, created_at, created_by_id와 필드마다 x_<필드 키>','desk_entityrecord.values'],['검색 가능한 속성과 엔티티의 모든 필드','조직과 그 컬럼을 묶은 인덱스','']])
L('실행한 DDL은 desk_configapplyrun.statements에 남고, 만든 컬럼과 테이블 이름은 desk_metaattribute.column과 desk_metaobject.table에 있다.',
 '속성을 사용 중지해도 컬럼은 지우지 않는다.',
 'x_ent_ 테이블의 id는 desk_entityrecord의 id와 같은 값이다. x_ 컬럼과 x_ent_ 테이블에는 FK 제약이 없다.',
 '장애와 서비스 요청은 같은 desk_ticket을 쓰므로 두 객체의 확장 속성이 한 테이블에 함께 생긴다.',
 '한 DB에 조직이 여럿이면 같은 이름의 컬럼과 테이블을 함께 쓰고, 자료형이 다르면 구성 적용을 거부한다.')
H('표준 패키지를 설치했을 때의 실제 결과',2)
P('시험용 DB에 데모 조직을 만들고 ITSM_PROCESS_STD, VULN_REMEDIATION_APP, ACCESS_REQUEST_APP을 설치한 뒤 구성 적용을 실행해 확인했다. FK 제약은 하나도 늘지 않았다.')
rows=[]
for t in sorted(DEMO):
    old={c[0] for c in T[t]['cols']} if t in T else set(); n=[c for c in DEMO[t]['cols'] if c[0] not in old]
    if n: rows.append([t,'새 테이블' if t not in T else f'컬럼 {len(n)}개',', '.join(c[0] for c in n)])
assert sum(len(DEMO[t]['fk']) for t in DEMO)==nf
TB(['테이블','더해진 것','컬럼'],rows)
P('실제 설치본의 구성은 아래 조회로 확인한다.')
p=d.add_paragraph(); r=p.add_run("SELECT table_name, column_name, data_type\n  FROM information_schema.columns\n WHERE table_schema = 'public'\n   AND (column_name LIKE 'x\\_%' OR table_name LIKE 'x\\_ent\\_%')\n ORDER BY 1, 2;"); r.font.name='Consolas'
H('대조 결과')
H('그림에서 빠진 테이블',2)
P(f'DB의 테이블 {len(T)}개가 모두 상세 ERD {len(G)}장에 한 번씩 들어 있다. 빠진 테이블과 두 번 나온 테이블은 없다. 문서를 만드는 스크립트가 이것을 검사하며, 맞지 않으면 만들기를 멈춘다. 테이블별 위치는 부록에 있다.')
H('테이블정의서 2.17과의 차이',2)
P(f'테이블 254개, 컬럼 2,797개의 이름, 자료형, NULL 허용, 참조 테이블을 하나씩 대조했다. 아래 5가지 말고는 모두 같다. 이름을 붙인 제약과 인덱스 472개도 모두 DB에 있다.')
TB(['번호','위치','테이블정의서','실제 DB','제안'],[
 ['1','django_migrations','없음','있음(컬럼 4개)','Django가 만드는 스키마 버전 기록이다. 정의서에 추가'],
 ['2','desk_person.display_name','없음','있음. 트리거가 빈 문자열만 허용','이름은 desk_userprofile로 옮겼고 모델에는 없다. 정의서에 "쓰지 않음"으로 추가하거나 컬럼 삭제'],
 ['3','auth_group_permissions, auth_user_groups, auth_user_user_permissions의 id','integer','bigint','정의서의 자료형을 고침'],
 ['4','desk_workorderpredecessor.before_id의 한글 이름','적용 전 내용','앞에 끝나야 하는 작업지시를 가리키는 FK','"선행 작업지시"로 고침'],
 ['5','desk_documentversion.content_type의 한글 이름','모델 종류','파일의 MIME 유형','"파일 형식"으로 고침']])
P('그림에는 4번과 5번도 지금 테이블정의서의 이름으로 적었다. 정의서를 고치면 다음 판에 함께 바뀐다. 숫자형의 표기는 띄어쓰기만 다르다(numeric(16, 2)와 numeric(16,2)).')
H('구조에서 찾은 점',2)
P('ERD를 만들면서 찾은 것이다. 제품은 고치지 않았다. 지금 오류가 난다는 뜻은 아니며, 바꿀지는 2027년 1월 3일 이후에 정한다.')
TB(['번호','찾은 점','영향'],[
 ['1',f'업무 건을 가리키는 논리 참조 {len(A)}개를 DB가 검사하지 않음','DB에서 직접 지우거나 이관하면 대상 없는 행이 남아도 오류가 나지 않는다. 남은 행을 찾는 점검 조회가 있으면 확인할 수 있다'],
 ['2','x_ent_ 테이블에 FK 제약과 조직 경계 트리거가 없음','원본인 desk_entityrecord에는 둘 다 있다. x_ent_ 테이블을 직접 고치면 원본과 어긋날 수 있다'],
 ['3','같은 뜻의 컬럼 이름과 길이가 다름','객체 종류가 object_key, entity_type, source_key, kind로 나뉘고 object_key의 길이도 20, 40, 60자가 섞여 있다. 보고서나 이관 조회를 만들 때 테이블마다 맞춰야 한다'],
 ['4','역할을 role_key와 role_id 두 컬럼으로 가리킴(desk_rolemenupolicy, desk_roledatapolicy, desk_scopedrolegrant)','두 값이 서로 맞는지 DB가 검사하지 않는다'],
 ['5','desk_deliveryimport와 desk_deliveryrecord 사이에 연결 컬럼이 없음','어느 수신에서 들어온 기록인지 DB로 되짚을 수 없다'],
 ['6','desk_person.display_name이 쓰지 않는 채로 남아 있음','트리거가 값 저장을 막아 문제가 생기지는 않는다. 정리 대상이다']])
H('부록')
H('테이블 찾아보기',2)
wh={full(t):(i+1,ti) for i,(a,ti,ts) in enumerate(G) for t in ts.split()}
TB(['테이블 ID','테이블명','영역','상세 ERD'],[[t,name(t),area(t),f'ERD-{wh[t][0]:02d} {wh[t][1]}'] for t in sorted(T)])
H('FK 목록',2)
P(f'조직 {cnt["desk_organization"]}개, 사용자 {cnt["desk_person"]}개, 고객사 {cnt["desk_tenant"]}개를 뺀 FK {len(own)}개다. 전체 {nf}개는 테이블정의서의 필드 정의에 있다. 관계는 참조하는 쪽에서 본 것이며, "선택"은 비워 둘 수 있다는 뜻이다.')
TB(['참조하는 테이블','컬럼','참조되는 테이블','관계'],[[t,c,r,('1:1' if one(t,c) else 'N:1')+('(선택)' if null[t][c] else '')] for t,c,r in sorted(own)])
S=os.path.join(OUT,'src.docx'); d.save(S)
CO='㈜쓰리에이치에스'
meta=dict(title='통합 ITSM ERD',ver=ver,date=date,code='문서번호: 3HS-STU_ED504-A1',hist=PAST+[(ver,date,chg,CO,'')])
pg=None
for k in range(3):
    c=Conv(S,meta); c.build(pg); c.out.save(out)
    subprocess.run(['soffice','-env:UserInstallation=file:///tmp/lo_erd','--headless','--convert-to','pdf','--outdir',os.path.dirname(out),out],capture_output=True)
    p,n=pages_of(out[:-4]+'pdf',c.toc); print('목차',len(c.toc),'찾은 쪽',len(p),'전체 쪽',n,'확정',p==pg,os.path.getsize(out),flush=True)
    if p==pg: break
    pg=p
