"""Moving several records of a list to another group at once (G-46, ADR-095).

Every record goes through the ordinary command (itsm_assign) on its own: the same rights, stage rules, history and audit as
moving it from its own screen. One that is refused keeps its group and is reported with the reason; the others go through."""
import hashlib

from . import app_runtime, itsm_flow, services as s

MOST = 200  # records in one go; every one of them is a full command
SIZE = 100


def offered(person, key, worklist):
    """Shown on the work lists of the processes whose records have a group, for those who work on them."""
    from . import change_control as cc
    return bool(worklist and key in itsm_flow.ASSIGNABLE and cc.staff(person))


def matching(person, key, mode, open_only, params):
    """Ids of all records that match the conditions of a list, as this person sees it."""
    out, number = [], 1
    while number:
        page = app_runtime.list_page(person, key, {**params, 'limit': str(SIZE), 'page': str(number)}, mode, open_only)
        if page['pages']['total'] > MOST: s.fail('TOO_MANY', f"한 번에 {MOST}건까지 바꿉니다. 조건을 좁혀 주십시오. (지금 {page['pages']['total']}건)", 409)
        out += [item['id'] for item in page['items']]
        number = page['pages']['next']
    return out


def move(person, key, idents, group_id, reason, idempotency_key, request_id):
    """[{id, number, message}] of what was refused, and how many went through."""
    if not isinstance(idempotency_key, str) or not 8 <= len(idempotency_key) <= 100: s.fail('IDEMPOTENCY_KEY_REQUIRED', 'Idempotency-Key 헤더가 필요합니다.', 400)
    if not isinstance(idents, list) or not idents: s.fail('NOTHING_CHOSEN', '바꿀 건을 고르십시오.')
    if len(idents) > MOST: s.fail('TOO_MANY', f'한 번에 {MOST}건까지 바꿉니다.', 409)
    done, failed = 0, []
    for ident in dict.fromkeys(str(s.identifier(i)) for i in idents):
        number = ident
        try:
            obj = itsm_flow._load(person, key, ident)
            number = obj.number
            own = hashlib.sha256(f'{idempotency_key}:{ident}'.encode()).hexdigest()
            data = {'object': key, 'group_id': group_id, 'assignee_id': None, 'expected_version': obj.row_version}
            if reason: data['reason'] = reason
            s.execute(person, 'itsm_assign', data, own, request_id, ident)
            done += 1
        except s.BusinessError as refused:
            if refused.code == 'IDEMPOTENCY_CONFLICT': done += 1  # the same request again after a lost answer: this record went through then
            else: failed.append(dict(id=ident, number=number, message=refused.message))
    return dict(done=done, failed=failed)
