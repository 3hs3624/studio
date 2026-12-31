"""Rules of the knowledge process (ADR-070), switched by settings of the workflow stages 작성, 검토 and 공개.

- 검토: with `kb_review` = ASK an article for everyone is always reviewed and the writer chooses for the others; ALWAYS
  reviews every article. A reviewer is a 지식 검토자 (without one a service or change manager, duties.py) who neither wrote nor last edited the article.
- 개정: with `kb_revision` = COPY the published version stays readable while a copy is edited and reviewed. On approval the
  article takes the new contents under the same number, and the copy keeps the earlier version.
- 유효 기간: with `valid_months` = n the reviewers are told when an article was not confirmed for n months.
- 평가: with `kb_rating` = ON readers say whether an article helped, and openings are counted.
"""
import calendar
import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from . import services as s
from .models import Group, KnowledgeArticle, KnowledgeAudience, KnowledgeRating, Membership, ObjectExtension, Organization

REVIEW = {'OFF': '사용 안 함 · 관리자가 바로 공개', 'ASK': '공개 범위가 전체이면 필수, 나머지는 작성자가 선택', 'ALWAYS': '모두 필수'}
REVISION = {'DRAFT': '공개를 내리고 작성 단계로 돌림', 'COPY': '이전 판을 계속 보여 주고 개정본을 따로 작성'}
SYMPTOM = {'OPTIONAL': '선택', 'REQUIRED': '작성을 마칠 때 필수'}
AUDIENCES = {'INTERNAL': '담당자용', 'GROUP': '지정 그룹', 'PUBLIC': '전체'}
MAX_GROUPS = 10
CONTENT = ('kind', 'title', 'symptom', 'cause', 'resolution', 'keywords', 'category', 'audience')
VERSION = (*CONTENT, 'edited_by_id', 'published_by_id', 'published_at', 'revision', 'confirmed_at')


def setting(organization, name):
    from .stage_actions import profile
    return profile(organization, 'KNOWLEDGE')[name]


def must_review(a):
    mode = setting(a.organization, 'kb_review')
    return mode == 'ALWAYS' or mode == 'ASK' and a.audience == 'PUBLIC'


def reviews(p, a):
    """May `p` decide on the review of this article (본인 승인 금지), also as the delegate of a reviewer (ADR-120)?"""
    from .delegations import by_role
    return bool(by_role(p, 'KNOWLEDGE', a, lambda x: reviewer(x, a)))


def reviewer(p, a):
    from .knowledge import publisher
    return publisher(p) and p.id not in (a.created_by_id, a.edited_by_id)


def waiting(p):
    """Articles this person may review now."""
    from .approval_lines import mine
    from .knowledge import publisher, query
    rows = query(p).filter(status='REVIEW')
    from .delegations import standing_for
    if standing_for(p, 'KNOWLEDGE'): return mine(p, 'KNOWLEDGE', rows, rows.filter(id__in=[a.id for a in rows if reviews(p, a)]))
    return mine(p, 'KNOWLEDGE', rows, rows.exclude(created_by=p).exclude(edited_by=p) if publisher(p) else rows.none())


def readable(p, qs, writer, publisher):
    """The articles a person may read: everyone's when published, internal ones for workers, those of a group for its members."""
    if publisher: return qs
    member = Q(audience='GROUP', id__in=KnowledgeAudience.objects.filter(group__membership__person=p).values('article_id'))
    if writer: return qs.filter(~Q(audience='GROUP') | member | Q(created_by=p) | Q(edited_by=p))
    return qs.filter(status='PUBLISHED').filter(Q(audience='PUBLIC') | member)


def actions(p, a, writer, publisher):
    mode = setting(a.organization, 'kb_review')
    mine = p.id in (a.created_by_id, a.edited_by_id)
    direct = publisher if mode == 'OFF' else writer and not must_review(a)
    pending = a.status == 'PUBLISHED' and a.revisions.filter(status__in=['DRAFT', 'REVIEW']).exists()
    return [x for x, ok in {
        'SUBMIT': a.status == 'DRAFT' and writer and mode != 'OFF', 'PUBLISH': a.status == 'DRAFT' and direct,
        'APPROVE': a.status == 'REVIEW' and reviews(p, a), 'REJECT': a.status == 'REVIEW' and reviews(p, a),
        'REVISE': writer and (a.status == 'PUBLISHED' and not pending or a.status == 'RETIRED' and bool(a.published_at) and not a.revises_id),
        'CONFIRM': a.status == 'PUBLISHED' and publisher and (valid_until(a) is not None or unchecked(a) and not mine),
        'RETIRE': a.status == 'PUBLISHED' and publisher and not pending or a.status == 'DRAFT' and (publisher or mine),
    }.items() if ok]


# ---------------------------------------------------------------- audience

def set_groups(p, a, raw):
    """The groups of an article with the audience GROUP (1 to 10); the other audiences have none, whatever was chosen."""
    if a.audience != 'GROUP':
        a.audiences.all().delete()
        return
    if raw is None and a.audiences.exists(): return
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_GROUPS: s.fail('INVALID_FIELD', f'공개할 작업그룹을 1~{MAX_GROUPS}개 고르십시오.')
    ids = {s.identifier(x) for x in raw}
    groups = list(Group.objects.filter(organization=p.organization, id__in=ids, active=True))
    if len(groups) != len(raw): s.fail('INVALID_GROUP', '활성 작업그룹을 중복 없이 고르십시오.')
    a.audiences.exclude(group__in=groups).delete()
    for g in groups: KnowledgeAudience.objects.get_or_create(organization=p.organization, article=a, group=g)


# ---------------------------------------------------------------- revisions

def new_revision(p, a):
    """A draft copy of a published article; the published version stays as it is."""
    n = a.revision + 1
    copy = KnowledgeArticle(organization_id=a.organization_id, number=f'{a.number}-R{n}', created_by=p, edited_by=p, revises=a, revision=n, status='DRAFT',
                            **{k: getattr(a, k) for k in CONTENT})
    copy.save()
    for x in a.audiences.all(): KnowledgeAudience.objects.create(organization_id=a.organization_id, article=copy, group_id=x.group_id)
    row = ObjectExtension.objects.filter(organization_id=a.organization_id, object_key='KNOWLEDGE', object_id=a.id).first()
    if row: ObjectExtension.objects.create(organization_id=a.organization_id, object_key='KNOWLEDGE', object_id=copy.id, values=row.values, updated_by=p)
    return copy


def take_over(p, copy):
    """The article takes the contents of its approved revision; the copy keeps the version that was published before."""
    a = KnowledgeArticle.objects.select_for_update().get(id=copy.revises_id)
    for name in VERSION:
        mine, other = getattr(a, name), getattr(copy, name)
        setattr(a, name, other); setattr(copy, name, mine)
    old, new = ([x.group_id for x in row.audiences.all()] for row in (a, copy))
    for row, groups in ((a, new), (copy, old)):
        row.audiences.all().delete()
        KnowledgeAudience.objects.bulk_create([KnowledgeAudience(organization_id=a.organization_id, article=row, group_id=g) for g in groups])
    values = {x.object_id: x for x in ObjectExtension.objects.select_for_update().filter(organization_id=a.organization_id, object_key='KNOWLEDGE', object_id__in=[a.id, copy.id])}
    kept = [values[x].values if x in values else {} for x in (a.id, copy.id)]
    for row, given in ((a, kept[1]), (copy, kept[0])):
        found = values.get(row.id)
        if found: found.values = given; found.row_version += 1; found.save()
        elif given: ObjectExtension.objects.create(organization_id=a.organization_id, object_key='KNOWLEDGE', object_id=row.id, values=given, updated_by=p)
    copy.number, a.expiry_notified_at = f'{a.number}-R{copy.revision}', None
    return a


def discard(copy):
    """A revision given up before it was published frees its number for the next one."""
    if copy.revises_id: copy.number = f'{copy.revises.number}-X{uuid.uuid4().hex[:6].upper()}'


def earlier(a):
    """Versions of an article that were published before, newest first."""
    return a.revisions.filter(status='RETIRED', published_at__isnull=False).order_by('-revision')


def current_only(qs):
    """Lists leave out the earlier versions; they open from their article."""
    return qs.exclude(revises__isnull=False, status='RETIRED')


# ---------------------------------------------------------------- validity

def months_after(moment, months):
    y, m = divmod(moment.month - 1 + months, 12)
    y, m = moment.year + y, m + 1
    return moment.replace(year=y, month=m, day=min(moment.day, calendar.monthrange(y, m)[1]))


def valid_until(a):
    months = setting(a.organization, 'valid_months')
    return months_after(a.confirmed_at or a.published_at, months) if months and a.status == 'PUBLISHED' else None


def expiry_notices(now=None, limit=200):
    """Scheduled job: once per period, the reviewers are asked whether an article still holds."""
    from .duties import people
    from .process_marks import tell
    now, sent = now or timezone.now(), 0
    for org in Organization.objects.filter(active=True):
        months = setting(org, 'valid_months')
        if not months: continue
        rows = KnowledgeArticle.objects.filter(organization=org, status='PUBLISHED', expiry_notified_at__isnull=True, published_at__lte=now - timedelta(days=28 * months))
        for ident in list(rows.order_by('published_at').values_list('id', flat=True)[:limit]):
            with transaction.atomic():
                a = KnowledgeArticle.objects.select_for_update().get(id=ident)
                if a.status != 'PUBLISHED' or a.expiry_notified_at or valid_until(a) > now: continue
                tell('KNOWLEDGE', a, people(org, 'KNOWLEDGE'), '지식 유효 확인', f'{months}개월 동안 확인하지 않은 지식입니다. 내용이 맞으면 [유효 확인]을, 바뀌었으면 [개정]이나 [폐기]를 누르십시오.')
                KnowledgeArticle.objects.filter(id=a.id).update(expiry_notified_at=now)
                sent += 1
    return sent


# ---------------------------------------------------------------- known errors made from a problem (KB-10, ADR-074)

def unchecked(a):
    """A known error that went out without a review and that no reviewer has looked at yet."""
    from .policies import value
    return (a.status == 'PUBLISHED' and a.source_key == 'PROBLEM' and a.kind == 'KEDB' and a.confirmed_at is None and a.published_by_id == a.created_by_id and a.revision == 1
            and value(a, 'knowledge.known_error', 'days') > 0)


def _reviewers(organization, a):
    from .duties import people
    return [x for x in people(organization, 'KNOWLEDGE') if x.id not in (a.created_by_id, a.edited_by_id)]


def ask_known_error_check(p, a, given):
    from .process_marks import tell
    if a.status == 'REVIEW': tell('KNOWLEDGE', a, _reviewers(a.organization, a), '지식 검토 요청', f'{p.display_name}님이 문제에서 만든 알려진 오류입니다.', skip=p.id)
    elif given['days']: tell('KNOWLEDGE', a, _reviewers(a.organization, a), '알려진 오류 확인', f"문제에서 만든 알려진 오류를 담당자용으로 공개했습니다. {given['days']}영업일 안에 내용을 확인하고 [유효 확인]을 누르십시오.", skip=p.id)


def known_error_checks(now=None):
    """Scheduled job: a known error that nobody checked in time is shown to the reviewers again, once."""
    from .incident_rules import _business_days
    from .policies import value
    from .record_deadlines import _each, _once
    now = now or timezone.now()

    def late(a):
        if not unchecked(a) or _business_days(a.published_at, value(a, 'knowledge.known_error', 'days'), a) > now: return 0
        return _once('KNOWLEDGE', a, _reviewers(a.organization, a), '알려진 오류 확인 기한 지남', '공개한 뒤 기한까지 확인하지 않은 알려진 오류입니다. 내용을 확인하고 [유효 확인]을 누르십시오.', 'checked', a.published_at.isoformat())
    return _each(KnowledgeArticle.objects.filter(status='PUBLISHED', source_key='PROBLEM', kind='KEDB', confirmed_at__isnull=True, revision=1).select_related('organization'), late)


# ---------------------------------------------------------------- rating and views

def can_rate(p, a): return a.status == 'PUBLISHED' and setting(a.organization, 'kb_rating') == 'ON' and p.id not in (a.created_by_id, a.edited_by_id)


def rate(p, data, request_id, target):
    """One answer per reader and article; a second one replaces the first."""
    from .knowledge import data as article_data, get
    s.check_fields(data, ['helpful'], ['helpful'])
    a = get(p, target, True)
    if not can_rate(p, a): s.fail('RATING_NOT_ALLOWED', '공개된 다른 사람의 지식만 평가할 수 있습니다(평가를 사용하는 조직).', 409)
    helpful = {'Y': True, 'N': False}.get(data['helpful'], data['helpful']) if isinstance(data['helpful'], (str, bool)) else None
    if type(helpful) is not bool: s.fail('INVALID_FIELD', '도움이 되었는지 고르십시오.')
    KnowledgeRating.objects.update_or_create(article=a, person=p, defaults=dict(organization=p.organization, helpful=helpful))
    s.record(p, a, 'KNOWLEDGE_RATED', request_id, after={'helpful': helpful})
    return article_data(p, a, True), 200


def opened(p, a):
    """The article was opened by a reader."""
    if can_rate(p, a): KnowledgeArticle.objects.filter(id=a.id).update(views=F('views') + 1)


def score(p, a):
    rows = list(a.ratings.values_list('person_id', 'helpful'))
    return dict(views=a.views, helpful=sum(x for _, x in rows), unhelpful=sum(not x for _, x in rows), mine=dict(rows).get(p.id))
