from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from .views import context
from . import services as s,procurement as p
from .models import (Supplier,Contract,Stockroom,StockItem,PurchaseRequisition,PurchaseOrder,StockBalance,
                     StockMovement,StockAsset,Person,RoleGrant,Asset)

def render_page(request,template,build):
    try:
        c=context(request);build(c,c['actor']);return render(request,'desk/'+template,c)
    except s.BusinessError as exc: return HttpResponse(exc.message,status=exc.status)

@login_required
def inventory(request):
    def build(c,actor):
        if not c['can_stock_read']: s.fail('FORBIDDEN','재고 조회 권한이 필요합니다.',403)
        balances=StockBalance.objects.filter(organization=c['org']).select_related('item','stockroom')
        c.update(s.page(actor,balances,request.GET.dict(),p.balance_data,'stock_balances'))
        c['balances_all']=list(balances)
        c['balance_versions']={str(b.item_id)+':'+str(b.stockroom_id):b.row_version for b in c['balances_all']}
        c.update(stockrooms=Stockroom.objects.filter(organization=c['org']),
                 people=Person.objects.filter(organization=c['org'],active=True,user__is_active=True))
        if c['is_stock_manager']:
            from .catalog import request_query
            from .permissions import people_with
            c['source_requests']=request_query(actor,'queue').filter(status='IN_PROGRESS')
            c['bulk_balances']=[b for b in c['balances_all'] if b.item.tracking=='BULK' and b.quantity>0]
            c['stock_assets']=StockAsset.objects.filter(organization=c['org'],stockroom__isnull=False,asset__status='STOCK').select_related('asset','item')
    return render_page(request,'inventory.html',build)

@login_required
def movements(request):
    def build(c,actor):
        if not c['can_stock_read']: s.fail('FORBIDDEN','재고 조회 권한이 필요합니다.',403)
        qs=StockMovement.objects.filter(organization=c['org']).select_related('item','source','target','actor','recipient')
        c.update(s.page(actor,qs,request.GET.dict(),p.movement_data,'stock_movements'))
    return render_page(request,'stock-movements.html',build)

# --- roadmap phase E (ADR-009) ---
@login_required
def counts(request):
    def build(c,actor):
        from . import lifecycle as lc
        if not c['is_stock_manager']: s.fail('FORBIDDEN','재고 관리자 권한이 필요합니다.',403)
        c.update(counts=[lc.count_data(x) for x in lc.count_query(actor).order_by('-created_at')[:50]],
                 stockrooms=Stockroom.objects.filter(organization=c['org']))
    return render_page(request,'stock-counts.html',build)

@login_required
def count(request,id):
    def build(c,actor):
        from . import lifecycle as lc
        c['count']=lc.count_data(lc.get_count(actor,id),True)
    return render_page(request,'stock-count-detail.html',build)

@login_required
def costs(request):
    def build(c,actor):
        from . import lifecycle as lc
        c['costs']=lc.costs(actor)
    return render_page(request,'procurement-costs.html',build)
