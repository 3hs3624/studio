"""민감 작업의 본인 확인 (C-47, ADR-094): asks once more who is at the keyboard before sensitive work is saved.

An operating policy (`common.identity_check`) switches it; the product default is off. When it is on, the policy says for
which tasks (TASKS), how long one check counts (every time, or 5, 10 or 30 minutes) and when it is left out: right after a
login through SSO or with a second factor, from a listed network, or for a listed task. One matching condition is enough and
is written to the access log. A change of this policy itself is never let through by a condition.

`before` is called by the command pipeline, `used` after the command has been carried out. The check itself is made by
account_views.reauth (password, second factor) or by a new login at the identity provider (sso_views).
"""
import ipaddress

from django.utils import timezone

from . import services as s

KEY = 'common.identity_check'
TASKS = {'ROLES': '권한과 역할 변경', 'POLICY': '정책 값 승인', 'GO_LIVE': '운영 시작 확정', 'DESTROY': '파기 확인', 'CORRECTION': '관리자 교정 승인', 'PACKAGE': '설정 이관 승인'}
SKIPS = {'LOGIN': '방금 로그인함', 'NETWORK': '허용한 네트워크', 'TASK': '지정한 작업'}
PERIODS = {'ALWAYS': '매번', '5': '5분 유지', '10': '10분 유지', '30': '30분 유지'}
OPERATIONS = {'pol_decide': 'POLICY', 'stc_decide': 'POLICY', 'ret_confirm': 'DESTROY', 'itsm_correction': 'CORRECTION', 'pkg_release_decide': 'PACKAGE', 'pkg_review': 'PACKAGE',
              'pkg_std_review': 'PACKAGE', 'launch_confirm': 'GO_LIVE', 'launch_reopen': 'GO_LIVE', 'env_choose': 'GO_LIVE', 'sso_provider': 'ROLES', 'cus_assign': 'ROLES'}
WAYS = {'PASSWORD': '비밀번호', 'OTP': '추가 인증', 'SSO': '통합 로그인', 'NONE': '없음'}
READS = ('manage_policy_preview',)
AT, ONCE = 'identity_checked_at', 'identity_once'  # session: when the last check succeeded, and that it has not been used yet
AT_ONCE = 300  # seconds between a check and the one command it is for
CONSOLE = 600  # seconds the operator at the command line of the server counts as checked


def networks(text): return [ipaddress.ip_network(part.strip(), strict=False) for part in text.replace('\n', ',').split(',') if part.strip()]


def problem(v):
    """Why the chosen values do not fit together."""
    try: listed = networks(v['networks'])
    except ValueError: return '허용한 네트워크: IP 주소나 대역(예: 10.0.0.0/24)을 쉼표로 이어 입력하십시오.'
    if any(n.prefixlen == 0 for n in listed): return '허용한 네트워크: 모든 주소를 허용하는 대역은 쓸 수 없습니다.'
    if v['use'] != 'ON': return None
    if not v['targets']: return '대상 작업을 하나 이상 고르십시오.'
    if 'NETWORK' in v['skip'] and not listed: return '허용한 네트워크 조건을 쓰려면 네트워크 주소를 입력하십시오.'
    if 'TASK' in v['skip'] and not v['skip_tasks']: return '지정한 작업 조건을 쓰려면 건너뛸 작업을 고르십시오.'
    if set(v['skip_tasks']) - set(v['targets']): return '건너뛸 작업은 대상 작업 가운데에서 고르십시오.'
    return None


def policy(organization):
    from .policies import common
    return common(organization, KEY)


def task_of(operation):
    if operation in READS: return None
    if operation.startswith(('manage_', 'admin_')): return 'ROLES'
    return OPERATIONS.get(operation)


def _changes_itself(p, operation, target):
    """The two steps that can bring another value of this policy into force."""
    if operation not in ('pol_submit', 'pol_decide'): return False
    from .models import PolicyValue
    return PolicyValue.objects.filter(organization=p.organization, id=s.identifier(target), key=KEY).exists()


def before(p, operation, target):
    """Refuses the command when a check is needed first. True: it goes through because of a check, which `used` then ends."""
    task = task_of(operation)
    if not task and operation != 'pol_submit': return False
    chosen = policy(p.organization)
    if chosen['use'] != 'ON': return False
    itself = _changes_itself(p, operation, target)
    if not itself and task not in chosen['targets']: return False
    if checked(p, chosen): return True
    condition = None if itself else _skipped(p, chosen, task)
    if not condition: s.fail('IDENTITY_CHECK_REQUIRED', '민감한 작업입니다. 본인 확인을 한 뒤 다시 하십시오.', 403)
    from .security import evidence
    evidence('IDENTITY_CHECK_SKIPPED', p, p._request_context, detail=f'{TASKS[task]} · {SKIPS[condition]}')
    return False


def fresh(session, chosen):
    age = timezone.now().timestamp() - session.get(AT, 0)
    if chosen['period'] == 'ALWAYS': return bool(session.get(ONCE)) and age <= AT_ONCE
    return age <= int(chosen['period']) * 60


def checked(p, chosen):
    request = getattr(p, '_request_context', None)
    if request is None: return timezone.now().timestamp() - getattr(p, '_recent_auth', 0) <= CONSOLE  # never true for a messenger or an integration
    return fresh(request.session, chosen)


def used(p):
    """`매번`: one check is good for one command."""
    request = getattr(p, '_request_context', None)
    if request is not None and request.session.get(ONCE): del request.session[ONCE]


def _skipped(p, chosen, task):
    request = getattr(p, '_request_context', None)
    if request is None: return None
    if 'LOGIN' in chosen['skip']:
        strong = request.session.get('auth_method') == 'SSO' or request.session.get('mfa_verified_for') == str(p.id)
        if strong and timezone.now().timestamp() - request.session.get('recent_auth_at', 0) <= int(chosen['login_minutes']) * 60: return 'LOGIN'
    if 'NETWORK' in chosen['skip'] and not getattr(p, '_proxy_unverified', False):
        from .security_policy import client_ip
        try: address = ipaddress.ip_address(client_ip(request))
        except ValueError: address = None
        if address and any(address in n for n in networks(chosen['networks'])): return 'NETWORK'
    return 'TASK' if 'TASK' in chosen['skip'] and task in chosen['skip_tasks'] else None


# ---------------------------------------------------------------- how a person is checked

def provider_of(person):
    from .models import ExternalIdentity
    from .sso import enabled
    if not enabled(): return None
    link = ExternalIdentity.objects.select_related('provider').filter(person=person, provider__active=True).order_by('-last_login_at').first()
    return link and link.provider


def way(request, person, credential):
    """As this person signs in: PASSWORD (with the second factor when there is one), OTP or SSO; NONE when nothing is left."""
    if request.session.get('auth_method') != 'SSO' and person.user.has_usable_password(): return 'PASSWORD'
    if credential.mfa_secret: return 'OTP'
    if provider_of(person): return 'SSO'
    return 'PASSWORD' if person.user.has_usable_password() else 'NONE'


def remember(request):
    request.session[AT], request.session[ONCE] = timezone.now().timestamp(), True
