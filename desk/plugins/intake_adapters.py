"""Intake adapters (kind ``intake_adapter``, ADR-024): turn a vendor's raw payload into the normalized items of
an intake channel (ADR-023). Pure functions: no I/O, no database; the host authenticates, dedupes and writes.

- ``intake.alertmanager``: Prometheus Alertmanager webhook (version 4) -> events.
- ``intake.zabbix``: Zabbix webhook media type JSON (one problem or recovery) -> event.
- ``intake.mime``: raw RFC 5322 mail (e.g. a mail gateway's pipe) -> mail item.
"""
import json
import re
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr

from .. import services as s

MAX_RAW = 262144
MAX_ITEMS = 50
SEVERITIES = ['CRITICAL', 'MAJOR', 'MINOR', 'WARNING', 'INFO']


def _raw(payload):
    s.check_fields(payload, ['text'], ['text'])
    value = payload['text']
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_RAW:
        s.fail('INVALID_PLUGIN_INPUT', f'원본은 {MAX_RAW:,}자 이내 문자열이어야 합니다.')
    return value


def _json(payload):
    try:
        value = json.loads(_raw(payload))
    except ValueError:
        s.fail('INVALID_PLUGIN_INPUT', '원본이 JSON 형식이 아닙니다.')
    if not isinstance(value, dict): s.fail('INVALID_PLUGIN_INPUT', '원본은 JSON 객체여야 합니다.')
    return value


def _s(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ('' if value is None else str(value)[:limit])


def _config(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        s.fail('INVALID_PLUGIN_CONFIG', '설정 항목을 확인하십시오: ' + ', '.join(sorted(keys)))
    return value


# ---- Alertmanager --------------------------------------------------------------------------------------
AM_DEFAULTS = dict(severity_label='severity', default_severity='MINOR', ci_label='instance')
AM_SETTINGS = (dict(key='severity_label', label='심각도 라벨 이름', type='string', default='severity', maxlength=40),
               dict(key='default_severity', label='라벨이 없거나 모를 때 심각도', type='enum', default='MINOR', options=SEVERITIES),
               dict(key='ci_label', label='CI 라벨 이름 (CI 번호·이름)', type='string', default='instance', maxlength=40))
AM_MAP = {'critical': 'CRITICAL', 'page': 'CRITICAL', 'error': 'MAJOR', 'major': 'MAJOR', 'high': 'MAJOR', 'warning': 'WARNING',
          'warn': 'WARNING', 'minor': 'MINOR', 'medium': 'MINOR', 'info': 'INFO', 'informational': 'INFO', 'low': 'INFO', 'none': 'INFO'}


def am_validate(value):
    v = _config(value, AM_DEFAULTS)
    for key in ('severity_label', 'ci_label'):
        if not isinstance(v[key], str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,39}', v[key]):
            s.fail('INVALID_PLUGIN_CONFIG', '라벨 이름은 영문·숫자·_ 40자 이내입니다.')
    if v['default_severity'] not in SEVERITIES: s.fail('INVALID_PLUGIN_CONFIG', '기본 심각도를 확인하십시오.')
    return dict(v)


def am_execute(payload, configuration):
    data = _json(payload)
    alerts = data.get('alerts')
    if not isinstance(alerts, list) or not alerts or len(alerts) > MAX_ITEMS:
        s.fail('INVALID_PLUGIN_INPUT', f'alerts 목록(1~{MAX_ITEMS}건)이 필요합니다.')
    items = []
    for a in alerts:
        if not isinstance(a, dict): s.fail('INVALID_PLUGIN_INPUT', 'alert 항목은 객체여야 합니다.')
        labels = a.get('labels') if isinstance(a.get('labels'), dict) else {}
        notes = a.get('annotations') if isinstance(a.get('annotations'), dict) else {}
        key = _s(a.get('fingerprint'), 200) or _s(json.dumps(labels, sort_keys=True), 200)
        status = 'OK' if a.get('status') == 'resolved' else 'PROBLEM'
        raw_sev = _s(labels.get(configuration['severity_label']), 40).lower()
        summary = _s(notes.get('summary') or labels.get('alertname') or 'Alertmanager 경보', 200)
        items.append(dict(event_id=_s(f"{key}:{status}:{_s(a.get('startsAt'), 40)}:{_s(a.get('endsAt'), 40) if status == 'OK' else ''}", 200),
                          alert_key=key, status=status, severity=AM_MAP.get(raw_sev, configuration['default_severity']), summary=summary,
                          detail=_s(notes.get('description') or '', 8000) + '\n' + ', '.join(f'{k}={_s(v, 100)}' for k, v in sorted(labels.items()))[:1000],
                          ci=_s(labels.get(configuration['ci_label']), 200).split(':')[0]))
    return {'items': items, 'text': f'{len(items)}건 변환'}


# ---- Zabbix --------------------------------------------------------------------------------------------
ZB_DEFAULTS = dict(not_classified='INFO')
ZB_SETTINGS = (dict(key='not_classified', label='"Not classified" 심각도', type='enum', default='INFO', options=SEVERITIES),)
ZB_MAP = {'disaster': 'CRITICAL', 'high': 'MAJOR', 'average': 'MINOR', 'warning': 'WARNING', 'information': 'INFO'}


def zb_validate(value):
    v = _config(value, ZB_DEFAULTS)
    if v['not_classified'] not in SEVERITIES: s.fail('INVALID_PLUGIN_CONFIG', '심각도를 확인하십시오.')
    return dict(v)


def zb_execute(payload, configuration):
    """Expected media-type parameters: event_id, trigger_id, status (PROBLEM|RESOLVED|OK), severity, host, name, message."""
    d = _json(payload)
    event_id, trigger = _s(d.get('event_id'), 100), _s(d.get('trigger_id'), 100)
    if not event_id: s.fail('INVALID_PLUGIN_INPUT', 'event_id가 필요합니다.')
    status = 'OK' if _s(d.get('status'), 20).upper() in ('RESOLVED', 'OK') else 'PROBLEM'
    host = _s(d.get('host'), 200)
    key = f"zabbix:{trigger or event_id}:{host}"[:200]
    item = dict(event_id=f'{event_id}:{status}'[:200], alert_key=key, status=status,
                severity=ZB_MAP.get(_s(d.get('severity'), 40).lower(), configuration['not_classified']),
                summary=_s(d.get('name') or 'Zabbix 문제', 200), detail=_s(d.get('message'), 9000), ci=host)
    return {'items': [item], 'text': '1건 변환'}


# ---- raw mail ------------------------------------------------------------------------------------------
MIME_DEFAULTS = dict(prefer_html=False)
MIME_SETTINGS = (dict(key='prefer_html', label='텍스트 본문이 없을 때 HTML을 글자로 변환', type='boolean', default=False),)


def mime_validate(value):
    v = _config(value, MIME_DEFAULTS)
    if type(v['prefer_html']) is not bool: s.fail('INVALID_PLUGIN_CONFIG', 'prefer_html은 boolean입니다.')
    return dict(v)


def mime_execute(payload, configuration):
    msg = BytesParser(policy=policy.default).parsebytes(_raw(payload).encode('utf-8', 'surrogateescape'))  # parts decode by their own charset
    sender = parseaddr(str(msg.get('From', '')))[1]
    message_id = _s(str(msg.get('Message-ID', '')), 200)
    if not sender or not message_id: s.fail('INVALID_PLUGIN_INPUT', 'From과 Message-ID 헤더가 필요합니다.')
    part = msg.get_body(preferencelist=('plain',)) or (msg.get_body(preferencelist=('html',)) if configuration['prefer_html'] else None)
    body = ''
    if part is not None:
        try: body = part.get_content()
        except (LookupError, ValueError): body = ''
        if part.get_content_type() == 'text/html': body = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', body))
    attachments = [p.get_filename() for p in msg.iter_attachments() if p.get_filename()]
    if attachments: body += '\n\n[첨부 파일 ' + str(len(attachments)) + '건: ' + ', '.join(_s(a, 80) for a in attachments[:10]) + ' — 본문만 접수됨]'
    clean = lambda v: v.encode('utf-8', 'replace').decode('utf-8')  # no lone surrogates from mislabelled 8-bit data
    return {'items': [dict(message_id=clean(message_id), **{'from': clean(sender)}, subject=clean(_s(str(msg.get('Subject', '')), 500)), body=clean(body.strip()[:9000]))],
            'text': '1건 변환'}
