"""Run the load test against a running server (L1, ADR-047). Exit status 1 when a threshold is violated."""
import json
import os

from django.core.management.base import BaseCommand, CommandError

from desk import loadtest


class Command(BaseCommand):
    help = 'Virtual users sign in and repeat agent/requester scenarios against --base-url; prints a Markdown report.'

    def add_arguments(self, parser):
        parser.add_argument('--base-url', required=True)
        parser.add_argument('--accounts', default='load-accounts.json', help='account list written by seed_load')
        parser.add_argument('--users', type=int, default=0, help='virtual users (0 = every account)')
        parser.add_argument('--duration', type=int, default=60, help='seconds after ramp-up')
        parser.add_argument('--ramp', type=int, default=10, help='seconds to start all users')
        parser.add_argument('--think-ms', type=int, default=0, help='mean pause between iterations')
        parser.add_argument('--write-every', type=int, default=10, help='create an incident every N iterations (0 = never)')
        parser.add_argument('--forwarded-https', action='store_true', help='send X-Forwarded-Proto: https (server behind TLS proxy, TRUST_PROXY_HEADERS=1)')
        parser.add_argument('--p95-ms', type=float, default=1000)
        parser.add_argument('--max-error-rate', type=float, default=0.01)
        parser.add_argument('--report', default='', help='also write the Markdown report to this file')
        parser.add_argument('--title', default='부하 시험 결과')

    def handle(self, *args, **options):
        password = os.environ.get('LOAD_TEST_PASSWORD', '')
        if not password: raise CommandError('LOAD_TEST_PASSWORD 환경 변수가 필요합니다.')
        with open(options['accounts'], encoding='utf-8') as handle: accounts = json.load(handle)['accounts']
        if options['users']:
            agents = [a for a in accounts if a['kind'] == 'agent']; requesters = [a for a in accounts if a['kind'] != 'agent']
            share = max(1, round(options['users'] * len(agents) / len(accounts))) if agents else 0
            accounts = agents[:share] + requesters[:options['users'] - share]
        result = loadtest.run(options['base_url'], [(a['username'], a['kind']) for a in accounts], password, duration=options['duration'],
                              ramp=options['ramp'], think_ms=options['think_ms'], write_every=options['write_every'], forwarded_https=options['forwarded_https'])
        text = loadtest.markdown(result, options['title'])
        problems = loadtest.verdict(result, options['p95_ms'], options['max_error_rate'])
        text += '\n' + ('판정: 통과' if not problems else '판정: 실패\n' + '\n'.join('- ' + p for p in problems)) + '\n'
        self.stdout.write(text)
        if options['report']:
            with open(options['report'], 'w', encoding='utf-8') as handle: handle.write(text)
        if problems: raise SystemExit(1)
