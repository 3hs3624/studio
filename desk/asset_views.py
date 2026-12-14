from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.db.models import Q
from . import assets, services as s
from .models import Asset, Person, ASSET_STATUSES
from .views import context

def candidates(p):
    from .catalog import request_query
    return request_query(p,'queue').filter(status='IN_PROGRESS').select_related('requested_by')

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
