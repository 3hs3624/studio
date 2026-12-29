import uuid

def explained(request, response):
    """A refusal or a failure of a screen says what to do next and carries a number to ask about (ADR-095)."""
    if response.status_code < 400 or response.streaming or request.path.startswith('/api/') or not response.get('Content-Type', '').startswith('text/html') or '<' in (text := response.content.decode(errors='replace')): return response
    from django.template.loader import render_to_string
    titles = {403: '열 수 없는 화면입니다', 404: '찾을 수 없습니다'}
    response.content = render_to_string('desk/error-page.html', dict(message=text, title=titles.get(response.status_code, '화면을 열지 못했습니다'), number=request.request_id[:8].upper(),
                                                                    retry=response.status_code >= 500 and request.method == 'GET', path=request.get_full_path()))
    response['Content-Length'] = str(len(response.content))
    return response


class RequestIDMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.request_id = str(uuid.uuid4())
        from .request_context import CLIENT_IP, LAUNCH_PROMPT
        from .security_policy import client_ip
        token = CLIENT_IP.set(client_ip(request) or None)
        launch = LAUNCH_PROMPT.set(request)
        try:
            response = self.get_response(request)
        finally:
            CLIENT_IP.reset(token)
            LAUNCH_PROMPT.reset(launch)
        response['X-Request-ID'] = request.request_id
        response = explained(request, response)
        if request.path.startswith('/api/'):
            response['Cache-Control'] = 'no-store'
        if 'Content-Security-Policy' not in response:  # served document content sets a stricter policy itself (ADR-029)
            response['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        return response


class SessionBindingMiddleware:
    """Old, unbound or authorization-changed sessions require fresh authentication."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            from django.contrib.auth import logout
            from django.utils.crypto import constant_time_compare
            from django.shortcuts import redirect
            from .models import Person
            from .security import SESSION_KEY, binding, evidence
            person=Person.objects.filter(user=request.user).select_related('organization','user').first()
            expected=binding(person) if person else ''
            valid=person and person.active and person.user.is_active and person.organization.active
            from .account_switch import broken
            if not valid or not constant_time_compare(request.session.get(SESSION_KEY,''),expected) or broken(request):
                evidence('SESSION_REVOKED',person,request)
                logout(request)
                if request.path.startswith('/api/'):
                    from .api import error
                    return error(request,'SESSION_REVOKED','계정 또는 권한이 변경되었습니다. 다시 로그인하십시오.',403)
                return redirect('/login/')
        return self.get_response(request)


class SecurityPolicyMiddleware:
    def __init__(self,get_response):self.get_response=get_response
    def __call__(self,request):
        from django.utils import timezone
        from django.shortcuts import redirect
        from django.contrib.auth import logout
        from .models import Person, LoginSession
        from .security_policy import policy, state, password_due, expired, allowed_ip, management_actor
        from .security import evidence
        if request.user.is_authenticated:
            person=Person.objects.select_related('organization','user').filter(user=request.user).first()
            if person:
                now=timezone.now();config=policy(person.organization,'session')
                key=request.session.session_key
                session,_=LoginSession.objects.get_or_create(session_key=key,defaults=dict(organization=person.organization,person=person))
                newest=list(LoginSession.objects.filter(person=person,revoked=False).order_by('-started_at','-id').values_list('id',flat=True)[:config['max_sessions']])
                invalid=session.id not in newest or session.revoked or (now-session.last_seen_at).total_seconds()>config['idle_minutes']*60 or (now-session.started_at).total_seconds()>config['max_hours']*3600 or expired(person)
                if invalid:
                    evidence('SESSION_EXPIRED',person,request);session.revoked=True;session.save(update_fields=['revoked']);logout(request)
                    reads=request.method=='GET' and not request.path.startswith('/api/')
                    if reads:request.session['resume']=dict(user=person.user_id,path=request.get_full_path())
                    if request.path.startswith('/api/'):
                        from .api import error
                        return error(request,'SESSION_EXPIRED','세션이 만료되었습니다.',403)
                    from urllib.parse import urlencode
                    return redirect('/login/?'+urlencode({'next':request.get_full_path()}) if reads else '/login/')
                background=request.headers.get('X-Background')=='1'  # a page that refreshes itself is not someone at work
                if not background and (now-session.last_seen_at).total_seconds()>=60:  # idle limits are minutes: one write a minute, not per request (L1)
                    session.last_seen_at=now;session.save(update_fields=['last_seen_at'])
                if not allowed_ip(person,request):
                    from django.http import HttpResponse
                    return HttpResponse('허용되지 않은 관리 접속 경로입니다.',status=403)
                # A switched test session was let in by the login of the test administrator (ADR-100).
                allowed='account_switch' in request.session or request.path in ('/account/security','/logout/','/login/mfa/') or request.path.startswith('/static/')
                if not allowed:
                    credential=state(person)
                    required=(credential.mfa_secret or (management_actor(person) and policy(person.organization,'access')['admin_mfa_required'])) and request.session.get('mfa_verified_for')!=str(person.id)
                    # SSO sessions never use the local password, so its rotation policy does not apply to them.
                    code='MFA_REQUIRED' if required else 'PASSWORD_CHANGE_REQUIRED' if request.session.get('auth_method')!='SSO' and password_due(person) else None
                    if code:
                        if request.path.startswith('/api/'):
                            from .api import error
                            return error(request,code,'내 계정 보안에서 인증 설정을 완료하십시오.',403)
                        return redirect('/account/security')
                request.session_ends=dict(idle=config['idle_minutes']*60,hard=int(config['max_hours']*3600-(now-session.started_at).total_seconds()))
        response=self.get_response(request)
        if request.path.startswith(('/account/','/console/users','/console/security','/login/','/activate/')):
            response['Cache-Control']='no-store, private'
        return response


class MenuAccessMiddleware:
    def __init__(self,get_response):self.get_response=get_response
    def __call__(self,request):
        if request.user.is_authenticated:
            from .services import actor_for,BusinessError
            from .menu_access import path_allowed
            from .api import error
            from django.http import HttpResponse
            try:
                actor=actor_for(request.user)
                if not path_allowed(actor,request.path):
                    return error(request,'MENU_FORBIDDEN','이 메뉴에 대한 접근 권한이 없습니다.',403) if request.path.startswith('/api/') else HttpResponse('이 메뉴에 대한 접근 권한이 없습니다.',status=403)
            except BusinessError:pass
        return self.get_response(request)
