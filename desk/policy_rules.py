"""The policies operators change on [정책 설정] and the principles they only see there (ADR-071).

A policy: no (item number of the process standard), area, label, control (NOW | REVIEW), effect (when a new value starts to
count, as the screen writes it), note, fields, and
- process: the values are workflow stage settings of this process, which stay the value until a version exists,
- at: record -> when it entered the stage the policy is about; without it a new value counts at once for every record,
- count: organization -> records the policy is about now,
- replay: (organization, values, since) -> what the new values would have done in the last 30 days,
- check: values -> why they do not fit together,
- applied: (organization, now) -> run when a version comes into force,
- owner: the permission of the people who hear about a new value (standard: service.manage).

A field: label and either options, or min, max and unit; default is the value without a version or a workflow setting.
"""
from django.db.models import Count, F, OuterRef, Subquery

from .models import (ChangeRequest, ChangeWorkOrder, Delegation, Incident, KnowledgeArticle, Problem, RequestSurvey, SLAInstance,
                     SlaEvaluation, StatusHistory, ChangeHistory, Ticket, IncidentParent, ProxyRegistration)

SWITCH = {'ON': '사용', 'OFF': '사용 안 함'}
LIVE = ('NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING')
CHANGES = ('DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING')


def _switch(label='사용 여부'): return dict(label=label, options=SWITCH, default='ON')
def _number(label, low, high, default, unit): return dict(label=label, min=low, max=high, default=default, unit=unit)


# ---------------------------------------------------------------- when a record entered the stage

def registered(obj): return obj.created_at


def _entered(t, status):
    return StatusHistory.objects.filter(ticket=t, to_status=status).order_by('-created_at').values_list('created_at', flat=True).first() if t.status == status else None


def answered_from(t): return _entered(t, 'FULFILLED')


def ended(t): return _entered(t, 'CLOSED')


def observed_from(pr):
    if pr.status != 'RESOLVED': return None
    return ChangeHistory.objects.filter(organization_id=pr.organization_id, object_key='PROBLEM', object_id=pr.id, to_status='RESOLVED').order_by('-created_at').values_list('created_at', flat=True).first()


# ---------------------------------------------------------------- what a value is about

def _incidents(o, *statuses): return Ticket.objects.filter(organization=o, type='INCIDENT', status__in=statuses or LIVE)
def _requests(o, *statuses): return Ticket.objects.filter(organization=o, type='SERVICE_REQUEST', status__in=statuses)
def _changes(o): return ChangeRequest.objects.filter(organization=o, status__in=CHANGES)
def _orders(o): return ChangeWorkOrder.objects.filter(organization=o, status__in=('OPEN', 'IN_PROGRESS'))
def _clocks(o): return SLAInstance.objects.filter(organization=o, resolved_at__isnull=True)


def _gaps(model, first, then, **where):
    """Time between the last move to `first` and each later move of the same record to `then`."""
    before = model.objects.filter(**where, to_status=first[1], **{first[0]: OuterRef(first[0])}, created_at__lt=OuterRef('created_at')).order_by('-created_at')
    return model.objects.filter(**where, **then).annotate(gap=F('created_at') - Subquery(before.values('created_at')[:1]))


def _days(row): return row.gap.total_seconds() / 86400 if row.gap is not None else None


def replay_survey(o, given, since):
    rows = [_days(r) for r in _gaps(StatusHistory, ('ticket', 'FULFILLED'), dict(from_status='FULFILLED', created_at__gte=since), organization=o)]
    late = sum(1 for d in rows if d is not None and given['survey_days'] and d > given['survey_days'])
    return f'확인을 마친 요청 {len(rows)}건 가운데 {late}건은 새 기간이었다면 답하기 전에 자동 종료됩니다.'


def replay_reopen(o, given, since):
    rows = [_days(r) for r in _gaps(StatusHistory, ('ticket', 'CLOSED'), dict(from_status='CLOSED', created_at__gte=since), organization=o, ticket__type='INCIDENT')]
    late = sum(1 for d in rows if d is not None and d > given['reopen_days'])
    return f'재처리 요청 {len(rows)}건 가운데 {late}건은 새 기간이었다면 요청할 수 없습니다.'


def replay_observed(o, given, since):
    rows = [_days(r) for r in _gaps(ChangeHistory, ('object_id', 'RESOLVED'), dict(from_status='RESOLVED', to_status='ANALYSIS', created_at__gte=since), organization=o, object_key='PROBLEM')]
    late = sum(1 for d in rows if d is not None and d > given['observe_days'])
    return f'관찰 중 재발 {len(rows)}건 가운데 {late}건은 새 기간이었다면 이미 종료된 뒤입니다.'


def replay_delegation(o, given, since):
    rows = [r.ends_at - r.starts_at for r in Delegation.objects.filter(organization=o, created_at__gte=since)]
    return f"등록한 위임 {len(rows)}건 가운데 {sum(1 for d in rows if d.days >= given['days'] and d.total_seconds() > given['days'] * 86400)}건은 새 한도를 넘습니다."


def replay_proxy(o, given, since): return f'대리 등록 {ProxyRegistration.objects.filter(organization=o, created_at__gte=since).count()}건이 있었습니다.'


def replay_broadcast(o, given, since):
    rows = Incident.objects.filter(ticket__organization=o, ticket__created_at__gte=since)
    return f"등록한 장애 {rows.count()}건 가운데 {rows.filter(priority__lte=given['broadcast_priority']).count()}건이 전파 대상입니다."


def replay_work(o, given, since):
    rows = ChangeWorkOrder.objects.filter(organization=o, created_at__gte=since, change__isnull=False).values('change').annotate(n=Count('id'))
    return f"작업지시가 있는 변경 {len(rows)}건 가운데 {sum(1 for r in rows if r['n'] > given['max_orders'])}건은 새 한도를 넘습니다."


# ---------------------------------------------------------------- checks

def _notice_first(v):
    if v['survey_days'] and v['survey_notice_days'] >= v['survey_days']: return '알림은 자동 종료보다 먼저여야 합니다. 알림 일수를 자동 종료 기간보다 작게 입력하십시오.'


def recheck_clocks(organization, now):
    """The next check of every running clock is brought forward, because it was planned with the old value."""
    _clocks(organization).update(next_evaluation_at=now)


POLICIES = {
    'delegation': dict(no='C-08', area='공통', label='부재 위임 기간', control='NOW', effect='새로 등록하는 위임부터', note='한 번에 위임할 수 있는 가장 긴 기간입니다.',
                       fields={'days': _number('최대 기간', 1, 180, 90, '일')}, count=lambda o: 0, replay=replay_delegation),
    'sla.warning': dict(no='C-15', area='공통', label='목표 초과 경고', control='NOW', effect='즉시', note='목표 시간의 이 비율을 쓰면 담당자와 그룹에 알립니다. 값을 정하기 전에는 SLA 정책마다 정한 비율을 씁니다.',
                        fields={'percent': dict(_number('경고 비율', 50, 95, None, '%'), none='SLA 정책에서 정한 값')}, count=lambda o: _clocks(o).count(), applied=recheck_clocks),
    'sla.escalation': dict(no='C-16', area='공통', label='목표 초과 뒤 단계별 통보', control='NOW', effect='즉시', note='초과하면 그룹장에게 바로 알리고, 이 시간이 지나도 끝나지 않으면 서비스 관리자에게 알립니다. 0이면 초과할 때 함께 알립니다.',
                           process='INCIDENT', fields={'escalate_minutes': _number('서비스 관리자 통보까지', 0, 1440, 0, '분')}, count=lambda o: _clocks(o).count(), applied=recheck_clocks),
    'request.proxy': dict(no='SR-03', area='서비스 요청', label='대리 등록', control='NOW', effect='즉시', note='처리 담당자가 다른 사람을 대신해 요청을 등록하는 것을 허용합니다.',
                          fields={'use': _switch('대리 등록')}, count=lambda o: 0, replay=replay_proxy),
    'request.unanswered': dict(no='SR-07', area='서비스 요청', label='미응답 자동 종료', control='REVIEW', effect='새로 확인 단계에 들어온 건부터', note='요청자가 답하지 않으면 자동으로 끝내는 기간입니다. 0이면 자동으로 끝내지 않습니다.',
                               process='SERVICE_REQUEST', fields={'survey_days': _number('자동 종료', 0, 90, 7, '일'), 'survey_notice_days': _number('알림(종료 며칠 전)', 0, 30, 2, '일')},
                               at=answered_from, count=lambda o: _requests(o, 'FULFILLED').count(), replay=replay_survey, check=_notice_first),
    'request.survey': dict(no='SR-08', area='서비스 요청', label='만족도', control='NOW', effect='새 건부터', note='사용하지 않으면 점수 없이 확인만 받습니다. 점수 단계를 바꾸면 이전 평균과 비교할 수 없습니다.',
                           fields={'use': _switch('만족도 점수'), 'scale': dict(label='점수 단계', options={'5': '1~5점', '3': '1~3점'}, default='5')}, at=registered,
                           count=lambda o: _requests(o, 'PENDING_APPROVAL', 'APPROVED', 'IN_PROGRESS', 'PENDING', 'FULFILLED').count()),
    'incident.broadcast': dict(no='INC-05', area='장애', label='장애 전파', control='REVIEW', effect='새 장애부터', note='접수할 때 이 우선순위까지는 전파가 기본이고, 전파하지 않으려면 사유를 적습니다. 0이면 접수할 때 묻지 않습니다.',
                               process='INCIDENT', fields={'broadcast_priority': _number('전파가 기본인 우선순위(P1부터)', 0, 5, 0, '')}, at=registered,
                               count=lambda o: _incidents(o, 'NEW', 'ASSIGNED').count(), replay=replay_broadcast),
    'incident.family': dict(no='INC-07', area='장애', label='부모·자식 장애 묶기', control='NOW', effect='즉시', note='끄면 새로 묶을 수 없습니다. 이미 묶은 장애는 그대로 함께 끝납니다.',
                            fields={'use': _switch(), 'children': _number('한 장애에 묶는 건수', 1, 200, 200, '건')}, count=lambda o: IncidentParent.objects.filter(organization=o, parent__status__in=LIVE).count()),
    'incident.reopen': dict(no='INC-11', area='장애', label='재처리 요청 기간', control='REVIEW', effect='새로 끝나는 건부터', note='끝난 장애를 다시 열 수 있는 기간입니다. 0이면 새 장애로 등록합니다.',
                            process='INCIDENT', fields={'reopen_days': _number('재처리 기간', 0, 90, 3, '일')}, at=ended,
                            count=lambda o: _incidents(o, 'CLOSED').filter(updated_at__gte=_ago(90)).count(), replay=replay_reopen),
    'problem.observe': dict(no='PRB-08', area='문제', label='재발 관찰', control='NOW', effect='새로 관찰을 시작하는 건부터', note='해결한 문제를 끝내기 전에 재발을 지켜보는 기간입니다. 0이면 바로 끝냅니다.', owner='change.manage',
                            process='PROBLEM', fields={'observe_days': _number('관찰 기간', 0, 180, 0, '일')}, at=observed_from,
                            count=lambda o: Problem.objects.filter(organization=o, status='RESOLVED').count(), replay=replay_observed),
    'problem.finish': dict(no='PRB-11', area='문제', label='연결 장애 일괄 처리', control='NOW', effect='즉시', note='문제에 연결된 장애를 골라 함께 처리완료합니다.', owner='change.manage',
                           fields={'use': _switch(), 'incidents': _number('한 번에 처리하는 건수', 1, 500, 500, '건')}, count=lambda o: Problem.objects.filter(organization=o, status__in=('KNOWN_ERROR', 'RESOLVED')).count()),
    'change.conflict': dict(no='CHG-07', area='변경', label='일정 충돌', control='REVIEW', effect='다음 계획완료부터', note='같은 구성항목을 다루는 변경의 일정이 겹칠 때의 처리입니다. 경고로 바꾸면 사유 없이 진행하고 겹친 변경을 기록합니다.', owner='change.manage',
                            fields={'mode': dict(label='겹칠 때', options={'BLOCK': '차단(변경 관리자 사유로만 진행)', 'WARN': '경고'}, default='BLOCK')}, count=lambda o: _changes(o).filter(status__in=('DRAFT', 'ASSESSMENT')).count()),
    'change.post_approval': dict(no='CHG-15', area='변경', label='사후 결재 기한', control='NOW', effect='다음 상신부터', note='긴급 변경을 처리완료한 뒤 결재를 마칠 기한입니다. 넘으면 변경 관리자에게 알립니다.', owner='change.manage',
                                 process='CHANGE', fields={'post_days': _number('결재 기한', 1, 30, 3, '영업일')}, count=lambda o: 0),
    'work.orders': dict(no='WO-02', area='작업지시', label='작업지시 건수', control='NOW', effect='즉시', note='한 건에 만들 수 있는 작업지시의 수입니다.', owner='change.manage',
                        fields={'max_orders': _number('최대 건수', 1, 100, 100, '건')}, count=lambda o: _changes(o).count(), replay=replay_work),
    'work.assignees': dict(no='WO-03', area='작업지시', label='한 번에 배정하는 작업자', control='NOW', effect='즉시', note='작업자마다 작업지시를 1건씩 만듭니다.', owner='change.manage',
                           fields={'people': _number('최대 인원', 1, 50, 20, '명')}, count=lambda o: 0),
    'work.before': dict(no='WO-04', area='작업지시', label='선행 작업', control='NOW', effect='새 건부터', note='선행 작업이 모두 끝나야 다음 작업을 시작합니다. 0이면 선행 작업을 쓰지 않습니다.', owner='change.manage',
                        fields={'before': _number('선행 작업', 0, 20, 20, '건')}, at=registered, count=lambda o: _changes(o).count()),
    'work.give_back': dict(no='WO-08', area='작업지시', label='그룹에 되돌리기', control='NOW', effect='즉시', note='작업자가 맡은 작업을 사유와 함께 그룹으로 돌려보냅니다.', owner='change.manage',
                           fields={'use': _switch()}, count=lambda o: _orders(o).filter(assignee__isnull=False).count()),
    'knowledge.valid': dict(no='KB-07', area='지식', label='유효 기간 점검', control='NOW', effect='다음 실행부터', note='이 기간 동안 확인하지 않은 지식을 검토자에게 알립니다. 0이면 알리지 않습니다.',
                            process='KNOWLEDGE', fields={'valid_months': _number('점검 주기', 0, 36, 0, '개월')}, count=lambda o: KnowledgeArticle.objects.filter(organization=o, status='PUBLISHED').count()),
    'knowledge.rating': dict(no='KB-09', area='지식', label='평가와 조회수', control='NOW', effect='즉시', note='읽은 사람이 도움이 되었는지 답하고 조회수를 셉니다.',
                             process='KNOWLEDGE', fields={'kb_rating': dict(label='평가와 조회수', options=SWITCH, default='OFF')}, count=lambda o: KnowledgeArticle.objects.filter(organization=o, status='PUBLISHED').count()),
    'slm.improvement': dict(no='SLM-09', area='서비스수준', label='미달 조치', control='NOW', effect='다음 달 평가부터', note='목표에 못 미친 지표마다 개선 조치를 등록해야 평가를 마칠 수 있습니다.',
                            process='SLA_EVALUATION', fields={'improvement': dict(label='개선 조치', options={'REQUIRED': '필수', 'OPTIONAL': '선택'}, default='OPTIONAL')}, at=registered,
                            count=lambda o: SlaEvaluation.objects.filter(organization=o).exclude(status='CLOSED').count()),
}
PROCESS_POLICIES = {}
for _key, _policy in POLICIES.items():
    if _policy.get('process'): PROCESS_POLICIES.setdefault(_policy['process'], []).append(_key)


def _ago(days):
    from datetime import timedelta
    from django.utils import timezone
    return timezone.now() - timedelta(days=days)


# ---------------------------------------------------------------- principles

def _stage(process, name, *kept):
    """The workflow designer can still open this principle: tells whether this organization keeps it."""
    def check(organization):
        from .stage_actions import stage_profile
        return stage_profile(organization, process).get(name) in kept
    return check


def _fixed(no, area, label, reason, kept=None): return dict(no=no, area=area, label=label, reason=reason, kept=kept)


FIXED = [
    _fixed('C-01', '공통', '단계와 진행 값', '화면, 통계, 연계가 모두 이 값을 씁니다.'),
    _fixed('C-03', '공통', '종료 구분', '집계와 분기의 기준입니다. 표시 이름만 바꿉니다.'),
    _fixed('C-09', '공통', '본인 승인 금지', '등록과 승인을 나누는 통제입니다.', _stage('CHANGE', 'self_approval', 'BOTH')),
    _fixed('C-10', '공통', '승인 반려의 도착 단계', '바로 앞 단계로 돌아가며 건은 끝나지 않습니다.'),
    _fixed('C-14', '공통', '처리 시계의 시작과 끝', '상태가 바뀐 서버 시각으로만 계산합니다.'),
    _fixed('C-18', '공통', '댓글의 공개와 내부 구분', '요청자에게 보이는 정보의 경계입니다.'),
    _fixed('C-20', '공통', '이력', '자동으로 남고 고치거나 지울 수 없습니다.'),
    _fixed('C-22', '공통', '변경한 흐름의 적용 시점', '건마다 시점이 다르면 결과를 추적할 수 없습니다.', _stage('INCIDENT', 'applies_to', 'NEW')),
    _fixed('C-26', '공통', '접수 반려의 도착 단계', '등록한 사람에게 돌아가 고치거나 취소합니다.'),
    _fixed('C-27', '공통', '이관 건의 접수 반려 금지', '이관으로 들어온 건은 담당을 바꿔 처리합니다.'),
    _fixed('C-34', '공통', '동시 수정 방지', '다른 사람이 저장한 내용을 덮어쓰지 않게 합니다.'),
    _fixed('C-39', '공통', '건 번호', '운영 중에 바꾸면 검색과 연계가 끊깁니다.'),
    _fixed('C-40', '공통', '고객사 구분', '자료가 보이는 범위를 정합니다.'),
    _fixed('INC-10', '장애', '처리완료 뒤 가는 단계', '장애는 바로 끝나고 재처리 요청으로 다시 엽니다.'),
    _fixed('PRB-09', '문제', '해결 구분', '구분마다 다음 단계가 다릅니다.'),
    _fixed('PRB-10', '문제', '종료 뒤 재발', '새 문제로 등록해 앞 문제의 기록을 보존합니다.', _stage('PROBLEM', 'reopen_days', 0)),
    _fixed('CHG-02', '변경', '변경 유형', '유형마다 거치는 단계가 다릅니다.'),
    _fixed('CHG-10', '변경', '변경 승인 반려', '계획으로 돌아가 다시 상신합니다.'),
    _fixed('CHG-11', '변경', '승인 뒤 계획 변경', '승인받은 계획과 다른 작업을 막습니다.'),
    _fixed('CHG-13', '변경', '긴급 변경 사후 결재', '승인 없이 시작한 변경의 승인 기록을 남깁니다.', _stage('CHANGE', 'post_approval', 'EMERGENCY')),
    _fixed('CHG-16', '변경', '사후 결재 반려', '처리로 돌아가 기록을 보완합니다.'),
    _fixed('CHG-18', '변경', '구성 정보 반영', '성공한 변경만 끝날 때 한 번 반영합니다.'),
    _fixed('REL-03', '릴리스', '시험 결과', '불합격한 배포본은 승인으로 가지 못합니다.', _stage('RELEASE', 'test_stage', 'ON')),
    _fixed('REL-05', '릴리스', '배포 승인 반려', '앞 단계로 돌아가 다시 상신합니다.'),
    _fixed('REL-08', '릴리스', '배포 결과와 변경 결과', '두 결과가 어긋나지 않게 합니다.'),
    _fixed('WO-05', '작업지시', '작업 시작 조건', '승인 전에는 작업을 시작하지 못합니다.'),
    _fixed('WO-07', '작업지시', '작업 취소', '취소된 변경에는 작업이 남지 않습니다.'),
    _fixed('WO-09', '작업지시', '작업 실패', '실패한 작업 뒤의 작업은 저절로 열리지 않습니다.'),
    _fixed('CI-03', '구성', '운영 구분', '장애 영향 계산에 씁니다.'),
    _fixed('CI-07', '구성', '자산 연결', '구성항목과 자산을 자산번호로 잇습니다.'),
    _fixed('AST-02', '자산', '재고 등록', '입고 확인을 거쳐야 재고가 됩니다.'),
    _fixed('AST-04', '자산', '수리', '수리가 끝나면 원래 단계로 돌아갑니다.', _stage('ASSET', 'repair', 'ON')),
    _fixed('AST-05', '자산', '반납', '상태를 확인한 뒤 재고로 돌아갑니다.', _stage('ASSET', 'return_check', 'ON')),
    _fixed('AST-06', '자산', '폐기 조건', '되돌릴 수 없는 처리입니다.'),
    _fixed('KB-02', '지식', '공개 범위', '조회 권한과 이어집니다.'),
    _fixed('KB-05', '지식', '검토 반려', '작성으로 돌아가 고칩니다.'),
    _fixed('KB-06', '지식', '공개 뒤 수정', '검토하는 동안 이전 판을 보여 줍니다.', _stage('KNOWLEDGE', 'kb_revision', 'COPY')),
    _fixed('KB-08', '지식', '폐기', '지우지 않고 이력으로 보관합니다.'),
    _fixed('SLM-02', '서비스수준', '적용한 계약의 잠금', '새 버전으로만 바꿉니다.', _stage('SLA_CONTRACT', 'apply_approval', 'ON')),
    _fixed('SLM-04', '서비스수준', '실적 승인', '입력한 사람은 승인하지 못합니다.'),
    _fixed('SLM-05', '서비스수준', '실적 승인 반려', '실적 수집으로 돌아갑니다.'),
    _fixed('SLM-07', '서비스수준', '평가 확정 반려', '평가 작성으로 돌아가고 승인된 실적은 유지합니다.'),
    _fixed('SLM-08', '서비스수준', '확정한 평가의 정정', '정정 차수로만 고칩니다.'),
    _fixed('U-06', '화면', '단계 막대', '상태 모델을 그대로 보여 줍니다.'),
    _fixed('U-07', '화면', '버튼 노출', '권한과 조건에 맞는 버튼만 보입니다.'),
    _fixed('U-10', '화면', '나의 할 일', '담당과 결재를 한곳에 모읍니다.'),
    _fixed('U-11', '화면', '승인 화면', '사유 없는 반려를 막습니다.'),
    _fixed('U-12', '화면', '작은 화면', '화면 구조입니다.'),
]
