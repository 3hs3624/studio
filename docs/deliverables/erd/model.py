"""공통: 스키마 JSON + 테이블정의서 한글 이름 + 영역."""
import json,sys,os
HERE=os.path.dirname(os.path.abspath(__file__)); REPO=os.environ.get('STUDIO_REPO',os.path.abspath(HERE+'/../../..'))
sys.path.insert(0,REPO+'/docs/deliverables'); import data_glossary as g
SCHEMA=os.environ.get('ERD_SCHEMA','/tmp/erd/schema.json'); OUT=os.environ.get('ERD_OUT','/tmp/erd/out')
J=json.load(open(SCHEMA)); T=J['tables']
SPECIAL={'contenttypes.ContentType':'django_content_type','sessions.Session':'django_session'}
INFO={'django_migrations':('공통·계정','마이그레이션 적용 이력',None)}
for m,(a,l) in g.TABLE_NAMES.items(): INFO[SPECIAL.get(m) or (m.lower().replace('.','_') if '.' in m else 'desk_'+m.lower())]=(a,l,m)
AREAS=[a for a,_ in g.AREAS]
missing=[t for t in T if t not in INFO]; extra=[t for t in INFO if t not in T]
if missing or extra: raise SystemExit(f'영역이나 이름이 없는 테이블 {missing}, DB에 없는 테이블 {extra}')
area=lambda t:INFO[t][0]; name=lambda t:INFO[t][1]
COMMON=('desk_organization','desk_person','desk_tenant')
META=json.load(open(os.environ.get('ERD_META','/tmp/erd/meta.json')))  # export_metadata.py 결과
FN={(f[0],f[2]):f[3] for f in META['fields']}
FN.update({('django_migrations',c):n for c,n in {'id':'식별자','app':'앱','name':'마이그레이션 이름','applied':'적용 일시'}.items()})
FN['desk_person','display_name']='표시 이름(쓰지 않음)'  # DB에만 남은 컬럼
lost=[(t,c[0]) for t in T for c in T[t]['cols'] if (t,c[0]) not in FN]
if lost: raise SystemExit(f'한글 이름이 없는 컬럼 {lost}')
