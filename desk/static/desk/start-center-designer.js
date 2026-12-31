// Start center visual editor (dashboards D4, ADR-060).
// Edits target roles, header buttons and portlets (type, title, width, order and type-specific settings) without
// JSON. The editor writes its state into the [data-json] textareas of the form, which config-forms.js posts;
// editing a textarea (advanced mode) reloads the editor. The server validates everything again on save.
(function () {
  const holder = document.querySelector('[data-start-center-editor]');
  const source = document.getElementById('start-center-designer-data');
  if (!holder || !source) return;
  const data = JSON.parse(source.textContent);
  const form = holder.closest('form');
  const area = name => form.querySelector(`[data-json="${name}"]`);
  const TYPES = {INBOX: '내가 할 일', RESULT_SET: '목록 결과', KPI: 'KPI', METRICS: '지표 묶음', LINKS: '바로가기', MENU: '업무 메뉴', NOTICE: '공지', REPORT: '보고서', SLA_LIVE: '실시간 SLA', BOARD: '자산 건수 현황'};
  const WIDTHS = [['', '기본 폭'], ['THIRD', '1/3'], ['HALF', '1/2'], ['FULL', '전체']];
  const listKey = l => `${l.object}:${l.code}`;
  let state = null, drag = null;

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'value') node.value = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (v === true) node.setAttribute(k, '');
      else if (v !== false && v != null) node.setAttribute(k, v);
    }
    for (const c of children) if (c != null) node.append(c);
    return node;
  }
  const btn = (text, label, handler, cls = 'secondary') => el('button', {type: 'button', class: cls + ' app-editor-mini', 'aria-label': label, title: label, text, onclick: handler});
  const move = (list, from, to) => { if (to < 0 || to >= list.length) return; const [x] = list.splice(from, 1); list.splice(to, 0, x); };
  const parse = (name, fallback) => { try { const v = area(name)?.value.trim(); return v ? JSON.parse(v) : fallback; } catch (e) { return null; } };
  const field = (label, input) => el('label', {}, label, input);
  function text(obj, key, label, attrs = {}) {
    return field(label, el('input', {value: obj[key] ?? '', ...attrs, oninput: e => { if (e.target.value === '' && !attrs.required) delete obj[key]; else obj[key] = attrs.type === 'number' ? Number(e.target.value) : e.target.value; write(); }}));
  }
  function choice(obj, key, label, options, after) {
    const select = el('select', {onchange: e => { if (e.target.value === '') delete obj[key]; else obj[key] = e.target.value; write(); if (after) after(); }},
      ...options.map(([v, l]) => el('option', {value: v, text: l, selected: (obj[key] ?? '') === v})));
    return field(label, select);
  }
  // METRICS and LINKS as CARDS: cards in one row, a number 1 to 8; empty keeps the arrangement of the product (ADR-116)
  function perRow(p, automatic, key) {
    const help = el('span', {'data-help-text': '카드를 한 행에 이 수까지 놓고, 넘으면 다음 행으로 내립니다. 블록이나 창이 좁아 글자가 잘릴 만하면 더 적게 놓습니다.',
      'data-help-title': '한 행의 카드 수', 'data-help-plain': true, 'data-help-key': key}, '한 행의 카드 수');
    return field(help, el('select', {'aria-label': '한 행의 카드 수', onchange: e => { if (e.target.value) p.per_row = Number(e.target.value); else delete p.per_row; write(); }},
      ...[['', automatic], ...[1, 2, 3, 4, 5, 6, 7, 8].map(n => [String(n), `${n}개`])].map(([v, l]) => el('option', {value: v, text: l, selected: String(p.per_row ?? '') === v}))));
  }
  function listChoice(obj, label) {
    const options = [['', '목록 선택']].concat(data.lists.map(l => [listKey(l), `${l.object} · ${l.code} ${l.name}`]));
    const current = obj.object && obj.list ? `${obj.object}:${obj.list}` : '';
    return field(label, el('select', {onchange: e => { const [o, c] = e.target.value.split(':'); obj.object = o; obj.list = c; write(); }},
      ...options.map(([v, l]) => el('option', {value: v, text: l, selected: v === current}))));
  }
  function thresholds(obj) {
    return el('div', {class: 'form-row'}, text(obj, 'warn', '경고 기준', {type: 'number', min: 0}), text(obj, 'alarm', '위험 기준', {type: 'number', min: 0}),
      el('label', {class: 'check'}, el('input', {type: 'checkbox', checked: obj.higher_is_worse !== false, onchange: e => { obj.higher_is_worse = e.target.checked; write(); }}), '높을수록 나쁨'));
  }
  function rows(list, columns, blank, title) {
    const body = el('tbody');
    list.forEach((row, i) => body.append(el('tr', {}, ...columns.map(([key, label, kind]) => el('td', {},
      kind === 'metric' ? metricSource(row) : el('input', {'aria-label': label, value: row[key] ?? '', oninput: e => { if (e.target.value === '' && key !== 'label' && key !== 'path') delete row[key]; else row[key] = e.target.value; write(); }}))),
      el('td', {}, btn('↑', '위로', () => { move(list, i, i - 1); render(); }), btn('↓', '아래로', () => { move(list, i, i + 1); render(); }), btn('✕', '삭제', () => { list.splice(i, 1); render(); })))));
    return el('div', {class: 'table-wrap'}, el('table', {}, el('thead', {}, el('tr', {}, ...columns.map(c => el('th', {text: c[1]})), el('th', {text: ''}))), body),
      btn('＋ ' + title, title, () => { list.push(structuredClone(blank)); render(); }));
  }
  function metricSource(row) {
    const options = [['', '지표 선택']].concat(data.metrics.map(m => ['metric:' + m.key, '시스템 · ' + m.label]), data.lists.map(l => ['list:' + listKey(l), `목록 · ${l.object} · ${l.code}`]));
    const current = row.metric ? 'metric:' + row.metric : row.object ? `list:${row.object}:${row.list}` : '';
    return el('select', {'aria-label': '지표 원천', onchange: e => {
      const [kind, a, b] = e.target.value.split(':');
      delete row.metric; delete row.object; delete row.list; delete row.warn; delete row.alarm; delete row.higher_is_worse;
      if (kind === 'metric') row.metric = a; else if (kind === 'list') { row.object = a; row.list = b; }
      write();
    }}, ...options.map(([v, l]) => el('option', {value: v, text: l, selected: v === current})));
  }

  function settings(p) {
    const box = el('div', {class: 'start-center-editor-settings'});
    if (!['INBOX', 'MENU', 'METRICS', 'SLA_LIVE', 'BOARD'].includes(p.type)) box.append(text(p, 'title', '제목', {maxlength: 100, required: true}));
    else box.append(text(p, 'title', '제목(선택)', {maxlength: 100}));
    box.append(choice(p, 'width', '폭', WIDTHS), choice(p, 'audience', '표시 대상', [['', '모두'], ['WORKERS', '처리 담당자'], ['REQUESTERS', '요청자']]),
      text(p, 'requires', '필요 권한 코드(선택)', {maxlength: 40}), text(p, 'lacks', '제외 권한 코드(선택)', {maxlength: 40}));
    if (p.type === 'RESULT_SET') box.append(listChoice(p, '목록'), text(p, 'limit', '표시 건수(1~20)', {type: 'number', min: 1, max: 20}));
    if (p.type === 'KPI') box.append(listChoice(p, '목록'), thresholds(p));
    if (p.type === 'NOTICE') box.append(field('공지 내용', el('textarea', {rows: 3, maxlength: 2000, value: p.text || '', oninput: e => { p.text = e.target.value; write(); }})));
    if (p.type === 'REPORT') box.append(choice(p, 'report', '보고서', [['', '보고서 선택']].concat(data.reports.map(r => [r.code, `${r.code} ${r.name}`]))),
      text(p, 'limit', '표시 행 수(1~50)', {type: 'number', min: 1, max: 50}));
    if (p.type === 'BOARD') box.append(el('p', {class: 'muted'}, '줄과 카드, 접기는 ', el('a', {href: '/console/apps/ASSET', text: '애플리케이션 디자이너'}), '의 "건수 현황"에서 정합니다.'));
    if (p.type === 'MENU') box.append(choice(p, 'area', '메뉴 영역', data.areas.map(a => [a.key, a.label])));
    if (p.type === 'LINKS') {
      p.links = p.links || [];
      box.append(choice(p, 'style', '표시 방식', [['', '목록'], ['CARDS', '카드']], () => { if (p.style !== 'CARDS') delete p.per_row; render(); }),
        p.style === 'CARDS' ? perRow(p, '자동(자리에 맞게)', 'cards-per-row') : '',
        rows(p.links, [['label', '이름'], ['path', '내부 경로(/...)'], ['description', '설명(선택)']], {label: '', path: '/'}, '링크 추가'));
    }
    if (p.type === 'METRICS') {
      p.items = p.items || [];
      box.append(perRow(p, '기본(3개)', 'metrics-per-row'), rows(p.items, [['label', '이름'], ['source', '원천', 'metric'], ['path', '연결 경로(선택)']], {label: ''}, '지표 추가'));
    }
    return box;
  }

  function portletCard(p, i) {
    const card = el('li', {class: 'app-editor-section start-center-editor-portlet' + (p.hidden ? ' is-hidden' : ''), draggable: 'true',
      ondragstart: () => { drag = i; }, ondragover: e => { e.preventDefault(); card.classList.add('app-editor-drop'); },
      ondragleave: () => card.classList.remove('app-editor-drop'),
      ondrop: e => { e.preventDefault(); if (drag !== null) { move(state.portlets, drag, i); drag = null; render(); } }},
      el('div', {class: 'app-editor-section-head'}, el('strong', {text: `${i + 1}. ${TYPES[p.type] || p.type}`}), el('span', {class: 'muted', text: p.title ? ' · ' + p.title : ''}), p.hidden ? el('span', {class: 'badge', text: '숨김'}) : null,
        btn(p.hidden ? '보이기' : '숨기기', p.hidden ? '포틀릿 보이기' : '포틀릿 숨기기', () => { if (p.hidden) delete p.hidden; else p.hidden = true; render(); }),
        btn('↑', '위로', () => { move(state.portlets, i, i - 1); render(); }), btn('↓', '아래로', () => { move(state.portlets, i, i + 1); render(); }),
        btn('✕', '포틀릿 삭제', () => { state.portlets.splice(i, 1); render(); })),
      p.hidden ? null : settings(p));  // el() leaves null out: a box nobody sees must not stop the form
    return card;
  }

  function render() {
    holder.replaceChildren();
    if (!state) {
      holder.append(el('p', {class: 'error', text: '아래 JSON에 오류가 있어 화면 편집기를 표시할 수 없습니다. JSON을 고치면 편집기가 다시 열립니다.'}));
      return;
    }
    const roles = el('fieldset', {class: 'app-editor-block start-center-editor-roles'}, el('legend', {text: '대상 역할'}),
      ...data.roles.map(r => el('label', {class: 'check'}, el('input', {type: 'checkbox', checked: state.roles.includes(r.key), onchange: e => {
        state.roles = e.target.checked ? state.roles.concat([r.key]) : state.roles.filter(x => x !== r.key); write(); }}), r.name)));
    const actions = el('div', {class: 'app-editor-block'}, el('h3', {text: '머리 버튼(최대 3개, 첫 번째가 주요 버튼)'}),
      rows(state.actions, [['label', '이름'], ['path', '내부 경로(/...)']], {label: '', path: '/'}, '머리 버튼 추가'));
    const palette = el('div', {class: 'app-editor-actions'}, ...Object.entries(TYPES).map(([type, label]) => btn('＋ ' + label, label + ' 추가', () => {
      const blank = {type};
      if (type === 'LINKS') Object.assign(blank, {title: '바로가기', links: []});
      if (type === 'NOTICE') Object.assign(blank, {title: '공지', text: ''});
      if (type === 'METRICS') blank.items = [];
      if (type === 'BOARD') blank.object = 'ASSET';
      if (type === 'MENU') blank.area = data.areas[0].key;
      if (type === 'RESULT_SET') blank.limit = 5;
      if (type === 'REPORT') Object.assign(blank, {title: '보고서', limit: 10});
      state.portlets.push(blank); render();
    })));
    const list = el('ol', {class: 'start-center-editor-list'}, ...state.portlets.map(portletCard));
    holder.append(roles, actions, el('div', {class: 'app-editor-block'}, el('h3', {text: '포틀릿'}), palette,
      state.portlets.length ? list : el('p', {class: 'muted', text: '포틀릿을 추가하십시오.'})));
    write();  // structural changes (add, move, delete) re-render: keep the posted JSON in step
  }

  function write() {
    area('roles').value = JSON.stringify(state.roles, null, 2);
    area('actions').value = JSON.stringify(state.actions, null, 2);
    area('portlets').value = JSON.stringify(state.portlets, null, 2);
  }
  function load() {
    const roles = parse('roles', []), actions = parse('actions', []), portlets = parse('portlets', []);
    state = Array.isArray(roles) && Array.isArray(actions) && Array.isArray(portlets) ? {roles, actions, portlets} : null;
    render();
  }
  ['roles', 'actions', 'portlets'].forEach(name => area(name)?.addEventListener('change', load));
  load();
})();
