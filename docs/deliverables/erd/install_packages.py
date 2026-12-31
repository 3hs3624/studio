"""시험용 DB(setup_demo를 마친 것)에 표준 패키지를 설치하고 구성 적용을 실행한다. 운영 DB에서 쓰지 않는다."""
import os,sys,uuid,time; sys.path.insert(0,os.path.abspath(os.path.dirname(os.path.abspath(__file__))+'/../../..')); os.environ['DJANGO_SETTINGS_MODULE']='config.settings'
import django; django.setup()
from desk.models import *; from desk import physical
from desk.services import execute,BusinessError
from desk.standard_packages import *
import desk.standard_packages as sp
org=Organization.objects.get(); P=lambda u:Person.objects.select_related('user','organization').get(user__username=u)
for u in('orgadmin','manager'):
  for r in('SOLUTION_OPERATOR','ORG_ADMIN','SERVICE_MANAGER','DEVELOPER'): 
    try: RoleGrant.objects.get_or_create(organization=org,person=P(u),role=r)
    except Exception as e: print(r,str(e)[:80])
a,b=P('orgadmin'),P('manager')
for x in(a,b): x._recent_auth=time.time()
for code in ('ITSM_PROCESS_STD','VULN_REMEDIATION_APP','ACCESS_REQUEST_APP'):
  try:
    execute(b,'pkg_std_review',dict(code=code,reason='ERD 확인'),'r'+code+str(time.time()),uuid.uuid4())
    from desk.models import PackageReview
    r,_=execute(a,'pkg_std_install',dict(code=code,reason='ERD',expected_version=0),'i'+code+str(time.time()),uuid.uuid4()); print(code,r.get('applied'),r.get('counts'))
  except BusinessError as e: print(code,e.code,e.message[:200])

w=physical.pending(org); print('pending',len(w)); from django.db import transaction
with transaction.atomic(): r=physical.apply(a,dict(reason='ERD 확인'),uuid.uuid4())
print(r[0]['status'],r[0]['counts'])
