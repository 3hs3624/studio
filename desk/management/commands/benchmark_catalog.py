"""Measure designed-list latency on a large ticket population before and after Apply Configuration Changes.

Creates a separate organization (never touches existing data unless --keep is omitted and it cleans up nothing:
run it only on a disposable database), N incidents with two extension attributes, then times
desk.object_lists.run_list for (a) JSON storage and (b) physical columns. Results go to stdout as Markdown.
"""
import statistics
import time
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from desk.models import (Organization, Person, Group, Membership, RoleGrant, Ticket, Incident, ObjectAttribute, ObjectExtension, ObjectList)
from desk import metadata, physical
from desk.object_lists import run_list, reindex

CASES = [
    ('조건 없음 · 생성일 정렬', None, 'created_at'),
    ('정수 확장 속성 >= 90 · 생성일 정렬', {'field': 'score', 'op': 'gte', 'value': 90}, 'created_at'),
    ('문자 확장 속성 = NET · 생성일 정렬', {'field': 'team', 'op': 'eq', 'value': 'NET'}, 'created_at'),
    ('정수 >= 90 AND 문자 IN · 확장 속성 정렬', {'all': [{'field': 'score', 'op': 'gte', 'value': 90}, {'field': 'team', 'op': 'in', 'value': ['NET', 'APP']}]}, 'score'),
]


class Command(BaseCommand):
    help = 'Benchmark designed lists with JSON extension storage versus applied physical columns (disposable database only).'

    def add_arguments(self, parser):
        parser.add_argument('--tickets', type=int, default=100000)
        parser.add_argument('--runs', type=int, default=20)
        parser.add_argument('--yes', action='store_true', help='confirm the database is disposable')

    def handle(self, *args, **options):
        if not options['yes']: raise CommandError('일회용 DB에서만 실행하십시오. 확인했다면 --yes를 붙이십시오.')
        n, runs = options['tickets'], options['runs']
        org, actor = self.population(n)
        self.stdout.write(f'# 목록 성능 측정\n\n- DB: {connection.vendor} · 장애 {n:,}건 · 확장 속성 2개 · 각 {runs}회, 1페이지 25건 + 전체 건수\n')
        before = self.measure(org, actor, runs)
        started = time.perf_counter()
        with transaction.atomic():
            result, _ = physical.apply(actor, {'reason': 'benchmark'}, uuid.uuid4())
        apply_seconds = time.perf_counter() - started
        after = self.measure(org, actor, runs)
        self.stdout.write(f"- 구성 적용: 컬럼 {result['counts']['columns']} · 색인 {result['counts']['indexes']} · 이관 {result['counts']['backfilled']:,}건 · {apply_seconds:.1f}초\n")
        self.stdout.write('\n| 목록 | JSON p50 (ms) | JSON p95 (ms) | 컬럼 p50 (ms) | 컬럼 p95 (ms) | 컬럼 경로 DB 처리 | 건수 |\n|---|---|---|---|---|---|---|\n')
        for (label, _, _), b, a in zip(CASES, before, after):
            self.stdout.write(f"| {label} | {b['p50']:.0f} | {b['p95']:.0f} | {a['p50']:.0f} | {a['p95']:.0f} | {'예' if a['database'] else '아니오'} | {a['total']:,} |\n")

    def population(self, n):
        User = get_user_model()
        tag = uuid.uuid4().hex[:8]
        org = Organization.objects.create(name='PERF-' + tag)
        user = User.objects.create_user('perf-' + tag, password=uuid.uuid4().hex)
        actor = Person(organization=org, user=user); actor.display_name = '성능 측정'; actor.save()
        for role in ('SERVICE_MANAGER', 'ORG_ADMIN'): RoleGrant.objects.create(organization=org, person=actor, role=role)
        group = Group.objects.create(organization=org, name='Perf desk', triage=True)
        Membership.objects.create(organization=org, person=actor, group=group)
        for key, type_ in (('score', 'integer'), ('team', 'text')):
            ObjectAttribute.objects.create(organization=org, object_key='INCIDENT', key=key, label=key, type=type_, updated_by=actor)
        teams = ['NET', 'APP', 'DB', 'SEC', 'OPS']
        now = timezone.now()
        batch = 5000
        for start in range(0, n, batch):
            with transaction.atomic():
                tickets = [Ticket(organization=org, number=f'P{tag}-{i}', title=f'성능 {i}', description='-', requested_by=actor, status='ASSIGNED',
                                  group=group, assignee=actor, created_at=now - timedelta(seconds=i)) for i in range(start, min(n, start + batch))]
                Ticket.objects.bulk_create(tickets)
                Incident.objects.bulk_create([Incident(ticket=t, impact=2, urgency=2, priority=3) for t in tickets])
                exts = [ObjectExtension(organization=org, object_key='INCIDENT', object_id=t.id, values={'score': i % 100, 'team': teams[i % 5]}, updated_by=actor)
                        for i, t in zip(range(start, start + len(tickets)), tickets)]
                ObjectExtension.objects.bulk_create(exts)
                for e in exts: reindex(org, 'INCIDENT', e.object_id, e.values)
            self.stderr.write(f'적재 {min(n, start + batch):,}/{n:,}')
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor: cursor.execute('ANALYZE')
        metadata.ensure(org)
        return org, actor

    def measure(self, org, actor, runs):
        results = []
        for label, condition, sort_key in CASES:
            definition = ObjectList(organization=org, code='PERF', name=label, object_key='INCIDENT', columns=['number', 'score', 'team'],
                                    condition=condition, sort_key=sort_key, sort_desc=True, page_size=25, updated_by=actor)
            times, data = [], None
            for _ in range(runs):
                started = time.perf_counter()
                data = run_list(actor, definition)
                times.append((time.perf_counter() - started) * 1000)
            times.sort()
            results.append(dict(p50=statistics.median(times), p95=times[max(0, int(round(0.95 * len(times))) - 1)], database=data['database'], total=data['total']))
        return results
