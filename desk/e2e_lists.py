"""The basic operations every business list shares, done in a browser one after another (docs/screen-rules.md, 3장).

`fill` puts enough records behind every list for several pages; `operations` does on one list what a person does: turn the pages,
change the number of rows, search, choose a condition, sort, download, open a record and come back, and several of these together.
It looks only at the screen, so it runs against any installation. test_e2e_browser runs both before every merge.
"""
import os
import re
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

OPERATIONS = ('쪽 이동', '한 쪽 건수', '검색', '조건', '정렬', '엑셀', '상세와 돌아오기', '함께 쓰기')


def fill(org, people, group, item_version, count=13):
    """`count` open and `count` finished records behind every list. They are written straight to the tables: the lists are under test,
    not the way to the records."""
    from django.utils import timezone

    from .models import (Asset, ChangeRequest, ChangeWorkOrder, ConfigurationItem, Contract, Feedback, Incident, KnowledgeArticle, Problem, PurchaseOrder, PurchaseRequisition, Release,
                         RequestApproval, ServiceRequest, SlaContract, SlaEvaluation, StockItem, Supplier, Ticket)
    from .catalog import catalog_data
    me, other = people
    snapshot = catalog_data(item_version, True)
    now, today = timezone.now(), timezone.localdate()
    made = dict(organization=org)
    stock, supplier = StockItem.objects.filter(organization=org).first(), Supplier.objects.filter(organization=org).first()

    def add(model, n, **values):
        with patch('django.utils.timezone.now', return_value=now - timedelta(minutes=n * 7 % 97, seconds=n)): return model.objects.create(**values)
    for n in range(count * 2):
        done, no, title = n >= count, f'{n:03}', f'목록 확인 {n:03}'
        task = dict(made, title=title, description='목록 확인', group=group)
        t = add(Ticket, n, **task, number=f'INC-L-{no}', type='INCIDENT', requested_by=me, assignee=other, status='CLOSED' if done else 'IN_PROGRESS')
        Incident.objects.create(ticket=t, impact=n % 3 + 1, urgency=n % 3 + 1, priority=n % 4 + 1, pending_reason='', resolution='')
        t = add(Ticket, n, **task, number=f'REQ-L-{no}', type='SERVICE_REQUEST', requested_by=me, status='CLOSED' if done else 'PENDING_APPROVAL')
        ServiceRequest.objects.create(**made, ticket=t, catalog_version=item_version, snapshot=snapshot)
        RequestApproval.objects.create(**made, ticket=t, approver=other, status='APPROVED' if done else 'PENDING')
        add(Problem, n, **task, number=f'PRB-L-{no}', created_by=me, status='CLOSED' if done else 'ANALYSIS')
        change = add(ChangeRequest, n, **task, number=f'CHG-L-{no}', requested_by=me, implementation_plan='', backout_plan='', test_plan='', status='CANCELLED' if done else 'DRAFT')
        add(ChangeWorkOrder, n, **made, number=f'WO-L-{no}', title=title, instructions='목록 확인', group=group, created_by=me, change=change, status='CANCELLED' if done else 'OPEN')
        add(Release, n, **made, number=f'REL-L-{no}', name=title, description='목록 확인', owner=me, status='CANCELLED' if done else 'PLANNING')
        for kind in ('KEDB', 'FAQ'):
            add(KnowledgeArticle, n, **made, number=f'{kind}-L-{no}', title=title, symptom='목록 확인', created_by=me, kind=kind, status='PUBLISHED', audience='PUBLIC', published_at=now)
        contract = add(SlaContract, n, **made, number=f'SLC-L-{no}', code=f'SLC-L-{no}', name=title, customer='고객', provider='제공', starts_on=today, ends_on=today + timedelta(days=30), created_by=me)
        add(SlaEvaluation, n, **made, contract=contract, number=f'EV-L-{no}', month=today.replace(day=1), created_by=me)
        add(Feedback, n, **made, number=f'FB-L-{no}', kind='DEFECT', title=title, body='목록 확인', page='', response='', created_by=me)
        add(Asset, n, **made, asset_no=f'AST-L-{no}', name=title, location='본사', status='STOCK')
        add(ConfigurationItem, n, **made, ci_no=f'CI-L-{no}', name=title, type='SERVER')
        add(Contract, n, **made, supplier=supplier, code=f'CON-L-{no}', name=title, starts_on=today, ends_on=today + timedelta(days=30), currency='KRW', amount=n + 1)
        asked = add(PurchaseRequisition, n, **made, item=stock, quantity=n + 1, currency='KRW', max_unit_price=n + 1, requester=me, approver=other, reason=title)
        add(PurchaseOrder, n, **made, requisition=asked, supplier=supplier, number=f'PO-L-{no}', currency='KRW', quantity=n + 1, unit_price=1, total=n + 1)


class Broken(AssertionError):
    pass


def operations(page, address, brief=False):
    """{operation: '정상', or what went wrong, or '확인 못 함: why'} for one list. `brief` tries one value of each condition instead of
    three and two columns instead of all: what a list has of its own is still pressed once."""
    form = page.locator('[data-list-form]')
    panel = page.locator('section.panel', has=form).first
    foot = panel.locator('.list-pages')

    def need(ok, said):
        if not ok: raise Broken(said)

    def shown():
        said = page.locator('main h1').first.inner_text()
        need(form.count() == 1, f'목록이 아닌 화면: {said} {page.url}')

    def go(url):
        r = page.goto(url)
        need(r.status == 200, f'{r.status} {url}'); shown()

    def click(link):
        with page.expect_navigation() as answer: link.click()
        need(answer.value is None or answer.value.status in (200, 304), f'{answer.value and answer.value.status} {page.url}'); shown()

    def rows(): return panel.locator('tbody tr:not(:has(.list-empty)):has(a[href])').evaluate_all("x=>x.map(r=>r.querySelector('a[href]').getAttribute('href'))")
    def total(): return int(re.sub(r'\D', '', panel.locator('.list-count').first.inner_text()) or 0)
    def query(): return {k: v for k, v in parse_qs(urlsplit(page.url).query).items()}
    def number(): return int(foot.locator('[aria-current=page]').inner_text()) if foot.locator('[aria-current=page]').count() else 1
    def size(): return int(re.sub(r'\D', '', foot.locator('.page-sizes strong').inner_text()))
    def turn(name): click(foot.locator('.page-steps').get_by_role('link', name=name, exact=True))

    def walk():
        """Every row, from the first page to the last with [다음]."""
        out, per = rows(), size()
        while foot.locator('a.next').count():
            need(len(rows()) == per, f'한 쪽 {per}건인데 {len(rows())}건: {page.url}')
            before = number(); turn('다음')
            need(number() == before + 1, f'{before}쪽 다음이 {number()}쪽'); out += rows()
        need(len(out) == len(set(out)), f'두 쪽에 겹치는 건 {len(out) - len(set(out))}개')
        need(len(out) == total(), f'전체 {total()}건인데 모두 넘기면 {len(out)}건')
        return out

    def several():
        if foot.locator('.page-steps').count() == 0: raise LookupError(f'{total()}건이라 한 쪽뿐임')

    def pages():
        several(); first = rows(); everything = walk(); last = number()
        need(last >= 3, f'{last}쪽뿐이라 처음과 끝을 가리지 못함')
        turn('이전'); need(number() == last - 1, '이전이 앞쪽이 아님')
        turn('1'); need(rows() == first, '1쪽이 처음과 다름')
        turn('2'); need(rows() == everything[len(first):2 * len(first)], '2쪽이 다음으로 간 2쪽과 다름')
        turn('1'); turn(str(last)); need(number() == last and rows() == everything[-len(rows()):], '마지막 쪽이 다름')
        page.go_back(); need(number() == 1 and rows() == first, '뒤로 가기가 1쪽이 아님')

    def sizes():
        count = total()
        for _ in range(1 if brief else 2):  # to each size, from every other
            for n in foot.locator('.page-sizes a, .page-sizes strong').all_inner_texts():
                link = foot.locator('.page-sizes').get_by_role('link', name=n, exact=True)
                if not link.count(): continue
                click(link); per = int(re.sub(r'\D', '', n))
                need((size(), number(), len(rows()), total()) == (per, 1, min(per, count), count), f'{n}을 눌렀는데 {size()}건 {number()}쪽 {len(rows())}행')
                if foot.locator('a.next').count(): turn('다음'); need(size() == per and number() == 2, f'{n}에서 다음 쪽이 {size()}건 {number()}쪽')

    def submit(): click(form.get_by_role('button', name='조회', exact=True))

    def search():
        count = total()
        if not count: raise LookupError('건이 없음')
        word = panel.locator('tbody tr:not(:has(.list-empty)):has(a[href]) a[href]').last.locator('xpath=ancestor::tr').locator('a[href]').first.inner_text().strip()
        form.locator('[name=q]').fill(word); submit()
        found = panel.locator('tbody tr:not(:has(.list-empty)):has(a[href])').all_inner_texts()
        need(total() >= 1 and all(word.lower() in x.lower() for x in found), f'"{word}" 검색 {total()}건')
        need(form.locator('[name=q]').input_value() == word, '검색어가 칸에 남지 않음')
        click(panel.locator('.list-conditions a', has_text='×').first); need(total() == count, f'검색을 뺐는데 {total()}건 (처음 {count}건)')
        form.locator('[name=q]').fill('없는말zz9'); submit(); need(total() == 0 and panel.locator('.list-empty').count() == 1, '없는 말 검색')
        click(panel.locator('.list-conditions').get_by_role('link', name='조건 지우기')); need(total() == count, '조건 지우기')

    def choices():
        """(name, value, label) of every condition that can be chosen."""
        return form.evaluate("""f=>{const out=[];
            f.querySelectorAll('.several input').forEach(i=>out.push([i.name,i.value,i.parentElement.textContent.trim(),'box']));
            f.querySelectorAll('select').forEach(s=>[...s.options].forEach(o=>{if(o.value&&!o.defaultSelected)out.push([s.name,o.value,o.textContent.trim(),'select']);}));return out;}""")

    def choose(name, value, kind):
        box = form.locator(f'select[name="{name}"]') if kind == 'select' else form.locator(f'.several input[name="{name}"][value="{value}"]')
        more = form.locator('details.more-conditions', has=page.locator(f'[name="{name}"]'))
        if more.count() and more.get_attribute('open') is None: more.locator('summary').first.click()
        if kind == 'select': return box.select_option(value)
        form.locator('details.several', has=page.locator(f'input[name="{name}"]')).locator('summary').click()
        box.check()

    def conditions():
        found, start = choices(), page.url
        if not found: raise LookupError('조건이 없음')
        count, best = total(), None
        for name in dict.fromkeys(x[0] for x in found):
            for _, value, label, kind in [x for x in found if x[0] == name][:1 if brief else 3]:
                go(start); choose(name, value, kind); submit()
                need(value in ','.join(query().get(name, [])).split(','), f'{label}: 주소에 조건이 없음')
                need(name == 'period' or total() <= count, f'{label}: 조건을 골랐는데 {count}건에서 {total()}건으로 늘어남')
                need(panel.locator('.list-conditions').count() == 1, f'{label}: 쓰고 있는 조건이 보이지 않음')
                if foot.locator('.page-steps').count() and best != name and not (brief and best): walk(); best = name
        go(start); need(total() == count, '조건 전과 다름')

    def sorting():
        heads = panel.locator('thead a').all_inner_texts()
        if not heads: raise LookupError('정렬하는 열이 없음')
        every = set(walk())
        for n in range(min(len(heads), 2) if brief else len(heads)):
            ways = []
            for _ in range(2):
                click(panel.locator('thead a').nth(n))
                need(number() == 1, f'{heads[n]}: 정렬한 뒤 1쪽이 아님')
                ways.append(panel.locator('thead th:has(a)').nth(n).get_attribute('aria-sort'))
                if n < (1 if brief else 2): need(set(walk()) == every, f'{heads[n]}: 정렬하면 건이 달라짐')
            need(set(ways) == {'ascending', 'descending'}, f'{heads[n]}: 두 번 눌러도 순서가 바뀌지 않음 {ways}')

    def excel():
        for word in ('', '1'):
            if word: form.locator('[name=q]').fill(word); submit()
            with page.expect_download() as given: form.locator('[data-export]').click()
            with ZipFile(given.value.path()) as book: sheet = book.read('xl/worksheets/sheet1.xml').decode()
            need(len(re.findall(r'<row[ >]', sheet)) - 1 == total(), f'엑셀 {len(re.findall(r"<row[ >]", sheet)) - 1}행, 목록 {total()}건')

    def record(at=None):
        if not total(): raise LookupError('건이 없음')
        if at is None and foot.locator('a.next').count(): turn('다음')
        place, here = page.url, rows()
        for way in ('목록으로', '뒤로 가기'):
            with page.expect_navigation() as answer: panel.locator('tbody tr:not(:has(.list-empty)):has(a[href]) a[href]').first.click()
            need(answer.value.status == 200, f'상세 {answer.value.status} {page.url}')
            back = page.locator('#main a.back').first
            if way == '뒤로 가기': page.go_back()
            elif not back.count(): need(False, '상세에 목록으로 가는 링크가 없음')
            else:
                with page.expect_navigation(): back.click()
            need(page.url == place and rows() == here, f'{way}: 보던 자리가 아님 {place} → {page.url}')

    def together():
        several()
        names = panel.locator('tbody tr:not(:has(.list-empty)):has(a[href])').evaluate_all("x=>x.map(r=>r.querySelector('a[href]').textContent.trim())")
        word = os.path.commonprefix(names).strip() or names[0][0]
        form.locator('[name=q]').fill(word); one = next((x for x in choices() if x[0] not in ('period', 'stage')), None)
        submit()
        if panel.locator('thead a').count(): click(panel.locator('thead a').first)
        smallest = foot.locator('.page-sizes').get_by_role('link').first; click(smallest)
        asked = {k: v for k, v in query().items() if k != 'page'}
        need({'q', 'limit'} <= set(asked), f'검색이나 건수가 주소에서 빠짐 {page.url}')
        walk(); need({k: v for k, v in query().items() if k != 'page'} == asked, f'쪽을 넘기면 조건이 빠짐 {page.url}')
        record(at=1)
        if one: choose(one[0], one[1], one[3]); submit(); need(set(asked) - {'limit'} <= set(query()) and query().get('page') is None, f'조건을 더하면 앞의 것이 빠짐 {page.url}'); walk()

    out = {}
    for name, act in zip(OPERATIONS, (pages, sizes, search, conditions, sorting, excel, record, together)):
        try: go(address); act(); out[name] = '정상'
        except LookupError as exc: out[name] = f'확인 못 함: {exc.args[0]}'
        except Broken as exc: out[name] = f'결함: {exc}'
        except Exception as exc: out[name] = f'결함: {type(exc).__name__} {str(exc).splitlines()[0]} {page.url}'
    return out
