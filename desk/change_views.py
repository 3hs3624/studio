"""Server-rendered pages for problem, change and release management."""
from datetime import datetime, time, timedelta

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from . import services as s, change_control as cc
from .models import ChangeFreeze, ConfigurationItem, Group, Membership, Person, Ticket, CHANGE_TYPES
from .views import context

STATUS_LABELS = {
    'NEW': '접수', 'ANALYSIS': '원인 분석', 'KNOWN_ERROR': '알려진 오류', 'RESOLVED': '해결', 'CLOSED': '종료', 'CANCELLED': '취소',
    'DRAFT': '초안', 'ASSESSMENT': '평가', 'APPROVAL': '승인 대기', 'SCHEDULED': '일정 확정', 'IMPLEMENTING': '작업 중',
    'REVIEW': '사후 검토', 'REJECTED': '반려', 'PLANNING': '계획', 'BUILD': '빌드', 'DEPLOYMENT': '배포',
}
ACTION_LABELS = {
    'START': '분석 시작', 'KNOWN_ERROR': '알려진 오류로 등록', 'RESOLVE': '해결', 'REOPEN': '재분석', 'CLOSE': '종료', 'CANCEL': '취소',
}
CHANGE_ACTION_LABELS = {
    'SUBMIT': '평가 요청(제출)', 'REQUEST_APPROVAL': '승인 요청', 'SCHEDULE': '일정 확정(표준 변경)', 'RESCHEDULE': '일정 변경',
    'START': '작업 착수', 'COMPLETE': '작업 완료 · 결과 등록', 'CLOSE': '사후 검토 · 종료', 'CANCEL': '변경 취소',
}
RELEASE_ACTION_LABELS = {'BUILD': '빌드 단계로', 'DEPLOY': '배포 단계로', 'CLOSE': '릴리스 종료', 'CANCEL': '릴리스 취소'}
TYPE_LABELS = {'STANDARD': '표준', 'NORMAL': '일반', 'EMERGENCY': '긴급'}
RISK_LABELS = {'LOW': '낮음', 'MEDIUM': '보통', 'HIGH': '높음'}


def render_page(request, template, build):
    try:
        c = context(request)
        cc.require_staff(c['actor'])
        build(c, c['actor'])
        c.update(status_labels=STATUS_LABELS, type_labels=TYPE_LABELS, risk_labels=RISK_LABELS)
        return render(request, 'desk/' + template, c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


def _groups(org):
    return Group.objects.filter(organization=org, active=True).order_by('name')


def _assignees(org, group_id):
    return Person.objects.filter(organization=org, membership__group_id=group_id, active=True, user__is_active=True).order_by('profile__full_name').distinct()


def _local(value):
    return timezone.localtime(value).strftime('%Y-%m-%dT%H:%M') if value else ''


@login_required
def problems(request):
    def build(c, actor):
        qs = cc.problem_query(actor)
        if request.GET.get('status'): qs = qs.filter(status=request.GET['status'])
        c.update(s.page(actor, qs, {k: v for k, v in request.GET.dict().items() if k in ('cursor', 'status')},
                        lambda x: cc.problem_data(actor, x), 'problem_page'))
        c['groups'] = _groups(c['org'])
        c['statuses'] = ['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED', 'CLOSED', 'CANCELLED']
    return render_page(request, 'problems.html', build)


@login_required
def problem(request, id):
    def build(c, actor):
        obj = cc.get_problem(actor, id)
        data = cc.problem_data(actor, obj, True)
        data['actions'] = [(a, ACTION_LABELS[a]) for a in data['allowed_actions']]
        c.update(problem=data, history=cc.history_rows(actor, 'PROBLEM', obj), assignees=_assignees(c['org'], obj.group_id),
                 incidents=s.ticket_query(actor, True).exclude(status='CLOSED').exclude(problem_links__problem=obj).order_by('-created_at')[:100],
                 groups=_groups(c['org']))
        from .objects import panel
        c['object_panel'] = panel(actor, 'PROBLEM', obj)
    return render_page(request, 'problem-detail.html', build)


@login_required
def changes(request):
    def build(c, actor):
        qs = cc.change_query(actor)
        for key in ('status', 'type', 'risk'):
            if request.GET.get(key): qs = qs.filter(**{key: request.GET[key]})
        c.update(s.page(actor, qs, {k: v for k, v in request.GET.dict().items() if k in ('cursor', 'status', 'type', 'risk')},
                        lambda x: cc.change_data(actor, x), 'change_page'))
        start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        scheduled, frozen = cc.schedule(actor, start)
        c.update(groups=_groups(c['org']), change_types=CHANGE_TYPES, calendar=scheduled, calendar_freezes=frozen,
                 calendar_start=start, calendar_end=start + timedelta(days=14),
                 freezes=ChangeFreeze.objects.filter(organization=c['org']).order_by('-starts_at')[:20],
                 is_change_manager=cc.change_manager(actor),
                 problems=cc.problem_query(actor).exclude(status__in=['CLOSED', 'CANCELLED']).order_by('-created_at')[:100],
                 cis=s.resources_query(actor, ConfigurationItem).order_by('ci_no')[:300],
                 statuses=['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'REVIEW', 'CLOSED', 'REJECTED', 'CANCELLED'])
    return render_page(request, 'changes.html', build)


@login_required
def change(request, id):
    def build(c, actor):
        obj = cc.get_change(actor, id)
        data = cc.change_data(actor, obj, True)
        data['actions'] = [(a, CHANGE_ACTION_LABELS[a]) for a in data['allowed_actions']]
        from .permissions import people_with
        c.update(change=data, history=cc.history_rows(actor, 'CHANGE', obj), assignees=_assignees(c['org'], obj.group_id),
                 approvers=people_with(c['org'], 'change.manage').exclude(id=obj.requested_by_id).order_by('profile__full_name'),
                 cis=s.resources_query(actor, ConfigurationItem).exclude(change_links__change=obj).order_by('ci_no')[:300],
                 planned_start_local=_local(obj.planned_start), planned_end_local=_local(obj.planned_end),
                 groups=_groups(c['org']), change_types=CHANGE_TYPES)
        from .objects import panel
        c['object_panel'] = panel(actor, 'CHANGE', obj)
    return render_page(request, 'change-detail.html', build)


@login_required
def releases(request):
    def build(c, actor):
        c.update(s.page(actor, cc.release_query(actor), {k: v for k, v in request.GET.dict().items() if k == 'cursor'},
                        lambda x: cc.release_data(actor, x), 'release_page'))
        c['is_change_manager'] = cc.change_manager(actor)
    return render_page(request, 'releases.html', build)


@login_required
def release(request, id):
    def build(c, actor):
        obj = cc.get_release(actor, id)
        data = cc.release_data(actor, obj, True)
        data['actions'] = [(a, RELEASE_ACTION_LABELS[a]) for a in data['allowed_actions']]
        c.update(release=data, history=cc.history_rows(actor, 'RELEASE', obj),
                 candidates=cc.change_query(actor).filter(release__isnull=True, status__in=cc.OPEN_CHANGE).order_by('-created_at')[:100])
        from .objects import panel
        c['object_panel'] = panel(actor, 'RELEASE', obj)
    return render_page(request, 'release-detail.html', build)
