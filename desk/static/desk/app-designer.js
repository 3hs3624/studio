// Application Designer visual editor (engine R1, ADR-056).
// Edits list columns, detail sections (attributes or related tables) and, for generated SYSTEM apps, the
// processing dialogs (ADR-055) without JSON. The editor writes its state into the [data-json] textareas of
// the form, which config-forms.js posts; editing a textarea (advanced mode) reloads the editor.
(function () {
  const holder = document.querySelector('[data-app-editor]');
  const source = document.getElementById('app-designer-data');
  if (!holder || !source) return;
  const data = JSON.parse(source.textContent);
  const form = holder.closest('form');
  const area = name => form.querySelector(`[data-json="${name}"]`);
  const labels = Object.fromEntries([...data.list_fields, ...data.detail_fields, ...data.attributes].map(a => [a.key, a.label]));
  const related = Object.fromEntries(data.related.map(r => [r.key, r.title]));
  const GROUPS = [['actions', '처리 동작'], ['commands', '명령'], ['create', '등록 양식'], ['edit', '수정 양식']];
  const FOLD_FROM = 7;  // an app with this many sections opens with its cards folded (ADR-068)
  const board = data.board;  // the count board of the 현황 screen (ADR-117), null when the object has none
  let state = null, drag = null, sectionFilter = '';
  let opened = new WeakSet();  // section objects whose card is unfolded

  // ---- helpers ----
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (v === true) node.setAttribute(k, '');
      else if (v !== false && v != null) node.setAttribute(k, v);
    }
    for (const c of children) if (c != null) node.append(c);
    return node;
  }
  const btn = (text, label, handler, cls = 'secondary') => el('button', {type: 'button', class: cls + ' app-editor-mini', 'aria-label': label, title: label, text, onclick: handler});
  const move = (list, from, to) => { if (to < 0 || to >= list.length) return; const [x] = list.splice(from, 1); list.splice(to, 0, x); };
  const clone = v => JSON.parse(JSON.stringify(v));
  const parse = (name, fallback) => { try { const v = area(name)?.value.trim(); return v ? JSON.parse(v) : fallback; } catch (e) { return null; } };

  // ---- dialogs: defaults + override <-> full model ----
  function dialogModel(group, name, over) {
    const base = group === 'create' || group === 'edit' ? data.dialog_defaults[group] : data.dialog_defaults[group][name];
    over = over || {};
    const byKey = Object.fromEntries(base.inputs.map(f => [f.key, f]));
    const rules = (over.inputs || []).filter(r => byKey[r.key]);
    const order = rules.map(r => r.key).concat(base.inputs.map(f => f.key).filter(k => !rules.some(r => r.key === k)));
    const rule = Object.fromEntries(rules.map(r => [r.key, r]));
    return {group, name, base,
      label: over.label || base.label || '', title: over.title || base.title || '', note: over.note ?? (base.note || ''), hidden: !!over.hidden,
      inputs: order.map(k => ({key: k, type: byKey[k].type, dlabel: byKey[k].label, dhelp: byKey[k].help || '', drequired: byKey[k].required,
        label: rule[k]?.label || byKey[k].label, help: rule[k]?.help ?? (byKey[k].help || ''), required: byKey[k].required || !!rule[k]?.required,
        hidden: !byKey[k].required && !!rule[k]?.hidden}))};
  }
  function dialogOverride(m) {
    const out = {}, b = m.base;
    if (m.group !== 'create' && m.group !== 'edit' && m.label.trim() && m.label.trim() !== b.label) out.label = m.label.trim();
    if (m.group !== 'actions' && m.title.trim() && m.title.trim() !== (b.title || '')) out.title = m.title.trim();
    if (m.group !== 'edit' && m.note.trim() !== (b.note || '')) out.note = m.note.trim();
    if ((m.group === 'actions' || m.group === 'commands') && m.hidden) out.hidden = true;
    const reordered = m.inputs.some((f, i) => f.key !== b.inputs[i].key);
    const rows = m.inputs.map(f => {
      const r = {key: f.key};
      if (f.label.trim() && f.label.trim() !== f.dlabel) r.label = f.label.trim();
      if (f.help.trim() !== f.dhelp) r.help = f.help.trim();
      if (f.required && !f.drequired) r.required = true;
      if (f.hidden && !f.required) r.hidden = true;
      return r;
    });
    if (reordered || rows.some(r => Object.keys(r).length > 1)) out.inputs = rows;
    return out;
  }

  // ---- count board: what the product offers + the saved arrangement <-> full model ----
  const inOrder = (offered, saved) => {
    const known = (saved || []).filter(x => offered.some(o => o.key === x.key));
    return known.concat(offered.filter(o => !known.some(x => x.key === o.key)).map(o => o.hidden ? {key: o.key, hidden: true} : {key: o.key}));
  };
  function boardModel(saved) {
    if (!board) return null;
    return {folded: saved.folded !== false, line: (saved.line || board.line).slice(), rows: inOrder(board.rows, saved.rows).map(r => {
      const offered = board.rows.find(x => x.key === r.key);
      return {key: r.key, hidden: !!r.hidden, title: offered.title, whole: offered.whole,
        cards: inOrder(offered.cards, r.cards).map(c => ({key: c.key, hidden: !!c.hidden, ...pickCard(offered, c.key)}))};
    })};
  }
  const made = r => r.key === 'made';  // lists the organization made: only the chosen ones are kept (ADR-118)
  const pickCard = (row, key) => { const {label, value, state: tone} = row.cards.find(c => c.key === key); return {label, value, tone}; };
  const allCounts = () => [board.total, ...board.rows.filter(r => !r.whole).flatMap(r => r.cards)];
  const untouched = (items, offered) => items.every((x, i) => !x.hidden === !offered[i].hidden && x.key === offered[i].key);
  function boardSetting() {
    const m = state.board, out = {};
    if (!m.folded) out.folded = false;
    const keep = x => x.hidden ? {key: x.key, hidden: true} : {key: x.key};
    const rows = m.rows.map(r => untouched(r.cards, board.rows.find(x => x.key === r.key).cards) ? keep(r) : {...keep(r), cards: (made(r) ? r.cards.filter(c => !c.hidden) : r.cards).map(keep)});
    if (!untouched(m.rows, board.rows) || rows.some(r => r.cards)) out.rows = rows;
    if (JSON.stringify(m.line) !== JSON.stringify(board.line)) out.line = m.line;
    return out;
  }

  function load() {
    const cols = parse('list_columns', []), sections = parse('sections', []), layout = parse('layout', {}), dialogs = data.generated ? parse('dialogs', {}) : {};
    if (!Array.isArray(cols) || !Array.isArray(sections) || dialogs === null || typeof dialogs !== 'object' || layout === null || typeof layout !== 'object' || Array.isArray(layout)) { holder.dataset.invalid = '1'; return false; }
    delete holder.dataset.invalid;
    const models = [];
    if (data.generated) for (const [group] of GROUPS) {
      const defaults = data.dialog_defaults[group];
      if (!defaults) continue;
      if (group === 'create' || group === 'edit') models.push(dialogModel(group, group, dialogs[group]));
      else for (const name of Object.keys(defaults)) models.push(dialogModel(group, name, (dialogs[group] || {})[name]));
    }
    state = {cols: clone(cols), sections: clone(sections), dialogs: models, layout: {...data.layout_default, ...layout}, board: boardModel(layout.board || {})};
    delete state.layout.board;
    opened = new WeakSet(state.sections.length < FOLD_FROM ? state.sections : []);
    return true;
  }

  function sync() {
    area('list_columns').value = JSON.stringify(state.cols);
    area('sections').value = JSON.stringify(state.sections);
    const layout = Object.fromEntries(Object.entries(state.layout).filter(([k, v]) => k !== 'board' && v !== data.layout_default[k])), counts = board ? boardSetting() : {};
    if (Object.keys(counts).length) layout.board = counts;
    area('layout').value = JSON.stringify(layout);
    if (data.generated) {
      const out = {};
      for (const m of state.dialogs) {
        const o = dialogOverride(m);
        if (!Object.keys(o).length) continue;
        if (m.group === 'create' || m.group === 'edit') out[m.group] = o;
        else (out[m.group] = out[m.group] || {})[m.name] = o;
      }
      area('dialogs').value = JSON.stringify(out, null, 1);
    }
  }
  const changed = () => { sync(); render(); };

  // ---- drag and drop of chips (columns and section attributes) ----
  function chip(text, key, list, index, family) {
    const node = el('li', {class: 'app-editor-chip', draggable: 'true', 'data-key': key},
      el('span', {text}), btn('◀', text + ' 앞으로', () => { move(list, index, index - 1); changed(); }),
      btn('▶', text + ' 뒤로', () => { move(list, index, index + 1); changed(); }), btn('×', text + ' 빼기', () => { list.splice(index, 1); changed(); }));
    node.addEventListener('dragstart', e => { drag = {list, index, family}; e.dataTransfer.setData('text/plain', key); e.dataTransfer.effectAllowed = 'move'; });
    node.addEventListener('dragend', () => { drag = null; });
    node.addEventListener('dragover', e => { if (drag && drag.family === family) { e.preventDefault(); node.classList.add('app-editor-drop'); } });
    node.addEventListener('dragleave', () => node.classList.remove('app-editor-drop'));
    node.addEventListener('drop', e => { e.preventDefault(); e.stopPropagation(); node.classList.remove('app-editor-drop'); if (drag && drag.family === family) dropInto(list, index); });
    return node;
  }
  function dropZone(node, list, family) {
    node.addEventListener('dragover', e => { if (drag && drag.family === family) e.preventDefault(); });
    node.addEventListener('drop', e => { e.preventDefault(); if (drag && drag.family === family) dropInto(list, list.length); });
  }
  function dropInto(list, index) {
    if (!drag) return;
    const {list: from, index: at} = drag;
    const [key] = from.splice(at, 1);
    if (from === list && at < index) index -= 1;
    list.splice(index, 0, key);
    drag = null; changed();
  }

  function adder(options, label, onAdd) {
    if (!options.length) return null;
    const select = el('select', {'aria-label': label}, ...options.map(o => el('option', {value: o.key, text: `${o.label} (${o.key})`})));
    return el('span', {class: 'app-editor-adder'}, select, btn('+ 추가', label, () => onAdd(select.value), 'primary'));
  }
  function sectionItems(section) {  // names shown inside a section: its search text and folded summary
    if (section.relationship) {
      const rel = (data.relationships || []).find(r => r.key === section.relationship);
      const names = Object.fromEntries((rel ? rel.fields : []).map(f => [f.key, f.label]));
      return section.columns.map(k => names[k] || k);
    }
    return section.related ? [related[section.related] || section.related] : section.attributes.map(k => labels[k] || k);
  }
  const sectionKind = section => section.relationship ? '관계 표' : section.related ? '관련 표' : '속성 섹션';
  function addSection(section) { state.sections.push(section); opened.add(section); sectionFilter = ''; changed(); }
  function applyFilter(box) {
    const word = sectionFilter.trim().toLowerCase();
    let shown = 0;
    box.querySelectorAll('[data-section]').forEach(card => {
      const section = state.sections[Number(card.dataset.section)];
      const text = [section.title, section.related, section.relationship, ...(section.attributes || []), ...sectionItems(section)].join(' ').toLowerCase();
      card.hidden = !!word && !text.includes(word);
      if (!card.hidden) shown += 1;
    });
    box.dataset.shown = shown;
    const empty = box.querySelector('[data-section-empty]');
    if (empty) empty.hidden = !word || shown > 0;
  }
  const usedInSections = () => new Set(state.sections.flatMap(s => s.attributes || []));

  // ---- rendering ----
  function renderColumns() {
    const list = el('ul', {class: 'app-editor-chips', 'data-columns': true});
    state.cols.forEach((k, i) => list.append(chip(labels[k] || k, k, state.cols, i, 'col')));
    dropZone(list, state.cols, 'col');
    const free = [...data.attributes, ...data.list_fields].filter(a => !state.cols.includes(a.key));
    return el('section', {class: 'app-editor-block'}, el('h3', {text: `목록 컬럼 (${state.cols.length}/${data.max_columns})`}),
      el('p', {class: 'muted', text: '끌어 놓거나 ◀ ▶로 순서를 바꿉니다.'}), list,
      state.cols.length < data.max_columns ? adder(free, '목록 컬럼 추가', k => { state.cols.push(k); changed(); }) : null,
      data.generated ? btn('기본 컬럼으로', '목록 컬럼을 기본값으로', () => { state.cols = clone(data.default_columns); changed(); }) : null);
  }

  // ---- how the blocks share the width of the screen (ADR-096) ----
  function renderLayout() {
    const count = (key, label) => {
      const select = el('select', {'aria-label': label, 'data-layout': key}, ...Array.from({length: data.max_width}, (_, i) => el('option', {value: i + 1, text: `${i + 1}단`, selected: state.layout[key] === i + 1})));
      select.addEventListener('change', () => { state.layout[key] = Number(select.value); changed(); });
      return el('label', {text: label}, select);
    };
    const previous = previousArrangement();
    const side = el('input', {type: 'checkbox', checked: state.layout.side, 'data-layout': 'side'});
    side.addEventListener('change', () => { state.layout.side = side.checked; changed(); });
    return el('section', {class: 'app-editor-block'}, el('h3', {text: '화면 배치'}),
      el('p', {class: 'muted', text: '넓은 화면에서 쓰는 단 수입니다. 화면이 좁으면 단이 저절로 줄어듭니다. 저장하기 전에 미리보기에서 확인하십시오.'}),
      el('div', {class: 'app-editor-layout'}, data.generated ? count('columns', '상세 화면') : null, count('form_columns', '등록·수정 양식'),
        data.generated ? el('label', {class: 'check'}, side, '짧은 단계 묶음을 나란히 놓기') : null,
        btn('기본 배치로', '화면 배치를 기본값으로', () => { state.layout = {...data.layout_default}; state.sections.forEach(x => { delete x.width; }); changed(); }),
        previous ? btn('바로 앞 배치로', '바로 앞에 저장한 화면 배치로', () => { state.layout = previous.layout; state.sections = previous.sections; notice.textContent = '바로 앞 배치를 불러왔습니다. 미리보기를 확인하고 \'앱 저장\'을 눌러야 적용됩니다.'; changed(); }) : null));
  }
  // the last saved version whose blocks stood elsewhere: only the arrangement is taken from it, not what a section shows
  const nameOf = section => section.related || JSON.stringify(section.attributes || []);
  function previousArrangement() {
    const arranged = (layout, sections) => JSON.stringify([layout.columns, layout.side, layout.form_columns, sections.map(x => [nameOf(x), x.width || 0])]);
    const [now, ...before] = data.history;
    if (data.generated && data.history.length < 20) before.push({layout: {}, sections: data.default_sections});  // before the first save: as the product shows it
    const of = h => h.sections.length ? h.sections : data.default_sections;
    if (!now) return null;
    const current = arranged({...data.layout_default, ...now.layout}, of(now));
    const found = before.find(h => arranged({...data.layout_default, ...h.layout}, of(h)) !== current);
    if (!found) return null;
    const order = of(found), place = section => { const i = order.findIndex(x => nameOf(x) === nameOf(section)); return i < 0 ? order.length : i; };
    const sections = clone(state.sections).sort((a, b) => place(a) - place(b));
    for (const section of sections) { const was = order[place(section)]; if (!was) continue; if (was.width) section.width = was.width; else delete section.width; }
    return {layout: {...data.layout_default, ...found.layout}, sections};
  }
  // ---- the count board on top of the 현황 screen: rows, cards, the folded line (ADR-117) ----
  function renderBoard() {
    if (!board) return null;
    const m = state.board;
    const show = (item, label) => {
      const box = el('input', {type: 'checkbox', checked: !item.hidden, 'aria-label': label + ' 보이기'});
      box.addEventListener('change', () => { item.hidden = !box.checked; changed(); });
      return box;
    };
    const body = el('tbody', {}, ...m.rows.map((r, i) => el('tr', {'data-board-row': r.key, class: r.hidden ? 'is-off' : ''},
      el('td', {}, el('label', {class: 'check'}, show(r, r.title), r.title)),
      el('td', {}, r.whole ? el('span', {class: 'muted', text: r.cards.map(c => c.label).join(' · ') + ' (줄 전체만 보이거나 숨깁니다)'}) :
        el('ul', {}, ...r.cards.map((c, j) => el('li', {'data-board-card': c.key, class: c.hidden ? 'is-off' : ''}, el('label', {class: 'check'}, show(c, c.label), c.label),
          btn('◀', c.label + ' 앞으로', () => { move(r.cards, j, j - 1); changed(); }), btn('▶', c.label + ' 뒤로', () => { move(r.cards, j, j + 1); changed(); }))))),
      el('td', {}, btn('▲', r.title + ' 줄 위로', () => { move(m.rows, i, i - 1); changed(); }), btn('▼', r.title + ' 줄 아래로', () => { move(m.rows, i, i + 1); changed(); })))));
    const folded = el('input', {type: 'checkbox', checked: m.folded, 'data-board': 'folded'});
    folded.addEventListener('change', () => { m.folded = folded.checked; changed(); });
    const names = Object.fromEntries(allCounts().map(c => [c.key, c.label]));
    const line = el('ul', {class: 'app-editor-chips', 'data-board-line': true}, ...m.line.map((k, i) => chip(names[k] || k, k, m.line, i, 'board-line')));
    dropZone(line, m.line, 'board-line');
    return el('section', {class: 'app-editor-block', 'data-board-editor': true}, el('h3', {text: '건수 현황'}),
      el('p', {class: 'muted', text: '현황 화면 위에 나오는 건수입니다. 체크를 풀면 줄이나 카드가 나오지 않습니다. 숫자를 세는 조건과 목록은 바뀌지 않습니다.'}),
      el('label', {class: 'check'}, folded, '처음에 접어 두기 (사람이 마지막에 고른 상태가 있으면 그것을 따릅니다)'),
      el('div', {class: 'table-wrap'}, el('table', {class: 'app-editor-board'}, el('thead', {}, el('tr', {}, ...['줄', '카드', '순서'].map(h => el('th', {text: h})))), body)),
      el('p', {class: 'muted'}, '필요한 항목이 없으면 ', el('a', {href: `/console/objects/${data.object_key}#lists`, target: '_blank', rel: 'noopener', text: '목록 디자이너'}), '에서 이름과 조건을 정해 목록을 등록하십시오. 등록한 목록은 이 표의 "직접 만든 항목" 줄에 나오며, 체크하면 현황에 보입니다.'),
      el('p', {class: 'muted', text: `접었을 때의 한 줄 요약 (${m.line.length}/${board.max_line})`}), line,
      m.line.length < board.max_line ? adder(allCounts().filter(c => !m.line.includes(c.key)), '한 줄 요약에 건수 추가', k => { m.line.push(k); changed(); }) : null,
      btn('기본 건수 현황으로', '건수 현황을 기본값으로', () => { state.board = boardModel({}); changed(); }));
  }
  function boardPreview() {
    if (!board) return [];
    const m = state.board, all = Object.fromEntries(allCounts().map(c => [c.key, c]));
    return [el('p', {class: 'muted', text: `건수 현황 · 처음에는 ${m.folded ? '접힘' : '펼침'} (내 권한으로 센 지금 숫자)`}),
      el('div', {class: 'app-editor-preview-section', 'data-board-preview': 'line'}, el('strong', {text: '접었을 때'}), el('p', {text: m.line.map(k => all[k]).filter(Boolean).map(c => `${c.label} ${c.value}`).join(' · ') || '요약 없음'})),
      ...m.rows.filter(r => !r.hidden && r.cards.some(c => !c.hidden)).map(r => el('div', {class: 'app-editor-preview-section', 'data-board-preview': r.key}, el('strong', {text: r.title}),
        el('p', {text: r.cards.filter(c => !c.hidden).map(c => `${c.label} ${c.value}`).join(' · ')})))];
  }
  function widthOf(section) {
    if (!data.generated) return null;
    const select = el('select', {class: 'app-editor-width', 'aria-label': '섹션 너비', 'data-section-width': true}, el('option', {value: '', text: '너비 자동'}),
      ...Array.from({length: data.max_width}, (_, i) => el('option', {value: i + 1, text: i + 1 === data.max_width ? '전체 폭' : `${i + 1}단 너비`, selected: section.width === i + 1})));
    select.addEventListener('change', () => { if (select.value) section.width = Number(select.value); else delete section.width; changed(); });
    return select;
  }

  function renderSections() {
    const box = el('div', {class: 'app-editor-sections'});
    const used = usedInSections();
    const usedRelated = new Set(state.sections.filter(s => s.related).map(s => s.related));
    state.sections.forEach((section, i) => {
      const title = el('input', {value: section.title, maxlength: 100, 'aria-label': '섹션 제목', required: true});
      title.addEventListener('input', () => { section.title = title.value; sync(); renderPreview(); });
      const head = el('div', {class: 'app-editor-section-head'}, title, widthOf(section),
        btn('▲', '섹션 위로', () => { move(state.sections, i, i - 1); changed(); }), btn('▼', '섹션 아래로', () => { move(state.sections, i, i + 1); changed(); }),
        btn('×', '섹션 삭제', () => { state.sections.splice(i, 1); changed(); }));
      const open = opened.has(section);
      const order = el('input', {type: 'number', min: 1, max: state.sections.length, value: i + 1, class: 'app-editor-order', 'aria-label': '섹션 순서'});
      order.addEventListener('change', () => { move(state.sections, i, Math.min(state.sections.length, Math.max(1, Math.trunc(Number(order.value)) || i + 1)) - 1); changed(); });
      order.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); order.blur(); } });
      const grip = el('span', {class: 'app-editor-grip', draggable: 'true', title: '끌어서 섹션 순서 바꾸기', 'aria-hidden': 'true', text: '⠿'});
      grip.addEventListener('dragstart', e => { drag = {list: state.sections, index: i, family: 'section'}; e.dataTransfer.setData('text/plain', section.title); e.dataTransfer.effectAllowed = 'move'; });
      grip.addEventListener('dragend', () => { drag = null; });
      head.prepend(btn(open ? '−' : '+', open ? '섹션 접기' : '섹션 펼치기', () => { if (open) opened.delete(section); else opened.add(section); render(); }), grip, order);
      const card = el('fieldset', {class: 'app-editor-section', 'data-section': i}, el('legend', {text: sectionKind(section)}), head);
      // a dragged section takes this place; a dragged attribute lands in this section even while it is folded
      const accepts = () => drag && (drag.family === 'section' || (drag.family === 'attr' && section.attributes));
      card.addEventListener('dragover', e => { if (accepts()) { e.preventDefault(); card.classList.add('app-editor-drop'); } });
      card.addEventListener('dragleave', () => card.classList.remove('app-editor-drop'));
      card.addEventListener('drop', e => {
        if (!accepts() || e.defaultPrevented) return;
        e.preventDefault();
        if (drag.family === 'section') dropInto(state.sections, i); else dropInto(section.attributes, section.attributes.length);
      });
      if (!open) {
        const items = sectionItems(section);
        if (items.join() !== section.title) card.append(el('p', {class: 'muted app-editor-fold', text: items.slice(0, 6).join(' · ') + (items.length > 6 ? ` 외 ${items.length - 6}개` : '') || '속성 없음'}));
        box.append(card); return;
      }
      if (section.relationship) {
        const rel = (data.relationships || []).find(r => r.key === section.relationship);
        if (!rel) { card.append(el('p', {class: 'error', text: `관계 ${section.relationship}가 없거나 사용 중지되었습니다. 섹션을 삭제하십시오.`})); box.append(card); return; }
        const tlabels = Object.fromEntries(rel.fields.map(f => [f.key, f.label]));
        const list = el('ul', {class: 'app-editor-chips', 'data-relationship-columns': section.relationship});
        section.columns.forEach((k, j) => list.append(chip(tlabels[k] || k, k, section.columns, j, 'rel:' + rel.key)));
        dropZone(list, section.columns, 'rel:' + rel.key);
        const condition = el('textarea', {rows: 2, 'aria-label': '관계 표 조건식 JSON', 'data-relationship-condition': section.relationship},
          section.condition ? JSON.stringify(section.condition) : '');
        condition.addEventListener('change', () => {
          try { const v = condition.value.trim(); if (v) section.condition = JSON.parse(v); else delete section.condition; condition.classList.remove('error'); sync(); }
          catch (e) { condition.classList.add('error'); }
        });
        card.append(el('p', {class: 'muted', text: `${rel.name} → ${rel.target}${rel.many ? ' (여러 건)' : ' (한 건)'} · 컬럼 최대 8개`}), list,
          section.columns.length < 8 ? adder(rel.fields.filter(f => !section.columns.includes(f.key)), '관계 표 컬럼 추가', k => { section.columns.push(k); changed(); }) : null,
          el('label', {text: '조건식 JSON (선택, 대상 레코드 걸러내기)'}, condition));
      } else if (section.related) {
        const select = el('select', {'aria-label': '관련 표'}, ...data.related.filter(r => r.key === section.related || !usedRelated.has(r.key))
          .map(r => el('option', {value: r.key, text: `${r.title} (${r.key})`, selected: r.key === section.related})));
        select.addEventListener('change', () => { section.related = select.value; changed(); });
        card.append(select);
      } else {
        const list = el('ul', {class: 'app-editor-chips'});
        section.attributes.forEach((k, j) => list.append(chip(labels[k] || k, k, section.attributes, j, 'attr')));
        dropZone(list, section.attributes, 'attr');
        card.append(list, adder([...data.attributes, ...data.detail_fields].filter(a => !used.has(a.key)), '섹션에 속성 추가', k => { section.attributes.push(k); changed(); }));
      }
      box.append(card);
    });
    const room = state.sections.length < data.max_sections;
    const freeRelated = data.related.filter(r => !usedRelated.has(r.key));
    const usedRelations = new Set(state.sections.filter(s => s.relationship).map(s => s.relationship));
    const freeRelations = (data.relationships || []).filter(r => !usedRelations.has(r.key) && r.fields.length);
    const search = el('input', {type: 'search', value: sectionFilter, placeholder: '섹션 제목이나 속성 이름', 'aria-label': '섹션 찾기'});
    search.addEventListener('input', () => { sectionFilter = search.value; applyFilter(box); });
    search.addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); });  // not a form submit
    box.append(el('p', {class: 'muted', 'data-section-empty': true, hidden: true, text: '찾는 섹션이 없습니다.'}));
    applyFilter(box);
    const tools = state.sections.length > 1 ? el('div', {class: 'app-editor-tools'}, search,
      btn('모두 펼치기', '모든 섹션 펼치기', () => { state.sections.forEach(x => opened.add(x)); render(); }),
      btn('모두 접기', '모든 섹션 접기', () => { opened = new WeakSet(); render(); })) : null;
    return el('section', {class: 'app-editor-block'}, el('h3', {text: `상세 섹션 (${state.sections.length}/${data.max_sections})`}),
      el('p', {class: 'muted', text: '섹션은 ⠿를 끌거나 순서 번호를 바꿔 옮깁니다. 속성은 접힌 섹션에도 끌어 놓을 수 있고 한 번만 배치합니다.'}), tools, box,
      el('div', {class: 'app-editor-actions'},
        room ? btn('+ 섹션', '속성 섹션 추가', () => addSection({title: '새 섹션', attributes: []}), 'primary') : null,
        room && freeRelated.length ? btn('+ 관련 표', '관련 표 추가', () => addSection({title: freeRelated[0].title, related: freeRelated[0].key}), 'primary') : null,
        room && freeRelations.length ? adder(freeRelations.map(r => ({key: r.key, label: r.name})), '관계 표 추가', k => {
          const r = freeRelations.find(x => x.key === k);
          addSection({title: r.name, relationship: r.key, columns: r.fields.slice(0, 3).map(f => f.key)}); }) : null,
        data.generated ? btn('기본 섹션으로', '상세 섹션을 기본값으로', () => { state.sections = clone(data.default_sections); opened = new WeakSet(); sectionFilter = ''; changed(); }) : null));
  }

  // What to know before a button is hidden: said when it is hidden, and in the (?) beside the choice.
  const BLOCKED = '버튼이 보이지 않고 서버도 처리를 막습니다. 결재함 같은 다른 화면의 같은 버튼과 사람이 보내는 API 요청도 막히며, 관리자도 예외가 아닙니다.';
  const GOES_ON = '예약 작업, 워크플로우, 외부 연계의 자동 처리는 계속됩니다. 일부 역할만 막으려면 숨기지 말고 콘솔의 [역할 관리]에서 역할의 권한을 빼십시오.';
  const FIXED = {
    edit: '수정 버튼에는 숨기기 설정이 없습니다. 수정 권한이 있는 사람에게, 고칠 수 있는 단계에서만 보입니다.',
    create: '등록 버튼에는 숨기기 설정이 없습니다. 등록할 수 있는 사람에게만 보입니다.'};
  const endsStage = m => ((data.stage_ends || {})[m.group] || {})[m.name];
  const stuck = m => {
    const stages = endsStage(m).map(x => `'${x}'`).join(', ');
    return `${stages ? stages + ' 단계를' : '단계를'} 끝내는 버튼입니다. 숨기면 사람이 건을 다음 단계로 넘기지 못합니다.`;
  };
  const buttonName = m => m.label.trim() || m.base.label;
  async function askHide(m, box) {
    const lines = [BLOCKED, GOES_ON, '체크를 풀면 다시 보입니다. [앱 저장]을 눌러야 적용됩니다.'];
    if (endsStage(m)) lines.unshift(stuck(m));
    box.checked = false;  // stays as it was until the answer
    if (!await desk.ask({title: `[${buttonName(m)}] 버튼을 숨기시겠습니까?`, text: lines.join('\n'), verb: '숨기기'})) return;
    m.hidden = true; m.open = true; changed();
    holder.querySelector(`[data-dialog="${m.group}.${m.name}"] [data-dialog-field=hidden]`)?.focus();
  }
  function hideChoice(m) {
    const fixed = FIXED[m.group];
    const box = el('input', {type: 'checkbox', checked: m.hidden, disabled: !!fixed, 'data-dialog-field': 'hidden'});
    box.addEventListener('change', () => { if (box.checked) askHide(m, box); else { m.hidden = false; changed(); } });
    const help = fixed || (endsStage(m) ? stuck(m) + ' ' : '') + BLOCKED + ' ' + GOES_ON;
    return el('div', {class: 'app-editor-hide'}, el('label', {class: 'check'}, box, '화면에서 숨김'),
      el('span', {'data-help-text': help, 'data-help-title': '화면에서 숨김', 'data-help-plain': true, 'data-help-key': `${m.group}.${m.name}`}));
  }

  function renderDialog(m) {
    const groupLabel = Object.fromEntries(GROUPS)[m.group];
    const isChanged = Object.keys(dialogOverride(m)).length > 0;
    const details = el('details', {class: 'app-editor-dialog', 'data-dialog': `${m.group}.${m.name}`, open: m.open || false});
    details.addEventListener('toggle', () => { m.open = details.open; });
    details.append(el('summary', {text: `${groupLabel} · ${m.group === 'create' || m.group === 'edit' ? m.title : m.label} (${m.name})${m.hidden ? (endsStage(m) ? ' · 숨김 (단계를 끝내는 버튼)' : ' · 숨김') : ''}${isChanged ? ' · 변경됨' : ''}`}));
    const text = (field, label, max) => {
      const input = el('input', {value: m[field], maxlength: max, 'aria-label': label, 'data-dialog-field': field});
      input.addEventListener('change', () => { m[field] = input.value; changed(); });
      return el('label', {text: label}, input);
    };
    const row = el('div', {class: 'form-row'});
    if (m.group === 'actions' || m.group === 'commands') row.append(text('label', '이름', 100));
    if (m.group !== 'actions') row.append(text('title', '제목', 100));
    if (m.group !== 'edit') row.append(text('note', '안내 문구', 500));
    details.append(row);
    details.append(hideChoice(m));
    if (m.inputs.length) {
      const body = el('tbody');
      m.inputs.forEach((f, i) => {
        const label = el('input', {value: f.label, maxlength: 100, 'aria-label': f.key + ' 이름'});
        label.addEventListener('change', () => { f.label = label.value; changed(); });
        const help = el('input', {value: f.help, maxlength: 300, 'aria-label': f.key + ' 도움말'});
        help.addEventListener('change', () => { f.help = help.value; changed(); });
        const req = el('input', {type: 'checkbox', checked: f.required, disabled: f.drequired || f.type === 'checkbox', 'aria-label': f.key + ' 필수'});
        req.addEventListener('change', () => { f.required = req.checked; if (f.required) f.hidden = false; changed(); });
        const hid = el('input', {type: 'checkbox', checked: f.hidden, disabled: f.required, 'aria-label': f.key + ' 숨김'});
        hid.addEventListener('change', () => { f.hidden = hid.checked; changed(); });
        const tr = el('tr', {draggable: 'true', 'data-input': f.key},
          el('td', {}, el('code', {text: f.key})), el('td', {}, label), el('td', {}, help), el('td', {}, req), el('td', {}, hid),
          el('td', {}, btn('▲', f.key + ' 위로', () => { move(m.inputs, i, i - 1); m.open = true; changed(); }), btn('▼', f.key + ' 아래로', () => { move(m.inputs, i, i + 1); m.open = true; changed(); })));
        tr.addEventListener('dragstart', e => { drag = {list: m.inputs, index: i, family: 'input'}; e.dataTransfer.setData('text/plain', f.key); });
        tr.addEventListener('dragover', e => { if (drag && drag.list === m.inputs) e.preventDefault(); });
        tr.addEventListener('drop', e => { e.preventDefault(); if (drag && drag.list === m.inputs) { m.open = true; dropInto(m.inputs, i); } });
        body.append(tr);
      });
      details.append(el('div', {class: 'table-wrap'}, el('table', {}, el('thead', {}, el('tr', {}, ...['키', '이름', '도움말', '필수', '숨김', '순서'].map(h => el('th', {text: h})))), body)));
    }
    details.append(btn('기본값으로', '이 대화상자를 기본값으로', () => { Object.assign(m, dialogModel(m.group, m.name, {}), {open: true}); changed(); }));
    return details;
  }

  function renderDialogs() {
    if (!data.generated) return null;
    return el('section', {class: 'app-editor-block'}, el('h3', {text: '처리 대화상자'}),
      el('p', {class: 'muted', text: '이름·안내·입력 순서·도움말을 바꾸고 선택 입력을 필수로 올리거나 숨깁니다. 업무 명령이 요구하는 입력(필수 고정)은 바꿀 수 없습니다.'}),
      ...state.dialogs.map(renderDialog));
  }

  const previewBox = el('section', {class: 'app-editor-block app-editor-preview', 'data-preview': true, 'aria-live': 'polite'});
  function renderPreview() {
    previewBox.replaceChildren(el('h3', {text: '미리보기'}), ...boardPreview(),
      el('p', {class: 'muted', text: '목록'}), el('div', {class: 'table-wrap'}, el('table', {}, el('thead', {}, el('tr', {}, ...state.cols.map(k => el('th', {text: labels[k] || k})))))),
      el('p', {class: 'muted', text: '상세'}),
      el('div', {class: 'app-editor-preview-grid', 'data-columns': data.generated ? state.layout.columns : 1}, ...state.sections.map(s => el('div', {class: 'app-editor-preview-section', 'data-width': s.width}, el('strong', {text: s.title || '(제목 없음)'}),
        el('p', {text: s.relationship ? `관계 표 · ${((data.relationships || []).find(r => r.key === s.relationship) || {}).name || s.relationship} (${s.columns.length}개 컬럼)`
          : s.related ? `관련 표 · ${related[s.related] || s.related}` : (s.attributes.map(k => labels[k] || k).join(' · ') || '속성 없음')})))));
  }

  function renderHistory() {
    if (!data.history.length) return null;
    const body = el('tbody');
    for (const h of data.history) {
      body.append(el('tr', {}, el('td', {text: 'v' + (h.version ?? '')}), el('td', {text: h.at}), el('td', {text: h.actor}), el('td', {text: h.reason}),
        el('td', {}, btn('불러오기', `v${h.version} 불러오기`, () => {
          area('list_columns').value = JSON.stringify(h.list_columns); area('sections').value = JSON.stringify(h.sections);
          area('layout').value = JSON.stringify(h.layout || {});
          if (data.generated) area('dialogs').value = JSON.stringify(h.dialogs || {});
          if (load()) { sync(); render(); notice.textContent = `v${h.version} 구성을 불러왔습니다. '앱 저장'을 눌러야 적용됩니다.`; }
        }))));
    }
    return el('section', {class: 'app-editor-block'}, el('h3', {text: '저장 이력'}),
      el('div', {class: 'table-wrap'}, el('table', {}, el('thead', {}, el('tr', {}, ...['버전', '저장 시각', '저장한 사람', '사유', ''].map(h => el('th', {text: h})))), body)));
  }

  const notice = el('p', {class: 'muted', role: 'status'});
  function render() {
    if (!state) { holder.replaceChildren(el('p', {class: 'error', text: '고급 JSON 형식이 올바르지 않아 편집기를 열 수 없습니다. JSON을 고친 뒤 다시 시도하십시오.'})); return; }
    renderPreview();
    holder.replaceChildren(notice, el('div', {class: 'app-editor-grid'}, el('div', {}, renderColumns(), renderLayout(), renderBoard(), renderSections(), renderDialogs()), el('div', {}, previewBox, renderHistory())));
  }

  for (const name of ['list_columns', 'sections', 'dialogs', 'layout']) {
    area(name)?.addEventListener('change', () => { if (load()) { sync(); } else state = null; render(); });
  }
  // a field the browser refuses must be visible: a filtered-out section with an empty title would block saving silently
  holder.addEventListener('invalid', () => holder.querySelectorAll('[data-section][hidden]').forEach(card => { card.hidden = false; }), true);
  if (load()) sync();
  render();
})();
