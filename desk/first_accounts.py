"""Names of the accounts that the installer creates (ADR-104).

They were called temp-admin, temp-manager and so on. An installation made then gets the short names at its next start
(`bootstrap_local_access`): only the login ID changes, the person, password, roles and history stay. A short name that
another account already uses is left alone, and the installer's account keeps its old name.
"""
import json
import os
import shutil
from pathlib import Path

from django.contrib.auth import get_user_model
from django.db import transaction

from .models import Person, SecurityEvent
from .security import evidence

ADMIN, MANAGER, EMPLOYEE, ASSETS, BUYER = NAMES = ('admin', 'manager', 'employee', 'assets', 'buyer')
RENAMED = 'ACCOUNT_RENAMED'


def old(name): return 'temp-' + name


def current(name):
    """The login ID of an installer account on this installation: the old one only while an account still has it."""
    return old(name) if name in NAMES and get_user_model().objects.filter(username=old(name)).exists() else name


def variable(name):
    """Password variable of a hosted installation. It keeps its first name, so a running service needs no new setting."""
    return f'TEMP_{name.upper()}_PASSWORD'


def detail(name): return f'{old(name)} → {name}'


def listed(username, names):
    """Whether a deployment setting names this account, also when it still has the name from before the renaming."""
    if username in names: return True
    return username in NAMES and old(username) in names and SecurityEvent.objects.filter(
        action=RENAMED, detail=detail(username), person__user__username=username).exists()


def rename(credential_file=None):
    """Give the old names up. Returns the lines to show; nothing changes when the credential file cannot be written."""
    User, lines, done = get_user_model(), [], []
    with transaction.atomic():
        for person in Person.objects.select_related('user', 'organization').filter(user__username__in=[old(n) for n in NAMES]).order_by('user__username'):
            name = person.user.username.removeprefix('temp-')
            if User.objects.filter(username__iexact=name).exists():
                lines.append(f'{old(name)}: another account is called {name}; the old name stays.')
                continue
            person.user.username = name
            person.user.save(update_fields=['username'])
            evidence(RENAMED, person, detail=detail(name))
            done.append(name)
        # also after an interrupted start or a restored backup, when only one of the two has the new names
        taken = set(User.objects.filter(username__in=[old(n) for n in NAMES]).values_list('username', flat=True))
        if credential_file: _rename_in_file(Path(credential_file), {old(n): n for n in NAMES if old(n) not in taken})
    return lines + [f'{old(name)} is now {name}; password, roles and history stay.' for name in done]


def _rename_in_file(path, names):
    data = json.loads(path.read_text(encoding='utf-8'))
    found = [a for a in data['accounts'] if a['username'] in names]
    if not found: return
    for account in found: account['username'] = names[account['username']]
    partial = path.with_name(path.name + '.new')
    partial.unlink(missing_ok=True)
    with os.fdopen(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    shutil.copymode(path, partial)
    partial.replace(path)
