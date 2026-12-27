"""Everything a stage still misses, named in one answer (C-21, ADR-083).

A button that completes a stage checks its conditions one after another and stops at the first that is not met. When it
was refused for such a reason, `explain` asks the other conditions too, on the record as it is stored, and puts all of
them in the message. The code and the status of the answer stay those of the first condition. The checks themselves
stay where they are: this module only calls them again.
"""
from . import services as s, stage_fields

# refusals that are no condition of the stage: rights, a stale screen, a stage that moved on
OTHER = {'FORBIDDEN', 'NOT_FOUND', 'VERSION_CONFLICT', 'INVALID_STATE', 'INVALID_TRANSITION', 'INVALID_ACTION', 'ACTION_NOT_ALLOWED', 'INVALID_VALUES', 'INVALID_ID',
         'IDEMPOTENCY_CONFLICT', 'SESSION_REVOKED', 'TRANSITION_DISABLED', 'TRANSITION_FORBIDDEN'}


def _checks(key, action):
    """The business conditions of a button, as functions of the record that refuse with a message."""
    from . import change_steps as steps, change_work as work, problem_rules, release_rules as release, resource_rules
    from .itsm_flow import no_open_transfers
    from .record_rules import check_cause
    orders = [work.no_failed_work, work.no_unfinished_work]
    return {('INCIDENT', 'RESOLVE'): [check_cause],
            ('SERVICE_REQUEST', 'FULFILL'): [no_open_transfers, *orders, resource_rules.need_asset, check_cause],
            ('PROBLEM', 'RESOLVE'): [problem_rules.changes_done],
            ('CHANGE', 'COMPLETE'): [*orders, work.work_answered, work.in_window, lambda c: steps.check_decided(c, None), lambda c: steps.check_deployed(c, None)],
            ('RELEASE', 'BUILD'): [release.has_changes, release.has_window], ('RELEASE', 'APPROVE'): [release.ready, release.not_frozen],
            ('RELEASE', 'TESTED'): [release.buildable], ('RELEASE', 'BUILT'): [release.buildable], ('RELEASE', 'DEPLOY'): [release.buildable],
            ('RELEASE', 'DEPLOYED'): [release.in_window, *orders],
            ('RELEASE', 'CLOSE'): [release.changes_ended, *orders], ('RELEASE', 'FINISH'): [release.changes_ended, *orders]}.get((key, action), [])


def _refusals(checks, obj):
    out = []
    for check in checks:
        try: check(obj)
        except s.BusinessError as exc: out.append(exc.message)
    return out


def unmet(key, obj, action, given=None):
    """Messages of the conditions the record does not meet for this button; `given` are the answers in the dialog."""
    from .itsm_flow import workflow_managed
    from .stage_actions import requirements
    out = _refusals(_checks(key, action), obj)
    if workflow_managed(key, obj): return out
    stage = stage_fields.stage_code(key, obj.status)
    if stage != 'CONFIRM': out += [m for m in (stage_fields.missing(key, obj, stage, given),) if m]
    return out + [m for m in (requirements(key, obj, obj.status),) if m]


def explain(person, operation, data, target, given, refused):
    """The refusal of a command with everything else the stage misses, or the refusal itself."""
    from .objects import system_get
    from .statemachine import command_of
    key, action = command_of(operation, data)
    if refused.code in OTHER or refused.status in (403, 404) or not action or not stage_fields.asks(key, action): return refused
    if operation in ('req_decision', 'chg_decide'): return refused  # an approver answers for the vote only
    if action == 'TESTED' and data.get('test_result') == 'FAIL': return refused  # it goes back: nothing has to be complete
    from .access_cache import clear
    clear()  # the failed attempt was rolled back
    others = [m for m in unmet(key, system_get(person.organization, key, target), action, given if isinstance(given, dict) else {}) if m != refused.message]
    if not others: return refused
    found = [refused.message, *others]
    return s.BusinessError(refused.code, f'채우지 못한 조건이 {len(found)}개 있습니다. ' + ' '.join(f'{n}) {m}' for n, m in enumerate(found, 1)), refused.status)


def blocked(key, obj, first):
    """The line that stands in place of the dialog while the button cannot be used: `first` and what else is missing now
    apart from the inputs of the dialog itself."""
    if not first: return None
    from .stage_actions import requirements
    more = [m for m in (requirements(key, obj, obj.status),) if m]
    return ' '.join([*first, *more])
