/* Traffic Core — SPA клиент поверх асинхронного FastAPI REST API + Cytoscape.js */

const STATE = {
  screen: 'sn',
  snMeta: { groups: [], relations: [], concepts: [] },
  snSelectedGroups: new Set(),
  snCy: null,
  framesMeta: { classes: [], instances: [], slots: [] },
  framesSelectedId: null,
  framesGraphScope: 'classes_selected',
  framesCy: null,
  scList: { scenarios: [], runs: [], active_session: null },
  scSchema: null,
  scCy: null,
  rulesData: { rules: [], last_trace: [], last_conflicts: [] },
};

const GROUP_COLORS = [
  '#2563EB', // Синий — Цели и показатели
  '#16A34A', // Зелёный — Информационные объекты
  '#EA580C', // Оранжевый — Физические объекты
  '#9333EA', // Фиолетовый — Бизнес-процессы и операции
  '#DB2777', // Малиновый — Роли и участники
  '#DC2626', // Красный — Бизнес-правила и ограничения
  '#CA8A04', // Золотисто-янтарный — Система, модули, внешние системы
];

const GROUP_COLOR_BY_QNAME = {
  'sn:GroupGoalMetric': '#2563EB',
  'sn:GroupInfoObject': '#16A34A',
  'sn:GroupPhysicalObject': '#EA580C',
  'sn:GroupProcess': '#9333EA',
  'sn:GroupRole': '#DB2777',
  'sn:GroupRuleConstraint': '#DC2626',
  'sn:GroupSystemModule': '#CA8A04',
};

function getGroupColor(qname, idx = 0) {
  return GROUP_COLOR_BY_QNAME[qname] || GROUP_COLORS[idx % GROUP_COLORS.length];
}

let pendingRequests = 0;

function setLoading(delta) {
  pendingRequests = Math.max(0, pendingRequests + delta);
  const el = document.getElementById('global-loader');
  if (el) el.classList.toggle('visible', pendingRequests > 0);
}

function toast(message, type = 'info') {
  const box = document.getElementById('toast-container');
  const item = document.createElement('div');
  item.className = `toast ${type}`;
  item.textContent = message;
  box.appendChild(item);
  setTimeout(() => item.remove(), 4500);
}

function esc(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

async function apiFetch(url, options = {}, timeoutMs = 25000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  setLoading(1);
  try {
    const resp = await fetch(url, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...(options.headers || {}),
      },
      signal: controller.signal,
    });
    const text = await resp.text();
    let data;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = text;
    }
    if (!resp.ok) {
      const msg = (data && data.detail) ? data.detail : `Ошибка HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return data;
  } catch (err) {
    if (err.name === 'AbortError') {
      throw new Error(`Таймаут запроса (${Math.round(timeoutMs / 1000)} с): ${url}`);
    }
    throw err;
  } finally {
    clearTimeout(timer);
    setLoading(-1);
  }
}

/* ================================================================ */
/* МОДАЛЬНОЕ ОКНО И ПАНЕЛЬ «ЧТО ИЗМЕНИЛОСЬ»                         */
/* ================================================================ */
function openModal(title, htmlContent) {
  document.getElementById('modal-title').textContent = title;
  const body = document.getElementById('modal-body');
  body.innerHTML = htmlContent;
  document.getElementById('modal-backdrop').classList.add('open');
  enhanceAllSelects(body);
}

/* ================================================================ */
/* SEARCHABLE COMBOBOX (ПОДСТРОКА + НЕЧЁТКИЙ СКОРИНГ + <mark>)      */
/* ================================================================ */
function fuzzyScore(text, query) {
  const t = text.toLowerCase();
  const q = query.trim().toLowerCase();
  if (!q) return { score: 1, matchIdx: -1, matchLen: 0 };

  const idx = t.indexOf(q);
  if (idx !== -1) {
    // Точное вхождение подслова: чем раньше — тем выше приоритет
    return { score: 1000 - idx, matchIdx: idx, matchLen: q.length };
  }

  // Лёгкий нечёткий скоринг: подпоследовательность + пересечение биграмм
  let qi = 0;
  for (let ti = 0; ti < t.length && qi < q.length; ti++) {
    if (t[ti] === q[qi]) qi++;
  }
  const subseqScore = qi === q.length ? 200 : 0;

  let bigramHits = 0;
  if (q.length >= 2) {
    for (let i = 0; i < q.length - 1; i++) {
      if (t.includes(q.slice(i, i + 2))) bigramHits++;
    }
  }
  const bigramRatio = q.length >= 2 ? bigramHits / (q.length - 1) : 0;
  if (subseqScore > 0 || bigramRatio >= 0.5) {
    return { score: subseqScore + Math.round(bigramRatio * 100), matchIdx: -1, matchLen: 0 };
  }
  return { score: 0, matchIdx: -1, matchLen: 0 };
}

function highlightMatch(text, matchIdx, matchLen) {
  if (matchIdx < 0 || matchLen <= 0) return esc(text);
  return esc(text.slice(0, matchIdx)) +
    '<mark>' + esc(text.slice(matchIdx, matchIdx + matchLen)) + '</mark>' +
    esc(text.slice(matchIdx + matchLen));
}

function enhanceSelect(selectEl) {
  if (!selectEl || selectEl.dataset.cbEnhanced === '1') {
    if (selectEl && selectEl._cbRefresh) selectEl._cbRefresh();
    return;
  }
  selectEl.dataset.cbEnhanced = '1';
  selectEl.style.display = 'none';

  const wrap = document.createElement('div');
  wrap.className = 'cb-wrap';
  wrap.innerHTML = `
    <div class="cb-input-row">
      <input type="text" class="cb-input" autocomplete="off" placeholder="Поиск и выбор…" />
      <span class="cb-chevron">▼</span>
    </div>
    <div class="cb-dropdown"></div>
  `;
  selectEl.parentNode.insertBefore(wrap, selectEl.nextSibling);

  const input = wrap.querySelector('.cb-input');
  const dropdown = wrap.querySelector('.cb-dropdown');
  let highlightedIdx = 0;
  let visibleOptions = [];

  function getOptions() {
    return Array.from(selectEl.options).map(o => ({ value: o.value, label: o.textContent || o.value }));
  }

  function syncInputFromSelect() {
    const selOpt = selectEl.options[selectEl.selectedIndex];
    input.value = selOpt ? (selOpt.textContent || selOpt.value) : '';
  }

  function renderDropdown(query) {
    const opts = getOptions();
    const scored = opts
      .map(o => ({ ...o, ...fuzzyScore(o.label, query) }))
      .filter(o => o.score > 0)
      .sort((a, b) => b.score - a.score);

    visibleOptions = scored;
    highlightedIdx = Math.min(highlightedIdx, Math.max(0, scored.length - 1));

    if (!scored.length) {
      dropdown.innerHTML = `<div class="cb-empty">Ничего не найдено</div>`;
      return;
    }

    dropdown.innerHTML = scored.map((o, idx) => {
      const selCls = o.value === selectEl.value ? 'selected' : '';
      const hiCls = idx === highlightedIdx ? 'highlighted' : '';
      return `<div class="cb-option ${selCls} ${hiCls}" data-idx="${idx}" data-val="${esc(o.value)}">${highlightMatch(o.label, o.matchIdx, o.matchLen)}</div>`;
    }).join('');

    dropdown.querySelectorAll('.cb-option').forEach(el => {
      el.onmousedown = e => {
        e.preventDefault();
        pickOption(el.dataset.val);
      };
    });
  }

  function pickOption(val) {
    selectEl.value = val;
    syncInputFromSelect();
    dropdown.classList.remove('open');
    selectEl.dispatchEvent(new Event('change', { bubbles: true }));
  }

  input.onfocus = () => {
    input.select();
    highlightedIdx = 0;
    renderDropdown('');
    dropdown.classList.add('open');
  };

  input.oninput = () => {
    highlightedIdx = 0;
    renderDropdown(input.value);
    dropdown.classList.add('open');
  };

  input.onkeydown = e => {
    if (!dropdown.classList.contains('open')) {
      if (e.key === 'ArrowDown' || e.key === 'Enter') {
        renderDropdown('');
        dropdown.classList.add('open');
        e.preventDefault();
      }
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (visibleOptions.length) {
        highlightedIdx = (highlightedIdx + 1) % visibleOptions.length;
        renderDropdown(input.value);
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (visibleOptions.length) {
        highlightedIdx = (highlightedIdx - 1 + visibleOptions.length) % visibleOptions.length;
        renderDropdown(input.value);
      }
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (visibleOptions[highlightedIdx]) {
        pickOption(visibleOptions[highlightedIdx].value);
      }
    } else if (e.key === 'Escape') {
      dropdown.classList.remove('open');
      syncInputFromSelect();
    }
  };

  input.onblur = () => {
    setTimeout(() => {
      dropdown.classList.remove('open');
      syncInputFromSelect();
    }, 140);
  };

  selectEl._cbRefresh = () => {
    syncInputFromSelect();
  };
  syncInputFromSelect();
}

function enhanceAllSelects(root = document) {
  root.querySelectorAll('select').forEach(enhanceSelect);
}

function closeModal() {
  document.getElementById('modal-backdrop').classList.remove('open');
}

const REPORT_HISTORY = [];

function renderReport(report) {
  const body = document.getElementById('changes-drawer-body');
  const drawer = document.getElementById('changes-drawer');
  if (!report) {
    REPORT_HISTORY.length = 0;
    body.innerHTML = `<div class="muted-empty">Выполните любое изменение БЗ или запуск вывода — здесь появятся diff триплетов, статус SHACL, ризонер owlrl, демоны и журнал аудита.</div>`;
    return;
  }

  // Автоматически раскрываем панель «Что изменилось» при получении нового отчёта
  if (drawer) drawer.classList.remove('hidden');

  const ts = new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  REPORT_HISTORY.unshift({
    ts,
    ok: Boolean(report.ok),
    action: report.action || 'Операция',
    message: report.message || '',
    added: (report.added_triples || []).length,
    removed: (report.removed_triples || []).length,
  });
  if (REPORT_HISTORY.length > 12) REPORT_HISTORY.pop();

  const statusBadge = report.ok
    ? `<span class="badge badge-green">Успешно</span>`
    : `<span class="badge badge-red">Отклонено</span>`;

  let html = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
      <strong>${esc(report.action || 'Операция')}</strong>
      ${statusBadge}
    </div>
    <div style="font-size:12px;color:var(--text);">${esc(report.message || '')}</div>
  `;

  if (report.suggest_frame) {
    const sf = report.suggest_frame;
    html += `
      <div style="padding:10px;background:var(--primary-soft);border:1px solid #bfdbfe;border-radius:8px;">
        <div style="font-size:11.5px;margin-bottom:6px;">Создать связанный фрейм-прототип для <strong>${esc(sf.concept_id)}</strong>?</div>
        <button class="btn btn-primary btn-sm" id="btn-suggest-frame">Создать фрейм ${esc(sf.suggested_frame_id)}</button>
      </div>
    `;
  }

  const added = report.added_triples || [];
  const removed = report.removed_triples || [];
  if (added.length || removed.length) {
    html += `
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Изменения триплетов (+${added.length} / −${removed.length})</div>
        <div class="diff-box">${added.map(t => `<div class="diff-add">+ ${esc(t)}</div>`).join('')}${removed.map(t => `<div class="diff-rem">− ${esc(t)}</div>`).join('')}</div>
      </div>
    `;
  }

  if (report.shacl) {
    const ok = report.shacl.conforms;
    const viols = report.shacl.violations || [];
    html += `
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">SHACL: ${ok ? '<span class="badge badge-green">Валидно</span>' : `<span class="badge badge-red">Нарушений: ${viols.length}</span>`}</div>
        ${viols.length ? `<div class="diff-box">${viols.map(v => `• ${esc(v.focus_node || '')}: ${esc(v.message || '')}`).join('\n')}</div>` : ''}
      </div>
    `;
  }

  if (report.demons && report.demons.length) {
    html += `
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Демоны (${report.demons.length})</div>
        <div class="diff-box">${report.demons.map(d => `• [${esc(d.kind || d.demon || '')}] ${esc(d.message || d.detail || JSON.stringify(d))}`).join('\n')}</div>
      </div>
    `;
  }

  if (report.reasoner && report.reasoner.length) {
    html += `
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Ризонер owlrl (${report.reasoner.length})</div>
        <div class="diff-box">${report.reasoner.slice(0, 10).map(r => `• ${esc(r.instance)} → ${esc(r.inferred_class)}`).join('\n')}</div>
      </div>
    `;
  }

  const inf = report.inference;
  if (inf && ((inf.fired_rules && inf.fired_rules.length) || (inf.added_conclusions && inf.added_conclusions.length))) {
    html += `
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Прямой вывод (правил: ${(inf.fired_rules || []).length}, фактов: ${(inf.added_conclusions || []).length})</div>
        <div class="diff-box">${(inf.added_conclusions || []).slice(0, 12).map(c => `+ ${esc(typeof c === 'string' ? c : JSON.stringify(c))}`).join('\n')}</div>
      </div>
    `;
  }

  if (REPORT_HISTORY.length > 1) {
    html += `
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">История операций (${REPORT_HISTORY.length})</div>
        <div class="diff-box">${REPORT_HISTORY.map(h => `${esc(h.ts)} [${h.ok ? '✓' : '✕'}] ${esc(h.action)} (+${h.added}/−${h.removed})`).join('\n')}</div>
      </div>
    `;
  }

  body.innerHTML = html;

  const btnSf = document.getElementById('btn-suggest-frame');
  if (btnSf && report.suggest_frame) {
    btnSf.onclick = () => {
      switchScreen('frames');
      openAddPrototypeModal(report.suggest_frame);
    };
  }
}

/* ================================================================ */
/* НАВИГАЦИЯ ПО ЭКРАНАМ                                             */
/* ================================================================ */
function switchScreen(screenId) {
  STATE.screen = screenId;
  document.querySelectorAll('#main-tabs .nav-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.screen === screenId);
  });
  document.querySelectorAll('.screen').forEach(sec => {
    sec.classList.toggle('active', sec.id === `screen-${screenId}`);
  });
  if (screenId === 'sn' && STATE.snCy) setTimeout(() => { STATE.snCy.resize(); STATE.snCy.fit(undefined, 36); }, 60);
  if (screenId === 'frames') {
    loadFramesScreen();
  }
  if (screenId === 'scenarios') {
    loadScenariosScreen();
  }
  if (screenId === 'rules') {
    loadRulesScreen();
  }
}

function toggleFullscreen(wrapperId, cyInstance) {
  const el = document.getElementById(wrapperId);
  el.classList.toggle('fullscreen');
  setTimeout(() => {
    if (cyInstance) {
      cyInstance.resize();
      cyInstance.fit(undefined, 40);
    }
  }, 80);
}

/* ================================================================ */
/* ЭКРАН 1: СЕМАНТИЧЕСКАЯ СЕТЬ                                      */
/* ================================================================ */
async function loadSNMeta() {
  STATE.snMeta = await apiFetch('/api/sn/meta');
  const chips = document.getElementById('sn-group-chips');
  chips.innerHTML = '';
  STATE.snSelectedGroups.clear();

  STATE.snMeta.groups.forEach((g, idx) => {
    const color = getGroupColor(g.qname, idx);
    g._color = color;

    const chip = document.createElement('button');
    chip.className = 'chip active';
    chip.dataset.group = g.qname;
    chip.innerHTML = `<span class="legend-dot" style="background:${color}"></span>${esc(g.label)}`;
    chip.onclick = () => {
      if (STATE.snSelectedGroups.has(g.qname)) {
        STATE.snSelectedGroups.delete(g.qname);
        chip.classList.remove('active');
      } else {
        STATE.snSelectedGroups.add(g.qname);
        chip.classList.add('active');
      }
      refreshSNGraph();
    };
    STATE.snSelectedGroups.add(g.qname);
    chips.appendChild(chip);
  });

  const startSel = document.getElementById('sn-path-start');
  const endSel = document.getElementById('sn-path-end');
  const opts = STATE.snMeta.concepts.map(c => `<option value="${esc(c.qname)}">${esc(c.label)} (${esc(c.qname)})</option>`).join('');
  startSel.innerHTML = opts;
  endSel.innerHTML = opts;
  if (STATE.snMeta.concepts.length > 1) endSel.selectedIndex = 1;
  enhanceAllSelects(document.getElementById('screen-sn'));

  function syncPathBtnState() {
    const btn = document.getElementById('btn-sn-find-path');
    if (!btn) return;
    const s = startSel.value;
    const e = endSel.value;
    btn.disabled = !s || !e || s === e;
    btn.title = s === e ? 'Выберите два разных понятия' : '';
  }
  startSel.onchange = syncPathBtnState;
  endSel.onchange = syncPathBtnState;
  syncPathBtnState();
}

async function refreshSNGraph() {
  const groups = Array.from(STATE.snSelectedGroups);
  const data = await apiFetch('/api/sn/graph', {
    method: 'POST',
    body: JSON.stringify({ groups }),
  });

  const groupColorMap = {};
  STATE.snMeta.groups.forEach(g => { groupColorMap[g.qname] = g._color || '#2563eb'; });

  const elements = [];
  (data.nodes || []).forEach(n => {
    const id = n.id || n.qname;
    const color = groupColorMap[n.group || n.group_qname] || '#2563eb';
    elements.push({
      data: { id, label: n.label || id, color, group: n.group_label || '' },
    });
  });
  (data.edges || []).forEach((e, idx) => {
    elements.push({
      data: {
        id: `e_${idx}_${e.source}_${e.target}`,
        source: e.source,
        target: e.target,
        label: e.relation_label || e.relation || '',
      },
    });
  });

  if (STATE.snCy) STATE.snCy.destroy();
  STATE.snCy = cytoscape({
    container: document.getElementById('cy-sn'),
    elements,
    style: [
      {
        selector: 'node',
        style: {
          'background-color': 'data(color)',
          'label': 'data(label)',
          'color': '#0f172a',
          'font-family': 'JetBrains Mono, monospace',
          'font-size': 11,
          'font-weight': 600,
          'text-valign': 'bottom',
          'text-margin-y': 6,
          'text-wrap': 'wrap',
          'text-max-width': '130px',
          'text-outline-color': '#ffffff',
          'text-outline-width': 2.5,
          'text-outline-opacity': 1,
          'width': 28,
          'height': 28,
          'border-width': 2,
          'border-color': '#ffffff',
        },
      },
      {
        selector: 'node:selected',
        style: {
          'border-width': 3,
          'border-color': '#0f172a',
          'width': 28,
          'height': 28,
        },
      },
      {
        selector: 'edge',
        style: {
          'width': 1.8,
          'line-color': '#94a3b8',
          'target-arrow-color': '#64748b',
          'target-arrow-shape': 'triangle',
          'curve-style': 'bezier',
          'label': 'data(label)',
          'font-family': 'JetBrains Mono, monospace',
          'font-size': 9.5,
          'min-zoomed-font-size': 9,
          'color': '#334155',
          'text-outline-color': '#ffffff',
          'text-outline-width': 2.5,
          'text-outline-opacity': 1,
          'text-rotation': 'autorotate',
        },
      },
      {
        selector: '.faded',
        style: {
          'opacity': 0.18,
        },
      },
      {
        selector: 'node.highlight',
        style: {
          'opacity': 1,
        },
      },
      {
        selector: 'edge.highlight',
        style: {
          'line-color': '#2563eb',
          'target-arrow-color': '#2563eb',
          'width': 3,
          'opacity': 1,
        },
      },
    ],
    layout: {
      name: 'cose',
      animate: false,
      numIter: 250,
      randomize: false,
      nodeDimensionsIncludeLabels: true,
      nodeRepulsion: 20000,
      idealEdgeLength: 165,
      edgeElasticity: 120,
      padding: 44,
      spacingFactor: 1.5,
    },
  });

  STATE.snCy.on('tap', 'node', evt => {
    const node = evt.target;
    STATE.snCy.elements().addClass('faded').removeClass('highlight');
    node.closedNeighborhood().removeClass('faded').addClass('highlight');
    loadConceptCard(node.id());
  });
  STATE.snCy.on('tap', evt => {
    if (evt.target === STATE.snCy) {
      STATE.snCy.elements().removeClass('faded highlight');
    }
  });
}

async function loadConceptCard(conceptId) {
  setSubtab('sn-subtabs', 'sn-card', ['sn-tab-card', 'sn-tab-path', 'sn-tab-sparql', 'sn-tab-val']);
  const card = await apiFetch(`/api/sn/concept/${encodeURIComponent(conceptId)}`);
  const box = document.getElementById('sn-tab-card');

  const outList = card.outgoing_relations || card.outgoing || [];
  const inList = card.incoming_relations || card.incoming || [];
  const inhProps = card.inherited_properties || card.inherited_outgoing || [];
  const framesList = card.linked_frames || card.mapped_frames || [];

  const ownRels = outList.map(r => `<tr><td>${esc(r.relation_label || r.relation)}</td><td><a href="#" class="sn-link" data-id="${esc(r.target)}">${esc(r.target_label || r.target)}</a></td></tr>`).join('');
  const inRels = inList.map(r => `<tr><td><a href="#" class="sn-link" data-id="${esc(r.source)}">${esc(r.source_label || r.source)}</a></td><td>${esc(r.relation_label || r.relation)}</td></tr>`).join('');
  const inhRows = inhProps.map(r => `<tr><td>${esc(r.property || r.relation_label || r.relation || '')}</td><td><span class="badge badge-slate">от ${esc(r.from_label || r.from_ancestor_label || r.from_ancestor || '')}</span></td></tr>`).join('');
  const frames = framesList.map(f => `<button class="btn btn-sm btn-primary jump-frame" data-id="${esc(f.qname || f)}">${esc(f.label || f.qname || f)}</button>`).join(' ');

  box.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;">
      <div>
        <div style="font-size:14px;font-weight:700;">${esc(card.label)}</div>
        <div style="font-size:11.5px;color:var(--text-soft);">${esc(card.qname)} · <span class="badge badge-indigo">${esc(card.group_label || card.group_qname)}</span></div>
      </div>
      ${card.comment ? `<div style="font-size:12px;color:var(--text-muted);">${esc(card.comment)}</div>` : ''}
      ${frames ? `<div><div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Связанные фреймы:</div><div class="toolbar">${frames}</div></div>` : ''}
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Исходящие связи (${outList.length})</div>
        ${ownRels ? `<div class="table-wrap"><table><thead><tr><th>Отношение</th><th>Цель</th></tr></thead><tbody>${ownRels}</tbody></table></div>` : `<div class="muted-empty">Нет исходящих связей</div>`}
      </div>
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Входящие связи (${inList.length})</div>
        ${inRels ? `<div class="table-wrap"><table><thead><tr><th>Источник</th><th>Отношение</th></tr></thead><tbody>${inRels}</tbody></table></div>` : `<div class="muted-empty">Нет входящих связей</div>`}
      </div>
      ${inhRows ? `
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Унаследовано по isA (${inhProps.length})</div>
        <div class="table-wrap"><table><thead><tr><th>Свойство</th><th>Источник</th></tr></thead><tbody>${inhRows}</tbody></table></div>
      </div>` : ''}
    </div>
  `;

  box.querySelectorAll('.sn-link').forEach(a => {
    a.onclick = e => { e.preventDefault(); loadConceptCard(a.dataset.id); };
  });
  box.querySelectorAll('.jump-frame').forEach(btn => {
    btn.onclick = () => {
      switchScreen('frames');
      loadFrameCard(btn.dataset.id);
    };
  });
}

/* ================================================================ */
/* ЭКРАН 2: ФРЕЙМЫ                                                  */
/* ================================================================ */
let framesLoaded = false;

async function loadFramesScreen(force = false) {
  if (!framesLoaded || force) {
    framesLoaded = true;
    await loadFramesMeta();
    await refreshFramesGraph();
  } else if (STATE.framesCy) {
    setTimeout(() => { STATE.framesCy.resize(); STATE.framesCy.fit(undefined, 36); }, 60);
  }
}

async function loadFramesMeta() {
  STATE.framesMeta = await apiFetch('/api/frames/meta');
  const sel = document.getElementById('frames-class-filter');
  sel.innerHTML = `<option value="">Все классы (${STATE.framesMeta.instances.length} экз.)</option>` +
    STATE.framesMeta.classes.map(c => `<option value="${esc(c.qname)}">${esc(c.label)} (${esc(c.qname)})</option>`).join('');
  enhanceAllSelects(document.getElementById('screen-frames'));
  renderFramesLists();
}

function getInstanceTone(inst) {
  const cls = (inst.types || []).join(' ').toLowerCase();
  if (cls.includes('defect')) return 'tone-defect';
  if (cls.includes('simulationrun')) return 'tone-run';
  if (cls.includes('bound')) return 'tone-bound';
  if (cls.includes('router') || cls.includes('component')) return 'tone-component';
  return 'tone-other';
}

function renderFramesLists() {
  const filterClass = document.getElementById('frames-class-filter').value;
  const q = document.getElementById('frames-search').value.trim().toLowerCase();

  // Карточки экземпляров
  const instBox = document.getElementById('frames-instances-list');
  const filteredInst = STATE.framesMeta.instances.filter(inst => {
    if (filterClass && !(inst.types || []).includes(filterClass) && !(inst.inferred_types || []).includes(filterClass)) {
      return false;
    }
    if (q) {
      const hay = `${inst.label} ${inst.qname} ${(inst.types || []).join(' ')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filteredInst.length) {
    instBox.innerHTML = `<div class="muted-empty">Экземпляры не найдены.</div>`;
  } else {
    instBox.innerHTML = filteredInst.map(inst => {
      const tone = getInstanceTone(inst);
      const active = STATE.framesSelectedId === inst.qname ? 'active' : '';
      const badges = (inst.badges || []).map(b => `<span class="badge badge-${esc(b.tone || 'slate')}">${esc(b.label)}</span>`).join('');
      const typeLabel = (inst.type_labels && inst.type_labels[0]) || (inst.types && inst.types[0]) || 'Экземпляр';
      return `
        <div class="instance-card ${tone} ${active}" data-id="${esc(inst.qname)}">
          <div class="instance-card-top">
            <div class="instance-title">${esc(inst.label)}</div>
          </div>
          <div class="instance-sub">${esc(inst.qname)} · ${esc(typeLabel)}</div>
          ${badges ? `<div class="badge-row">${badges}</div>` : ''}
        </div>
      `;
    }).join('');
    instBox.querySelectorAll('.instance-card').forEach(card => {
      card.onclick = () => loadFrameCard(card.dataset.id);
    });
  }

  // Список классов
  const clsBox = document.getElementById('frames-classes-list');
  const filteredCls = STATE.framesMeta.classes.filter(c => {
    if (!q) return true;
    return `${c.label} ${c.qname}`.toLowerCase().includes(q);
  });
  clsBox.innerHTML = filteredCls.map(c => {
    const active = STATE.framesSelectedId === c.qname ? 'active' : '';
    return `
      <div class="class-item ${active}" data-id="${esc(c.qname)}">
        <div class="instance-title">${esc(c.label)}</div>
        <div class="instance-sub">${esc(c.qname)}${c.parent ? ` · AKO → ${esc(c.parent)}` : ''}</div>
      </div>
    `;
  }).join('');
  clsBox.querySelectorAll('.class-item').forEach(item => {
    item.onclick = () => loadFrameCard(item.dataset.id);
  });
}

async function refreshFramesGraph() {
  const data = await apiFetch('/api/frames/graph');
  const filterClass = document.getElementById('frames-class-filter').value;
  const scope = STATE.framesGraphScope || 'classes_selected';

  const allNodes = data.nodes || [];
  const allEdges = data.edges || [];

  // Определяем родительский класс для каждого экземпляра (по рёбрам rdf:type / instance_of)
  const instParentClass = {};
  const classNodesMap = {};
  allNodes.forEach(n => {
    const id = n.id || n.qname;
    if (n.kind !== 'instance') {
      classNodesMap[id] = n;
    }
  });
  allEdges.forEach(e => {
    if (!classNodesMap[e.source] && classNodesMap[e.target] && !instParentClass[e.source]) {
      instParentClass[e.source] = e.target;
    }
  });

  // Отбираем видимые узлы в зависимости от режима
  const visibleNodeIds = new Set();
  const usedClusters = new Set();

  allNodes.forEach(n => {
    const id = n.id || n.qname;
    const isClass = Boolean(classNodesMap[id]);
    if (isClass) {
      visibleNodeIds.add(id);
    } else if (scope === 'all_clusters') {
      visibleNodeIds.add(id);
      if (instParentClass[id]) usedClusters.add(instParentClass[id]);
    } else if (filterClass && instParentClass[id] === filterClass) {
      visibleNodeIds.add(id);
      usedClusters.add(filterClass);
    }
  });

  const elements = [];
  // Compound-контейнеры кластеров для экземпляров
  usedClusters.forEach(clsId => {
    const clsNode = classNodesMap[clsId];
    elements.push({
      data: {
        id: `cluster_${clsId}`,
        label: `Кластер: ${(clsNode && clsNode.label) || clsId}`,
        isCluster: 'yes',
      },
    });
  });

  allNodes.forEach(n => {
    const id = n.id || n.qname;
    if (!visibleNodeIds.has(id)) return;
    const isClass = Boolean(classNodesMap[id]);
    const parentCluster = (!isClass && instParentClass[id] && usedClusters.has(instParentClass[id]))
      ? `cluster_${instParentClass[id]}`
      : undefined;
    elements.push({
      data: {
        id,
        label: n.label || n.qname || id,
        color: isClass ? '#4f46e5' : '#2563eb',
        shape: isClass ? 'round-rectangle' : 'ellipse',
        ...(parentCluster ? { parent: parentCluster } : {}),
      },
    });
  });

  allEdges.forEach((e, idx) => {
    if (!visibleNodeIds.has(e.source) || !visibleNodeIds.has(e.target)) return;
    elements.push({
      data: {
        id: `fe_${idx}`,
        source: e.source,
        target: e.target,
        label: e.label || e.relation || '',
        inferred: e.inferred ? 'yes' : 'no',
      },
    });
  });

  if (STATE.framesCy) STATE.framesCy.destroy();
  STATE.framesCy = cytoscape({
    container: document.getElementById('cy-frames'),
    elements,
    style: [
      {
        selector: 'node[isCluster="yes"]',
        style: {
          'background-color': '#f1f5f9',
          'background-opacity': 0.75,
          'border-color': '#94a3b8',
          'border-width': 1.5,
          'border-style': 'dashed',
          'shape': 'round-rectangle',
          'padding': '18px',
          'label': 'data(label)',
          'font-family': 'JetBrains Mono, monospace',
          'font-size': 11,
          'font-weight': 700,
          'color': '#334155',
          'text-valign': 'top',
          'text-halign': 'center',
          'text-margin-y': -6,
        },
      },
      {
        selector: 'node[isCluster!="yes"]',
        style: {
          'background-color': 'data(color)',
          'shape': 'data(shape)',
          'label': 'data(label)',
          'color': '#0f172a',
          'font-family': 'JetBrains Mono, monospace',
          'font-size': 11,
          'font-weight': 600,
          'text-valign': 'bottom',
          'text-margin-y': 6,
          'text-wrap': 'wrap',
          'text-max-width': '140px',
          'text-outline-color': '#ffffff',
          'text-outline-width': 2.5,
          'text-outline-opacity': 1,
          'width': 32,
          'height': 32,
          'border-width': 2,
          'border-color': '#ffffff',
        },
      },
      {
        selector: 'edge',
        style: {
          'width': 1.6,
          'line-color': '#94a3b8',
          'target-arrow-color': '#64748b',
          'target-arrow-shape': 'triangle',
          'curve-style': 'bezier',
          'label': 'data(label)',
          'font-family': 'JetBrains Mono, monospace',
          'font-size': 9.5,
          'min-zoomed-font-size': 9,
          'color': '#334155',
          'text-outline-color': '#ffffff',
          'text-outline-width': 2.5,
          'text-outline-opacity': 1,
        },
      },
      {
        selector: 'edge[inferred="yes"]',
        style: {
          'line-style': 'dashed',
          'line-color': '#059669',
          'target-arrow-color': '#059669',
        },
      },
    ],
    layout: {
      name: 'cose',
      animate: false,
      numIter: 250,
      randomize: false,
      nodeDimensionsIncludeLabels: true,
      nodeRepulsion: 28000,
      idealEdgeLength: 140,
      nestingFactor: 1.2,
      padding: 40,
      spacingFactor: 1.35,
      stop: () => {
        if (STATE.framesCy) STATE.framesCy.fit(undefined, 36);
      },
    },
  });

  STATE.framesCy.on('tap', 'node[isCluster!="yes"]', evt => loadFrameCard(evt.target.id()));
}

const INHERITANCE_META = {
  O: { label: 'Override (собств.)', title: 'O — Override: собственное значение слота, переопределяющее прототип' },
  S: { label: 'Same (по умолч.)', title: 'S — Same: значение наследуется без изменения от прототипа' },
  U: { label: 'Unique (уник.)', title: 'U — Unique: уникальное значение, задаётся индивидуально для экземпляра' },
  R: { label: 'Range (диапазон)', title: 'R — Range: значение ограничено допустимым диапазоном / типом' },
};

async function loadFrameCard(frameId) {
  STATE.framesSelectedId = frameId;
  renderFramesLists();
  setSubtab('frames-detail-tabs', 'frame-card', ['frame-tab-card', 'frame-tab-shacl', 'frame-tab-sparql']);

  const card = await apiFetch(`/api/frames/card/${encodeURIComponent(frameId)}`);
  const box = document.getElementById('frame-tab-card');

  const slotsRows = (card.slots || []).map(s => {
    const ptrCode = String(s.inheritance_pointer || s.pointer || 'O').toUpperCase();
    const ptrInfo = INHERITANCE_META[ptrCode] || { label: ptrCode, title: ptrCode };
    const inhBadge = `<span class="badge badge-indigo" title="${esc(ptrInfo.title)}">${esc(ptrInfo.label)}</span>`;
    const srcBadge = s.source_type === 'inherited'
      ? `<span class="badge badge-slate">унасл.</span>`
      : (s.source_type === 'computed' ? `<span class="badge badge-teal">IF-NEEDED</span>` : `<span class="badge badge-blue">собств.</span>`);
    const valStr = Array.isArray(s.values) ? s.values.map(v => v.label || v.value || v).join(', ') : (s.value ?? '');
    return `
      <tr>
        <td><strong>${esc(s.slot_label || s.slot)}</strong><div style="font-size:10.5px;color:var(--text-soft);">${esc(s.slot)}</div></td>
        <td>${esc(valStr)}</td>
        <td>${inhBadge} ${srcBadge}</td>
        <td>
          ${card.kind !== 'class' ? `<button class="btn btn-sm edit-slot-btn" data-slot="${esc(s.slot)}" data-val="${esc(valStr)}">Изм.</button>` : ''}
        </td>
      </tr>
    `;
  }).join('');

  box.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;">
      <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;flex-wrap:wrap;">
        <div>
          <div style="font-size:14px;font-weight:700;">${esc(card.label)}</div>
          <div style="font-size:11.5px;color:var(--text-soft);">${esc(card.qname)} · тип: ${esc(card.kind || 'frame')}</div>
        </div>
        <div class="toolbar">
          ${card.maps_to_concept ? `<button class="btn btn-sm" id="btn-jump-concept">К понятию ${esc(card.maps_to_concept)}</button>` : ''}
          <button class="btn btn-sm btn-danger" id="btn-del-frame">Удалить</button>
        </div>
      </div>

      ${(card.inferred_classes && card.inferred_classes.length) ? `
        <div class="badge-row">
          <span style="font-size:11.5px;color:var(--text-muted);">Выведено owlrl:</span>
          ${card.inferred_classes.map(c => `<span class="badge badge-green">${esc(c.label || c.qname || c)}</span>`).join('')}
        </div>` : ''}

      <div class="table-wrap">
        <table>
          <thead><tr><th>Слот</th><th>Значение</th><th>Наследование</th><th>Действие</th></tr></thead>
          <tbody>${slotsRows || '<tr><td colspan="4" class="muted-empty">Слоты отсутствуют</td></tr>'}</tbody>
        </table>
      </div>
    </div>
  `;

  const btnJump = document.getElementById('btn-jump-concept');
  if (btnJump) {
    btnJump.onclick = () => {
      switchScreen('sn');
      loadConceptCard(card.maps_to_concept);
    };
  }

  document.getElementById('btn-del-frame').onclick = async () => {
    try {
      const rep = await apiFetch(`/api/frames/${encodeURIComponent(card.qname)}?cascade=false`, { method: 'DELETE' });
      renderReport(rep);
      if (rep.ok) {
        toast('Фрейм удалён', 'success');
        await loadFramesScreen(true);
      } else {
        toast(rep.message, 'error');
      }
    } catch (err) {
      toast(err.message, 'error');
    }
  };

  box.querySelectorAll('.edit-slot-btn').forEach(btn => {
    btn.onclick = () => {
      const slotId = btn.dataset.slot;
      const curVal = btn.dataset.val;
      openModal(`Изменить слот ${slotId}`, `
        <div class="field" style="margin-bottom:10px;">
          <label>Новое значение для ${esc(card.qname)} → ${esc(slotId)}</label>
          <input type="text" id="modal-slot-val" value="${esc(curVal)}" />
        </div>
        <div class="toolbar" style="justify-content:flex-end;">
          <button class="btn" onclick="closeModal()">Отмена</button>
          <button class="btn btn-primary" id="modal-slot-save">Сохранить</button>
        </div>
      `);
      document.getElementById('modal-slot-save').onclick = async () => {
        const val = document.getElementById('modal-slot-val').value;
        try {
          const rep = await apiFetch('/api/frames/slot', {
            method: 'PATCH',
            body: JSON.stringify({ instance_id: card.qname, slot_id: slotId, value: val }),
          });
          renderReport(rep);
          closeModal();
          if (rep.ok) {
            toast('Слот обновлён', 'success');
            await loadFramesMeta();
            await loadFrameCard(card.qname);
          } else {
            toast(rep.message, 'error');
          }
        } catch (err) {
          toast(err.message, 'error');
        }
      };
    };
  });
}

/* ================================================================ */
/* ЭКРАН 3: СЦЕНАРИИ                                                */
/* ================================================================ */
let scenariosLoaded = false;

async function loadScenariosScreen(force = false) {
  if (!scenariosLoaded || force) {
    scenariosLoaded = true;
    STATE.scList = await apiFetch('/api/scenarios/list');
    const scSel = document.getElementById('sc-select');
    const runSel = document.getElementById('sc-run-select');
    scSel.innerHTML = STATE.scList.scenarios.map(s => `<option value="${esc(s.qname)}">${esc(s.label)} (${esc(s.qname)})</option>`).join('');
    runSel.innerHTML = STATE.scList.runs.map(r => `<option value="${esc(r.qname)}">${esc(r.label)} (${esc(r.qname)})</option>`).join('');
    enhanceAllSelects(document.getElementById('screen-scenarios'));
    if (STATE.scList.scenarios.length) {
      await loadScenarioSchema(STATE.scList.scenarios[0].qname);
    }
  } else if (STATE.scCy) {
    setTimeout(() => { STATE.scCy.resize(); STATE.scCy.fit(undefined, 36); }, 60);
  }
}

async function loadScenarioSchema(scenarioId) {
  const res = await apiFetch(`/api/scenarios/schema/${encodeURIComponent(scenarioId)}`);
  STATE.scSchema = res.schema;
  STATE.scList.active_session = res.active_session;
  renderScenarioGraph();
  renderScenarioState();
}

function renderScenarioGraph() {
  if (!STATE.scSchema) return;
  const sess = STATE.scList.active_session;
  const visited = new Set((sess && sess.visited_scenes) || []);
  const current = sess ? sess.current_scene : null;

  const elements = [];
  (STATE.scSchema.scenes || []).forEach(sc => {
    let color = '#64748b';
    let bg = '#ffffff';
    let stateClass = 'pending';
    if (sc.is_atypical) {
      color = '#d97706';
      bg = '#fffbeb';
      stateClass = 'atypical';
    }
    if (visited.has(sc.qname)) {
      color = '#059669';
      bg = '#ecfdf5';
      stateClass = 'visited';
    }
    if (current === sc.qname) {
      color = '#2563eb';
      bg = '#eff6ff';
      stateClass = 'current';
    }
    const rawLabel = String(sc.label || '').replace(/^\d+\.\s*/, '').trim();
    const label = `${sc.order}. ${rawLabel}`;
    elements.push({
      data: { id: sc.qname, label, color, bg },
      classes: stateClass,
    });
    const isTaken = (fromId, toId) => visited.has(fromId) && (visited.has(toId) || current === toId);
    if (sc.next_scene) {
      const taken = isTaken(sc.qname, sc.next_scene);
      elements.push({
        data: { id: `n_${sc.qname}_${sc.next_scene}`, source: sc.qname, target: sc.next_scene, label: 'next' },
        classes: sess ? (taken ? 'edge-taken' : 'edge-untaken') : '',
      });
    }
    (sc.transitions || []).forEach((tr, idx) => {
      const taken = isTaken(sc.qname, tr.to_scene);
      elements.push({
        data: { id: `t_${sc.qname}_${idx}`, source: sc.qname, target: tr.to_scene, label: tr.rule_id },
        classes: sess ? (taken ? 'edge-taken' : 'edge-untaken') : '',
      });
    });
  });

  if (STATE.scCy) STATE.scCy.destroy();
  STATE.scCy = cytoscape({
    container: document.getElementById('cy-scenarios'),
    elements,
    style: [
      {
        selector: 'node',
        style: {
          'background-color': 'data(bg)',
          'border-color': 'data(color)',
          'border-width': 2.5,
          'shape': 'round-rectangle',
          'label': 'data(label)',
          'color': '#0f172a',
          'font-family': 'JetBrains Mono, monospace',
          'font-size': 11,
          'font-weight': 600,
          'text-valign': 'center',
          'text-halign': 'center',
          'text-wrap': 'wrap',
          'text-max-width': '205px',
          'width': 225,
          'height': 66,
          'padding': '8px',
        },
      },
      {
        selector: 'edge',
        style: {
          'width': 2,
          'line-color': '#94a3b8',
          'target-arrow-color': '#64748b',
          'target-arrow-shape': 'triangle',
          'curve-style': 'bezier',
          'label': 'data(label)',
          'font-family': 'JetBrains Mono, monospace',
          'font-size': 10,
          'color': '#334155',
          'text-outline-color': '#ffffff',
          'text-outline-width': 2.5,
          'text-outline-opacity': 1,
        },
      },
      {
        selector: 'edge.edge-taken',
        style: {
          'line-color': '#059669',
          'target-arrow-color': '#059669',
          'width': 3,
        },
      },
      {
        selector: 'edge.edge-untaken',
        style: {
          'line-style': 'dashed',
          'line-color': '#cbd5e1',
          'target-arrow-color': '#cbd5e1',
          'opacity': 0.7,
        },
      },
    ],
    layout: { name: 'breadthfirst', directed: true, padding: 40, spacingFactor: 1.6 },
  });
}

function renderScenarioState() {
  const sess = STATE.scList.active_session;
  const stateBox = document.getElementById('sc-state-box');
  const logBox = document.getElementById('sc-log-box');
  const dlgBox = document.getElementById('sc-dialog-box');

  const btnStep = document.getElementById('btn-sc-step');
  const btnRunAll = document.getElementById('btn-sc-run-all');
  const btnReset = document.getElementById('btn-sc-reset');
  const canStep = Boolean(sess && !sess.finished);
  if (btnStep) btnStep.disabled = !canStep;
  if (btnRunAll) btnRunAll.disabled = !canStep;
  if (btnReset) btnReset.disabled = !sess;

  if (!sess) {
    stateBox.innerHTML = `<div class="muted-empty">Выберите сценарий и прогон, затем нажмите «Запустить».</div>`;
    logBox.innerHTML = '';
    dlgBox.style.display = 'none';
    return;
  }

  const curSceneObj = (STATE.scSchema && STATE.scSchema.scenes || []).find(s => s.qname === sess.current_scene);
  if (curSceneObj && curSceneObj.dialog_prompt && !sess.finished) {
    dlgBox.style.display = 'block';
    document.getElementById('sc-dialog-prompt').textContent = curSceneObj.dialog_prompt;
  } else {
    dlgBox.style.display = 'none';
  }

  stateBox.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div><strong>Сценарий:</strong> ${esc(sess.scenario_label)}</div>
      <div><strong>Прогон:</strong> ${esc(sess.run_label)} (${esc(sess.run_id)})</div>
      <div><strong>Текущая сцена:</strong> <span class="badge badge-blue">${esc(sess.current_scene || 'завершён')}</span> ${sess.finished ? '<span class="badge badge-green">Завершён</span>' : ''}</div>
    </div>
  `;

  const steps = sess.step_log || [];
  if (steps.length) {
    logBox.innerHTML = `
      <div style="font-size:12px;font-weight:700;margin-bottom:6px;">Журнал шагов (${steps.length})</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>#</th><th>Сцена</th><th>Действие / переход</th></tr></thead>
          <tbody>
            ${steps.map((st, i) => `<tr><td>${i + 1}</td><td>${esc(String(st.scene_label || st.scene || '').replace(/^\d+\.\s*/, ''))}</td><td>${esc(st.action || '')}${st.rule ? ` <span class="badge badge-indigo">${esc(st.rule)}</span>` : ''}</td></tr>`).join('')}
          </tbody>
        </table>
      </div>
    `;
  } else {
    logBox.innerHTML = '';
  }
}

/* ================================================================ */
/* ЭКРАН 4: ПРАВИЛА И ВЫВОД                                         */
/* ================================================================ */
let selectedRuleId = null;

function renderRuleCard(rule) {
  selectedRuleId = rule.id;
  document.querySelectorAll('#rules-list .instance-card').forEach(el => {
    el.classList.toggle('active', el.dataset.ruleId === rule.id);
  });
  setSubtab('rules-subtabs', 'rules-card', ['rules-tab-card', 'rules-tab-trace', 'rules-tab-backward', 'rules-tab-explain']);
  const box = document.getElementById('rules-card-box');
  box.className = '';
  box.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;">
      <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <div>
          <div style="font-size:14px;font-weight:700;">${esc(rule.id)} — ${esc(rule.title)}</div>
          <div class="badge-row" style="margin-top:4px;">
            <span class="badge badge-indigo">приоритет ${esc(rule.priority)}</span>
            ${rule.scope ? `<span class="badge badge-slate">Q (scope): ${esc(rule.scope)}</span>` : ''}
            ${rule.source ? `<span class="badge badge-teal">источник: ${esc(rule.source)}</span>` : ''}
          </div>
        </div>
        <button class="btn btn-sm btn-primary" id="btn-edit-selected-rule">Редактировать</button>
      </div>
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:3px;">P (предусловие):</div>
        <div class="diff-box">${esc(rule.precondition || '—')}</div>
      </div>
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:3px;">A → B (ядро SPARQL Update):</div>
        <div class="diff-box">${esc(rule.core || '—')}</div>
      </div>
      <div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:3px;">N (постусловие / действие):</div>
        <div class="diff-box">${esc(rule.post_action || '—')}</div>
      </div>
    </div>
  `;
  const btnEdit = document.getElementById('btn-edit-selected-rule');
  if (btnEdit) {
    btnEdit.onclick = () => openRuleModal(rule);
  }
}

async function loadRulesScreen() {
  STATE.rulesData = await apiFetch('/api/rules/list');
  document.getElementById('rules-count').textContent = STATE.rulesData.rules.length;
  const list = document.getElementById('rules-list');
  list.innerHTML = STATE.rulesData.rules.map(r => `
    <div class="instance-card tone-other ${selectedRuleId === r.id ? 'active' : ''}" data-rule-id="${esc(r.id)}">
      <div class="instance-card-top">
        <div class="instance-title">${esc(r.id)} — ${esc(r.title)}</div>
        <span class="badge badge-indigo">приоритет ${esc(r.priority)}</span>
      </div>
      <div class="instance-sub">${esc(r.precondition)}</div>
      <div class="badge-row">
        ${r.scope ? `<span class="badge badge-slate">scope: ${esc(r.scope)}</span>` : ''}
        ${r.source ? `<span class="badge badge-teal">источник: ${esc(r.source)}</span>` : ''}
      </div>
    </div>
  `).join('');

  list.querySelectorAll('.instance-card').forEach(card => {
    card.onclick = () => {
      const rule = STATE.rulesData.rules.find(r => r.id === card.dataset.ruleId);
      if (rule) renderRuleCard(rule);
    };
  });

  renderRulesTrace(STATE.rulesData.last_trace, STATE.rulesData.last_conflicts);
}

function renderRulesTrace(trace, conflicts) {
  const box = document.getElementById('rules-trace-box');
  if (!trace || !trace.length) {
    box.innerHTML = `<div class="muted-empty">Трасса пуста. Нажмите «Запустить прямой вывод».</div>`;
    return;
  }
  box.innerHTML = `
    <div style="display:flex;flex-direction:column;gap:10px;">
      ${conflicts && conflicts.length ? `<div class="badge badge-amber">Разрешено конфликтов: ${conflicts.length}</div>` : ''}
      <div class="table-wrap">
        <table>
          <thead><tr><th>Цикл</th><th>Правило</th><th>Выведенные факты</th></tr></thead>
          <tbody>
            ${trace.map(t => `
              <tr>
                <td>${esc(t.cycle ?? '')}</td>
                <td><strong>${esc(t.rule_id || t.rule)}</strong></td>
                <td>${esc((t.added || t.conclusions || []).join('; '))}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

/* ================================================================ */
/* ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ И МОДАЛКИ ДОБАВЛЕНИЯ                     */
/* ================================================================ */
function setSubtab(groupId, activeKey, panelIds) {
  document.querySelectorAll(`#${groupId} .subtab`).forEach(btn => {
    btn.classList.toggle('active', btn.dataset.subtab === activeKey);
  });
  panelIds.forEach(pid => {
    const el = document.getElementById(pid);
    if (el) el.style.display = pid.endsWith(activeKey.split('-').pop()) ? 'block' : 'none';
  });
}

function openAddPrototypeModal(prefill = {}) {
  const clsOpts = STATE.framesMeta.classes.map(c => `<option value="${esc(c.qname)}">${esc(c.label)} (${esc(c.qname)})</option>`).join('');
  openModal('Добавить фрейм-прототип (AKO)', `
    <div class="field" style="margin-bottom:8px;">
      <label>ID класса (например ex:AdaptiveRouter)</label>
      <input type="text" id="mp-id" value="${esc(prefill.suggested_frame_id || 'ex:NewPrototype')}" />
    </div>
    <div class="field" style="margin-bottom:8px;">
      <label>Название</label>
      <input type="text" id="mp-label" value="${esc(prefill.suggested_label || '')}" />
    </div>
    <div class="field" style="margin-bottom:8px;">
      <label>Родительский класс (AKO)</label>
      <select id="mp-parent">${clsOpts}</select>
    </div>
    <div class="field" style="margin-bottom:10px;">
      <label>Связь с понятием семантической сети (необязательно)</label>
      <input type="text" id="mp-concept" value="${esc(prefill.concept_id || '')}" />
    </div>
    <div class="toolbar" style="justify-content:flex-end;">
      <button class="btn" onclick="closeModal()">Отмена</button>
      <button class="btn btn-primary" id="mp-save">Сохранить</button>
    </div>
  `);
  document.getElementById('mp-save').onclick = async () => {
    try {
      const rep = await apiFetch('/api/frames/prototype', {
        method: 'POST',
        body: JSON.stringify({
          class_id: document.getElementById('mp-id').value.trim(),
          label: document.getElementById('mp-label').value.trim(),
          parent_id: document.getElementById('mp-parent').value,
          maps_to_concept: document.getElementById('mp-concept').value.trim() || null,
        }),
      });
      renderReport(rep);
      closeModal();
      if (rep.ok) {
        toast('Прототип добавлен', 'success');
        await loadFramesScreen(true);
      } else toast(rep.message, 'error');
    } catch (err) { toast(err.message, 'error'); }
  };
}

/* ================================================================ */
/* ИНИЦИАЛИЗАЦИЯ И ПРИВЯЗКА СОБЫТИЙ                                 */
/* ================================================================ */
async function init() {
  document.querySelectorAll('#main-tabs .nav-tab').forEach(btn => {
    btn.onclick = () => switchScreen(btn.dataset.screen);
  });

  document.getElementById('btn-toggle-drawer').onclick = () => {
    document.getElementById('changes-drawer').classList.toggle('hidden');
  };
  document.getElementById('btn-close-drawer').onclick = () => {
    document.getElementById('changes-drawer').classList.add('hidden');
  };
  document.getElementById('modal-close').onclick = closeModal;
  document.getElementById('modal-backdrop').onclick = e => {
    if (e.target.id === 'modal-backdrop') closeModal();
  };

  document.getElementById('btn-reload-kb').onclick = async () => {
    try {
      await apiFetch('/api/reload', { method: 'POST' });
      renderReport(null);
      await loadSNMeta();
      await refreshSNGraph();
      framesLoaded = false;
      scenariosLoaded = false;
      if (STATE.screen === 'frames') await loadFramesScreen(true);
      if (STATE.screen === 'scenarios') await loadScenariosScreen(true);
      if (STATE.screen === 'rules') await loadRulesScreen();
      toast('База знаний перезагружена из kb/*.ttl', 'success');
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-reset-manual').onclick = async () => {
    try {
      const rep = await apiFetch('/api/reset-manual', { method: 'POST' });
      renderReport(rep);
      await loadSNMeta();
      await refreshSNGraph();
      await loadFramesMeta();
      if (STATE.framesCy) await refreshFramesGraph();
      framesLoaded = true;
      scenariosLoaded = false;
      if (STATE.screen === 'scenarios') await loadScenariosScreen(true);
      if (STATE.screen === 'rules') await loadRulesScreen();
      toast(rep.message || 'Ручные правки сброшены', 'success');
    } catch (err) { toast(err.message, 'error'); }
  };

  // Экран 1: события
  function applySNSearchFocus() {
    if (!STATE.snCy) return;
    const q = document.getElementById('sn-search').value.trim().toLowerCase();
    STATE.snCy.elements().removeClass('faded highlight');
    if (!q) {
      STATE.snCy.animate({ fit: { eles: STATE.snCy.elements(), padding: 36 }, duration: 250 });
      return;
    }
    const matched = STATE.snCy.nodes().filter(n => {
      const lbl = String(n.data('label') || '').toLowerCase();
      const id = String(n.id() || '').toLowerCase();
      return lbl.includes(q) || id.includes(q);
    });
    if (!matched.length) return;
    const neighborhood = matched.closedNeighborhood();
    STATE.snCy.elements().addClass('faded');
    neighborhood.removeClass('faded').addClass('highlight');
    STATE.snCy.animate({ fit: { eles: neighborhood, padding: 80 }, duration: 300 });
  }

  let snSearchTimer = null;
  document.getElementById('sn-search').oninput = () => {
    clearTimeout(snSearchTimer);
    snSearchTimer = setTimeout(applySNSearchFocus, 180);
  };
  document.getElementById('btn-sn-reset-filters').onclick = () => {
    document.getElementById('sn-search').value = '';
    STATE.snSelectedGroups.clear();
    STATE.snMeta.groups.forEach(g => STATE.snSelectedGroups.add(g.qname));
    document.querySelectorAll('#sn-group-chips .chip').forEach(ch => ch.classList.add('active'));
    refreshSNGraph();
  };
  document.getElementById('sn-groups-all').onclick = () => {
    STATE.snSelectedGroups.clear();
    STATE.snMeta.groups.forEach(g => STATE.snSelectedGroups.add(g.qname));
    document.querySelectorAll('#sn-group-chips .chip').forEach(ch => ch.classList.add('active'));
    refreshSNGraph();
  };
  document.getElementById('sn-groups-none').onclick = () => {
    STATE.snSelectedGroups.clear();
    document.querySelectorAll('#sn-group-chips .chip').forEach(ch => ch.classList.remove('active'));
    refreshSNGraph();
  };
  document.getElementById('sn-zoom-in').onclick = () => STATE.snCy && STATE.snCy.zoom(STATE.snCy.zoom() * 1.25);
  document.getElementById('sn-zoom-out').onclick = () => STATE.snCy && STATE.snCy.zoom(STATE.snCy.zoom() * 0.8);
  document.getElementById('sn-fit').onclick = () => STATE.snCy && STATE.snCy.fit(undefined, 36);
  document.getElementById('sn-relayout').onclick = refreshSNGraph;
  document.getElementById('sn-fullscreen').onclick = () => toggleFullscreen('sn-graph-wrapper', STATE.snCy);

  async function runSNValidate() {
    setSubtab('sn-subtabs', 'sn-val', ['sn-tab-card', 'sn-tab-path', 'sn-tab-sparql', 'sn-tab-val']);
    try {
      const res = await apiFetch('/api/sn/validate');
      document.getElementById('sn-val-result').innerHTML = `
        <div class="badge ${res.valid ? 'badge-green' : 'badge-red'}" style="margin-bottom:8px;">${res.valid ? '✓ Сеть валидна' : '✕ Найдены проблемы'}</div>
        <div class="diff-box">${esc(JSON.stringify(res, null, 2))}</div>
      `;
    } catch (err) { toast(err.message, 'error'); }
  }

  document.querySelectorAll('#sn-subtabs .subtab').forEach(btn => {
    btn.onclick = () => {
      setSubtab('sn-subtabs', btn.dataset.subtab, ['sn-tab-card', 'sn-tab-path', 'sn-tab-sparql', 'sn-tab-val']);
      if (btn.dataset.subtab === 'sn-val') runSNValidate();
    };
  });

  const btnSnVal = document.getElementById('btn-sn-validate');
  if (btnSnVal) btnSnVal.onclick = runSNValidate;
  const btnValTab = document.getElementById('btn-sn-validate-tab');
  if (btnValTab) btnValTab.onclick = runSNValidate;

  document.getElementById('btn-sn-find-path').onclick = async () => {
    try {
      const res = await apiFetch('/api/sn/path', {
        method: 'POST',
        body: JSON.stringify({
          start_id: document.getElementById('sn-path-start').value,
          end_id: document.getElementById('sn-path-end').value,
          algorithm: document.getElementById('sn-path-algo').value,
          directed: document.getElementById('sn-path-directed').checked,
        }),
      });
      const box = document.getElementById('sn-path-result');
      if (!res.found) {
        box.innerHTML = `<div class="muted-empty">Путь не найден (посещено узлов: ${esc(res.visited_count ?? 0)}).</div>`;
        return;
      }
      const edges = res.edges || [];
      const pathNodes = res.path || [];
      const visited = res.visited_order || [];
      const pathLen = edges.length || Math.max(0, pathNodes.length - 1);
      const labelById = {};
      pathNodes.forEach(p => { labelById[p.qname] = p.label || p.qname; });

      box.innerHTML = `
        <div class="badge-row" style="margin-bottom:8px;">
          <span class="badge badge-green">Алгоритм: ${esc(res.algorithm || 'BFS')}</span>
          <span class="badge badge-blue">Длина пути: ${pathLen}</span>
          <span class="badge badge-slate">Посещено: ${esc(res.visited_count ?? visited.length)}</span>
        </div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Вершины пути (${pathNodes.length}):</div>
        <div class="diff-box" style="margin-bottom:8px;">${pathNodes.map((p, i) => `${i + 1}. ${esc(p.label || p.qname)} (${esc(p.qname)})`).join('\n')}</div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Переходы (${edges.length}):</div>
        <div class="diff-box" style="margin-bottom:8px;">${edges.map(e => `${esc(labelById[e.from] || e.from)} —[${esc(e.relation_label || e.relation)}]→ ${esc(labelById[e.to] || e.to)}`).join('\n')}</div>
        <div style="font-size:11.5px;font-weight:700;margin-bottom:4px;">Порядок обхода (первые ${Math.min(12, visited.length)} из ${visited.length}):</div>
        <div class="diff-box">${visited.slice(0, 12).map((v, i) => `${i + 1}. ${esc(v.label || v.qname)}`).join(' → ')}</div>
      `;

      // Подсветка найденного пути на графе
      if (STATE.snCy) {
        const pathIds = new Set(pathNodes.map(p => p.qname));
        STATE.snCy.elements().addClass('faded').removeClass('highlight');
        const hiNodes = STATE.snCy.nodes().filter(n => pathIds.has(n.id()));
        const hiEdges = STATE.snCy.edges().filter(e => pathIds.has(e.source().id()) && pathIds.has(e.target().id()));
        hiNodes.union(hiEdges).removeClass('faded').addClass('highlight');
        if (hiNodes.length) {
          STATE.snCy.animate({ fit: { eles: hiNodes.union(hiEdges), padding: 70 }, duration: 300 });
        }
      }
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-sn-run-sparql').onclick = async () => {
    try {
      const res = await apiFetch('/api/sn/sparql', {
        method: 'POST',
        body: JSON.stringify({ query: document.getElementById('sn-sparql-query').value }),
      });
      renderSparqlTable('sn-sparql-result', res);
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-sn-add-concept').onclick = () => {
    const grpOpts = STATE.snMeta.groups.map(g => `<option value="${esc(g.qname)}">${esc(g.label)}</option>`).join('');
    openModal('Добавить понятие в семантическую сеть', `
      <div id="mc-error" style="display:none;padding:8px 10px;margin-bottom:8px;background:var(--danger-soft);border:1px solid #fecaca;border-radius:6px;color:#b91c1c;font-size:12px;"></div>
      <div class="field" style="margin-bottom:8px;"><label>ID понятия (например sn:AdaptiveToll)</label><input type="text" id="mc-id" value="sn:NewConcept" /></div>
      <div class="field" style="margin-bottom:8px;"><label>Название</label><input type="text" id="mc-label" placeholder="Например, Адаптивный налог Пигу" /></div>
      <div class="field" style="margin-bottom:8px;"><label>Группа</label><select id="mc-group">${grpOpts}</select></div>
      <div class="field" style="margin-bottom:8px;"><label>Родительское понятие (связь является / isA, той же группы)</label><select id="mc-parent"></select></div>
      <div class="field" style="margin-bottom:10px;"><label>Комментарий</label><textarea id="mc-comment"></textarea></div>
      <div class="toolbar" style="justify-content:flex-end;">
        <button class="btn" onclick="closeModal()">Отмена</button>
        <button class="btn btn-primary" id="mc-save">Добавить</button>
      </div>
    `);
    const grpSel = document.getElementById('mc-group');
    const parSel = document.getElementById('mc-parent');
    const lblInput = document.getElementById('mc-label');
    const idInput = document.getElementById('mc-id');
    const saveBtn = document.getElementById('mc-save');
    function syncConceptSaveBtn() {
      const ok = Boolean(lblInput.value.trim() && idInput.value.trim());
      saveBtn.disabled = !ok;
      saveBtn.title = ok ? '' : 'Заполните ID и название понятия';
    }
    lblInput.oninput = syncConceptSaveBtn;
    idInput.oninput = syncConceptSaveBtn;
    syncConceptSaveBtn();
    function updateParentOptions() {
      const g = grpSel.value;
      const sameGroup = STATE.snMeta.concepts.filter(c => c.group_qname === g);
      parSel.innerHTML = `<option value="">— Без родителя —</option>` +
        sameGroup.map(c => `<option value="${esc(c.qname)}">${esc(c.label)} (${esc(c.qname)})</option>`).join('');
      if (parSel._cbRefresh) parSel._cbRefresh();
    }
    grpSel.onchange = updateParentOptions;
    updateParentOptions();

    document.getElementById('mc-save').onclick = async () => {
      const errBox = document.getElementById('mc-error');
      errBox.style.display = 'none';
      try {
        const parentId = parSel.value;
        const relations = parentId ? [['sn:isA', parentId]] : [];
        const rep = await apiFetch('/api/sn/concept', {
          method: 'POST',
          body: JSON.stringify({
            concept_id: document.getElementById('mc-id').value.trim(),
            label: document.getElementById('mc-label').value.trim(),
            group_id: grpSel.value,
            comment: document.getElementById('mc-comment').value.trim(),
            relations,
          }),
        });
        renderReport(rep);
        if (rep.ok) {
          closeModal();
          toast('Понятие добавлено', 'success');
          await loadSNMeta();
          await refreshSNGraph();
        } else {
          errBox.textContent = rep.message || 'Операция отклонена';
          errBox.style.display = 'block';
        }
      } catch (err) {
        errBox.textContent = err.message;
        errBox.style.display = 'block';
      }
    };
  };

  document.getElementById('btn-sn-add-relation').onclick = () => {
    const grpLabelByQn = {};
    STATE.snMeta.groups.forEach(g => { grpLabelByQn[g.qname] = g.label; });
    const conceptByQn = {};
    STATE.snMeta.concepts.forEach(c => { conceptByQn[c.qname] = c; });
    const relByQn = {};
    STATE.snMeta.relations.forEach(r => { relByQn[r.qname] = r; });

    const cOpts = STATE.snMeta.concepts.map(c => `<option value="${esc(c.qname)}">${esc(c.label)} (${esc(c.qname)})</option>`).join('');
    const rOpts = STATE.snMeta.relations.map(r => {
      let hint = '';
      if (r.same_group_only) {
        hint = 'внутри одной группы';
      } else {
        const dom = (r.domain_groups || []).map(g => grpLabelByQn[g] || g).join('/') || 'любая';
        const rng = (r.range_groups || []).map(g => grpLabelByQn[g] || g).join('/') || 'любая';
        hint = `${dom} → ${rng}`;
      }
      return `<option value="${esc(r.qname)}">${esc(r.label)} (${esc(r.qname)}: ${esc(hint)})</option>`;
    }).join('');
    openModal('Добавить связь в семантическую сеть', `
      <div id="mr-error" style="display:none;padding:8px 10px;margin-bottom:8px;background:var(--danger-soft);border:1px solid #fecaca;border-radius:6px;color:#b91c1c;font-size:12px;"></div>
      <div class="field" style="margin-bottom:8px;"><label>От понятия</label><select id="mr-src">${cOpts}</select></div>
      <div class="field" style="margin-bottom:8px;"><label>Отношение (допустимые группы)</label><select id="mr-rel">${rOpts}</select></div>
      <div class="field" style="margin-bottom:10px;"><label>К понятию (отфильтровано по словарю отношений)</label><select id="mr-dst"></select></div>
      <div class="toolbar" style="justify-content:flex-end;">
        <button class="btn" onclick="closeModal()">Отмена</button>
        <button class="btn btn-primary" id="mr-save">Добавить</button>
      </div>
    `);
    const srcSel = document.getElementById('mr-src');
    const relSel = document.getElementById('mr-rel');
    const dstSel = document.getElementById('mr-dst');
    const saveRelBtn = document.getElementById('mr-save');
    const relErrBox = document.getElementById('mr-error');

    function formatRelOption(r) {
      let hint = '';
      if (r.same_group_only) {
        hint = 'внутри одной группы';
      } else {
        const dom = (r.domain_groups || []).map(g => grpLabelByQn[g] || g).join('/') || 'любая';
        const rng = (r.range_groups || []).map(g => grpLabelByQn[g] || g).join('/') || 'любая';
        hint = `${dom} → ${rng}`;
      }
      return `<option value="${esc(r.qname)}">${esc(r.label)} (${esc(r.qname)}: ${esc(hint)})</option>`;
    }

    function updateRelationOptions() {
      const src = conceptByQn[srcSel.value];
      const allowedRels = STATE.snMeta.relations.filter(r => {
        if (r.same_group_only) return true;
        if (!r.domain_groups || !r.domain_groups.length) return true;
        return src ? r.domain_groups.includes(src.group_qname) : true;
      });
      relSel.innerHTML = allowedRels.map(formatRelOption).join('');
      if (relSel._cbRefresh) relSel._cbRefresh();
      updateTargetOptions();
    }

    function updateTargetOptions() {
      const src = conceptByQn[srcSel.value];
      const rel = relByQn[relSel.value];
      let candidates = STATE.snMeta.concepts.filter(c => c.qname !== srcSel.value);
      if (rel) {
        if (rel.same_group_only && src) {
          candidates = candidates.filter(c => c.group_qname === src.group_qname);
        } else if (rel.range_groups && rel.range_groups.length) {
          const allowed = new Set(rel.range_groups);
          candidates = candidates.filter(c => allowed.has(c.group_qname));
        }
      }
      dstSel.innerHTML = candidates.map(c => `<option value="${esc(c.qname)}">${esc(c.label)} (${esc(c.qname)})</option>`).join('');
      if (dstSel._cbRefresh) dstSel._cbRefresh();
      const hasPair = Boolean(srcSel.value && relSel.value && candidates.length > 0);
      saveRelBtn.disabled = !hasPair;
      if (!hasPair) {
        relErrBox.textContent = 'Нет допустимых целевых понятий для выбранной пары (источник + отношение).';
        relErrBox.style.display = 'block';
      } else {
        relErrBox.style.display = 'none';
      }
    }
    srcSel.onchange = updateRelationOptions;
    relSel.onchange = updateTargetOptions;
    updateRelationOptions();

    document.getElementById('mr-save').onclick = async () => {
      const errBox = document.getElementById('mr-error');
      errBox.style.display = 'none';
      try {
        const rep = await apiFetch('/api/sn/relation', {
          method: 'POST',
          body: JSON.stringify({
            source_id: srcSel.value,
            relation_id: relSel.value,
            target_id: dstSel.value,
          }),
        });
        renderReport(rep);
        if (rep.ok) {
          closeModal();
          toast('Связь добавлена', 'success');
          await refreshSNGraph();
        } else {
          errBox.textContent = rep.message || 'Операция отклонена';
          errBox.style.display = 'block';
        }
      } catch (err) {
        errBox.textContent = err.message;
        errBox.style.display = 'block';
      }
    };
  };

  // Экран 2: события
  document.querySelectorAll('#frames-list-tabs .subtab').forEach(btn => {
    btn.onclick = () => {
      document.querySelectorAll('#frames-list-tabs .subtab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const isInst = btn.dataset.list === 'instances';
      document.getElementById('frames-instances-list').style.display = isInst ? 'flex' : 'none';
      document.getElementById('frames-classes-list').style.display = isInst ? 'none' : 'flex';
    };
  });
  document.getElementById('frames-class-filter').onchange = () => {
    renderFramesLists();
    if (STATE.framesGraphScope === 'classes_selected') refreshFramesGraph();
  };
  document.getElementById('frames-scope-classes').onclick = () => {
    STATE.framesGraphScope = 'classes_selected';
    document.getElementById('frames-scope-classes').classList.add('btn-primary');
    document.getElementById('frames-scope-all').classList.remove('btn-primary');
    refreshFramesGraph();
  };
  document.getElementById('frames-scope-all').onclick = () => {
    STATE.framesGraphScope = 'all_clusters';
    document.getElementById('frames-scope-all').classList.add('btn-primary');
    document.getElementById('frames-scope-classes').classList.remove('btn-primary');
    refreshFramesGraph();
  };
  document.getElementById('frames-search').oninput = renderFramesLists;
  document.getElementById('btn-frames-reset-filters').onclick = () => {
    const sel = document.getElementById('frames-class-filter');
    sel.value = '';
    if (sel._cbRefresh) sel._cbRefresh();
    document.getElementById('frames-search').value = '';
    renderFramesLists();
    if (STATE.framesGraphScope === 'classes_selected') refreshFramesGraph();
  };
  document.getElementById('frames-zoom-in').onclick = () => STATE.framesCy && STATE.framesCy.zoom(STATE.framesCy.zoom() * 1.25);
  document.getElementById('frames-zoom-out').onclick = () => STATE.framesCy && STATE.framesCy.zoom(STATE.framesCy.zoom() * 0.8);
  document.getElementById('frames-fit').onclick = () => STATE.framesCy && STATE.framesCy.fit(undefined, 36);
  document.getElementById('frames-relayout').onclick = refreshFramesGraph;
  document.getElementById('frames-fullscreen').onclick = () => toggleFullscreen('frames-graph-wrapper', STATE.framesCy);

  document.querySelectorAll('#frames-detail-tabs .subtab').forEach(btn => {
    btn.onclick = () => setSubtab('frames-detail-tabs', btn.dataset.subtab, ['frame-tab-card', 'frame-tab-shacl', 'frame-tab-sparql']);
  });

  document.getElementById('btn-frame-validate').onclick = async () => {
    setSubtab('frames-detail-tabs', 'frame-shacl', ['frame-tab-card', 'frame-tab-shacl', 'frame-tab-sparql']);
    try {
      const res = await apiFetch('/api/frames/validate', { method: 'POST' });
      const ok = res.shacl && res.shacl.conforms;
      document.getElementById('frame-shacl-result').innerHTML = `
        <div class="badge ${ok ? 'badge-green' : 'badge-red'}" style="margin-bottom:8px;">${ok ? 'SHACL: валидно' : 'SHACL: есть нарушения'}</div>
        <div class="diff-box">${esc(JSON.stringify(res, null, 2))}</div>
      `;
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-frame-run-sparql').onclick = async () => {
    try {
      const res = await apiFetch('/api/frames/sparql', {
        method: 'POST',
        body: JSON.stringify({ query: document.getElementById('frame-sparql-query').value }),
      });
      renderSparqlTable('frame-sparql-result', res);
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-frame-add-prototype').onclick = () => openAddPrototypeModal();
  document.getElementById('btn-frame-add-instance').onclick = () => {
    const clsOpts = STATE.framesMeta.classes.map(c => `<option value="${esc(c.qname)}">${esc(c.label)} (${esc(c.qname)})</option>`).join('');
    openModal('Добавить фрейм-экземпляр', `
      <div class="field" style="margin-bottom:8px;"><label>ID экземпляра (например ex:Run_70k_Test)</label><input type="text" id="mi-id" value="ex:NewInstance" /></div>
      <div class="field" style="margin-bottom:8px;"><label>Класс</label><select id="mi-class">${clsOpts}</select></div>
      <div class="field" style="margin-bottom:8px;"><label>Название *</label><input type="text" id="mi-label" placeholder="Название экземпляра" /></div>
      <div id="mi-shacl-hint" style="font-size:11px;color:var(--text-muted);margin-bottom:8px;padding:7px 9px;background:var(--surface-alt);border:1px solid var(--border);border-radius:6px;">
        SHACL-подсказка: для <code>ex:SimulationRun</code> допустимы <code>finishedCount</code> (0..10 000 000), <code>activeAgentsPool</code> (1..200 000), <code>teleportsCount</code> (&ge;0). Невалидное значение будет отклонено сервером с отчётом SHACL.
      </div>
      <div class="field" style="margin-bottom:10px;"><label>Слоты (JSON, например {"ex:finishedCount": 68500})</label><textarea id="mi-slots">{}</textarea></div>
      <div class="toolbar" style="justify-content:flex-end;">
        <button class="btn" onclick="closeModal()">Отмена</button>
        <button class="btn btn-primary" id="mi-save">Создать</button>
      </div>
    `);
    const miId = document.getElementById('mi-id');
    const miLbl = document.getElementById('mi-label');
    const miSave = document.getElementById('mi-save');
    function syncInstBtn() {
      miSave.disabled = !(miId.value.trim() && miLbl.value.trim());
    }
    miId.oninput = syncInstBtn;
    miLbl.oninput = syncInstBtn;
    syncInstBtn();
    document.getElementById('mi-save').onclick = async () => {
      try {
        const slots = JSON.parse(document.getElementById('mi-slots').value || '{}');
        const rep = await apiFetch('/api/frames/instance', {
          method: 'POST',
          body: JSON.stringify({
            instance_id: document.getElementById('mi-id').value.trim(),
            class_id: document.getElementById('mi-class').value,
            label: document.getElementById('mi-label').value.trim(),
            slot_values: slots,
          }),
        });
        renderReport(rep);
        closeModal();
        if (rep.ok) { toast('Экземпляр добавлен', 'success'); await loadFramesScreen(true); }
        else toast(rep.message, 'error');
      } catch (err) { toast(err.message, 'error'); }
    };
  };

  // Экран 3: события
  document.getElementById('sc-select').onchange = e => loadScenarioSchema(e.target.value);
  document.getElementById('sc-fit').onclick = () => STATE.scCy && STATE.scCy.fit(undefined, 36);
  document.getElementById('sc-fullscreen').onclick = () => toggleFullscreen('sc-graph-wrapper', STATE.scCy);

  document.getElementById('btn-sc-start').onclick = async () => {
    try {
      const res = await apiFetch('/api/scenarios/start', {
        method: 'POST',
        body: JSON.stringify({
          scenario_id: document.getElementById('sc-select').value,
          run_id: document.getElementById('sc-run-select').value,
        }),
      });
      STATE.scList.active_session = res.session;
      renderScenarioGraph();
      renderScenarioState();
      toast('Сценарий запущен', 'success');
    } catch (err) { toast(err.message, 'error'); }
  };

  async function doScenarioStep(answer = null) {
    try {
      const res = await apiFetch('/api/scenarios/step', {
        method: 'POST',
        body: JSON.stringify({ dialog_answer: answer }),
      });
      STATE.scList.active_session = res.session || res;
      renderScenarioGraph();
      renderScenarioState();
    } catch (err) { toast(err.message, 'error'); }
  }

  document.getElementById('btn-sc-step').onclick = () => doScenarioStep(null);
  document.getElementById('btn-sc-dialog-submit').onclick = () => {
    const val = document.getElementById('sc-dialog-input').value.trim();
    document.getElementById('sc-dialog-input').value = '';
    doScenarioStep(val || null);
  };
  document.getElementById('btn-sc-run-all').onclick = async () => {
    try {
      const res = await apiFetch('/api/scenarios/run-to-end', { method: 'POST' });
      STATE.scList.active_session = res.session || res;
      renderScenarioGraph();
      renderScenarioState();
      toast('Сценарий выполнен до конца', 'success');
    } catch (err) { toast(err.message, 'error'); }
  };
  document.getElementById('btn-sc-reset').onclick = async () => {
    await apiFetch('/api/scenarios/reset', { method: 'POST' });
    STATE.scList.active_session = null;
    renderScenarioGraph();
    renderScenarioState();
  };

  document.querySelectorAll('#sc-dialog-quick .chip').forEach(ch => {
    ch.onclick = () => {
      document.getElementById('sc-dialog-input').value = ch.dataset.quick || '';
    };
  });

  // Экран 4: события
  document.querySelectorAll('#rules-subtabs .subtab').forEach(btn => {
    btn.onclick = () => setSubtab('rules-subtabs', btn.dataset.subtab, ['rules-tab-card', 'rules-tab-trace', 'rules-tab-backward', 'rules-tab-explain']);
  });

  document.getElementById('btn-rules-forward').onclick = async () => {
    try {
      const res = await apiFetch('/api/rules/forward', { method: 'POST' });
      renderReport(res.report);
      await loadRulesScreen();
      setSubtab('rules-subtabs', 'rules-trace', ['rules-tab-card', 'rules-tab-trace', 'rules-tab-backward', 'rules-tab-explain']);
      toast('Прямой вывод выполнен', 'success');
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-run-backward').onclick = async () => {
    try {
      const res = await apiFetch('/api/rules/backward', {
        method: 'POST',
        body: JSON.stringify({
          subject_id: document.getElementById('bw-subject').value.trim(),
          predicate_id: document.getElementById('bw-predicate').value.trim(),
          target_value: document.getElementById('bw-target').value.trim() || null,
        }),
      });
      document.getElementById('bw-result').innerHTML = `
        <div class="badge ${res.proved ? 'badge-green' : 'badge-amber'}" style="margin-bottom:6px;">${res.proved ? 'Цель доказана' : 'Цель не доказана'}</div>
        <div class="diff-box">${esc(JSON.stringify(res, null, 2))}</div>
      `;
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-run-explain').onclick = async () => {
    try {
      const res = await apiFetch('/api/rules/explain', {
        method: 'POST',
        body: JSON.stringify({
          subject_id: document.getElementById('ex-subject').value.trim(),
          predicate_id: document.getElementById('ex-predicate').value.trim(),
          value: document.getElementById('ex-value').value.trim() || null,
        }),
      });
      document.getElementById('ex-result').innerHTML = `<div class="diff-box">${esc(JSON.stringify(res, null, 2))}</div>`;
    } catch (err) { toast(err.message, 'error'); }
  };

  document.getElementById('btn-rules-export').onclick = () => {
    window.open('/api/rules/trace/export', '_blank');
  };

  function openRuleModal(rule = null) {
    const defaultCore = `PREFIX ex: <http://traffic-core.bmstu.ru/kb#>
INSERT { ?r ex:congestionLevel "high_detour" . }
WHERE {
  ?r a ex:SimulationRun ;
     ex:detourRatio ?dr .
  FILTER(?dr > 1.8)
}`;
    const preSuggestions = Array.from(new Set(
      (STATE.rulesData.rules || []).map(r => r.precondition).filter(Boolean)
    )).slice(0, 12);
    const datalistOpts = preSuggestions.map(p => `<option value="${esc(p)}"></option>`).join('');

    openModal(rule ? `Редактировать правило ${rule.id}` : 'Добавить / изменить продукционное правило', `
      <div class="field" style="margin-bottom:8px;"><label>ID правила (например R35)</label><input type="text" id="mru-id" value="${esc(rule ? rule.id : 'R35')}" /></div>
      <div class="field" style="margin-bottom:8px;"><label>Заголовок</label><input type="text" id="mru-title" value="${esc(rule ? rule.title : 'Диагностика избыточного объезда (detourRatio > 1.8)')}" placeholder="Краткое описание правила" /></div>
      <div class="field" style="margin-bottom:8px;"><label>Область (scope, например ex:Scene3_CheckInvariants)</label><input type="text" id="mru-scope" value="${esc(rule ? rule.scope : 'ex:Scene3_CheckInvariants')}" /></div>
      <div class="field" style="margin-bottom:8px;">
        <label>Предусловие (P) — выберите типовое или введите своё</label>
        <input type="text" id="mru-pre" list="mru-pre-list" value="${esc(rule ? rule.precondition : 'Прогон завершён и рассчитан коэффициент объезда (detourRatio)')}" />
        <datalist id="mru-pre-list">${datalistOpts}</datalist>
      </div>
      <div class="field" style="margin-bottom:8px;"><label>Ядро (SPARQL Update)</label><textarea id="mru-core" class="code-area">${esc(rule ? rule.core : defaultCore)}</textarea></div>
      <div class="field" style="margin-bottom:8px;"><label>Приоритет</label><input type="number" id="mru-prio" value="${esc(rule ? rule.priority : 15)}" /></div>
      <div class="toolbar" style="justify-content:flex-end;">
        <button class="btn" onclick="closeModal()">Отмена</button>
        <button class="btn btn-primary" id="mru-save">Сохранить правило</button>
      </div>
    `);
    const mruId = document.getElementById('mru-id');
    const mruTitle = document.getElementById('mru-title');
    const mruCore = document.getElementById('mru-core');
    const mruSave = document.getElementById('mru-save');
    function syncRuleBtn() {
      mruSave.disabled = !(mruId.value.trim() && mruTitle.value.trim() && mruCore.value.trim());
    }
    mruId.oninput = syncRuleBtn;
    mruTitle.oninput = syncRuleBtn;
    mruCore.oninput = syncRuleBtn;
    syncRuleBtn();

    mruSave.onclick = async () => {
      try {
        const rep = await apiFetch('/api/rules/save', {
          method: 'POST',
          body: JSON.stringify({
            rule_id: document.getElementById('mru-id').value.trim(),
            title: document.getElementById('mru-title').value.trim(),
            scope_id: document.getElementById('mru-scope').value.trim(),
            precondition: document.getElementById('mru-pre').value.trim(),
            core_sparql: document.getElementById('mru-core').value,
            post_action: rule ? (rule.post_action || 'Обновить аудит') : 'Обновить аудит',
            priority: parseInt(document.getElementById('mru-prio').value, 10) || 10,
            source_id: rule ? (rule.source || '') : '',
          }),
        });
        renderReport(rep);
        closeModal();
        if (rep.ok) { toast('Правило сохранено', 'success'); await loadRulesScreen(); }
        else toast(rep.message, 'error');
      } catch (err) { toast(err.message, 'error'); }
    };
  }

  document.getElementById('btn-rules-new').onclick = () => openRuleModal(null);

  // Первичная загрузка health + метаданных экрана 1 параллельно
  try {
    const [h] = await Promise.all([
      apiFetch('/api/health'),
      loadSNMeta(),
    ]);
    const c = h.counts || {};
    document.getElementById('health-summary').textContent =
      `RDF/OWL/SHACL · понятий: ${c.concepts ?? 0} · классов: ${c.classes ?? 0} · экз.: ${c.instances ?? 0} · правил: ${c.rules ?? 0}`;
    await refreshSNGraph();
  } catch (err) {
    toast(`Ошибка инициализации: ${err.message}`, 'error');
  }
}

function renderSparqlTable(targetId, res) {
  const box = document.getElementById(targetId);
  const vars = res.vars || [];
  const rows = res.rows || [];
  if (!rows.length) {
    box.innerHTML = `<div class="muted-empty">Запрос вернул 0 строк.</div>`;
    return;
  }
  box.innerHTML = `
    <div class="table-wrap">
      <table>
        <thead><tr>${vars.map(v => `<th>?${esc(v)}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(r => `<tr>${vars.map(v => `<td>${esc(r[v])}</td>`).join('')}</tr>`).join('')}</tbody>
      </table>
    </div>
  `;
}

document.addEventListener('DOMContentLoaded', init);
