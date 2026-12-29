from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.db.models import Q
from . import assets, services as s
from .models import Asset, Person, ASSET_STATUSES
from .views import context

def candidates(p):
    from .catalog import asset_requests,request_query
    found=request_query(p).filter(Q(id__in=request_query(p,'queue').values('id'))|asset_requests(p),status='IN_PROGRESS')
    return found.select_related('requested_by')

@login_required
def template(request):
    from . import asset_import
    try:
        p=context(request)['actor'];asset_import.allowed(p)
        response=HttpResponse(asset_import.template(p),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition']='attachment; filename="asset-import.xlsx"'
        return response
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)

@login_required
def bulk(request):
    """Excel registration: the file is checked first, then the rows that passed are registered."""
    import json
    from . import asset_import
    try:
        c=context(request);p=c['actor'];asset_import.allowed(p)
        c.update(max_rows=asset_import.MAX_ROWS)
        if request.method=='POST':
            try:
                if request.POST.get('rows'):
                    try: rows=[(int(n),{str(k):str(v) for k,v in row.items()}) for n,row in json.loads(request.POST['rows'])]
                    except (ValueError,TypeError,AttributeError): s.fail('INVALID_INPUT','검사한 내용을 읽을 수 없습니다. 파일을 다시 올리십시오.')
                    if len(rows)>asset_import.MAX_ROWS: s.fail('TOO_MANY_ROWS',f'한 번에 {asset_import.MAX_ROWS}행까지 등록합니다.')
                    c['done']=True
                else:
                    given=request.FILES.get('file')
                    if not given: s.fail('REQUIRED_FIELD','파일을 고르십시오.')
                    rows=asset_import.read(p,given.read(asset_import.MAX_BYTES+1))
                result=asset_import.run(p,rows,bool(c.get('done')))
                good=[x['row'] for x in result if x['state']=='NEW']
                c.update(result=result,good=len(good),skipped=sum(x['state']=='SKIP' for x in result),errors=sum(x['state']=='ERROR' for x in result),
                    payload='' if c.get('done') else json.dumps([r for r in rows if r[0] in good],ensure_ascii=False))
            except s.BusinessError as exc: c['problem']=exc.message
        return render(request,'desk/asset-import.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)

@login_required
def mine(request):
    try:
        c=context(request);p=c['actor']
        qs=assets.history_query(p,personal=True)
        c.update(active_assets=[assets.data(a,p) for a in Asset.objects.filter(organization=p.organization,custodian=p)],
            history_items=s.page(p,qs,request.GET.dict(),lambda h:assets.history_data(h,p,True),'my_asset_history'))
        return render(request,'desk/my-assets.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)
