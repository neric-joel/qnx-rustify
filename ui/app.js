/* QNX Rustify report. Plain script, no build step.
   The same file runs in two places: served by `qnx-rustify ui`, where it
   fetches the report and can start a check, and written into report.html,
   where the report is a JSON block in the page. */
(() => {
'use strict';

const NBSP = '\u00a0';
const state = { report: null, served: false, suite: null, run: null, problem: '' };
const ui = { kind: {}, file: {}, mutations: true };

// ---- small helpers ---------------------------------------------------------

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value == null || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key === 'html') el.innerHTML = value;            // only the drawings below
    else if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? '' : value);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const of = (a, b) => `${a}${NBSP}of${NBSP}${b}`;
const count = (n, one, many) => `${n}${NBSP}${n === 1 ? one : (many || one + 's')}`;
const sum = (list, fn) => list.reduce((total, x) => total + fn(x), 0);
const link = (...parts) => '#/' + parts.map(encodeURIComponent).join('/');
const code = (text, cls) => h('code', { class: cls }, text);

function when(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso || '';
  return d.toLocaleString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

const store = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, on) { try { on ? localStorage.setItem(key, '1') : localStorage.removeItem(key); } catch { /* private mode */ } },
};

const MARK = '<svg width="28" height="20" viewBox="0 0 28 20" aria-hidden="true">'
  + '<rect x="1" y="4.5" width="8" height="11" rx="2" fill="none" stroke="#131416" stroke-width="1.5"/>'
  + '<rect x="19" y="4.5" width="8" height="11" rx="2" fill="#1b6c80"/>'
  + '<path d="M9 10h10" stroke="#131416" stroke-width="1.5"/>'
  + '<circle cx="14" cy="10" r="2.6" fill="#f9fbfc" stroke="#131416" stroke-width="1.5"/></svg>';
const GLYPH = '<svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" fill="none" stroke="#fff" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">';
const GLYPHS = {
  ok: GLYPH + '<path d="M2 5.3l2 2 4-4.6"/></svg>',
  warn: GLYPH + '<path d="M5 2.2v3.4M5 7.7v.1"/></svg>',
  fail: GLYPH + '<path d="M2.7 2.7l4.6 4.6M7.3 2.7L2.7 7.3"/></svg>',
};

const STATUS = {
  'matching': ['matching', 'positive'],
  'c-fault': ['fault only in C', 'warning'],
  'flaky': ['flaky', ''],
  'differing': ['differing', 'negative'],
};
const pill = (text, tone) => h('span', { class: 'pill ' + (tone || '') }, text);
const statusPill = status => pill(...(STATUS[status] || [status, '']));

function verdictPills(text) {
  const [head, tail] = String(text).split(' - ');
  const tone = head.startsWith('passed') ? 'positive' : head.startsWith('differences') ? 'negative' : 'warning';
  return [pill(head, tone), tail ? pill(tail) : null];
}

const SIGNALS = { 6: 'SIGABRT', 7: 'SIGBUS', 8: 'SIGFPE', 9: 'SIGKILL', 11: 'SIGSEGV' };
function exitText(exit) {
  if (exit == null || exit === '') return 'no exit code';
  const n = Number(exit);
  if (n > 128) return `killed by ${SIGNALS[n - 128] || 'signal ' + (n - 128)} (exit ${n})`;
  return `exit ${exit}`;
}

function targetName(rep) {
  const u = ((rep.target && rep.target.uname) || '').split(/\s+/);
  return u.length >= 3 ? `${u[0]} ${u[2]}, ${u[u.length - 1]}` : 'the QNX target';
}
function rustcShort(text) {
  const m = /^(\S+)(?:.*?\((Ferrocene [\d.]+))?/.exec(text || '');
  return m ? `rustc ${m[1]}` + (m[2] ? `, ${m[2]}` : '') : 'rustc';
}

function copyButton(text) {
  const button = h('button', { class: 'btn small quiet', type: 'button' }, 'Copy');
  button.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(text); }
    catch {
      const area = h('textarea', { style: 'position:fixed;opacity:0' }, text);
      document.body.append(area); area.select(); document.execCommand('copy'); area.remove();
    }
    button.textContent = 'Copied';
    setTimeout(() => { button.textContent = 'Copy'; }, 1200);
  });
  return button;
}

function cells(cases) {
  const n = k => cases.filter(c => c.status === k).length;
  const label = Object.keys(STATUS).filter(k => n(k)).map(k => `${n(k)} ${STATUS[k][0]}`).join(', ');
  return h('span', { class: 'cells', role: 'img', 'aria-label': label || 'not run yet' },
    cases.map(c => h('i', { class: 'cell ' + (c.status || ''), title: c.status ? `${c.id}: ${(STATUS[c.status] || [c.status])[0]}` : c.id })));
}

function strip(items, cls) {
  return h('dl', { class: 'strip ' + (cls || '') }, items.map(item => h('div', {},
    h('dt', {}, item.label),
    h('dd', { class: 'figure' }, h('b', {}, item.figure), item.unit ? ' ' + item.unit : null),
    h('dd', { class: 'hint' }, item.note))));
}

// The mirror: C on the left, Rust on the right, what both were given in the
// middle. A row whose two sides differ is tinted.
function mirror(head, rows, options) {
  const { tone, limit = 60, cls = '', silent = {} } = options || {};
  const cell = (side, value) => h('td', { class: side },
    value == null ? h('span', { class: 'none' }, 'nothing') : value === '' ? NBSP : value);
  const empty = { l: rows.length > 1 && rows.every(row => row.left == null), r: rows.length > 1 && rows.every(row => row.right == null) };
  const side = (key, value, index, n) => !empty[key] ? cell(key, value)
    : index ? null : h('td', { class: `${key} silent`, rowspan: n }, silent[key] || 'Nothing was printed.');
  const body = h('tbody');
  const draw = n => body.replaceChildren(...rows.slice(0, n).map((row, index) => h('tr', { class: row.left === row.right || empty.l || empty.r ? null : 'diff' },
    side('l', row.left, index, Math.min(n, rows.length)), h('td', { class: 'm' }, row.mid), side('r', row.right, index, Math.min(n, rows.length)))));
  const table = h('table', { class: `mirror ${cls} ${tone === 'warning' ? 'warning' : ''}` },
    h('colgroup', {}, h('col', { class: 'l' }), h('col', { class: 'm' }), h('col', { class: 'r' })),
    h('thead', {}, h('tr', {},
      h('th', { class: 'l', scope: 'col' }, head[0]), h('th', { class: 'm', scope: 'col' }, head[1]), h('th', { class: 'r', scope: 'col' }, head[2]))),
    body);
  const firstDiff = rows.findIndex(row => row.left !== row.right);
  const shown = rows.length > limit && firstDiff < limit ? limit : rows.length;
  draw(shown);
  if (shown === rows.length) return table;
  const more = h('button', { class: 'btn small more', type: 'button' }, `Show all ${rows.length} lines`);
  more.addEventListener('click', () => { draw(rows.length); more.remove(); });
  return h('div', {}, table, more);
}

// "01 get sensor=3 -> error ENOENT": what the client sent, and the answer.
function exchange(line) {
  const m = /^(\d+)\s+(.*?)\s+->\s+(.*)$/.exec(line || '');
  return m ? { n: m[1], sent: m[2], answer: m[3] } : null;
}

function transcriptRows(kind, cLines, rLines) {
  const rows = [];
  for (let i = 0; i < Math.max(cLines.length, rLines.length); i++) {
    const c = cLines[i], r = rLines[i];
    const ce = kind === 'server' ? exchange(c) : null, re = kind === 'server' ? exchange(r) : null;
    const one = ce || re;
    if (one && (!ce || !re || (ce.n === re.n && ce.sent === re.sent)) && (c == null || ce) && (r == null || re)) {
      rows.push({ mid: [h('span', { class: 'n' }, one.n), one.sent], left: ce ? ce.answer : null, right: re ? re.answer : null });
    } else {
      rows.push({ mid: h('span', { class: 'n' }, String(i + 1)), left: c == null ? null : c, right: r == null ? null : r });
    }
  }
  return rows;
}

// Comments are set back; nothing else is coloured.
function codeSegments(text) {
  const out = [];
  let block = false;
  for (const line of text.replace(/\r/g, '').split('\n')) {
    const segs = [];
    let i = 0, plain = '';
    const flush = () => { if (plain) { segs.push(['', plain]); plain = ''; } };
    while (i < line.length) {
      if (block) {
        const end = line.indexOf('*/', i);
        const stop = end < 0 ? line.length : end + 2;
        segs.push(['cm', line.slice(i, stop)]); i = stop; block = end < 0;
        continue;
      }
      const two = line.substr(i, 2);
      if (two === '//') { flush(); segs.push(['cm', line.slice(i)]); break; }
      if (two === '/*') {
        flush();
        const end = line.indexOf('*/', i + 2);
        const stop = end < 0 ? line.length : end + 2;
        segs.push(['cm', line.slice(i, stop)]); i = stop; block = end < 0;
        continue;
      }
      if (line[i] === '"') {
        let j = i + 1;
        while (j < line.length && line[j] !== '"') j += line[j] === '\\' ? 2 : 1;
        plain += line.slice(i, j + 1); i = j + 1;
        continue;
      }
      const ch = /^'(\\.|[^'\\])'/.exec(line.slice(i, i + 4));
      if (ch) { plain += ch[0]; i += ch[0].length; continue; }
      plain += line[i]; i++;
    }
    flush();
    out.push(segs);
  }
  if (out.length && !out[out.length - 1].length) out.pop();
  return out;
}

// ---- routing ---------------------------------------------------------------

function route() {
  const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  if (!parts.length) return { view: 'overview' };
  if (parts[0] === 'p') return { view: 'program', id: parts[1] || '', tab: parts[2] || 'cases', item: parts[3] || '' };
  return { view: parts[0] };
}

function render() {
  const r = route();
  const main = document.getElementById('main');
  const key = [r.view, r.id, r.tab].join('/');
  const keep = key === render.key
    ? { top: main.scrollTop, inner: [...main.querySelectorAll('[data-scroll]')].map(el => [el.dataset.scroll, el.scrollTop]) } : null;
  const focused = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.key : '';
  document.body.classList.remove('menu-open');
  drawSide(r);
  drawBar(r);
  let view;
  if (r.view === 'run' && state.served) view = viewRun();
  else if (!state.report) view = viewNoReport();
  else view = (VIEWS[r.view] || viewMissing)(r);
  main.replaceChildren(view);
  render.key = key;
  if (keep) {
    main.scrollTop = keep.top;
    for (const [name, top] of keep.inner) {
      const el = main.querySelector(`[data-scroll="${name}"]`);
      if (el) el.scrollTop = top;
    }
  } else main.scrollTop = 0;
  if (view.after) view.after();
  if (focused) {
    const el = main.querySelector(`[data-key="${CSS.escape(focused)}"]`);
    if (el) el.focus({ preventScroll: true });
  }
  document.title = (view.dataset.title ? view.dataset.title + ' · ' : '') + 'QNX Rustify';
}

function page(title, ...kids) {
  return h('div', { class: 'page', 'data-title': title }, kids);
}

// ---- frame -----------------------------------------------------------------

function drawSide(r) {
  const rep = state.report;
  const item = (href, label, current, extra) =>
    h('a', { href, 'aria-current': current ? 'page' : null }, h('span', {}, label), extra);
  const running = state.run && state.run.active;
  document.getElementById('side').replaceChildren(
    h('a', { class: 'brand', href: '#/' }, h('span', { html: MARK }), h('b', {}, 'QNX Rustify')),
    h('nav', { class: 'nav', 'aria-label': 'Report' },
      item('#/', 'Overview', r.view === 'overview'),
      rep ? [
        h('p', { class: 'nav-label' }, 'Programs'),
        rep.programs.map(p => item(link('p', p.id), p.title, r.view === 'program' && r.id === p.id,
          h('span', { class: 'count' }, p.state === 'checked' ? `${p.counts.matching}/${p.counts.cases}` : 'not run'))),
        h('p', { class: 'nav-label' }, 'Checker'),
        item('#/crate', 'qnx-ipc crate', r.view === 'crate'),
        item('#/builds', 'Builds', r.view === 'builds', h('span', { class: 'count' }, rep.builds.length)),
        item('#/method', 'Method and limits', r.view === 'method'),
      ] : null,
      state.served ? [
        h('p', { class: 'nav-label' }, 'Run'),
        item('#/run', 'Live check', r.view === 'run', running ? h('span', { class: 'live', title: 'A check is running' }) : null),
      ] : null),
    rep ? h('div', { class: 'side-foot' },
      h('b', {}, targetName(rep)),
      h('span', {}, `qcc ${rep.toolchain.qcc}`), h('br'),
      h('span', {}, rustcShort(rep.toolchain.rustc))) : null);
}

const TABS = { cases: 'Cases', faults: 'Faults only in C', pairings: 'Pairings', seeded: 'Seeded faults', review: 'Review queue', source: 'Source', record: 'Record' };

function drawBar(r) {
  const rep = state.report;
  let crumbs = [['Overview']];
  if (r.view === 'program' && rep) {
    const p = rep.programs.find(x => x.id === r.id);
    crumbs = [['Programs', '#/'], [p ? p.title : r.id, link('p', r.id)], [TABS[r.tab] || '']];
  } else if (r.view === 'crate') crumbs = [['Checker'], ['qnx-ipc crate']];
  else if (r.view === 'builds') crumbs = [['Checker'], ['Builds']];
  else if (r.view === 'method') crumbs = [['Checker'], ['Method and limits']];
  else if (r.view === 'run') crumbs = [['Run'], ['Live check']];
  const running = state.run && state.run.active;
  document.getElementById('bar').replaceChildren(
    h('div', { class: 'crumbs' },
      h('button', { class: 'btn small menu', type: 'button', onclick: () => document.body.classList.toggle('menu-open') }, 'Menu'),
      crumbs.filter(c => c[0]).map((c, i, all) => [
        i ? h('i', { 'aria-hidden': 'true' }, '/') : null,
        c[1] && i < all.length - 1 ? h('a', { href: c[1] }, c[0]) : h('span', {}, c[0]),
      ])),
    h('div', { class: 'bar-end' },
      rep ? h('span', { class: 'stamp' }, `Checked ${when(rep.generated)}`) : null,
      state.served && running ? h('a', { class: 'btn', href: '#/run' }, h('span', { class: 'live' }), 'Check running…')
        : state.served && r.view !== 'run' ? h('button', { class: 'btn primary', type: 'button', onclick: startRun }, 'Run check') : null));
}

// ---- overview --------------------------------------------------------------

function viewNoReport() {
  return page('No report',
    h('div', { class: 'empty' },
      h('h1', {}, 'No check has been run yet'),
      h('p', { class: 'sub muted' }, state.problem || 'A check builds the C originals and the Rust ports with the QNX SDP, runs both on the QNX target against the committed cases and writes the report shown here.'),
      state.served
        ? h('button', { class: 'btn primary', type: 'button', onclick: startRun }, 'Run check')
        : h('pre', { class: 'cmd' }, 'python -m rustify verify')));
}

function viewMissing() {
  return page('Not found', h('div', { class: 'empty' },
    h('h1', {}, 'Nothing at this address'),
    h('p', { class: 'sub muted' }, 'The report has no page with this name.'),
    h('a', { class: 'btn', href: '#/' }, 'Go to the overview')));
}

function originLabel(p) {
  return (p.rust.origin && p.rust.origin.label) || 'origin not recorded';
}

function viewOverview() {
  const rep = state.report, t = rep.totals;
  const checked = rep.programs.filter(p => p.state === 'checked');
  const seeded = checked.map(p => p.mutation).filter(Boolean);
  const seededTotal = sum(seeded, m => m.total), caught = sum(seeded, m => m.caught);
  const faults = checked.flatMap(p => p.faults.map(f => ({ p, f })));

  const row = p => {
    if (p.state !== 'checked') {
      return h('tr', {},
        h('td', {}, h('a', { class: 'title', href: link('p', p.id) }, p.title), h('span', { class: 'under' }, p.kind)),
        h('td', { colspan: 5 }, pill('not checked', 'warning'), ' ', p.note));
    }
    const pairs = p.interop.filter(x => !x.baseline);
    const review = p.review.items.length + p.review.unmapped.length;
    return h('tr', {},
      h('td', {},
        h('a', { class: 'title', href: link('p', p.id) }, p.title),
        h('span', { class: 'under' }, p.kind === 'server' ? `server, registers ${p.name}` : 'filter, stdin to stdout')),
      h('td', { 'data-label': 'Rust port' }, originLabel(p),
        h('span', { class: 'under' }, `${p.rust.lines} lines, ${p.rust.safety ? p.rust.safety.unsafe : '?'} unsafe`)),
      h('td', { 'data-label': 'Cases' }, cells(p.cases),
        h('span', { class: 'under' }, `${of(p.counts.matching, p.counts.cases)} matching`)),
      h('td', { 'data-label': 'Pairings' }, pairs.length
        ? [of(sum(pairs, x => x.matching), sum(pairs, x => x.cases)), h('span', { class: 'under' }, 'C and Rust mixed')]
        : h('span', { class: 'muted' }, 'no client to pair')),
      h('td', { 'data-label': 'Seeded faults' }, p.mutation
        ? [of(p.mutation.caught, p.mutation.total), h('span', { class: 'under' }, 'caught')]
        : h('span', { class: 'muted' }, 'none set up')),
      h('td', { class: 'num', 'data-label': 'To review' }, h('a', { class: 'ref', href: link('p', p.id, 'review') }, review)));
  };

  return page('Overview',
    h('header', { class: 'head' },
      h('div', {},
        h('h1', {}, 'Check report'),
        h('p', { class: 'sub' }, `C originals against their Rust ports. Both were built with the QNX SDP and run on ${targetName(rep)}; every case ran ${count(rep.runs_per_case, 'time')} per build.`)),
      h('div', { class: 'tags' }, verdictPills(rep.verdict))),
    rep.reasons.length ? h('ul', { class: 'note negative' }, rep.reasons.map(x => h('li', {}, x))) : null,
    strip([
      { label: 'Same result in C and Rust', figure: t.matching, unit: `of ${count(t.cases, 'case')}`, note: 'transcript and exit codes, in every run' },
      { label: 'Faults only in the C original', figure: t.c_faults, note: t.c_faults ? 'C hung or crashed, the port did not' : 'none showed in these cases' },
      seededTotal
        ? { label: 'Seeded faults caught', figure: caught, unit: `of ${seededTotal}`, note: 'deliberately wrong ports the cases flagged' }
        : { label: 'Seeded faults caught', figure: 'none', note: 'the mutation check was not run' },
      { label: 'Left for a person', figure: t.review_items, unit: t.review_items === 1 ? 'site' : 'sites', note: 'IPC and memory calls, C beside Rust' },
    ]),
    h('p', { class: 'meta' }, 'The best a run can say is “passed on QNX”: every case agreed, apart from faults that showed only in C. It does not say a port is correct. ',
      h('a', { class: 'ref', href: '#/method' }, 'Method and limits')),
    h('section', {},
      h('h2', {}, 'Programs'),
      h('div', { class: 'scroll-x' }, h('table', { class: 'table fold' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'Program'), h('th', {}, 'Rust port'), h('th', {}, 'Cases'), h('th', {}, 'Pairings'),
          h('th', {}, 'Seeded faults'), h('th', { class: 'num' }, 'To review'))),
        h('tbody', {}, rep.programs.map(row))))),
    h('div', { class: 'pair' },
      h('section', { class: 'panel' },
        h('h2', {}, 'Seen only in the C original'),
        faults.length ? h('ul', { class: 'lines' }, faults.map(({ p, f }) => h('li', {},
          h('div', { class: 'top' }, pill(f.kind, 'warning'),
            h('a', { class: 'ref', href: link('p', p.id, 'faults') }, `${p.title}, case ${f.case}`)),
          h('p', {}, f.c), h('p', { class: 'rs-ink' }, f.rust))))
          : h('p', { class: 'muted' }, 'No case made the C original hang or crash where the port did not.')),
      h('section', { class: 'panel' },
        h('h2', {}, 'What this run does not show'),
        h('ul', { class: 'limits' }, rep.limits.map(text => {
          const cut = text.indexOf('. ');
          return h('li', {}, cut > 0 ? [h('b', {}, text.slice(0, cut + 1)), text.slice(cut + 1)] : text);
        })))));
}

// ---- one program -----------------------------------------------------------

function viewProgram(r) {
  const p = state.report.programs.find(x => x.id === r.id);
  if (!p) return viewMissing();
  const head = h('header', { class: 'head' },
    h('div', {},
      h('h1', {}, p.title),
      h('p', { class: 'sub' }, p.blurb),
      h('p', { class: 'meta' },
        code(p.c.path), ` ${p.c.lines} lines of C`, h('span', { class: 'arrow' }, '→'),
        code(p.rust.path), ` ${p.rust.lines} lines of Rust, ${p.rust.safety ? p.rust.safety.unsafe : '?'} unsafe`)),
    h('div', { class: 'tags' }, pill(originLabel(p))));
  if (p.state !== 'checked') {
    return page(p.title, head,
      h('p', { class: 'note negative' }, `Not checked: ${p.note}.`),
      [p.c.build, p.rust.build].filter(b => b && !b.ok).map(b => h('section', {},
        h('h2', {}, 'Build output'), h('p', { class: 'meta' }, code(b.command)), h('pre', { class: 'evidence wrap' }, b.log || 'no output'))));
  }
  const tabs = [
    ['cases', p.counts.cases],
    ['faults', p.faults.length],
    p.kind === 'server' ? ['pairings', null] : null,
    ['seeded', p.mutation ? p.mutation.total : null],
    ['review', p.review.items.length + p.review.unmapped.length],
    ['source', null],
    ['record', null],
  ].filter(Boolean);
  const tab = TABS[r.tab] && tabs.some(x => x[0] === r.tab) ? r.tab : 'cases';
  const body = PROGRAM_TABS[tab](p, r);
  const view = page(`${p.title}: ${TABS[tab]}`, head,
    h('nav', { class: 'tabs', 'aria-label': p.title },
      tabs.map(([id, n]) => h('a', { href: link('p', p.id, id), 'aria-current': id === tab ? 'page' : null, 'data-key': 'tab:' + id },
        TABS[id], n == null ? null : h('span', { class: 'count' }, n)))),
    h('div', { class: 'tabbody' }, body));
  view.after = body.after;
  return view;
}

function tabCases(p, r) {
  const current = p.cases.find(c => c.id === r.item) || p.cases[0];
  if (!current) return h('div', { class: 'empty' }, h('h2', {}, 'No cases'), h('p', {}, 'This program has no cases in its cases file.'));
  const groups = [...new Set(p.cases.map(c => c.group))];
  const names = { cases: 'Behaviour', robustness: 'Robustness' };
  const list = h('nav', { class: 'caselist', 'aria-label': 'Cases', 'data-scroll': 'cases' },
    groups.map(g => [
      groups.length > 1 ? h('p', { class: 'group' }, names[g] || g) : null,
      p.cases.filter(c => c.group === g).map(c => h('a', {
        href: link('p', p.id, 'cases', c.id), 'aria-current': c === current ? 'true' : null, 'data-key': 'case:' + c.id,
      }, h('span', { class: 'id' }, c.id), h('span', { class: 'what' }, c.title),
        c.status === 'matching' ? h('i', { class: 'cell matching', title: 'matching', role: 'img', 'aria-label': 'matching' }) : statusPill(c.status))),
    ]));
  list.addEventListener('keydown', event => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const links = [...list.querySelectorAll('a')];
    const next = links[links.indexOf(document.activeElement) + (event.key === 'ArrowDown' ? 1 : -1)];
    if (next) { event.preventDefault(); next.focus(); next.scrollIntoView({ block: 'nearest' }); location.hash = next.getAttribute('href'); }
  });
  return h('div', { class: 'split' }, list, caseDetail(p, current));
}

function caseDetail(p, c) {
  const server = p.kind === 'server';
  const tone = c.status === 'c-fault' ? 'warning' : 'negative';
  const ended = side => side.status === 'hung' ? 'still blocked at the limit' : exitText(side.exit);
  const alike = side => side.stable ? `${of(side.runs, side.runs)} runs alike` : 'runs differed';
  const outcome = [{ mid: server ? 'client ended' : 'process ended', left: ended(c.c), right: ended(c.rust) }];
  if (server) outcome.push({ mid: 'server ended', left: c.c.server_exit === '' ? 'stopped by the checker' : exitText(c.c.server_exit), right: c.rust.server_exit === '' ? 'stopped by the checker' : exitText(c.rust.server_exit) });
  outcome.push({ mid: 'repeated', left: alike(c.c), right: alike(c.rust) });
  const rows = transcriptRows(p.kind, c.c.transcript, c.rust.transcript);
  const logs = server && (c.c.server_log.length || c.rust.server_log.length);
  return h('article', { class: 'detail' },
    h('header', {}, h('h2', {}, c.title), statusPill(c.status)),
    h('div', { class: 'facts' },
      h('span', {}, 'case ', code(c.id)),
      c.input ? h('span', {}, server ? 'commands ' : 'stdin ', code(c.input)) : null,
      c.launcher ? h('span', {}, 'client started with ', code(c.launcher)) : null,
      c.expect ? h('span', {}, 'both must show ', code(c.expect)) : null,
      c.covers ? h('span', {}, `covers ${c.covers}`) : null),
    c.note ? h('p', { class: 'note ' + (c.status === 'matching' ? '' : tone) }, c.note[0].toUpperCase() + c.note.slice(1) + '. ',
      c.status === 'c-fault' ? h('a', { class: 'ref', href: link('p', p.id, 'faults') }, 'Evidence') : null) : null,
    mirror(['C original', 'outcome', 'Rust port'], outcome, { tone, cls: 'words' }),
    h('h3', {}, server ? 'One client, two servers' : 'Same input, two builds'),
    h('p', {}, server
      ? 'The unchanged C client sent each request to the C server and to the Rust server. Its answers are on either side.'
      : 'Both builds read the same file on stdin. What each printed is on either side, line by line.'),
    rows.length
      ? mirror(server ? ['C server answered', 'client sent', 'Rust server answered'] : ['C original printed', 'line', 'Rust port printed'],
        rows, { tone, cls: server ? '' : 'narrow', silent: {
          l: c.c.status === 'hung' ? 'Nothing. The client was still blocked when the limit ran out, so no answer was ever printed.' : 'The C original printed nothing.',
          r: c.rust.status === 'hung' ? 'Nothing. The client was still blocked when the limit ran out.' : 'The port printed nothing.' } })
      : h('p', { class: 'note' }, 'Neither build printed anything.'),
    logs ? h('details', {},
      h('summary', {}, 'What each server printed'),
      mirror(['C server', 'line', 'Rust server'], transcriptRows('filter', c.c.server_log, c.rust.server_log), { tone, cls: 'narrow' })) : null);
}

function tabFaults(p) {
  if (!p.faults.length) {
    return h('div', { class: 'empty' },
      h('h2', {}, 'No fault showed only in C'),
      h('p', {}, 'In every case of this program the C original and the port either agreed or differed in a way that is counted as a difference.'));
  }
  return h('div', {},
    h('p', { class: 'intro' }, 'Cases where the C original itself failed on the target and the port did not. They are not counted as matching, because the behaviour changed: a person decides whether the new behaviour is the wanted one.'),
    h('div', { class: 'block' }, p.faults.map(f => {
      const c = p.cases.find(x => x.id === f.case);
      const short = side => !c ? '' : side.status === 'hung' ? 'Client left REPLY-blocked'
        : Number(side.exit) === 0 ? 'Finished, exit 0' : exitText(side.exit).replace(/^./, x => x.toUpperCase());
      return h('article', { class: 'fault' },
        h('header', {}, h('h2', {}, c ? c.title : f.title), pill(f.kind, 'warning'),
          h('a', { class: 'ref small', href: link('p', p.id, 'cases', f.case) }, `case ${f.case}`)),
        h('div', { class: 'sides' },
          h('div', {}, h('p', { class: 'who' }, 'C original'), h('p', { class: 'outcome' }, c ? short(c.c) : ''), h('p', {}, f.c)),
          h('div', {}, h('p', { class: 'who rs' }, 'Rust port'), h('p', { class: 'outcome' }, c ? short(c.rust) : ''), h('p', {}, f.rust))),
        f.evidence.length
          ? f.evidence.map(e => [h('h3', {}, e.label), h('pre', { class: 'evidence' + (e.text.includes('\n') ? '' : ' wrap') }, e.text)])
          : h('p', { class: 'meta' }, 'No further evidence was collected for this case.'));
    })));
}

function tabPairings(p) {
  if (!p.interop.length) {
    return h('div', { class: 'empty' }, h('h2', {}, 'Pairings were not run'),
      h('p', {}, 'They need a Rust build of the test client. It was not built in this run.'));
  }
  const find = (client, server) => p.interop.find(x => x.client === client && x.server === server);
  const cell = x => !x ? h('td', {}, 'not run') : h('td', {},
    h('p', { class: 'figure' }, h('b', {}, x.matching), ` of ${count(x.cases, 'case')}`),
    x.baseline ? pill('baseline') : x.matching === x.cases ? pill('same as the baseline', 'positive') : pill(`${x.cases - x.matching} differing`, 'negative'),
    x.differing.length ? h('p', { class: 'meta' }, x.differing.map(id => [h('a', { class: 'ref', href: link('p', p.id, 'cases', id) }, id), ' '])) : null);
  const n = p.interop[0].cases;
  return h('div', {},
    h('p', { class: 'intro' }, `${count(n, 'case')} that leave every client running were repeated with a Rust build of the test client, so that C and Rust meet in every combination. The all-C pairing is the baseline; the other three have to give the same transcript and the same exit codes.`),
    h('table', { class: 'matrix' },
      h('thead', {}, h('tr', {}, h('th', {}), h('th', { scope: 'col' }, 'C server'), h('th', { scope: 'col', class: 'rs' }, 'Rust server'))),
      h('tbody', {},
        h('tr', {}, h('th', { scope: 'row' }, 'C client'), cell(find('C', 'C')), cell(find('C', 'Rust'))),
        h('tr', {}, h('th', { scope: 'row', class: 'rs' }, 'Rust client'), cell(find('Rust', 'C')), cell(find('Rust', 'Rust'))))),
    h('p', { class: 'meta' }, 'Left out here: cases that kill a client, hold one blocked, start it with a launcher or are known to fail in C. The C client against both servers is the Cases tab.'));
}

function tabSeeded(p) {
  const m = p.mutation;
  if (!m) {
    return h('div', { class: 'empty' },
      h('h2', {}, 'No seeded faults for this program'),
      h('p', {}, 'A seeded fault is one deliberate error put into a copy of the port, to see whether the cases notice it. This program has no mutations file yet, so nothing here says how sharp its cases are.'),
      h('pre', { class: 'cmd' }, `cases/${p.id}/mutations.toml`));
  }
  const tones = { 'flagged': 'positive', 'refused by the compiler': 'positive', 'not flagged': 'negative' };
  return h('div', {},
    h('p', { class: 'intro' }, 'A check that never fails shows little. Each fault below is one small, deliberate error in a copy of the port; the real file is not touched. The copy is built with the SDP and run on the target against the unchanged C client. A fault is caught when at least one case gives a different result from the C original, or the compiler refuses the copy.'),
    strip([
      { label: 'Caught', figure: m.caught, unit: `of ${m.total}`, note: 'flagged by a case or refused by the compiler' },
      { label: 'Missed', figure: m.missed, note: m.missed ? 'a gap in the cases: add one that notices it' : 'no seeded fault went unnoticed' },
      { label: 'Cases run against each', figure: m.cases, note: 'cases known to fail in C are left out' },
    ], 'three'),
    h('ul', { class: 'seeded block' }, m.items.map(item => h('li', {},
      h('div', {},
        h('h3', {}, h('span', { class: 'id' }, item.id), item.title),
        h('p', { class: 'what' }, item.what)),
      h('div', {},
        h('p', { class: 'where' }, code(item.file), item.line ? ` line ${item.line}` : ''),
        item.before != null
          ? h('div', { class: 'change' },
            h('div', { class: 'del' }, h('i', {}, '−'), h('span', {}, item.before)),
            h('div', { class: 'add' }, h('i', {}, '+'), h('span', {}, item.after)))
          : h('p', { class: 'muted' }, item.note)),
      h('div', {},
        h('div', { class: 'result' }, pill(item.state, tones[item.state]),
          item.flagged_by.length ? h('span', { class: 'small muted' }, `by ${of(item.flagged_by.length, item.cases)} cases`) : null),
        item.first ? h('p', { class: 'first' },
          'First difference, case ', h('a', { class: 'ref', href: link('p', p.id, 'cases', item.first.case) }, item.first.case), item.first.line ? `, line ${item.first.line}` : '',
          h('span', { class: 'two-lines' },
            h('span', {}, 'C original'), code(item.first.c == null ? 'nothing' : item.first.c),
            h('span', {}, 'seeded port'), code(item.first.rust == null ? 'nothing' : item.first.rust, 'rs')))
          : item.before != null && item.note ? h('p', { class: 'first' }, item.note) : null)))));
}

function tabReview(p) {
  const items = p.review.items, unmapped = p.review.unmapped;
  if (!items.length && !unmapped.length) {
    return h('div', { class: 'empty' }, h('h2', {}, 'Nothing queued'),
      h('p', {}, 'No IPC or memory call was found in the C original, or the port carries no C line markers.'));
  }
  const key = item => `qnx-rustify:read:${p.id}:${item.c_line}:${item.rust_line}`;
  const kinds = [...new Set(items.map(i => i.kind))];
  const chosen = kinds.includes(ui.kind[p.id]) ? ui.kind[p.id] : '';
  const progress = h('span', { class: 'progress' });
  const tell = () => { progress.textContent = `${of(items.filter(i => store.get(key(i))).length, items.length)} ticked as read`; };
  tell();
  const chip = (kind, label, n) => h('button', {
    class: 'chip', type: 'button', 'aria-pressed': String(chosen === kind), 'data-key': 'kind:' + kind,
    onclick: () => { ui.kind[p.id] = kind; render(); },
  }, label, h('span', { class: 'count' }, n));
  const row = item => {
    const box = h('input', { type: 'checkbox', 'aria-label': `${item.id} read`, checked: !!store.get(key(item)) });
    const tr = h('tr', { class: box.checked ? 'read' : null },
      h('td', {}, h('span', { class: 'kind' }, item.kind), h('span', { class: 'rid' }, item.id)),
      h('td', { 'data-label': 'C original and Rust port' }, h('div', { class: 'sitepair' },
        h('a', { href: link('p', p.id, 'source', item.c_line), title: 'Show in the source' }, `C ${item.c_line}`), code(item.c_code),
        h('a', { href: link('p', p.id, 'source', item.c_line), title: 'Show in the source' }, `Rust ${item.rust_line}`), code(item.rust_code, 'rs'))),
      h('td', { class: 'confirm', 'data-label': 'Confirm' }, item.check),
      h('td', { class: 'tick', 'data-label': 'Read' }, box));
    box.addEventListener('change', () => { store.set(key(item), box.checked); tr.classList.toggle('read', box.checked); tell(); });
    return tr;
  };
  return h('div', {},
    h('p', { class: 'intro' }, 'Every IPC and memory call in the C original, beside the line that took its place in the port. The checker finds and pairs them through the ', code('// C:n'), ' markers; it does not judge them. Ticks stay in this browser.'),
    h('div', { class: 'toolbar' },
      h('div', { class: 'chips', role: 'group', 'aria-label': 'Kind of site' },
        chip('', 'All', items.length), kinds.map(k => chip(k, k, items.filter(i => i.kind === k).length))),
      progress),
    h('table', { class: 'table review fold' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Site'), h('th', {}, 'C original and Rust port'), h('th', {}, 'Confirm'), h('th', { class: 'num' }, 'Read'))),
      h('tbody', {}, items.filter(i => !chosen || i.kind === chosen).map(row))),
    unmapped.length ? h('section', {},
      h('h2', {}, 'C sites with no line in the port'),
      h('p', { class: 'intro muted' }, 'No line of the port carries a marker for these. Either the port cannot reach that state, or it left the call out. Read the C around each one.'),
      h('table', { class: 'table review' }, h('tbody', {}, unmapped.map(u => h('tr', {},
        h('td', {}, h('div', { class: 'sitepair' },
          h('a', { href: link('p', p.id, 'source', u.c_line) }, `C ${u.c_line}`), code(u.c_code)))))))) : null);
}

function tabSource(p, r) {
  if (!p.c.source || !p.rust.source) {
    return h('div', { class: 'empty' }, h('h2', {}, 'The source is not in the report'),
      h('p', {}, 'This program may not be redistributed, so only its results are kept here.'));
  }
  const items = p.review.items;
  const files = [{ path: p.c.path, source: p.c.source, main: true }, ...p.headers.map(x => ({ path: x.path, source: x.source }))];
  const file = files[ui.file[p.id] || 0] || files[0];
  const told = h('p', { class: 'selected' }, 'Marked lines are IPC and memory sites. Choose one to bring its counterpart into view on the other side.');
  const lines = { c: new Map(), rs: new Map() };

  const pane = (side, title, source, marks, right) => {
    const rows = h('div', { class: 'rows' }, codeSegments(source).map((segs, index) => {
      const no = index + 1, item = marks.get(no);
      const line = h('div', item ? { class: 'ln site', tabindex: '0', role: 'button', 'aria-label': `${item.kind}, line ${no}` } : { class: 'ln' },
        h('span', { class: 'no' }, no), h('span', {}, segs.length ? segs.map(([cls, text]) => cls ? h('span', { class: cls }, text) : text) : ' '));
      if (item) {
        lines[side].set(no, line);
        line.addEventListener('click', () => choose(item, side));
        line.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); choose(item, side); } });
      }
      return line;
    }));
    return h('section', { class: 'pane ' + side },
      h('header', {}, title, right),
      h('div', { class: 'code', 'data-scroll': 'code-' + side, tabindex: '0', 'aria-label': side === 'c' ? 'C source' : 'Rust source' }, rows));
  };
  const centre = line => {
    if (!line) return;
    const box = line.closest('.code');
    box.scrollTop = line.offsetTop - box.clientHeight / 2 + 10;
  };
  const choose = (item, from) => {
    for (const el of document.querySelectorAll('.code .sel')) el.classList.remove('sel');
    const c = lines.c.get(item.c_line), rs = lines.rs.get(item.rust_line);
    if (c) c.classList.add('sel');
    if (rs) rs.classList.add('sel');
    if (from !== 'c') centre(c);
    if (from !== 'rs') centre(rs);
    told.replaceChildren(h('b', {}, `${item.id} ${item.kind}`), `, C line ${item.c_line} and Rust line ${item.rust_line}. `, item.check);
  };

  const view = h('div', {},
    told,
    h('div', { class: 'source' },
      pane('c', h('span', {}, h('b', {}, 'C original'), ` ${file.path}`), file.source,
        file.main ? new Map(items.map(i => [i.c_line, i])) : new Map(),
        files.length > 1 ? h('span', { class: 'files' }, files.map((x, i) => h('button', {
          class: 'chip', type: 'button', 'aria-pressed': String(x === file), 'data-key': 'file:' + i,
          onclick: () => { ui.file[p.id] = i; render(); },
        }, x.path.split('/').pop()))) : null),
      pane('rs', h('span', {}, h('b', {}, 'Rust port'), ` ${p.rust.path}`), p.rust.source,
        new Map(items.map(i => [i.rust_line, i])), h('span', {}, originLabel(p)))));
  view.after = () => {
    const wanted = items.find(i => String(i.c_line) === r.item);
    if (wanted && file.main) choose(wanted);
  };
  return view;
}

function buildRows(build, label) {
  if (!build) return [h('dt', {}, label), h('dd', {}, 'not built')];
  return [h('dt', {}, label), h('dd', { class: 'command' }, code(build.command), copyButton(build.command)),
    h('dt', {}, `${label}: warnings`), h('dd', {}, build.ok ? String(build.warnings) : 'the build failed')];
}

function tabRecord(p) {
  const o = p.rust.origin || {}, rec = o.record, s = p.rust.safety;
  const origin = h('section', {},
    h('h2', {}, 'Where the port came from'),
    h('p', { class: 'intro muted' }, rec
      ? 'The label is worked out, not typed: it reads “unedited” only while the file still has the SHA-256 recorded when the converter installed it.'
      : 'No converter record exists for this file, so it is labelled as written by hand.'),
    h('dl', { class: 'kv' },
      h('dt', {}, 'Label'), h('dd', {}, pill(originLabel(p))),
      rec ? [
        h('dt', {}, 'Model'), h('dd', {}, code(rec.model)),
        h('dt', {}, 'How it was asked'), h('dd', {}, { file: 'prompt written to a file, reply read from a file', api: 'Anthropic API', cli: 'the local claude command' }[rec.backend] || rec.backend),
        h('dt', {}, 'Drafts'), h('dd', {}, `${rec.drafts}, on ${rec.date}`),
        rec.history.map(d => [h('dt', {}, `Draft ${d.draft}`),
          h('dd', {}, d.ok ? 'passed the pre-build check, the SDP compiler and the cases on the target' : `stopped at: ${d.gate}`, h('span', { class: 'muted' }, d.summary))]),
        h('dt', {}, 'SHA-256 of the port'), h('dd', {}, code(rec.sha256), copyButton(rec.sha256)),
        h('dt', {}, 'C original since then'), h('dd', {}, o.c_changed ? 'changed: the port was drafted from an older C file' : 'unchanged'),
        h('dt', {}, 'Prompt and reply'), h('dd', {}, code(`fixtures/${p.id}/`)),
      ] : null));
  const safety = h('section', {},
    h('h2', {}, 'Pre-build check of the port'),
    s ? h('dl', { class: 'kv' },
      h('dt', {}, 'unsafe'), h('dd', {}, String(s.unsafe)),
      h('dt', {}, 'extern blocks'), h('dd', {}, String(s.extern)),
      h('dt', {}, 'Crates outside the allowed list'), h('dd', {}, s.foreign_crates.length ? s.foreign_crates.join(', ') : 'none'),
      s.problems.length ? [h('dt', {}, 'Problems'), h('dd', {}, s.problems.join('; '))] : null)
      : h('p', { class: 'muted' }, 'The port was not read.'));
  const builds = h('section', {},
    h('h2', {}, 'Builds'),
    h('dl', { class: 'kv' }, buildRows(p.c.build, 'C original'), buildRows(p.rust.build, 'Rust port')));
  return h('div', {}, origin, safety, builds);
}

const PROGRAM_TABS = { cases: tabCases, faults: tabFaults, pairings: tabPairings, seeded: tabSeeded, review: tabReview, source: tabSource, record: tabRecord };

// ---- checker pages ---------------------------------------------------------

function viewCrate() {
  const crate = state.report.crate;
  const files = Object.entries(crate.unsafe.files);
  const part = line => { const cut = line.indexOf(' '); return cut < 0 ? [line, ''] : [line.slice(0, cut), line.slice(cut + 1)]; };
  const rows = [];
  for (let i = 0; i < Math.max(crate.layout.c.length, crate.layout.rust.length); i++) {
    const c = crate.layout.c[i], r = crate.layout.rust[i];
    const pc = c == null ? null : part(c), pr = r == null ? null : part(r);
    if (pc && pr && pc[0] === pr[0]) rows.push({ mid: pc[0], left: pc[1], right: pr[1] });
    else rows.push({ mid: String(i + 1), left: c == null ? null : c, right: r == null ? null : r });
  }
  const same = rows.filter(x => x.left === x.right).length;
  return page('qnx-ipc crate',
    h('header', { class: 'head' }, h('div', {},
      h('h1', {}, 'qnx-ipc crate'),
      h('p', { class: 'sub' }, 'The crate both ports use for QNX message passing: channels, reply-once tokens, pulses, timers and wire structs. The ports themselves contain no unsafe code; what the kernel calls need is kept in one file of this crate.'))),
    strip([
      { label: 'Tests on the target', figure: crate.tests.passed, unit: `of ${crate.tests.total}`, note: 'run on QNX, not on the host' },
      { label: 'Struct layout lines identical to C', figure: same, unit: `of ${rows.length}`, note: 'sizes and offsets printed by a C and a Rust probe' },
      { label: 'unsafe', figure: crate.unsafe.total, unit: crate.unsafe.total === 1 ? 'use' : 'uses', note: files.length ? `in ${files.map(([f, n]) => files.length > 1 ? `qnx-ipc/${f} (${n})` : `qnx-ipc/${f}`).join(', ')}` : 'none found' },
    ], 'three'),
    h('section', {},
      h('h2', {}, 'Tests'),
      crate.tests.cases.length ? h('ul', { class: 'tests' }, crate.tests.cases.map(t => h('li', {},
        code(t.name), h('span', { class: t.ok ? 'ok' : 'bad' }, t.ok ? 'passed' : 'failed'))))
        : h('p', { class: 'muted' }, 'The test binary gave no results.')),
    h('section', {},
      h('h2', {}, 'Struct layouts, C header against Rust'),
      h('p', { class: 'intro muted' }, 'A C program built against the QNX headers and a Rust program built against the crate print the size, alignment and field offsets of every type that crosses the kernel boundary. The two printouts are compared on the target.'),
      rows.length ? mirror(['C probe', 'type or field', 'Rust probe'], rows, { limit: 24 }) : h('p', { class: 'muted' }, 'The probes gave no output.')));
}

function viewBuilds() {
  const builds = state.report.builds;
  const failed = builds.filter(b => !b.ok);
  return page('Builds',
    h('header', { class: 'head' }, h('div', {},
      h('h1', {}, 'Builds'),
      h('p', { class: 'sub' }, `Everything that was compiled for this run, with the exact command. C goes through qcc, Rust through the rustc of the SDP, which links with qcc. ${of(builds.length - failed.length, builds.length)} built, ${count(sum(builds, b => b.warnings), 'warning')}.`))),
    h('div', { class: 'scroll-x block' }, h('table', { class: 'table fold' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Output'), h('th', {}, 'Role'), h('th', {}, 'Command'), h('th', { class: 'num' }, 'Warnings'))),
      h('tbody', {}, builds.map(b => h('tr', {},
        h('td', {}, code(b.output), h('span', { class: 'under' }, b.lang)),
        h('td', { class: 'nowrap', 'data-label': 'Role' }, b.role),
        h('td', { 'data-label': 'Command' }, h('div', { class: 'command' }, code(b.command), copyButton(b.command)),
          b.ok ? null : h('pre', { class: 'evidence wrap' }, b.log || 'no output')),
        h('td', { class: 'num', 'data-label': 'Warnings' }, b.ok ? b.warnings : pill('failed', 'negative'))))))));
}

function viewMethod() {
  const rep = state.report;
  const def = (term, text) => h('div', {}, h('dt', {}, term), h('dd', {}, text));
  return page('Method and limits',
    h('header', { class: 'head' }, h('div', {},
      h('h1', {}, 'Method and limits'),
      h('p', { class: 'sub' }, 'What the words in this report mean, and what a run cannot tell you.'))),
    h('section', {},
      h('h2', {}, 'How one case is judged'),
      h('dl', { class: 'defs' },
        def(statusPill('matching'), 'The same transcript and the same exit codes, in every run of both builds.'),
        def(statusPill('c-fault'), 'The C original failed the way the case says it does (it left a client blocked, or was killed by a signal) and the port finished with exit 0. Kept apart from matching, because the behaviour changed.'),
        def(statusPill('flaky'), 'One build did not give the same result in every run. Nothing is concluded from the case.'),
        def(statusPill('differing'), 'Anything else: another transcript, another exit code, or a hang on one side only.'))),
    h('section', {},
      h('h2', {}, 'What a run can say'),
      h('dl', { class: 'defs' },
        def(verdictPills('passed on QNX - needs review'), 'No case is differing or flaky, every pairing agrees with the baseline, the crate tests passed and the struct layouts are identical. There is no status called success.'),
        def(verdictPills('differences found - needs review'), 'At least one of those does not hold. The overview lists which.'),
        def(verdictPills('incomplete - needs review'), 'A program did not build, so it was not run.'))),
    h('section', {},
      h('h2', {}, 'What a run does not show'),
      h('ul', { class: 'limits' }, rep.limits.map(text => {
        const cut = text.indexOf('. ');
        return h('li', {}, cut > 0 ? [h('b', {}, text.slice(0, cut + 1)), text.slice(cut + 1)] : text);
      }))),
    h('section', {},
      h('h2', {}, 'This run'),
      h('dl', { class: 'kv' },
        h('dt', {}, 'Target'), h('dd', {}, code(rep.target.uname)),
        h('dt', {}, 'C compiler'), h('dd', {}, code(`qcc ${rep.toolchain.qcc} -V${rep.toolchain.qcc_variant}`)),
        h('dt', {}, 'Rust compiler'), h('dd', {}, code(`rustc ${rep.toolchain.rustc}`)),
        h('dt', {}, 'Rust target'), h('dd', {}, code(rep.toolchain.rust_target)),
        h('dt', {}, 'Runs per case and build'), h('dd', {}, String(rep.runs_per_case)),
        h('dt', {}, 'Checked'), h('dd', {}, when(rep.generated)),
        h('dt', {}, 'Tool'), h('dd', {}, `${rep.tool.name} ${rep.tool.version}`))));
}

const VIEWS = { overview: viewOverview, program: viewProgram, crate: viewCrate, builds: viewBuilds, method: viewMethod };

// ---- live check ------------------------------------------------------------

function plannedStages() {
  const stages = [['preflight', 'Toolchain and target'], ['build', 'Build with the QNX SDP'], ['deploy', 'Copy to the target'], ['crate', 'qnx-ipc on the target']];
  for (const p of (state.suite ? state.suite.programs : [])) {
    stages.push([`check:${p.id}`, `${p.title}: cases`]);
    if (p.interop) stages.push([`interop:${p.id}`, `${p.title}: pairings`]);
    if (p.mutations && ui.mutations) stages.push([`mutate:${p.id}`, `${p.title}: seeded faults`]);
  }
  return stages;
}

function newRun() {
  return { active: true, stages: new Map(plannedStages().map(([id, title]) => [id, { title, state: '', detail: '' }])),
    cases: {}, log: [], verdict: '', error: '', done: false };
}

function applyEvent(run, event) {
  if (event.t === 'stage') {
    const stage = run.stages.get(event.id) || { title: event.title };
    run.stages.set(event.id, { ...stage, state: event.state, detail: event.detail || '' });
  } else if (event.t === 'case') {
    (run.cases[event.program] = run.cases[event.program] || {})[event.id] = event.status;
  } else if (event.t === 'log') {
    run.log.push(event.line);
    if (run.log.length > 400) run.log.splice(0, run.log.length - 400);
  } else if (event.t === 'verdict') {
    run.verdict = event.text;
  } else if (event.t === 'done') {
    run.done = true;
    run.error = event.ok ? '' : (event.error || 'the check stopped');
  }
}

let redraw = 0;
function runChanged() {
  if (redraw) return;
  redraw = requestAnimationFrame(() => {
    redraw = 0;
    if (route().view !== 'run') return;
    const main = document.getElementById('main');
    const log = main.querySelector('.log');
    const pinned = !log || log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
    const top = main.scrollTop, logTop = log ? log.scrollTop : 0;
    main.replaceChildren(viewRun());
    main.scrollTop = top;
    const now = main.querySelector('.log');
    if (now) now.scrollTop = pinned ? now.scrollHeight : logTop;
  });
}

function listen() {
  const run = state.run = newRun();
  const source = new EventSource('/api/events');
  source.onmessage = message => { applyEvent(run, JSON.parse(message.data)); runChanged(); };
  const finish = async () => {
    source.close();
    if (!run.active) return;
    run.active = false;
    if (!run.done) run.error = run.error || 'the connection to qnx-rustify was lost';
    if (!run.error) await loadReport();
    render();
  };
  source.addEventListener('end', finish);
  source.onerror = finish;
}

async function startRun() {
  if (state.run && state.run.active) { location.hash = '#/run'; return; }
  let problem = '';
  try {
    const answer = await fetch('/api/run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mutations: ui.mutations }) });
    if (!answer.ok && answer.status !== 409) problem = (await answer.json()).error || `the server answered ${answer.status}`;
  } catch (error) {
    problem = 'qnx-rustify is not answering. Is `qnx-rustify ui` still running?';
  }
  if (problem) {
    state.run = { ...newRun(), active: false, done: true, error: problem };
  } else listen();
  if (route().view === 'run') render(); else location.hash = '#/run';
}

function viewRun() {
  const run = state.run;
  const stages = run ? [...run.stages] : plannedStages().map(([id, title]) => [id, { title, state: '', detail: '' }]);
  const programs = state.suite ? state.suite.programs : [];
  const seen = run ? run.cases : {};
  return page('Live check',
    h('header', { class: 'head' },
      h('div', {},
        h('h1', {}, 'Live check'),
        h('p', { class: 'sub' }, 'Builds the C originals and the Rust ports with the QNX SDP, runs both on the target against the committed cases, and replaces the report when it ends.')),
      h('div', { class: 'tags' }, run && run.verdict ? verdictPills(run.verdict) : run && run.error ? pill('stopped', 'negative') : run && run.active ? pill('running') : null)),
    run && run.error ? h('p', { class: 'note negative' }, `Stopped: ${run.error}`) : null,
    h('div', { class: 'runhead' },
      run && run.active
        ? h('span', { class: 'muted' }, 'A check is running. The page can be left and opened again.')
        : [h('button', { class: 'btn primary', type: 'button', onclick: startRun, 'data-key': 'run' }, run ? 'Run again' : 'Run check'),
          h('label', { class: 'check' },
            h('input', { type: 'checkbox', checked: ui.mutations, 'data-key': 'mutations', onchange: event => { ui.mutations = event.target.checked; if (!state.run) render(); } }),
            'Include the seeded faults')],
      run && run.done && !run.error ? h('a', { class: 'btn', href: '#/' }, 'Open the report') : null),
    h('div', { class: 'run' },
      h('ol', { class: 'stages' }, stages.map(([, s]) => h('li', { class: s.state },
        h('span', { class: 'mark', html: GLYPHS[s.state] || '' }),
        h('span', { class: 'name' }, s.title),
        s.detail ? h('span', { class: 'detail' }, s.detail) : null))),
      h('div', { class: 'runside' },
        h('h2', {}, 'Cases'),
        programs.length ? h('div', { style: 'margin-top:12px' }, programs.map(p => {
          const got = seen[p.id] || {};
          const done = Object.keys(got).length;
          return h('div', { class: 'prog' },
            h('div', { class: 'label' }, h('span', {}, p.title), h('span', { class: 'muted small' }, done ? `${of(done, p.cases.length)} judged` : `${count(p.cases.length, 'case')}`)),
            cells(p.cases.map(c => ({ id: c.id, status: got[c.id] || '' }))));
        })) : h('p', { class: 'muted' }, 'The case list could not be read.'),
        h('h2', { style: 'margin-top:32px' }, 'Output from the tools and the target'),
        h('pre', { class: 'log', tabindex: '0', 'aria-label': 'Log' }, run && run.log.length ? run.log.join('\n') : 'Nothing yet.'))));
}

// ---- start -----------------------------------------------------------------

async function loadReport() {
  try {
    const answer = await fetch('/api/report');
    if (answer.ok) { state.report = await answer.json(); state.problem = ''; }
    else if (answer.status !== 404) state.problem = `The report could not be read (${answer.status}).`;
  } catch {
    state.problem = 'qnx-rustify is not answering. Start it with `qnx-rustify ui`.';
  }
}

async function start() {
  const embedded = document.getElementById('report-data');
  if (embedded) {
    try { state.report = JSON.parse(embedded.textContent); }
    catch { state.problem = 'The report data in this file is damaged.'; }
  } else {
    state.served = true;
    await loadReport();
    try {
      state.suite = await (await fetch('/api/suite')).json();
      if (state.suite.running) listen();
    } catch { /* the pages that need it say so */ }
  }
  window.addEventListener('hashchange', render);
  render();
}

start();
})();
