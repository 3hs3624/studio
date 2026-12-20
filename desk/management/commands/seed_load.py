"""Seed a disposable database with an organization, sign-in accounts and incidents for the load test (L1, ADR-047).

Accounts are load-<tag>-a<N> (agents in one triage group) and load-<tag>-r<N> (requesters); all use the password
in the LOAD_TEST_PASSWORD environment variable. The account list is written to --accounts as JSON for load_test.
"""
import json
import os
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from desk.models import Organization, Person, Group, Membership, RoleGrant, Ticket, Incident, SecurityPolicy
from desk import metadata


class Command(BaseCommand):
    help = 'Seed load-test accounts and incidents (disposable database only).'

    def add_arguments(self, parser):
        parser.add_argument('--agents', type=int, default=20)
        parser.add_argument('--requesters', type=int, default=80)
        parser.add_argument('--tickets', type=int, default=100000)
        parser.add_argument('--accounts', default='load-accounts.json', help='where to write the account list')
        parser.add_argument('--yes', action='store_true', help='confirm the database is disposable')

    def handle(self, *args, **options):
        if not options['yes']: raise CommandError('일회용 DB에서만 실행하십시오. 확인했다면 --yes를 붙이십시오.')
        password = os.environ.get('LOAD_TEST_PASSWORD', '')
        if len(password) < 12: raise CommandError('LOAD_TEST_PASSWORD 환경 변수에 12자 이상 비밀번호를 지정하십시오.')
        tag = uuid.uuid4().hex[:6]
        User = get_user_model()
        org = Organization.objects.create(name='LOAD-' + tag)
        group = Group.objects.create(organization=org, name='Load desk', triage=True)
        accounts, agents, requesters = [], [], []
        hashed = User(); hashed.set_password(password)  # hash once: the same password for every account
        for kind, count, roles in (('a', options['agents'], ('AGENT',)), ('r', options['requesters'], ())):
            for i in range(count):
                name = f'load-{tag}-{kind}{i}'
                user = User.objects.create(username=name, password=hashed.password)
                person = Person(organization=org, user=user); person.display_name = name; person.save()
                for role in roles: RoleGrant.objects.create(organization=org, person=person, role=role)
                if kind == 'a': Membership.objects.create(organization=org, person=person, group=group); agents.append(person)
                else: requesters.append(person)
                accounts.append(dict(username=name, kind='agent' if kind == 'a' else 'requester'))
        # Every virtual user signs in from the load generator's one address: raise that organization's per-address
        # sign-in limit to its maximum so the test measures the service, not the brute-force guard.
        from desk.security_policy import FIELDS
        login = {key: meta[0] for key, meta in FIELDS['login'].items()}
        login['ip_limit'] = FIELDS['login']['ip_limit'][2]
        SecurityPolicy.objects.create(organization=org, category='login', configuration=login, applied_by=(agents or requesters)[0])
        now = timezone.now()
        n, batch = options['tickets'], 5000
        people = requesters or agents
        for start in range(0, n, batch):
            with transaction.atomic():
                tickets = [Ticket(organization=org, number=f'L{tag}-{i}', title=f'부하 시험 기준 데이터 {i}', description='-', requested_by=people[i % len(people)],
                                  status='ASSIGNED', group=group, assignee=agents[i % len(agents)] if agents and i % 3 else None,
                                  created_at=now - timedelta(seconds=i)) for i in range(start, min(n, start + batch))]
                Ticket.objects.bulk_create(tickets)
                Incident.objects.bulk_create([Incident(ticket=t, impact=2, urgency=2, priority=3) for t in tickets])
            self.stderr.write(f'적재 {min(n, start + batch):,}/{n:,}')
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor: cursor.execute('ANALYZE')
        metadata.ensure(org)
        with open(options['accounts'], 'w', encoding='utf-8') as handle:
            json.dump(dict(organization=org.name, accounts=accounts), handle, ensure_ascii=False, indent=1)
        self.stdout.write(f"조직 {org.name}: 담당자 {len(agents)}명, 요청자 {len(requesters)}명, 장애 {n:,}건, 계정 목록 {options['accounts']}")
