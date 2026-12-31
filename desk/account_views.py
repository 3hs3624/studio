"""Self-service password/second factor; no password or recovery code in persistent UI state."""
import uuid
from urllib.parse import urlencode
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect
from django.utils import timezone
from .models import Person, Organization, LoginSession
from .security import SESSION_KEY, binding, evidence
from .security_policy import state, policy, change_password, password_due, management_actor
from . import identity_check, mfa, services as s


def refresh(request,person):
    person.refresh_from_db()
    request.session[SESSION_KEY]=binding(person)
    identity_check.remember(request)
    LoginSession.objects.filter(person=person).exclude(session_key=request.session.session_key).update(revoked=True)
    LoginSession.objects.get_or_create(session_key=request.session.session_key,defaults=dict(organization=person.organization,person=person))


def chat_links(person):
    from .models import ChatAccountLink
    return ChatAccountLink.objects.filter(person=person,active=True).select_related('connector').order_by('-created_at')


def confirmed(request,person):
    """It is the same person: a new session key, and sensitive work is open for the time the policy sets."""
    previous=LoginSession.objects.filter(session_key=request.session.session_key).first()
    if previous:previous.revoked=True;previous.save(update_fields=['revoked'])
    request.session.cycle_key()
    LoginSession.objects.create(organization=person.organization,person=person,session_key=request.session.session_key,started_at=previous.started_at if previous else timezone.now())
    identity_check.remember(request)


@login_required
def reauth(request):
    """The dialog in front of sensitive work (ADR-089, ADR-094). GET: what has to be entered, and whether the check has been
    made meanwhile (in the window of the identity provider). POST: checks it with the same limits as the account page. It
    only notes the check; whether a command needs one is decided by identity_check.before."""
    from .auth_backend import register_failure
    person=Person.objects.select_related('user','organization').get(user=request.user)
    chosen=identity_check.policy(person.organization);minutes=0 if chosen['period']=='ALWAYS' else int(chosen['period'])
    def answer(status=200,**data):
        response=JsonResponse(data,status=status);response['Cache-Control']='no-store, private';return response
    def refuse(message,status=422,**extra):return answer(status,error=dict(code='REAUTH_FAILED',message=message,**extra))
    credential=state(person);way=identity_check.way(request,person,credential)
    if request.method=='GET':
        provider=identity_check.provider_of(person) if way=='SSO' else None
        return answer(recent=identity_check.fresh(request.session,chosen),way=way,otp=bool(credential.mfa_secret) and way!='SSO',minutes=minutes,
                      provider=provider.name if provider else '',url=f'/sso/{provider.slug}/recheck' if provider else '')
    if request.method!='POST':return refuse('허용되지 않은 메서드입니다.',405)
    if way not in ('PASSWORD','OTP'):return refuse('이 계정은 이 창에서 확인할 수 없습니다.',409)
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=person.organization_id)
        credential=state(person)
        if credential.locked_until and credential.locked_until>timezone.now():return refuse('인증 실패가 많아 계정이 잠겨 있습니다. 잠금이 풀린 뒤 다시 시도하십시오.',423)
        wrong='현재 비밀번호를 확인하십시오.' if way=='PASSWORD' and not person.user.check_password(request.POST.get('current_password','')) else \
              'MFA 인증번호 또는 복구 코드를 확인하십시오.' if credential.mfa_secret and not mfa.verify_state(credential,request.POST.get('otp','')) else ''
        if wrong:
            register_failure(person,request);evidence('REAUTH_FAILED',person,request,detail=identity_check.WAYS[way])
            credential=state(person)
            if credential.locked_until and credential.locked_until>timezone.now():wrong='인증 실패가 많아 계정을 잠갔습니다. 잠금이 풀린 뒤 다시 시도하십시오.'
            return refuse(wrong)
        credential.failed_count=0;credential.first_failed_at=None;credential.save()
        confirmed(request,person);evidence('REAUTHENTICATED',person,request,detail=identity_check.WAYS[way])
    return answer(minutes=minutes)


@login_required
def account_security(request):
    person=Person.objects.select_related('user','organization').get(user=request.user)
    credential=state(person);error='';notice='';codes=[];chat_code=''
    if request.method=='POST':
        try:
            with transaction.atomic():
                Organization.objects.select_for_update().get(pk=person.organization_id)
                credential=state(person)
                if request.POST.get('action')=='notice_mail':
                    from .models import UserProfile
                    UserProfile.objects.filter(person=person).update(mail_off=request.POST.get('mail')!='on')
                    notice='알림 메일 설정을 저장했습니다.'
                elif not person.user.check_password(request.POST.get('current_password','')):
                    from .auth_backend import register_failure
                    register_failure(person,request)
                    error='현재 비밀번호를 확인하십시오.'
                else:
                    action=request.POST.get('action')
                    if credential.locked_until and credential.locked_until>timezone.now():raise ValidationError('계정이 잠겨 있습니다. 잠금 해제 후 다시 시도하십시오.')
                    if credential.mfa_secret and action in ('password','reauth','mfa_disable'):
                        if not mfa.verify_state(credential,request.POST.get('otp','')):raise ValidationError('MFA 인증번호 또는 복구 코드를 확인하십시오.')
                        credential.failed_count=0;credential.first_failed_at=None;credential.locked_until=None;credential.save()
                    if action=='password':
                        value=request.POST.get('new_password','')
                        if value!=request.POST.get('confirm_password',''):raise ValidationError('새 비밀번호가 일치하지 않습니다.')
                        due=password_due(person)
                        change_password(person,value)
                        update_session_auth_hash(request,person.user)
                        refresh(request,person);notice='비밀번호를 변경하고 다른 세션을 회수했습니다.'
                        evidence('PASSWORD_CHANGED',person,request)
                        if due:return redirect('/')  # the change was asked for on the way in: go on to the home
                    elif action=='reauth':
                        confirmed(request,person);notice='본인 확인을 마쳤습니다.';evidence('REAUTHENTICATED',person,request,detail=identity_check.WAYS['PASSWORD'])
                    elif action=='mfa_enroll':
                        pending=request.session.get('pending_mfa_seed')
                        if not pending or credential.mfa_secret:raise ValidationError('MFA 등록 상태를 확인하십시오.')
                        secret=mfa.decrypt(pending);counter=mfa.verify(secret,request.POST.get('otp',''))
                        if counter is None:raise ValidationError('인증번호를 확인하십시오.')
                        credential.mfa_secret=pending;credential.mfa_last_counter=counter
                        codes,credential.recovery_hashes=mfa.recovery_codes();credential.save()
                        person.session_epoch=uuid.uuid4();person.save(update_fields=['session_epoch'])
                        request.session.cycle_key()
                        request.session['mfa_verified_for']=str(person.id)
                        request.session.pop('pending_mfa_seed',None);refresh(request,person)
                        notice='MFA를 등록했습니다. 복구 코드는 지금만 표시됩니다.';evidence('MFA_ENROLLED',person,request)
                    elif action=='mfa_disable':
                        if management_actor(person) and policy(person.organization,'access')['admin_mfa_required']:raise ValidationError('관리 기능 MFA 필수 정책에 따라 해제할 수 없습니다.')
                        if not credential.mfa_secret:raise ValidationError('MFA 등록 상태를 확인하십시오.')
                        credential.mfa_secret='';credential.recovery_hashes=[];credential.save()
                        person.session_epoch=uuid.uuid4();person.save(update_fields=['session_epoch']);request.session.cycle_key();refresh(request,person)
                        request.session.pop('mfa_verified_for',None);notice='MFA를 해제했습니다.';evidence('MFA_DISABLED',person,request)
                    elif action=='chat_code':
                        from .chatops import issue_code,CODE_MINUTES
                        chat_code=issue_code(person);notice=f'메신저 연결 코드를 만들었습니다. {CODE_MINUTES}분 안에 메신저에서 "link 코드"를 입력하십시오.'
                    elif action=='chat_unlink':
                        from .chatops import _revoke
                        from .models import ChatAccountLink
                        try:link=ChatAccountLink.objects.filter(person=person,active=True,id=uuid.UUID(request.POST.get('link_id',''))).first()
                        except ValueError:link=None
                        if not link:raise ValidationError('연결을 찾을 수 없습니다.')
                        _revoke(link,'USER_UNLINKED');notice='메신저 연결을 해제했습니다.';evidence('CHAT_UNLINKED',person,request)
                    else:raise ValidationError('허용되지 않은 작업입니다.')
        except ValidationError as exc:
            error=' '.join(exc.messages)
            if 'MFA 인증번호' in error:
                from .auth_backend import register_failure
                with transaction.atomic():
                    Organization.objects.select_for_update().get(pk=person.organization_id)
                    register_failure(person,request)
    credential=state(person)
    secret=''
    if not credential.mfa_secret:
        if not request.session.get('pending_mfa_seed'):request.session['pending_mfa_seed']=mfa.encrypt(mfa.new_secret())
        secret=mfa.decrypt(request.session['pending_mfa_seed'])
    response=render(request,'desk/account-security.html',dict(actor=person,org=person.organization,
        error=error,notice=notice,recovery_codes=codes,chat_code=chat_code,chat_links=chat_links(person),mfa_enabled=bool(credential.mfa_secret),mail_on=not person.profile.mail_off,mfa_secret=secret,
        provisioning_uri='otpauth://totp/IT-Operations:'+person.user.username+'?'+urlencode(dict(secret=secret,issuer='IT-Operations')) if secret else '',
        identity_check=identity_check.policy(person.organization)['use']=='ON' and identity_check.way(request,person,credential)=='PASSWORD',password_due=password_due(person),password_policy=policy(person.organization,'password')))
    response['Cache-Control']='no-store, private'
    return response


def mfa_login(request):
    now=timezone.now().timestamp();user_id=request.session.get('pending_mfa_user')
    if not user_id or now-request.session.get('pending_mfa_time',0)>300:return redirect('/login/')
    person=Person.objects.filter(user_id=user_id,active=True,user__is_active=True,organization__active=True).select_related('user','organization').first()
    if not person:return redirect('/login/')
    error=''
    if request.method=='POST':
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=person.organization_id)
            credential=state(person)
            if credential.locked_until and credential.locked_until>timezone.now():error='인증할 수 없습니다. 잠시 후 다시 시도하십시오.'
            elif mfa.verify_state(credential,request.POST.get('otp','')):
                credential.failed_count=0;credential.first_failed_at=None;credential.locked_until=None;credential.save()
                destination=request.session.pop('pending_mfa_next','/')
                request.session.pop('pending_mfa_user',None);request.session.pop('pending_mfa_time',None)
                method=request.session.pop('pending_auth_method',None)
                login(request,person.user,backend='desk.auth_backend.PolicyBackend')
                if method:request.session['auth_method']=method
                request.session['mfa_verified_for']=str(person.id);return redirect(destination)
            else:
                from .auth_backend import register_failure
                register_failure(person,request);error='인증번호 또는 복구 코드를 확인하십시오.'
                evidence('MFA_FAILED',person,request)
    response=render(request,'desk/mfa-login.html',dict(error=error));response['Cache-Control']='no-store';return response


def activate_account(request,uid,token=None):
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.http import urlsafe_base64_decode
    from django.contrib.auth import get_user_model
    if request.method!='POST':return render(request,'desk/activate-account.html',dict(error=''))
    token=token or request.POST.get('token','')
    try:user=get_user_model().objects.get(pk=urlsafe_base64_decode(uid).decode())
    except Exception:return HttpResponse('유효하지 않은 초대입니다.',status=400)
    person=Person.objects.filter(user=user,active=True,organization__active=True).first()
    if not person or user.has_usable_password() or not default_token_generator.check_token(user,token):return HttpResponse('초대가 만료되었거나 이미 사용되었습니다.',status=400)
    error=''
    if request.method=='POST':
        try:
            with transaction.atomic():
                Organization.objects.select_for_update().get(pk=person.organization_id)
                user.refresh_from_db()
                if user.has_usable_password() or not default_token_generator.check_token(user,token):raise ValidationError('초대가 만료되었습니다.')
                password=request.POST.get('new_password','')
                if password!=request.POST.get('confirm_password',''):raise ValidationError('비밀번호가 일치하지 않습니다.')
                change_password(person,password);evidence('INVITATION_ACCEPTED',person,request)
                return redirect('/login/')
        except ValidationError as exc:error=' '.join(exc.messages)
    return render(request,'desk/activate-account.html',dict(error=error))


@login_required
def delegation(request):
    """대결 설정: who stands in for me, for everything or for one process (ADR-120). The profile dialog opens it over the screen."""
    from .delegations import window
    from .views import context
    c=context(request)
    if 'person' in request.GET:return _closed_to(c['actor'],request.GET)
    c.update(window(c['actor'],request.GET.get('process','')))
    return render(request,'desk/delegation.html',c)


@login_required
def own_contacts(request):
    """My two phone numbers in full, to be changed (ADR-122). The profile dialog opens it over the screen."""
    from .models import PrivacyAccessEvent
    from .phone_numbers import own_allowed
    from .views import context
    c=context(request);actor=c['actor'];c.update(own_contacts=own_allowed(actor.organization),profile=actor.profile)
    PrivacyAccessEvent.objects.create(organization=actor.organization,actor=actor,subject=actor,action='SELF_VIEW',request_id=request.request_id)
    response=render(request,'desk/own-contacts.html',c);response['Cache-Control']='no-store, private'
    return response


def _closed_to(actor,given):
    """The processes a chosen delegate cannot open, for the notice of the window; `for`: whose work it is, by default my own."""
    from .delegations import PROCESSES,closed_to
    try:
        people={str(x.id):x for x in Person.objects.filter(organization=actor.organization,active=True,id__in=[s.identifier(given[k]) for k in ('person','for') if given.get(k)]).select_related('user')}
        person=people.get(str(s.identifier(given['person'])))
        if not person:s.fail('NOT_FOUND','사용자를 찾을 수 없습니다.',404)
        away=people.get(given.get('for','')) or actor
    except s.BusinessError as exc:return JsonResponse(dict(error=dict(code=exc.code,message=exc.message)),status=exc.status)
    closed=closed_to(person)
    return JsonResponse(dict(name=person.display_name,closed=[dict(key=x,name=PROCESSES[x]) for x in closed],mine=[x for x in PROCESSES if x not in closed_to(away)]))
