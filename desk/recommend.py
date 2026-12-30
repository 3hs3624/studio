"""Recommendations on incidents and service requests (AI-01, ADR-051).

A worker who opens an incident or a service request sees three kinds of suggestion:

- SIMILAR: earlier records of the same kind that share words in the title or description, or the same CI or asset.
- KNOWLEDGE: published knowledge articles that share words with the record, or that were registered from one of
  the similar records.
- ASSIGNEE: eligible members of the record's work group, ranked by how many similar records they handled and by
  how much open work they hold now.

The policy `assist.recommend` (ADR-073) shows them, hides them or switches them off. It also suggests the 분류, the work
group and a draft of the answer from the same similar records, and lists similar records while somebody registers one.

Every suggestion carries a score (0-100) and the reasons behind it, in words. Nothing is decided automatically:
the worker adopts or dismisses a suggestion, and that choice is stored (RecommendationFeedback) with the score and
reasons shown at the time. Adopting an assignee runs the ordinary assignment command, with its own checks.

The engine is built in and deterministic (word overlap, shared resources, workload). It reads only what the
worker may read: candidate records come from the worker's own queries, and a record whose title or description is
hidden from the worker (field restriction) is never used. No data leaves the system. An external AI ranker is not
shipped; PROVIDERS is the place to add one as an opt-in extension (see docs/recommendations.md).
"""
import re
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from . import services as s
from .models import KnowledgeArticle, Membership, RecommendationFeedback, Ticket, TicketResource

KIND_LABELS = {'SIMILAR': '유사 건', 'KNOWLEDGE': '지식', 'ASSIGNEE': '담당자', 'CATEGORY': '분류', 'GROUP': '처리그룹', 'DRAFT': '답변 초안'}
ENGINE = 'studio-rules-1'  # what made the suggestion, stored with every choice; another provider names itself
OUTCOME_LABELS = {'ADOPTED': '채택', 'DISMISSED': '부적합'}
KEYS = ('INCIDENT', 'SERVICE_REQUEST')
DONE = {'INCIDENT': ('RESOLVED', 'CLOSED'), 'SERVICE_REQUEST': ('FULFILLED', 'CLOSED')}
OPEN = {'INCIDENT': ('ASSIGNED', 'IN_PROGRESS', 'PENDING'), 'SERVICE_REQUEST': ('APPROVED', 'IN_PROGRESS', 'PENDING')}
WINDOW_DAYS = 365
CANDIDATES = 200
LIMIT = 5
MIN_SCORE = 25
WORD = re.compile(r'[0-9A-Za-z가-힣]{2,}')
# words that say nothing about the problem itself
STOP = {'문의', '요청', '확인', '관련', '부탁', '드립니다', '합니다', '있습니다', '없습니다', '안됨', '안됩니다', '오류가', '문제가', '발생',
        'the', 'and', 'for', 'with', 'not', 'please', 'error', 'issue'}


def visible(organization):
    """Shown on the screens: the policy, or the environment variable of older installations."""
    from django.conf import settings
    from .policies import value
    use = value(organization, 'assist.recommend', 'use')
    return use == 'ON' or use == 'HIDDEN' and settings.RECOMMENDATIONS_VISIBLE


def check_used(organization):
    from .policies import value
    if value(organization, 'assist.recommend', 'use') == 'OFF': s.fail('POLICY_OFF', '추천을 사용하지 않는 설정입니다.', 409)


def tokens(text):
    return {w.casefold() for w in WORD.findall(text or '') if w.casefold() not in STOP}


def _jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def key_of(t):
    return t.type if t.type in KEYS else None


def load(p, ident, lock=False):
    """The incident or service request, through the same checks as its own screen."""
    t = Ticket.objects.filter(organization=p.organization, id=s.identifier(ident)).only('type').first()
    if not t or t.type not in KEYS: s.fail('NOT_FOUND', '대상을 찾을 수 없습니다.', 404)
    from .itsm_flow import _load
    return t.type, _load(p, t.type, ident, lock)


def can_view(p, key, t):
    """Recommendations are for the people who work the record, not for its requester."""
    if key == 'INCIDENT': return s.staff(p, t)
    from .catalog import request_staff
    return request_staff(p, t)


def _hidden(p, key, obj):
    from .objects import hidden_keys
    return hidden_keys(p, key, obj)


def _visible(p, key):
    if key == 'INCIDENT': return s.ticket_query(p, True)
    from .catalog import request_query
    return request_query(p)


def _resources(ids):
    out = {}
    for r in TicketResource.objects.filter(ticket_id__in=ids).select_related('asset', 'ci'):
        target = ('ci', r.ci_id, r.ci.name) if r.ci_id else ('asset', r.asset_id, getattr(r.asset, 'name', '') or str(r.asset_id))
        out.setdefault(r.ticket_id, set()).add(target)
    return out


def _dismissed(t, kind):
    if t._state.adding: return set()  # still being written
    return set(RecommendationFeedback.objects.filter(ticket=t, kind=kind, outcome='DISMISSED').values_list('target_id', flat=True))


def _scored(p, key, t, limit):
    """Similar records with their score and reasons, best first (dismissed ones included; callers filter)."""
    title, body = tokens(t.title), tokens(t.description)
    mine = {(k, i) for k, i, _ in _resources([t.id]).get(t.id, set())}
    if not title and not body and not mine: return []
    since = timezone.now() - timedelta(days=WINDOW_DAYS)
    cond = Q()
    for w in sorted(title, key=len, reverse=True)[:6]: cond |= Q(title__icontains=w)
    for w in sorted(body - title, key=len, reverse=True)[:4]: cond |= Q(description__icontains=w)
    if mine:
        cond |= Q(resources__ci_id__in=[i for k, i in mine if k == 'ci']) | Q(resources__asset_id__in=[i for k, i in mine if k == 'asset'])
    qs = _visible(p, key).exclude(id=t.id).filter(created_at__gte=since).filter(cond).distinct().order_by('-created_at')
    rows = list(qs[:CANDIDATES])
    shared = _resources([c.id for c in rows])
    out = []
    for c in rows:
        hidden = _hidden(p, key, c)
        if 'title' in hidden or 'description' in hidden: continue  # never rank on text the worker may not read
        ct, cb = tokens(c.title), tokens(c.description)
        common_title = sorted(title & ct)
        common_body = (body | title) & (cb | ct) - set(common_title)
        same = [name for k, i, name in shared.get(c.id, set()) if (k, i) in mine]
        score = 60 * _jaccard(title, ct) + 20 * _jaccard(body, cb) + (20 if same else 0)
        if c.status in DONE[key]: score += 5
        score = min(100, round(score))
        if score < MIN_SCORE: continue
        reasons = []
        if common_title: reasons.append('제목 단어 일치: ' + ', '.join(common_title[:5]))
        if common_body: reasons.append(f'본문 단어 {len(common_body)}개 일치')
        if same: reasons.append('같은 구성항목·자산: ' + ', '.join(sorted(same)[:3]))
        if c.status in DONE[key]: reasons.append('처리 완료 건')
        out.append((score, c, reasons, hidden))
    out.sort(key=lambda x: (-x[0], -x[1].created_at.timestamp()))
    return out[:limit]


def _url(key, t):
    from .itsm_flow import url
    return url(key, t.id)


def similar(p, key, t, scored=None):
    off = _dismissed(t, 'SIMILAR')
    items = []
    for score, c, reasons, hidden in (scored if scored is not None else _scored(p, key, t, 20)):
        if str(c.id) in off: continue
        extra = {}
        if key == 'INCIDENT' and 'resolution' not in hidden:
            res = getattr(getattr(c, 'incident', None), 'resolution', '') or ''
            if res: extra['resolution'] = res[:300]
        items.append(dict(kind='SIMILAR', id=str(c.id), label=f'{c.number} · {c.title}', url=_url(key, c), score=score, reasons=reasons,
                          status=c.status, assignee=s.person_data(c.assignee) if c.assignee_id else None, **extra))
        if len(items) >= LIMIT: break
    return items


def knowledge(p, key, t, scored):
    from . import knowledge as kb
    words = tokens(t.title) | tokens(t.description)
    sources = {c.id: c.number for _, c, _, _ in scored}
    qs = kb.query(p).filter(status='PUBLISHED')
    cond = Q(source_id__in=list(sources)) if sources else Q()
    for w in sorted(words, key=len, reverse=True)[:8]: cond |= Q(title__icontains=w) | Q(keywords__icontains=w) | Q(symptom__icontains=w)
    if not cond: return []
    off = _dismissed(t, 'KNOWLEDGE')
    items = []
    for a in qs.filter(cond).order_by('-updated_at')[:CANDIDATES]:
        if str(a.id) in off: continue
        hidden = _hidden(p, 'KNOWLEDGE', a)
        if 'title' in hidden: continue
        text = tokens(a.title) | tokens(a.keywords) | (set() if 'symptom' in hidden else tokens(a.symptom))
        common = sorted(words & text)
        score = 70 * (len(common) / len(words) if words else 0)
        reasons = ['단어 일치: ' + ', '.join(common[:5])] if common else []
        if a.source_id in sources:
            score += 30
            reasons.append(f'유사 건 {sources[a.source_id]}에서 등록')
        if a.kind == 'KEDB':
            score += 5
            reasons.append('알려진 오류')
        score = min(100, round(score))
        if score < MIN_SCORE: continue
        items.append(dict(kind='KNOWLEDGE', id=str(a.id), label=f'{a.number} · {a.title}', url=f'/knowledge/{a.id}', score=score, reasons=reasons))
    items.sort(key=lambda x: -x['score'])
    return items[:LIMIT]


def assignees(p, key, t, scored):
    from .itsm_flow import can_assign, can_take
    anyone = can_assign(p, key, t)
    if not (anyone or can_take(p, key, t)): return []
    from .admin_access import regular
    members = Membership.objects.filter(group_id=t.group_id, person__active=True, person__user__is_active=True)
    members = [m.person for m in members.filter(Q(id__in=regular(members).values('id')) | Q(person=p))
               .select_related('person__profile', 'person__user') if 'AGENT' in s.roles(m.person) and (anyone or m.person_id == p.id)]  # a queue member may only take it
    from . import tenancy
    members = tenancy.handlers(members, t)
    if not members: return []
    handled = {}
    for _, c, _, _ in scored:
        if c.assignee_id and c.status in DONE[key]: handled.setdefault(c.assignee_id, []).append(c.number)
    load_ = dict(Ticket.objects.filter(organization=p.organization, type=key, status__in=OPEN[key], assignee_id__in=[m.id for m in members])
                 .values('assignee_id').annotate(n=Count('id')).values_list('assignee_id', 'n'))
    off = _dismissed(t, 'ASSIGNEE')
    items = []
    for m in members:
        if m.id == t.assignee_id or str(m.id) in off: continue
        done, open_ = handled.get(m.id, []), load_.get(m.id, 0)
        score = min(60, 20 * len(done)) + max(0, 30 - 6 * open_) + 10
        reasons = [f'유사 건 {len(done)}건 처리: ' + ', '.join(done[:3])] if done else []
        reasons.append(f'현재 진행 {open_}건')
        reasons.append(f'작업그룹 {t.group.name} 구성원')
        items.append(dict(kind='ASSIGNEE', id=str(m.id), label=m.display_name, score=min(100, score), reasons=reasons, person=s.person_data(m)))
    items.sort(key=lambda x: (-x['score'], x['label']))
    return items[:3]


def _most(rows):
    """(value, how many of all) of the most frequent value; a tie or a single vote of several says nothing."""
    from collections import Counter
    ranked = Counter(rows).most_common(2)
    if not ranked or len(ranked) > 1 and ranked[0][1] == ranked[1][1]: return None, 0
    return ranked[0]


def categories(p, key, t, scored):
    """The category most of the similar incidents have. Another one than now, and never 보안 사고: that is for a person to say."""
    if key != 'INCIDENT' or t.status not in OPEN[key] + ('NEW',): return []
    from .objects import attributes, extension
    from .secret_incidents import CATEGORY as SECRET
    found = next((a for a in attributes(p.organization, key) if a.key == 'category'), None)
    if not found: return []
    given = lambda ident: (getattr(extension(p.organization, key, ident), 'values', None) or {}).get('category')
    values = [v for v in (given(c.id) for _, c, _, hidden in scored if 'category' not in hidden) if v and v != SECRET]
    value, times = _most(values)
    if not value or value == given(t.id) or value in _dismissed(t, 'CATEGORY'): return []
    from .objects import attribute_field, domain_options
    label = next((o['label'] for o in domain_options(attribute_field(found), p.organization, p) or [] if str(o.get('code', o.get('value'))) == value), value)
    return [dict(kind='CATEGORY', id=value, label=label, score=round(100 * times / len(values)), reasons=[f'유사 건 {len(values)}건 가운데 {times}건의 분류'])]


def groups(p, key, t, scored):
    from .itsm_flow import can_assign, can_dispatch
    if not (can_assign(p, key, t) or can_dispatch(p, key, t)): return []
    rows = [c for _, c, _, _ in scored if c.status in DONE[key] and c.group.active]
    value, times = _most([c.group_id for c in rows])
    if not value or value == t.group_id or str(value) in _dismissed(t, 'GROUP'): return []
    return [dict(kind='GROUP', id=str(value), label=next(c.group.name for c in rows if c.group_id == value), score=round(100 * times / len(rows)), reasons=[f'처리 완료한 유사 건 {len(rows)}건 가운데 {times}건을 처리'])]


def drafts(p, key, t, found, articles):
    """An answer to start from: what solved the most similar incident, or the solution of the best article."""
    if t.status not in OPEN[key]: return []
    off, out = _dismissed(t, 'DRAFT'), []
    source = next((i for i in found if i.get('resolution')), None)
    if source: out.append(dict(kind='DRAFT', id=source['id'], label=source['resolution'], url=source['url'], score=source['score'], reasons=[f"{source['label'].split(' · ')[0]}의 조치 내용"]))
    for i in articles[:1]:
        row = KnowledgeArticle.objects.filter(organization=p.organization, id=i['id']).first()
        text = row.resolution[:300] if row and 'resolution' not in _hidden(p, 'KNOWLEDGE', row) else ''
        if text: out.append(dict(kind='DRAFT', id=i['id'], label=text, url=i['url'], score=i['score'], reasons=[f"지식 {row.number}의 해결 방법"]))
    return [x for x in out if x['id'] not in off][:1]


def _problem_hints(p, text, words):
    """The same for a problem: earlier problems the person may open and published knowledge."""
    from .change_control import problem_query, staff
    from .models import Problem
    from .templatetags.desk_tags import state_label
    if not staff(p): s.fail('FORBIDDEN', '문제를 등록하는 사람이 씁니다.', 403)
    cond, rows = Q(), []
    for w in sorted(words, key=len, reverse=True)[:6]: cond |= Q(title__icontains=w)
    for c in problem_query(p).filter(cond, created_at__gte=timezone.now() - timedelta(days=WINDOW_DAYS)).order_by('-created_at')[:CANDIDATES]:
        if 'title' in _hidden(p, 'PROBLEM', c): continue
        score = round(100 * len(words & tokens(c.title)) / len(words))
        if score >= 50: rows.append((score, c))
    rows.sort(key=lambda x: (-x[0], -x[1].created_at.timestamp()))
    from .knowledge import suggest
    found = suggest(p, 'PROBLEM', Problem(organization=p.organization, title=text[:300], description=''), LIMIT)
    return dict(similar=[dict(label=f'{c.number} · {c.title}', status=state_label(c.status), url=f'/work/problems/{c.id}') for _, c in rows[:LIMIT]],
                knowledge=[dict(label=f"{a['number']} · {a['title']}", url=a['url']) for a in found])


def at_registration(p, key, text):
    """What the person who registers sees while writing: earlier records of their own and published knowledge (U-04)."""
    if key not in KEYS + ('PROBLEM',): s.fail('INVALID_OBJECT', '장애, 서비스 요청, 문제의 등록 화면에서 씁니다.')
    words = tokens(text)
    if len(text) > 2000 or not words: return dict(similar=[], knowledge=[])
    if key == 'PROBLEM': return _problem_hints(p, text, words)
    draft = Ticket(organization=p.organization, type=key, title=text[:300], description='')
    since, cond = timezone.now() - timedelta(days=WINDOW_DAYS), Q()
    for w in sorted(words, key=len, reverse=True)[:6]: cond |= Q(title__icontains=w)
    rows = []
    seen = Q(id__in=_visible(p, key).values('id')) | Q(id__in=s.ticket_query(p).values('id')) if key == 'INCIDENT' else Q(id__in=_visible(p, key).values('id'))  # also their own
    for c in Ticket.objects.filter(seen, created_at__gte=since).filter(cond).distinct().order_by('-created_at')[:CANDIDATES]:
        if 'title' in _hidden(p, key, c): continue
        common = words & tokens(c.title)
        score = round(100 * len(common) / len(words))
        if common and score >= 50: rows.append((score, c))
    rows.sort(key=lambda x: (-x[0], -x[1].created_at.timestamp()))
    from .templatetags.desk_tags import state_label
    link = lambda c: f'/portal/incidents/{c.id}' if key == 'INCIDENT' and c.requested_by_id == p.id else _url(key, c)
    return dict(similar=[dict(label=f'{c.number} · {c.title}', status=state_label(c.status), url=link(c)) for _, c in rows[:LIMIT]],
                knowledge=[dict(label=i['label'], url=i['url']) for i in knowledge(p, key, draft, [])])


# Opt-in re-rankers (e.g. an external AI service) can be listed here. Each is called with (person, key, ticket,
# result) and returns the result; none is shipped, so recommendations never leave the system by default.
PROVIDERS = []


def recommend(p, key, t):
    if not can_view(p, key, t): s.fail('FORBIDDEN', '추천은 처리 담당자만 볼 수 있습니다.', 403)
    check_used(p.organization)
    scored = _scored(p, key, t, 20)
    result = dict(object=key, id=str(t.id), engine=ENGINE, similar=similar(p, key, t, scored), knowledge=knowledge(p, key, t, scored),
                  assignees=assignees(p, key, t, scored), categories=categories(p, key, t, scored), groups=groups(p, key, t, scored))
    result['drafts'] = drafts(p, key, t, result['similar'], result['knowledge'])
    for provider in PROVIDERS: result = provider(p, key, t, result)
    return result


def items(result):
    return result['similar'] + result['knowledge'] + result['assignees'] + result['categories'] + result['groups'] + result['drafts']


def feedback_data(f):
    return dict(id=str(f.id), kind=f.kind, target_id=f.target_id, target_label=f.target_label, outcome=f.outcome, score=f.score,
                reasons=f.reasons, note=f.note, actor=s.person_data(f.actor), created_at=f.created_at.isoformat())


def history(t):
    return list(RecommendationFeedback.objects.filter(ticket=t).select_related('actor__profile').order_by('-created_at')[:50])


def stats(p, days=90):
    """Adoption by kind over the last `days` days, for service managers."""
    if not s.manager(p): s.fail('FORBIDDEN', '추천 채택 현황은 서비스 관리자만 볼 수 있습니다.', 403)
    since = timezone.now() - timedelta(days=days)
    rows = RecommendationFeedback.objects.filter(organization=p.organization, created_at__gte=since).values('kind', 'outcome').annotate(n=Count('id'))
    out = {k: dict(kind=k, label=KIND_LABELS[k], adopted=0, dismissed=0) for k in KIND_LABELS}
    for r in rows: out[r['kind']]['adopted' if r['outcome'] == 'ADOPTED' else 'dismissed'] += r['n']
    for v in out.values():
        total = v['adopted'] + v['dismissed']
        v['adoption_rate'] = round(100 * v['adopted'] / total, 1) if total else None
    return dict(days=days, kinds=list(out.values()))


# ---------------------------------------------------------------- command

def feedback(p, data, request_id, target):
    """Adopt or dismiss one current recommendation. Adopting an assignee assigns the record to that person."""
    s.check_fields(data, ['kind', 'target_id', 'outcome', 'note', 'expected_version'], ['kind', 'target_id', 'outcome'])
    if data['kind'] not in KIND_LABELS: s.fail('INVALID_FIELD', '추천 구분을 확인하십시오.')
    if data['outcome'] not in OUTCOME_LABELS: s.fail('INVALID_FIELD', '채택 또는 부적합을 고르십시오.')
    note = s.text(data, 'note', 500, required=data['outcome'] == 'DISMISSED')
    key, t = load(p, target, lock=True)
    current = {(i['kind'], i['id']): i for i in items(recommend(p, key, t))}
    item = current.get((data['kind'], str(data['target_id'])))
    if not item: s.fail('NOT_RECOMMENDED', '지금 추천 목록에 없는 항목입니다. 화면을 새로 고치십시오.', 409)
    assignment = None
    if data['kind'] == 'ASSIGNEE' and data['outcome'] == 'ADOPTED':
        from . import itsm_flow
        if 'expected_version' not in data: s.fail('INVALID_SCHEMA', '담당자 채택에는 expected_version이 필요합니다.', 400)
        reason = note or ('추천 담당자 채택 · ' + ' / '.join(item['reasons']))
        assignment, _ = itsm_flow.assign(p, key, {'group_id': str(t.group_id), 'assignee_id': item['id'], 'reason': reason[:2000],
                                                  'expected_version': data['expected_version']}, request_id, str(t.id))
    if data['kind'] == 'GROUP' and data['outcome'] == 'ADOPTED':
        from . import itsm_flow
        if 'expected_version' not in data: s.fail('INVALID_SCHEMA', '처리그룹 채택에는 expected_version이 필요합니다.', 400)
        assignment, _ = itsm_flow.assign(p, key, {'group_id': item['id'], 'reason': (note or '추천 처리그룹 채택 · ' + ' / '.join(item['reasons']))[:2000], 'expected_version': data['expected_version']}, request_id, str(t.id))
    if data['kind'] == 'CATEGORY' and data['outcome'] == 'ADOPTED':
        from .objects import store
        store(p, key, t, {'category': item['id']}, source='STAGE', request_id=request_id)
    row = RecommendationFeedback.objects.create(organization=p.organization, ticket=t, kind=item['kind'], target_id=item['id'],
                                                target_label=item['label'][:300], outcome=data['outcome'], score=item['score'],
                                                reasons=item['reasons'], note=note, actor=p)
    s.record(p, t, f'RECOMMENDATION_{data["outcome"]}', request_id, None,
             {'engine': ENGINE, 'kind': row.kind, 'target_id': row.target_id, 'score': row.score, 'reasons': row.reasons})
    out = feedback_data(row)
    if assignment: out['assignment'] = assignment
    return out, 200


OPS = {'rec_feedback': feedback}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)


def replay(p, op, data, result, target):
    key, t = load(p, target)
    if not can_view(p, key, t): s.fail('NOT_FOUND', '대상을 찾을 수 없습니다.', 404)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
