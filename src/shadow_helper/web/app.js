// SHADOW Helper 화면. 빌드 없이 도는 단일 파일이다.
// 모든 데이터는 로컬 REST API에서 오고, 에이전트(MCP)가 바꾼 내용도 몇 초 안에 여기 보인다.

const view = document.getElementById('view');
const dialog = document.getElementById('dialog');

const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const num = (value) => Number(value || 0).toLocaleString('ko-KR');
const enc = encodeURIComponent;

const state = {
  route: { page: 'board' },
  header: null,
  settings: null,
  clis: null,
  data: {}, // 현재 화면의 데이터
  ui: {}, // 화면별 입력 상태 (다시 그려도 유지)
  cache: {}, // 영역별 마지막 HTML
};

// API ------------------------------------------------------------------------
async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw Object.assign(new Error('앱 서버에 연결할 수 없습니다. SHADOW Helper가 켜져 있는지 확인해 주세요.'), { status: 0, data: {} });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(data.detail || `요청이 실패했습니다 (${response.status})`), { status: response.status, data });
  return data;
}

function toast(message, fail = false) {
  const box = document.getElementById('toast');
  const item = document.createElement('div');
  if (fail) item.className = 'fail';
  item.textContent = message;
  box.append(item);
  setTimeout(() => item.remove(), fail ? 7000 : 3200);
}

async function run(work, done) {
  try {
    const result = await work();
    if (done) toast(done);
    return result;
  } catch (error) {
    toast(error.message, true);
    return null;
  }
}

// 그리기 도구 ------------------------------------------------------------------
let composing = false; // 한글 조합 중
document.addEventListener('compositionstart', () => { composing = true; });
document.addEventListener('compositionend', () => { composing = false; });

// 선택 상자의 목록이 열려 있을 수 있는지. 누르거나 키로 열면 표시하고, 값을 고르거나 포커스가 빠지면 지운다.
// 포커스만 있고 닫혀 있는 선택 상자는 다시 그려도 된다(그린 뒤 같은 상자에 포커스를 돌려준다).
// 그래서 고른 직후 화면이 바로 바뀌고, 닫힌 상자에서 화살표 키로 값을 넘겨도 포커스가 유지된다.
const selectMayBeOpen = (el) => el?.tagName === 'SELECT' && el.dataset.open === '1';
document.addEventListener('mousedown', (event) => { if (event.target.tagName === 'SELECT') event.target.dataset.open = '1'; }, true);
document.addEventListener('keydown', (event) => {
  const el = event.target;
  if (el.tagName === 'SELECT' && (event.key === ' ' || event.key === 'F4' || (event.altKey && event.key === 'ArrowDown'))) el.dataset.open = '1';
}, true);
for (const type of ['change', 'blur']) document.addEventListener(type, (event) => { if (event.target.tagName === 'SELECT') delete event.target.dataset.open; }, true);

function put(id, html) {
  const el = document.getElementById(id);
  if (!el || state.cache[id] === html) return;
  const active = document.activeElement;
  const inside = active && el.contains(active);
  // 한글을 조합하는 중이거나 선택 상자가 열려 있을 수 있으면 건드리지 않는다. 다음 갱신 때 그린다.
  if (inside && (composing || selectMayBeOpen(active))) return;
  const keep = inside && active.id ? { id: active.id, start: active.selectionStart, end: active.selectionEnd, scroll: active.scrollTop } : null;
  el.innerHTML = html;
  state.cache[id] = html;
  if (keep) {
    const again = document.getElementById(keep.id);
    if (again) {
      again.focus({ preventScroll: true });
      try { again.setSelectionRange(keep.start, keep.end); } catch { /* 선택 범위가 없는 입력 */ }
      again.scrollTop = keep.scroll;
    }
  }
}

function shell(sections) {
  const key = JSON.stringify(sections);
  if (state.cache.__shell === key) return;
  state.cache = { __shell: key };
  view.innerHTML = sections.map((s) => `<div id="${s}"></div>`).join('');
}

const fmtTime = (iso) => {
  if (!iso) return '';
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, '0');
  const today = new Date().toDateString() === d.toDateString();
  return `${today ? '' : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} `}${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const fmtSpan = (from, to) => {
  if (!from) return '';
  const seconds = Math.max(0, Math.round(((to ? new Date(to) : new Date()) - new Date(from)) / 1000));
  return seconds < 60 ? `${seconds}초` : `${Math.floor(seconds / 60)}분 ${seconds % 60}초`;
};
const metaText = (meta = {}) => [meta.width && `${meta.width}×${meta.height}`, meta.duration && `${Number(meta.duration).toFixed(1)}초`].filter(Boolean).join(' · ');
const GROUPS = { picked: '채택', partial: '일부 채택', review: '검토 대기', running: '진행 중', fail: '실패', idle: '미착수' };
const TAKE_STATUS = { queued: '대기', running: '생성 중', done: '완료', failed: '실패', cancelled: '취소' };
const CONTI = [['shot_size', '샷 크기'], ['lens', '렌즈'], ['camera_position', '카메라 위치'], ['movement', '카메라 무브'], ['directing_point', '연출 포인트'], ['dof', '심도'], ['primary_focus', '포커스'], ['focus_planes', '포커스 면'], ['focus_transition', '포커스 전환'], ['focus_purpose', '포커스 의도']];
const SUMMARY = [['target_summary', '이 컷의 내용'], ['source_summary', '극적 맥락'], ['continuity_before', '앞 상황'], ['continuity_after', '뒤 상황']];
const KINDS = [['previz', '프리비즈 영상'], ['blockout', '블록아웃 (이미 만든 것)'], ['anchor', '앵커샷'], ['sheet', '캐릭터 시트'], ['background', '배경 레퍼런스'], ['prop', '소품 레퍼런스']];
const CLI_NAME = { claude: 'Claude Code', codex: 'Codex CLI', gemini: 'Gemini CLI' };

// 라우팅 ----------------------------------------------------------------------
function parseRoute() {
  const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  if (parts[0] === 'cut' && parts[1] && parts[2]) return { page: 'cut', scene: parts[1], cut: parts[2] };
  if (parts[0] === 'reel' && parts[1]) return { page: 'reel', scene: parts[1] };
  if (parts[0] === 'log') return { page: 'log' };
  if (parts[0] === 'settings') return { page: 'settings' };
  return { page: 'board', scene: parts[0] === 'scene' ? parts[1] : null };
}

async function navigate() {
  state.route = parseRoute();
  state.cache = {};
  state.data = {};
  view.innerHTML = '<div class="page"><p class="muted">불러오는 중…</p></div>';
  renderNav();
  await refresh(true);
  view.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function renderNav() {
  const page = ['cut', 'reel'].includes(state.route.page) ? 'board' : state.route.page;
  const items = [['board', '#/', '씬 보드'], ['log', '#/log', '전체 기록'], ['settings', '#/settings', '환경설정']];
  document.getElementById('nav').innerHTML = items.map(([key, href, label]) => `<a href="${href}"${key === page ? ' aria-current="page"' : ''}>${label}</a>`).join('');
}

// 상단 ------------------------------------------------------------------------
async function loadHeader() {
  try {
    state.header = await api('GET', '/api/header');
  } catch {
    document.getElementById('chips').innerHTML = '<span class="chip warn">앱 서버 연결 끊김</span>';
    return;
  }
  const h = state.header;
  const chips = [];
  if (h.demo) chips.push('<span class="chip warn">데모 모드 · 실제 서비스에 연결하지 않음</span>');
  if (h.prep_running) chips.push(`<span class="chip run"><i class="spin"></i>전처리 ${h.prep_running}</span>`);
  if (h.drafting) chips.push(`<span class="chip run"><i class="spin"></i>프롬프트 작성 ${h.drafting}</span>`);
  if (h.generating) chips.push(`<span class="chip run"><i class="spin"></i>Morphic 생성 중 ${h.generating}</span>`);
  chips.push(`<span class="chip">오늘 ${num(h.credits_today)} 크레딧</span>`);
  chips.push(h.project_set ? `<a class="chip line" href="#/settings" title="Morphic 프로젝트">${esc(h.project_name)}</a>` : '<a class="chip warn" href="#/settings">Morphic 프로젝트 미설정</a>');
  const html = chips.join('');
  if (state.cache.__chips !== html) {
    document.getElementById('chips').innerHTML = html;
    state.cache.__chips = html;
  }
  const pending = h.pending_project;
  const banner = pending
    ? `<div class="banner"><p>대화 중인 에이전트가 Morphic 프로젝트를 <strong>${esc(pending.name || pending.id)}</strong>(으)로 바꾸려 합니다. 본인 프로젝트가 맞을 때만 바꿔 주세요.</p>
        <button class="btn primary sm" data-act="project-confirm" data-accept="1">바꾸기</button><button class="btn sm" data-act="project-confirm" data-accept="">거절</button></div>`
    : '';
  if (state.cache.__banner !== banner) {
    document.getElementById('banner').innerHTML = banner;
    state.cache.__banner = banner;
  }
}

async function loadConfig(force = false) {
  if (!state.settings || force) state.settings = await api('GET', '/api/settings');
  if (!state.clis || force) {
    // CLI 버전 확인은 앱을 켠 직후 몇 초 걸린다. 화면을 먼저 그리고, 오면 다시 그린다.
    state.clis ||= { clis: [], pending: true, checked_at: null };
    api('GET', '/api/clis').then((found) => { state.clis = found; rerender(); }).catch(() => {});
  }
}

function rerender() {
  if (state.route.page === 'cut' && state.data.cut) renderCut();
  if (state.route.page === 'settings' && state.data.morphic) renderSettings();
}

// 씬 보드 ---------------------------------------------------------------------
async function loadBoard(first, route) {
  const d = state.data;
  if (first || !d.scenes || Date.now() - (d.scenesAt || 0) > 30000) {
    d.scenes = await api('GET', '/api/scenes');
    d.scenesAt = Date.now();
  }
  const codes = d.scenes.scenes.map((s) => s.code);
  let code = state.route.scene;
  if (!code) {
    let last = null;
    try { last = localStorage.getItem('shadow.scene'); } catch { /* 저장소 없음 */ }
    code = codes.includes(last) ? last : codes[0];
  }
  d.code = code || null;
  if (code) {
    try { localStorage.setItem('shadow.scene', code); } catch { /* 저장소 없음 */ }
    d.cuts = await api('GET', `/api/scenes/${enc(code)}/cuts`);
  }
  if (route !== state.route) return;
  renderBoard();
}

function renderBoard() {
  const d = state.data;
  const ui = (state.ui.board ||= { filter: 'all' });
  shell(['board']);
  const mk = d.scenes.master_keyframe;
  const sceneList = d.scenes.scenes.map((s) => `
    <a class="scene" href="#/scene/${enc(s.code)}"${s.code === d.code ? ' aria-current="page"' : ''}>
      <span class="row" style="justify-content:space-between"><span class="code">${esc(s.code)}</span><span class="dim">채택 ${s.picked} · 작업 ${s.worked}</span></span>
      ${s.title ? `<span class="dim">${esc(s.title)}</span>` : ''}
    </a>`).join('');
  let notice = '';
  if (!mk.configured) notice = '<p class="note">master-keyframe 주소가 없습니다. <a href="#/settings">환경설정</a>에 입력하면 씬과 컷이 여기 나옵니다.</p>';
  else if (!mk.ok) notice = `<p class="note fail">master-keyframe에 연결하지 못했습니다: ${esc(mk.error)}. 이 PC에 있는 작업 기록만 보여 줍니다.</p>`;

  let main = '';
  if (!d.code) {
    main = `${notice}<p class="empty">아직 씬이 없습니다. master-keyframe을 연결하거나, 아래에서 씬 코드와 컷 번호로 바로 여세요.</p>`;
  } else {
    const cuts = d.cuts.cuts;
    const counts = d.cuts.counts;
    const summary = [`컷 ${cuts.length}개`, ...Object.entries(GROUPS).filter(([key]) => counts[key]).map(([key, label]) => `${label} ${counts[key]}`)].join(' · ');
    const filters = [['all', '전체', cuts.length], ...Object.entries(GROUPS).map(([key, label]) => [key, label, counts[key] || 0])]
      .map(([key, label, count]) => `<button type="button" class="btn sm" data-act="filter" data-key="${key}" aria-pressed="${ui.filter === key}">${label} ${count}</button>`).join('');
    const shown = cuts.filter((c) => ui.filter === 'all' || c.group === ui.filter);
    const cards = shown.map((c) => {
      const take = c.picked[0] || c.thumb_take;
      const shots = c.shots || [];
      const left = shots.filter((x) => !x.by.length).map((x) => x.label);
      const elsewhere = [...new Set(shots.flatMap((x) => x.by).map((by) => by.split('·')[0]).filter((unit) => unit !== c.label))];
      // 샷이 여럿이거나 다른 컷의 작업에 묶인 샷이 있으면 샷별로 보여 준다.
      const chips = shots.length > 1 || elsewhere.length
        ? `<div class="shotchips" aria-label="샷별 채택">${shots.map((x) => `<span class="shotchip${x.by.length ? ' on' : ''}" title="${esc(x.by.length ? `${x.by.join(', ')}로 채택` : '채택 전')}">${esc(x.label)}</span>`).join('')}</div>` : '';
      const media = take
        ? `<video src="/files/${enc(c.scene)}/${c.label}/takes/${take}.mp4#t=0.1" preload="metadata" muted playsinline></video><span class="tag">${take}${c.picked.length ? ' 채택' : ''}</span>`
        : c.thumb_url ? `<img src="${esc(c.thumb_url)}" alt="" loading="lazy"><span class="tag">앵커샷</span>` : '자료 없음';
      const note = c.group === 'picked' ? (c.picked.length ? `테이크 ${c.take_count}개 · ${c.picked.join(', ')} 채택${elsewhere.length ? ` · ${elsewhere.join(', ')}에도 담김` : ''}` : `${elsewhere.join(', ')}의 테이크에 담겨 채택됨`)
        : c.group === 'partial' ? `아직 채택 전인 샷: ${left.join(', ')}`
        : c.group === 'review' ? `테이크 ${c.take_count}개 · 채택할 테이크를 골라 주세요`
        : c.group === 'running' ? c.status
        : c.group === 'fail' ? '마지막 테이크 실패 · 사유 보기'
        : c.draft_count ? `프롬프트 초안 v${c.draft_count} 있음 · 아직 생성 전`
        : c.steps.material === 'done' ? '자료 받음' : '자료를 아직 받지 않음';
      const meta = [c.mode, c.runtime_seconds && `${c.runtime_seconds}초`, c.shot_count > 1 && `샷 ${c.shot_count}개`].filter(Boolean).join(' · ');
      return `<a class="card" href="#/cut/${enc(c.scene)}/${c.cut}">
        <div class="thumb">${media}</div>
        <div class="body">
          <div class="row" style="gap:8px"><span class="code">${c.label}</span><span class="dim">${esc(meta)}</span><span class="status ${c.group}" style="margin-left:auto">${esc(c.status)}</span></div>
          ${c.title ? `<p class="small">${esc(c.title)}</p>` : ''}
          <div class="steps">${[['material', '자료'], ['prep', '전처리'], ['generate', '생성'], ['pick', '채택']].map(([key, label]) => `<div><i class="${c.steps[key]}"></i>${label}</div>`).join('')}</div>
          ${chips}
          <p class="dim">${esc(note)}</p>
        </div></a>`;
    }).join('');
    const sc = d.cuts.scenario || {};
    const scLine = sc.error ? `시나리오를 읽지 못했습니다: ${sc.error}`
      : sc.source === 'scene' ? `시나리오: 이 씬에 직접 넣음 · 컷 ${(sc.cuts || []).length}개`
      : sc.source === 'folder' ? `시나리오: ${sc.file} · 컷 ${(sc.cuts || []).length}개`
      : '시나리오 없음 — 넣으면 프롬프트를 만들 때 함께 읽힙니다';
    main = `<div class="page-head"><div class="title-row"><h1>${esc(d.code)}</h1>${d.cuts.title ? `<span>${esc(d.cuts.title)}</span>` : ''}<p class="muted">${summary}</p><p class="small ${sc.source && !sc.error ? 'dim' : 'warn'}">${esc(scLine)}</p></div>
        <div class="row"><button type="button" class="btn" data-act="scenario-open">${sc.source ? '시나리오' : '시나리오 넣기'}</button><a class="btn" href="#/reel/${enc(d.code)}">이어보기 · 내보내기</a></div></div>
      ${notice}
      <div class="filters" role="group" aria-label="상태로 걸러 보기">${filters}</div>
      ${shown.length ? `<div class="cards">${cards}</div>`
        : cuts.length ? '<p class="empty">이 상태에 해당하는 컷이 없습니다.</p>'
        : '<p class="empty">이 씬에는 아직 컷이 없습니다. master-keyframe에 없는 씬 코드라면 왼쪽에서 컷 번호까지 넣어 바로 열 수 있습니다.</p>'}`;
  }
  put('board', `<div class="board">
    <aside><div class="row" style="justify-content:space-between;padding:0 8px"><h3>씬</h3><span class="dim">master-keyframe 기준</span></div>
      <div class="stack tight">${sceneList || '<p class="dim" style="padding:0 8px">없음</p>'}</div>
      <form class="sub" data-submit="open-cut"><span class="label">씬 또는 컷 바로 열기</span>
        <div class="row"><input type="text" name="scene" aria-label="씬 코드" placeholder="S17" class="w-s" required><input type="number" name="cut" aria-label="컷 번호 (비우면 씬 보드)" placeholder="컷 (선택)" min="1" class="w-s"></div>
        <button class="btn sm">열기</button></form>
    </aside>
    <div class="main">${main}</div></div>`);
}

// 씬 이어보기 -------------------------------------------------------------------
// 채택본(없으면 최신 테이크)을 컷 순서대로 이어 본다. 플레이어는 한 번만 그리고 직접 다룬다.
// 3초마다 다시 읽어도 재생 중인 영상이 끊기지 않게 하기 위해서다.
const reelUi = () => (state.ui[`reel:${state.route.scene}`] ||= { index: null, over: {}, auto: true, joined: false, unpicked: false, result: null, exporting: false });

function reelItems() {
  const ui = reelUi();
  return state.data.reel.cuts.map((c) => {
    const id = c.takes.some((t) => t.id === ui.over[c.key]) ? ui.over[c.key] : c.take;
    return { ...c, shown: c.takes.find((t) => t.id === id) || null };
  });
}

async function loadReel(first, route) {
  const reel = await api('GET', `/api/scenes/${enc(route.scene)}/reel`);
  if (route !== state.route) return;
  state.data.reel = reel;
  const ui = reelUi();
  const items = reelItems();
  if (ui.index === null || !items[ui.index]?.shown) ui.index = items.findIndex((c) => c.shown);
  renderReel();
  const video = document.getElementById('reel-video');
  if (video && !video.dataset.bound) {
    video.dataset.bound = '1';
    video.addEventListener('ended', () => {
      const next = reelItems().findIndex((c, i) => i > reelUi().index && c.shown);
      if (reelUi().auto && next >= 0) reelShow(next, true);
    });
  }
  if (video && !video.getAttribute('src') && ui.index >= 0) reelShow(ui.index, false);
}

function reelShow(index, play) {
  const ui = reelUi();
  const item = reelItems()[index];
  if (!item?.shown) return;
  ui.index = index;
  const video = document.getElementById('reel-video');
  if (video) {
    if (video.getAttribute('src') !== item.shown.url) video.src = item.shown.url;
    else video.currentTime = 0;
    if (play) video.play().catch(() => {});
  }
  renderReel();
}

function renderReel() {
  const r = state.data.reel;
  const ui = reelUi();
  const items = reelItems();
  const scene = state.route.scene;
  shell(['reel-head', 'reel-stage', 'reel-now', 'reel-strip']);
  const missing = items.filter((c) => !c.picked).map((c) => c.name);
  let result = '';
  if (ui.exporting) result = '<p class="note run"><span class="row"><i class="spin"></i>내보내는 중입니다. 한 파일로 이을 때는 조금 걸립니다.</span></p>';
  else if (ui.result) {
    const x = ui.result;
    result = `<div class="note"><p><strong>${x.files.length}개 컷</strong>을 내보냈습니다: <span class="mono">${esc(x.folder)}</span></p>
      ${x.joined ? `<p>이어 붙인 파일: <span class="mono">${esc(x.joined.split(/[\\/]/).pop())}</span></p>` : ''}
      ${x.skipped.length ? `<p>빠진 컷: ${esc(x.skipped.join(', '))}</p>` : ''}
      <p class="dim">프리미어나 캡컷에는 이 폴더의 파일을 이름순으로 끌어다 놓으면 컷 순서대로 들어갑니다. 채택을 바꾸고 다시 내보내면 같은 이름의 파일이 바뀝니다.</p></div>
      ${x.join_error ? `<p class="note fail">${esc(x.join_error)}</p>` : ''}`;
  }
  put('reel-head', `<div class="page" style="padding-bottom:0">
    <div class="crumbs"><a href="#/scene/${enc(scene)}">씬 보드</a><span>/</span><span>${esc(scene)} 이어보기</span></div>
    <div class="page-head">
      <div class="title-row"><h1>${esc(scene)}</h1><span>이어보기</span><p class="muted">구간 ${items.length}개 · 영상 ${r.playable}개 · 채택 ${r.picked}개 · 약 ${Number(r.seconds).toFixed(1)}초</p></div>
      <div class="row">
        <label class="check"><input type="checkbox" data-change="reel-opt" data-key="unpicked"${ui.unpicked ? ' checked' : ''}>채택 안 된 컷은 최신 테이크로</label>
        <label class="check"><input type="checkbox" data-change="reel-opt" data-key="joined"${ui.joined ? ' checked' : ''}>한 파일로도 잇기</label>
        <button class="btn primary" data-act="reel-export"${ui.exporting || !r.playable ? ' disabled' : ''}>채택본 내보내기</button>
        ${r.exported || ui.result ? '<button class="btn" data-act="reel-open-folder">내보낸 폴더 열기</button>' : ''}
      </div>
    </div>
    ${result}
    ${r.conflicts.length ? `<p class="note fail">같은 샷이 두 테이크에 들어 있습니다. 한쪽 채택을 풀어 주세요: ${esc(r.conflicts.join(' / '))}</p>` : ''}
    ${r.playable && missing.length && !ui.unpicked ? `<p class="dim">채택 전이라 내보내기에서 빠지는 구간: ${esc(missing.join(', '))}</p>` : ''}
  </div>`);
  if (!r.playable) {
    put('reel-stage', '<div class="page"><p class="empty">이어 볼 영상이 아직 없습니다. 컷에서 생성을 마치면 여기 나옵니다.</p></div>');
    put('reel-now', '');
    put('reel-strip', '');
    return;
  }
  put('reel-stage', '<div class="page" style="padding-bottom:0"><div class="player reel-player"><video id="reel-video" controls playsinline preload="auto"></video></div></div>');
  const cur = items[ui.index] || items.find((c) => c.shown);
  const before = items.map((c, i) => (c.shown && i < ui.index ? i : -1)).filter((i) => i >= 0);
  const prev = before.length ? before[before.length - 1] : -1;
  const next = items.findIndex((c, i) => i > ui.index && c.shown);
  const first = items.findIndex((c) => c.shown);
  const takeButtons = cur.takes.map((t) => `<button type="button" class="btn sm" data-act="reel-take" data-id="${t.id}" aria-pressed="${t.id === cur.shown.id}">${t.id}${t.picked ? ' · 채택' : ''}</button>`).join('');
  put('reel-now', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="지금 보는 컷">
    <div class="row" style="justify-content:space-between">
      <div class="row"><span class="mono" style="font-size:18px">${esc(cur.name)}</span>${cur.title ? `<span>${esc(cur.title)}</span>` : ''}<span class="status ${cur.shown.picked ? 'picked' : 'review'}">${cur.shown.id}${cur.shown.picked ? ' 채택' : ' 채택 전'}</span></div>
      <div class="row">
        <button class="btn sm" data-act="reel-go" data-i="${first}">처음부터</button>
        <button class="btn sm" data-act="reel-go" data-i="${prev}"${prev < 0 ? ' disabled' : ''}>이전 컷</button>
        <button class="btn sm" data-act="reel-go" data-i="${next}"${next < 0 ? ' disabled' : ''}>다음 컷</button>
        <label class="check"><input type="checkbox" data-change="reel-opt" data-key="auto"${ui.auto ? ' checked' : ''}>끝나면 다음 컷으로</label>
      </div>
    </div>
    <div class="row">
      <span class="label">같은 샷을 담은 테이크</span><div class="versions" role="group" aria-label="${esc(cur.name)} 테이크 바꿔 보기">${takeButtons}</div>
      ${cur.shown.picked ? '' : `<button class="btn sm primary" data-act="reel-pick" data-cut="${cur.label}" data-take="${cur.shown.id}" data-name="${esc(cur.name)}">${esc(cur.name)}: ${cur.shown.id} 채택</button>`}
      <a class="btn sm ghost" href="#/cut/${enc(scene)}/${cur.cut}">컷 화면 열기</a>
    </div>
    ${cur.shown.memo ? `<p class="muted small">메모: ${esc(cur.shown.memo)}</p>` : ''}
  </section></div>`);
  const frames = items.map((c, i) => {
    if (!c.shown) return `<a class="frame gap" href="#/cut/${enc(scene)}/${c.cut}"><span class="thumb">${c.running ? '생성 중' : '영상 없음'}</span><span class="cap"><b class="mono">${esc(c.name)}</b><span class="dim">컷 열기</span></span></a>`;
    const seconds = c.shown.seconds ? `${Number(c.shown.seconds).toFixed(1)}초` : '';
    return `<button type="button" class="frame" data-act="reel-go" data-i="${i}" aria-pressed="${i === ui.index}" aria-label="${esc(c.name)} ${c.shown.id} 재생">
      <span class="thumb"><video src="${esc(c.shown.url)}#t=0.1" preload="metadata" muted playsinline tabindex="-1"></video><span class="tag">${c.shown.id}${c.shown.picked ? ' 채택' : ''}</span></span>
      <span class="cap"><b class="mono">${esc(c.name)}</b><span class="dim">${seconds}</span></span></button>`;
  }).join('');
  put('reel-strip', `<div class="page"><div class="strip">${frames}</div></div>`);
}

// 샷 구성 ------------------------------------------------------------------------
// 한 번에 생성할 샷은 작업자가 정한다. master-keyframe의 컷·샷 구성은 출발점일 뿐이다.
// 샷은 그림으로 보여 준다: 왼쪽부터 영상에 나오는 순서, 그림을 누르면 이번 생성에서 빼거나 넣는다.
function renderShots(c) {
  const shots = c.shots;
  const included = shots.filter((x) => x.use !== false);
  let nth = 0;
  const cards = shots.map((shot, index) => {
    const use = shot.use !== false;
    if (use) nth += 1;
    const label = esc(shot.label);
    const where = shot.manual ? '직접 추가' : shot.from ? `${shot.from}에서 가져옴` : '';
    const info = [where, shot.shot_size, shot.runtime_seconds && `${shot.runtime_seconds}초`, shot.note].filter(Boolean).map(esc).join(' · ');
    return `<li class="shotcard${use ? '' : ' off'}">
      <button type="button" class="thumb" data-act="shot-toggle" data-label="${label}" aria-pressed="${use}" title="${use ? '눌러서 이번 생성에서 빼기' : '눌러서 이번 생성에 넣기'}" aria-label="샷 ${label}: ${use ? '이번 생성에서 빼기' : '이번 생성에 넣기'}">
        ${shot.thumb_url ? `<img src="${esc(shot.thumb_url)}" alt="" loading="lazy">` : '<span>앵커샷 없음</span>'}
        <span class="tag">${use ? `${nth}번째` : '이번엔 뺌'}</span>
      </button>
      <div class="cap"><b class="mono">${label}</b><span class="dim">${info}</span></div>
      <div class="tools">
        <button type="button" class="btn sm" data-act="shot-move" data-label="${label}" data-dir="-1" title="앞으로" aria-label="샷 ${label} 앞으로"${index === 0 ? ' disabled' : ''}>◀</button>
        <button type="button" class="btn sm" data-act="shot-move" data-label="${label}" data-dir="1" title="뒤로" aria-label="샷 ${label} 뒤로"${index === shots.length - 1 ? ' disabled' : ''}>▶</button>
        <button type="button" class="btn sm" data-act="shot-pick" data-replace="${label}" title="다른 컷의 앵커샷을 빌려 쓰기">앵커 바꾸기</button>
        <button type="button" class="btn sm danger" data-act="shot-remove" data-label="${label}" title="이 구성에서 지우기" aria-label="샷 ${label} 지우기">✕</button>
      </div></li>`;
  }).join('');
  const add = `<li class="shotcard add"><button type="button" class="thumb" data-act="shot-pick" data-replace=""><b>＋</b><span>샷 붙이기</span></button>
    <div class="cap"><span class="dim">다른 컷의 샷을 이어 붙이거나, 콘티에 없는 샷을 넣습니다</span></div></li>`;
  const kind = included.length > 1 ? `멀티컷 · ${included.length}샷` : included.length === 1 ? '싱글컷' : '담을 샷 없음';
  put('cut-shots', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="이번에 생성할 샷">
    <header><h2>이번에 생성할 샷</h2><span class="status ${included.length ? 'review' : 'idle'}">${kind}</span>${c.next_covers ? `<span class="mono small">${esc(c.next_covers)}</span>` : ''}</header>
    <ul class="shotstrip">${cards}${add}</ul>
    <p class="dim">왼쪽부터 영상에 나오는 순서입니다. 그림을 누르면 이번 생성에서 빼거나 다시 넣습니다. master-keyframe의 구성은 출발점이고, 여기서 바꾼 구성은 자료를 다시 가져와도 유지됩니다.</p>
  </section></div>`);
}

// 다른 컷의 샷을 그림으로 보고 고른다. replace가 있으면 그 샷의 앵커샷만 바꾼다.
async function openShotPicker(replace) {
  const c = state.data.cut;
  const found = await run(() => api('GET', `/api/scenes/${enc(c.scene)}/shots`));
  if (!found) return;
  const have = new Set(c.shots.map((x) => `${x.origin_cut}:${x.origin_label}`));
  const rows = found.cuts.map((x) => `<div><div class="row"><b class="mono">${x.label}</b><span class="muted small">${esc(x.title)}</span>${x.cut === c.cut ? '<span class="dim">이 컷</span>' : ''}</div>
    <div class="pickshots">${x.shots.map((shot) => {
      const used = !replace && have.has(`${x.cut}:${shot.label}`);
      const info = [shot.shot_size, shot.seconds && `${shot.seconds}초`].filter(Boolean).map(esc).join(' · ');
      return `<button type="button" class="shotcard pick" data-act="shot-import" data-cut="${x.cut}" data-shot="${esc(shot.label)}" data-replace="${esc(replace)}"${used ? ' disabled' : ''}>
        <span class="thumb">${shot.thumb_url ? `<img src="${esc(shot.thumb_url)}" alt="" loading="lazy">` : '<span>앵커샷 없음</span>'}${used ? '<span class="tag">이미 있음</span>' : ''}</span>
        <span class="cap"><b class="mono">샷 ${esc(shot.label)}</b><span class="dim">${info}</span></span></button>`;
    }).join('')}</div></div>`).join('');
  dialog.className = 'wide';
  dialog.innerHTML = `<div class="stack">
    <div class="row" style="justify-content:space-between"><h2 id="dialog-title">${replace ? `샷 ${esc(replace)}의 앵커샷 바꾸기` : '샷 붙이기'}</h2><button type="button" class="btn sm" data-act="dialog-close">닫기</button></div>
    <p class="muted small">${replace
      ? `고른 샷의 앵커샷을 가져와 샷 ${esc(replace)}의 앵커샷으로 씁니다. 샷 구성과 콘티는 그대로입니다.`
      : '고른 샷이 맨 뒤에 붙습니다. 앵커샷, 영상, 전처리 결과, 콘티가 함께 옵니다. 붙인 뒤 ◀ ▶로 순서를 바꿉니다.'}</p>
    <div class="picklist">${rows || '<p class="empty">가져올 샷이 없습니다. master-keyframe이 연결돼 있거나, 다른 컷의 자료를 먼저 받아 두어야 합니다.</p>'}</div>
    ${replace ? '' : `<form class="sub" data-submit="shot-add"><span class="label">콘티에 없는 샷 넣기</span>
      <div class="row"><input type="text" name="label" aria-label="샷 이름" placeholder="인서트" class="w-s" required><input type="text" name="note" aria-label="메모 (선택)" placeholder="메모 (선택) — 프롬프트 작성에 전달됩니다" style="flex:1 1 200px"><button class="btn sm">넣기</button></div>
      <p class="dim">넣은 뒤 아래 "이 PC의 파일 추가"에서 샷 이름을 적어 앵커샷이나 영상을 올립니다.</p></form>`}
  </div>`;
  dialog.onclose = null;
  dialog.showModal();
}

// 씬 시나리오 -------------------------------------------------------------------
async function openScenario() {
  const code = state.data.code;
  if (!code) return;
  const info = await run(() => api('GET', `/api/scenes/${enc(code)}/scenario?text=true`));
  if (!info) return;
  const where = info.source === 'scene' ? '이 씬에 직접 넣은 시나리오'
    : info.source === 'folder' ? `시나리오 폴더의 ${info.file}` : '아직 없음';
  const cuts = info.cuts?.length ? ` · 컷 ${info.cuts.length}개 (${info.cuts.map((n) => `#${n}`).join(' ')})` : '';
  dialog.className = 'wide';
  dialog.innerHTML = `<div class="stack">
    <div class="row" style="justify-content:space-between"><h2 id="dialog-title">${esc(code)} 시나리오</h2><button type="button" class="btn sm" data-act="dialog-close">닫기</button></div>
    <p class="muted small">지금 쓰는 것: ${esc(where)}${esc(cuts)}</p>
    <p class="muted small">프롬프트를 만들 때 씬 대화를 새로 시작하면 씬 전체를, 대화를 이어 갈 때는 그 컷 부분을 함께 줍니다. 컷마다 <span class="mono">[CUT #1]</span> 같은 표시가 있으면 컷별로 나눠 씁니다. 여기 넣은 것이 환경설정의 시나리오 폴더보다 먼저입니다.</p>
    ${info.error ? `<p class="note fail">${esc(info.error)}</p>` : ''}
    <div class="row"><label class="btn sm">텍스트 파일 열기<input type="file" accept=".txt,text/plain" data-change="scenario-file" hidden></label><span class="dim small">UTF-8 텍스트(.txt)</span></div>
    <textarea id="scenario-text" rows="18" aria-label="시나리오 원문" placeholder="S# 2 공연장 외곽. N.&#10;&#10;[CUT #1] 부감 비행 샷 :&#10;…">${esc(info.text || '')}</textarea>
    <div class="row"><button type="button" class="btn primary" data-act="scenario-save">이 씬에 넣기</button>${info.source === 'scene' ? '<button type="button" class="btn" data-act="scenario-clear">직접 넣은 것 지우기</button>' : ''}</div>
  </div>`;
  dialog.onclose = null;
  dialog.showModal();
}

// 컷 --------------------------------------------------------------------------
const cutKey = () => `${state.route.scene}/${state.route.cut}`;
const cutPath = (tail = '') => `/api/cuts/${enc(state.route.scene)}/${enc(state.route.cut)}${tail}`;
const cutUi = () => (state.ui[cutKey()] ||= { instruction: '', seconds: '', resolution: '', version: null, sel: null, editing: false, memo: null, baseTake: null });

async function loadCut(first, route) {
  if (first) await loadConfig();
  const cut = await api('GET', `/api/cuts/${enc(route.scene)}/${enc(route.cut)}`);
  if (route !== state.route) return;
  state.data.cut = cut;
  renderCut();
  ensureEstimate();
}

function applyCut(data) {
  if (!data) return;
  // 초안·생성 시작 응답은 { cut: {...} }로 감싸져 오고, 나머지는 컷 기록 그대로 온다(기록의 cut은 번호).
  state.data.cut = data.cut && typeof data.cut === 'object' ? data.cut : data;
  renderCut();
  ensureEstimate();
  loadHeader();
}

async function ensureEstimate() {
  const c = state.data.cut;
  const ui = cutUi();
  const draft = currentDraft(c, ui);
  if (!draft) return;
  const resolution = ui.resolution || c.estimate.resolution;
  const seconds = draft.seconds || c.seconds_default;
  const key = `${resolution}|${seconds}|${ui.draftMode ? 'draft' : 'full'}|${c.refs.map((r) => r.input_id).join(',')}`;
  if (ui.estKey === key) return;
  ui.estKey = key;
  try {
    ui.estimate = await api('GET', cutPath(`/estimate?resolution=${enc(resolution)}&seconds=${seconds}${ui.draftMode ? '&draft=true' : ''}`));
  } catch (error) {
    ui.estimate = { error: error.message };
  }
  if (cutKey() === `${c.scene}/${state.route.cut}`) renderCut();
}

const currentDraft = (c, ui) => (c.drafts.length ? c.drafts.find((d) => d.version === ui.version) || c.drafts[c.drafts.length - 1] : null);
const diffHtml = (diff) => diff.map((d) => `<p class="${d.op === '-' ? 'minus' : 'plus'}">${d.op === '-' ? '−' : '+'} ${esc(d.text)}</p>`).join('');
// 바뀐 부분은 길어서 접어 둔다. 펼친 것은 화면이 3초마다 다시 그려져도 펼친 채로 둔다(cutUi().diffOpen).
const diffBlock = (key, title, diff) => {
  const open = (cutUi().diffOpen || {})[key];
  const added = diff.filter((d) => d.op !== '-').length;
  return `<details class="diff stack tight" data-diff="${esc(key)}"${open ? ' open' : ''}>
    <summary><b>${esc(title)}</b> <span class="dim">문장 ${diff.length - added}개 빠지고 ${added}개 더해짐${open ? '' : ' · 눌러서 보기'}</span></summary>${diffHtml(diff)}</details>`;
};

function renderCut() {
  const c = state.data.cut;
  const ui = cutUi();
  shell(['cut-head', 'cut-shots', 'cut-new', 'cut-takes', 'cut-inputs', 'cut-add', 'cut-materials']);
  renderShots(c);
  const s = c.summary;
  const credits = c.takes.reduce((sum, t) => sum + (t.credits_charged || 0) + (t.final?.status === 'done' ? t.final.credits_charged || 0 : 0), 0);
  const running = c.activities.filter((a) => a.status === 'running');

  // 머리 ----------------------------------------------------------------------
  put('cut-head', `<div class="page" style="padding-bottom:0"><div class="page-head">
    <div class="stack tight">
      <nav class="crumbs" aria-label="현재 위치"><a href="#/">씬 보드</a><span aria-hidden="true">/</span><a href="#/scene/${enc(c.scene)}">${esc(c.scene)}</a><span aria-hidden="true">/</span><span>${c.label}</span></nav>
      <div class="title-row"><h1>${esc(c.scene)} · ${c.label}</h1>${c.title ? `<span>${esc(c.title)}</span>` : ''}<span class="status ${s.group}">${esc(s.status)}</span></div>
      <p class="muted">${[c.mode_resolved, `${c.seconds_default}초`, '21:9', `테이크 ${c.takes.length}개`, credits ? `이 컷에 ${num(credits)} 크레딧 사용` : ''].filter(Boolean).join(' · ')}</p>
    </div>
    <div class="row">
      <label class="row" style="gap:6px">방식<select id="mode" data-change="mode" class="w-m">
        <option value=""${c.mode ? '' : ' selected'}>자동 (${c.mode_resolved})</option>
        <option value="i2v"${c.mode === 'i2v' ? ' selected' : ''}>i2v · 앵커샷만</option>
        <option value="v2v"${c.mode === 'v2v' ? ' selected' : ''}>v2v · 블록아웃 영상</option></select></label>
      <button class="btn" data-act="materials">${c.materials ? '자료 다시 가져오기' : 'master-keyframe에서 자료 가져오기'}</button>
      <button class="btn" data-act="open-folder">컷 폴더 열기</button>
    </div></div></div>`);

  // 새 테이크 -------------------------------------------------------------------
  const cli = state.settings.cli;
  const cliInfo = state.clis.clis.find((x) => x.id === cli) || {};
  const drafting = running.find((a) => a.kind === 'draft');
  const lastDraftError = c.activities.find((a) => a.kind === 'draft' && a.status !== 'running');
  const draft = currentDraft(c, ui);
  const hasDrafts = c.drafts.length > 0;
  let draftNote = '';
  if (drafting) draftNote = `<p class="note run row"><i class="spin"></i>${esc(drafting.stage || '작성 중')} · ${fmtSpan(drafting.started_at)} 경과. 스킬 문서를 읽고 쓰느라 몇 분 걸릴 수 있습니다.</p>`;
  else if (lastDraftError && lastDraftError.status === 'error') draftNote = `<p class="note fail">프롬프트 작성에 실패했습니다: ${esc(lastDraftError.error)}</p>`;
  if (!state.clis.pending && !cliInfo.installed && !state.header?.demo) draftNote += `<p class="note fail">${esc(CLI_NAME[cli])}가 이 PC에 없습니다. <a href="#/settings">환경설정</a>에서 다른 CLI를 고르거나, 대화 중인 에이전트에게 초안을 맡기세요.</p>`;

  let draftPanel = '';
  if (draft) {
    const latest = c.drafts[c.drafts.length - 1];
    const convWord = { continue: '씬 대화 이어서', new: '새 대화', single: '대화 밖에서 한 번' }[draft.conversation];
    const by = draft.source === 'cli' ? `${CLI_NAME[draft.cli] || draft.cli}${draft.model ? ` · ${draft.model}` : ''}${draft.effort ? ` · ${draft.effort}` : ''}${convWord ? ` · ${convWord}` : ''}${draft.elapsed_s ? ` · ${Math.round(draft.elapsed_s)}초` : ''}`
      : draft.source === 'agent' ? `대화 중인 에이전트${draft.cli ? ` (${draft.cli})` : ''}가 저장` : '직접 수정';
    const est = ui.estimate || {};
    const generating = running.some((a) => a.kind === 'generate');
    const nowRefs = c.refs.map((r) => `${r.tag}:${r.input_id}`).join();
    const draftRefs = (draft.refs || []).map((r) => `${r.tag}:${r.input_id}`).join();
    const refsChanged = draftRefs && draftRefs !== nowRefs;
    const blocked = !c.project.id ? 'Morphic 프로젝트를 먼저 정해야 합니다' : !c.refs.length ? '생성에 쓸 레퍼런스가 없습니다' : est.error || '';
    const body = ui.editing
      ? `<div class="cols"><div class="field"><label for="edit-en">영문 프롬프트</label><textarea id="edit-en" class="code" rows="16" data-input="editEn">${esc(ui.editEn)}</textarea></div>
          <div class="field"><label for="edit-ko">한글 요약</label><textarea id="edit-ko" rows="8" data-input="editKo">${esc(ui.editKo)}</textarea>
          <label for="edit-why">무엇을 고쳤는지 (선택)</label><input type="text" id="edit-why" data-input="editWhy" value="${esc(ui.editWhy || '')}"></div></div>
        <div class="row"><button class="btn primary" data-act="edit-save">새 버전으로 저장</button><button class="btn" data-act="edit-cancel">취소</button></div>`
      : `<div class="cols"><div class="stack tight"><h3>영문 프롬프트</h3><p class="prompt">${esc(draft.prompt_en)}</p></div>
          <div class="stack tight"><h3>한글 요약</h3><p class="prompt ko">${esc(draft.prompt_ko || '(없음)')}</p>${draft.note ? `<h3>설정 · 가정</h3><p class="prompt ko small muted">${esc(draft.note)}</p>` : ''}</div></div>
        ${refsChanged ? '<p class="note fail">이 초안을 만든 뒤 레퍼런스 구성이 바뀌어 @image/@video 번호가 다를 수 있습니다. 수정 요청으로 새 버전을 만드는 것이 안전합니다.</p>' : ''}
        <div class="row">
          <button class="btn primary" data-act="gen-open"${blocked || generating ? ' disabled' : ''}>Morphic에서 생성${est.total ? ` · 예상 ${num(est.total)} 크레딧` : ''}</button>
          <label class="row" style="gap:6px">해상도<select id="resolution" data-change="resolution" class="w-s"${ui.draftMode ? ' disabled' : ''}>${ui.draftMode ? '<option selected>480p</option>' : ['480p', '720p', '1080p'].map((r) => `<option${(ui.resolution || c.estimate.resolution) === r ? ' selected' : ''}>${r}</option>`).join('')}</select></label>
          <label class="row" style="gap:6px" title="Seedance 2.5 Draft: 빠른 480p 미리보기(일반 480p와 같은 값). 마음에 들면 14일 안에 같은 영상을 1080p로 완성합니다."><input type="checkbox" data-change="draftmode"${ui.draftMode ? ' checked' : ''}>드래프트 (480p 미리보기)</label>
          <button class="btn" data-act="edit-start">직접 고치기</button>
          <button class="btn" data-act="copy" data-what="draft">복사</button>
          <span class="small muted">${blocked ? esc(blocked) : generating ? '생성이 진행 중입니다' : `생성 위치: Morphic 프로젝트 <strong>${esc(c.project.name)}</strong>`}</span>
        </div>`;
    draftPanel = `<div class="sub">
      <div class="row"><h3>프롬프트 초안</h3>
        <div class="versions" role="group" aria-label="초안 버전">${c.drafts.map((d) => `<button class="btn sm" data-act="version" data-v="${d.version}" aria-pressed="${d.version === draft.version}">v${d.version}</button>`).join('')}</div>
        <span class="dim">${esc(by)} · ${fmtTime(draft.created_at)} · ${draft.seconds}초${draft.seconds_by === 'cli' && draft.seconds_start !== draft.seconds ? ` (내용에 맞게 CLI가 정함 · 출발 ${draft.seconds_start}초)` : ''}${draft.version !== latest.version ? ' · 최신 버전이 아닙니다' : ''}</span></div>
      ${draft.instruction ? `<p class="request"><span class="tag">요청</span><span>${esc(draft.instruction)}</span></p>` : ''}
      ${draft.conversation_note ? `<p class="small dim">${esc(draft.conversation_note)}</p>` : ''}
      ${draft.diff?.length ? diffBlock(`draft-${draft.version}`, `v${draft.version - 1}에서 바뀐 부분`, draft.diff) : ''}
      ${body}</div>`;
  }
  const base = ui.baseTake ? `<p class="note row">${ui.baseTake}의 프롬프트를 바탕으로 고칩니다.<button class="btn sm" data-act="base-clear">취소</button></p>` : '';
  // 이번 초안에 쓸 모델·effort. 고르지 않으면(undefined) 환경설정 값, '__cli__'은 CLI 기본값(빈 문자열)으로 보낸다.
  const defModel = state.settings.models[cli] || '';
  const defEffort = state.settings.efforts[cli] || '';
  const pickModel = ui.cliModel?.[cli];
  const pickEffort = ui.cliEffort?.[cli];
  const runModel = pickModel === undefined ? defModel : pickModel;
  const pickValue = (v) => (v === undefined ? '' : v === '' ? '__cli__' : v);
  const runSelect = (id, kind, picked, def, values) => `<select id="${id}" data-change="${kind}" class="w-m"${drafting ? ' disabled' : ''}>
      <option value=""${picked === '' ? ' selected' : ''}>기본값 · ${esc(def || 'CLI 기본값')}</option>
      ${def ? `<option value="__cli__"${picked === '__cli__' ? ' selected' : ''}>CLI 기본값</option>` : ''}
      ${values.map((v) => `<option value="${esc(v.value)}"${picked === v.value ? ' selected' : ''}>${esc(v.label)}</option>`).join('')}</select>`;
  const modelPick = runSelect('run-model', 'run-model', pickValue(pickModel), defModel, cliInfo.models || []);
  const effortPick = cliInfo.efforts?.length
    ? runSelect('run-effort', 'run-effort', pickValue(pickEffort), defEffort, cliInfo.efforts.map((e) => ({ value: e, label: e })))
    : '<span class="dim">없음</span>';
  // 씬 대화: 첫 초안에서 스킬과 자료를 읽고, 다음 초안부터는 같은 대화를 이어 가서 빠르다.
  const conv = c.conversation || {};
  let convLine = '';
  if (conv.resumable) {
    const otherModel = conv.active && runModel !== (conv.model || '');
    const status = otherModel
      ? `고른 모델(${runModel || 'CLI 기본값'})이 씬 대화의 모델(${conv.model || 'CLI 기본값'})과 달라 다음 초안은 새 대화로 시작합니다(스킬과 자료를 처음부터 읽어 몇 분 걸립니다).`
      : conv.active
      ? `씬 대화를 이어 갑니다 · 이 대화의 초안 ${conv.drafts}개 (${(conv.cuts || []).join(', ')}). 스킬과 자료를 다시 읽지 않아 더 빠릅니다.`
      : conv.next_new_reason
        ? `${conv.next_new_reason} — 다음 초안은 새 대화로 시작합니다(스킬과 자료를 처음부터 읽어 몇 분 걸립니다).`
        : '이 씬의 첫 초안은 새 대화로 시작합니다(스킬과 자료를 처음부터 읽어 몇 분 걸립니다).';
    convLine = `<div class="row small dim"><span>${esc(status)}</span>${conv.active && !otherModel
      ? `<label class="row" style="gap:6px"><input type="checkbox" data-change="newconv"${ui.newConversation ? ' checked' : ''}${drafting ? ' disabled' : ''}>새 대화로 시작</label>`
      : ''}</div>`;
  }
  put('cut-new', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="새 테이크">
    <header><h2>새 테이크</h2><span class="muted small">스킬로 프롬프트를 만들고, 확인한 뒤 생성합니다. 대화 중인 에이전트에게 시켜도 여기 같은 기록에 쌓입니다.</span></header>
    <div class="split">
      <div class="sub"><dl class="kv" style="grid-template-columns:1fr 1fr">
        <div><dt>스킬</dt><dd>${esc(c.skill)}</dd></div><div><dt>실행 CLI</dt><dd>${esc(CLI_NAME[cli])}${cliInfo.installed || state.clis.pending ? '' : ' (없음)'}</dd></div>
        <div><dt><label for="run-model">모델</label></dt><dd>${modelPick}</dd></div><div><dt><label for="run-effort">effort</label></dt><dd>${effortPick}</dd></div></dl>
        <span class="small dim">여기서 고른 값은 이 컷에서 만드는 초안에만 씁니다. <a href="#/settings">기본값은 환경설정에서</a></span></div>
      <div class="stack">
        <div class="field"><label for="instruction">${hasDrafts ? '수정 요청' : '추가 지시 (선택)'}</label>
          <textarea id="instruction" rows="3" data-input="instruction" placeholder="${hasDrafts ? '예: 손 동작을 박자에 맞춰 더 빠르게. 돌아보기 전에 반 박자 멈춤.' : '예: 대사는 없음. 마지막 1초는 표정만.'}">${esc(ui.instruction)}</textarea></div>
        ${base}
        <div class="row">
          <label class="row" style="gap:6px" title="비워 두면 CLI가 대사·행동에 맞게 정합니다(콘티 합 또는 앞 초안 길이에서 출발). 적으면 그 길이로 고정합니다.">길이(초)<input type="number" id="seconds" class="w-s" min="4" max="30" data-input="seconds" value="${esc(ui.seconds)}" placeholder="자동"></label>
          ${hasDrafts
            ? `<button class="btn primary" data-act="draft-run"${drafting ? ' disabled' : ''}>요청대로 고쳐 새 버전 만들기</button><button class="btn" data-act="draft-fresh"${drafting ? ' disabled' : ''}>처음부터 다시 쓰기</button>`
            : `<button class="btn primary" data-act="draft-fresh"${drafting ? ' disabled' : ''}>프롬프트 생성</button>`}
        </div>
        ${convLine}
        ${draftNote}
      </div>
    </div>${draftPanel}</section></div>`);

  // 테이크 ---------------------------------------------------------------------
  if (!c.takes.some((t) => t.id === ui.sel)) ui.sel = c.picked[0] || (c.takes.length ? c.takes[c.takes.length - 1].id : null);
  let takes = '<p class="empty">아직 테이크가 없습니다. 위에서 초안을 만들고 생성하면 여기에 쌓입니다.</p>';
  if (c.takes.length) {
    const list = [...c.takes].reverse().map((t) => {
      const picked = c.picked.includes(t.id);
      const chip = picked ? '<span class="status picked">채택</span>' : t.status === 'done' ? '' : `<span class="status ${t.status === 'failed' ? 'fail' : 'running'}">${TAKE_STATUS[t.status] || t.status}</span>`;
      const finalDone = t.final?.status === 'done' ? t.final.credits_charged || 0 : 0;
      const charge = (t.credits_charged ?? t.credits_estimated) + finalDone;
      return `<button type="button" class="take" data-act="take" data-id="${t.id}" aria-pressed="${ui.sel === t.id}">
        <span class="head"><span class="id">${t.id}</span><span class="dim">${fmtTime(t.created_at)}</span><span style="margin-left:auto">${chip}</span></span>
        <span class="dim">${esc(t.covers_text)} · ${t.resolution} · ${t.seconds}초 · ${num(charge)} 크레딧${t.credits_charged == null ? ' (예상)' : ''}${finalDone ? ' (1080p 완성 포함)' : ''}</span>
        ${t.memo ? `<span class="small">${esc(t.memo)}</span>` : ''}</button>`;
    }).join('');
    const t = c.takes.find((x) => x.id === ui.sel);
    const picked = c.picked.includes(t.id);
    let player = '';
    if (t.status === 'done' && t.url) player = `<div class="player"><video src="${esc(t.url)}" controls loop playsinline preload="metadata"></video></div>`;
    else if (t.status === 'failed') player = `<p class="note fail">생성에 실패했습니다: ${esc(t.error)}<br>이 테이크는 과금되지 않은 것으로 기록했습니다. Morphic에서 실제 과금 여부를 한 번 확인해 주세요.</p>`;
    else player = `<p class="note run row"><i class="spin"></i>${esc(t.stage || '진행 중')} · ${fmtSpan(t.created_at)} 경과. 창을 닫아도 계속 진행되고, 앱을 다시 켜면 이어서 확인합니다.</p>`;
    const memo = ui.memo !== null
      ? `<div class="field"><label for="memo">메모</label><textarea id="memo" rows="2" data-input="memo">${esc(ui.memo)}</textarea><div class="row"><button class="btn sm primary" data-act="memo-save">저장</button><button class="btn sm" data-act="memo-cancel">취소</button></div></div>`
      : t.memo ? `<p class="small"><span class="label">메모</span> ${esc(t.memo)}</p>` : '';
    takes = `<div class="split"><div class="takes">${list}</div>
      <div class="stack">
        ${player}
        <div class="row">
          ${t.status === 'done' ? `<button class="btn${picked ? '' : ' primary'}" data-act="pick">${picked ? '채택 해제' : '이 테이크 채택'}</button>` : ''}
          <button class="btn" data-act="copy" data-what="take">프롬프트 복사</button>
          <button class="btn" data-act="base-take">이 프롬프트를 고쳐 다시 만들기</button>
          <button class="btn" data-act="memo-start">메모 ${t.memo ? '고치기' : '쓰기'}</button>
        </div>
        ${finalHtml(t)}
        ${memo}
        <dl class="kv">
          <div><dt>모델 · 방식</dt><dd>${esc(t.model)} · ${t.mode}${t.final?.status === 'done' ? ' → 1080p 완성' : ''}</dd></div>
          <div><dt>해상도 · 길이</dt><dd>${t.resolution} · ${t.seconds}초 · ${t.aspect_ratio}</dd></div>
          <div><dt>크레딧</dt><dd>${t.credits_charged != null ? `${num(t.credits_charged)} (과금)` : `${num(t.credits_estimated)} (예상)`}${t.final && t.final.status !== 'failed' ? ` + 1080p 완성 ${t.final.credits_charged != null ? `${num(t.final.credits_charged)} (과금)` : `${num(t.final.credits_estimated)} (${t.final.credits_exact ? '예상' : '상한'})`}` : ''}</dd></div>
          <div><dt>생성 시각 · 소요</dt><dd>${fmtTime(t.created_at)}${t.finished_at ? ` · ${fmtSpan(t.created_at, t.finished_at)}` : ''}</dd></div>
          <div><dt>초안 버전</dt><dd>v${t.draft_version}</dd></div>
          <div><dt>Morphic 프로젝트</dt><dd>${esc(t.project_name)}</dd></div>
          ${t.generation_id ? `<div><dt>Morphic 생성 ID</dt><dd class="mono small">${esc(t.generation_id)}</dd></div>` : ''}
        </dl>
        <div class="cols">
          <div class="stack tight"><h3>영문 프롬프트</h3><p class="prompt">${esc(t.prompt_en)}</p></div>
          <div class="stack">
            <div class="stack tight"><h3>한글 요약</h3><p class="prompt ko">${esc(t.prompt_ko || '(없음)')}</p></div>
            ${t.instruction ? `<p class="request"><span class="tag">수정 요청</span><span>${esc(t.instruction)}</span></p>` : ''}
            ${t.diff?.length ? diffBlock(`take-${t.id}`, '앞 테이크에서 바뀐 부분', t.diff) : ''}
            <div class="stack tight"><h3>레퍼런스 연결</h3><ul class="refs">${t.refs.map((r) => `<li><span class="t">${esc(r.tag)}</span><span>${esc(r.title)}</span></li>`).join('')}</ul></div>
          </div>
        </div>
      </div></div>`;
  }
  put('cut-takes', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="테이크"><header><h2>테이크</h2></header>${takes}</section></div>`);

  // 입력 준비 -------------------------------------------------------------------
  const tiles = c.inputs.map((i) => {
    const busy = i.status === 'queued' || i.status === 'running';
    const isVideo = i.kind === 'previz' || i.kind === 'blockout';
    const media = !i.url ? (busy ? '<i class="spin"></i>' : '파일 없음') : isVideo ? `<video src="${esc(i.url)}#t=0.1" preload="metadata" muted playsinline controls></video>` : `<img src="${esc(i.url)}" alt="${esc(i.title)}" loading="lazy">`;
    const job = i.job || {};
    const progress = busy ? `<div class="bar" role="progressbar" aria-valuenow="${Math.round((job.progress || 0) * 100)}" aria-valuemin="0" aria-valuemax="100"><span style="width:${Math.round((job.progress || 0) * 100)}%"></span></div>
      <span class="small" style="color:var(--blue-text)">${esc(job.stage || '대기')}${job.position ? ` · 대기 ${job.position}번째` : ''} · ${Math.round((job.progress || 0) * 100)}%</span>` : '';
    const prep = i.status !== 'ready' ? '' : i.kind.startsWith('anchor')
      ? `<button class="btn sm" data-act="prep" data-op="upscale" data-id="${i.id}">업스케일</button><button class="btn sm" data-act="prep" data-op="denoise" data-id="${i.id}">노이즈 제거</button>`
      : i.kind === 'previz' ? `<button class="btn sm primary" data-act="prep" data-op="blockout" data-id="${i.id}">블록아웃 변환</button>` : '';
    return `<div class="tile${i.use ? '' : ' off'}">
      <div class="thumb">${media}</div>
      <div class="info">
        <span class="kind">${esc(i.label)}${i.source ? ` · ${esc(i.source)}` : ''}</span>
        <span class="name">${esc(i.title)}</span>
        ${metaText(i.meta) ? `<span class="dim mono">${metaText(i.meta)}</span>` : ''}
        ${progress}
        ${i.status === 'error' ? `<p class="note fail small">${esc(i.error)}</p>` : ''}
        ${i.status === 'ready' ? `<div class="row" style="justify-content:space-between"><label class="check"><input type="checkbox" data-change="use" data-id="${i.id}"${i.use ? ' checked' : ''}>생성에 사용</label>
          <span class="tagchip${i.tag ? '' : ' off'}">${i.tag || '미사용'}</span></div>` : ''}
        ${i.morphic ? `<span class="dim">Morphic에 올린 이름: ${esc(i.morphic.name)}</span>` : ''}
        <div class="row" style="gap:6px">${prep}${busy ? '' : `<button class="btn sm ghost danger" data-act="input-remove" data-id="${i.id}" aria-label="${esc(i.title)} 삭제">삭제</button>`}</div>
      </div></div>`;
  }).join('');
  const order = c.refs.length ? `<p class="small muted">업로드 순서 (${c.mode_resolved}): ${c.refs.map((r) => `<span class="mono" style="color:var(--accent)">${r.tag}</span> ${esc(r.title)}`).join(' → ')}</p>` : '';
  put('cut-inputs', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="입력 준비">
    <header><h2>입력 준비</h2><span class="muted small">생성에 쓸 이미지·영상. 전처리는 depth-your-3d에서 돌고, 끝나면 원본 대신 들어갑니다.</span></header>
    ${order}
    ${tiles ? `<div class="tiles">${tiles}</div>` : '<p class="empty">아직 입력이 없습니다. master-keyframe에서 자료를 가져오거나 아래에서 파일을 추가하세요.</p>'}
    </section></div>`);
  // 파일 추가 칸은 따로 둔다. 전처리 진행률이 바뀔 때 고른 파일이 지워지지 않게.
  put('cut-add', `<div class="page" style="padding-bottom:0;padding-top:12px"><form class="panel" data-submit="add-file"><span class="label">이 PC의 파일 추가 (프리비즈 영상, 직접 만든 앵커샷 등)</span>
      <div class="row">
        <select name="kind" aria-label="종류" class="w-m">${KINDS.map(([key, label]) => `<option value="${key}">${label}</option>`).join('')}</select>
        <input type="file" name="file" aria-label="파일" required style="flex:1 1 220px;padding:7px">
        <input type="text" name="shot" aria-label="샷 (선택)" placeholder="샷 A" class="w-s">
        <input type="text" name="character_id" aria-label="캐릭터 (선택)" placeholder="캐릭터" class="w-s">
        <button class="btn">추가</button>
      </div></form></div>`);

  // 컷 자료 --------------------------------------------------------------------
  const m = c.materials;
  let materials = '<p class="empty">master-keyframe에서 아직 자료를 가져오지 않았습니다.</p>';
  if (m) {
    const shots = c.shots.filter((shot) => !shot.manual).map((shot) => {
      const rows = CONTI.filter(([key]) => shot[key]).map(([key, label]) => `<div><dt>${label}</dt><dd>${esc(shot[key])}</dd></div>`).join('');
      const summary = SUMMARY.filter(([key]) => shot.summary?.[key]).map(([key, label]) => `<p class="small"><span class="label">${label}</span> ${esc(shot.summary[key])}</p>`).join('');
      return `<div class="sub"><div class="row"><h3>샷 ${esc(shot.label)}</h3><span class="dim">${[shot.from && `${shot.from}에서 가져옴`, shot.display_code, shot.runtime_seconds && `${shot.runtime_seconds}초`, shot.anchor_level && `앵커: ${shot.anchor_level}`].filter(Boolean).map(esc).join(' · ')}</span></div>
        ${rows ? `<dl class="kv">${rows}</dl>` : '<p class="dim">콘티 항목이 비어 있습니다.</p>'}${summary}</div>`;
    }).join('');
    materials = `<div class="cols">${shots}</div>
      <p class="dim">씬의 캐릭터: ${m.characters.length ? m.characters.map((x) => esc(x.name || x.character_id)).join(', ') : '등록된 레퍼런스 없음'} · ${fmtTime(m.fetched_at)}에 가져옴.</p>`;
  }
  // 이번 생성이 담는 컷의 시나리오 원문. 씬 보드의 "시나리오"에서 넣거나 환경설정의 시나리오 폴더에서 읽는다.
  const sc = c.scenario;
  const scenarioHtml = sc?.sections?.length
    ? sc.sections.map((s) => `<div class="sub"><div class="row"><h3>시나리오 [CUT #${s.number}]${s.label ? ` ${esc(s.label)}` : ''}</h3><span class="dim">${esc(sc.source === 'scene' ? '씬에 직접 넣은 시나리오' : sc.file)}${s.number !== s.cut ? ` · C${String(s.cut).padStart(2, '0')}에 맞는 부분이 없어 가까운 컷을 보여 줌` : ''}</span></div>
        <p class="small" style="white-space:pre-wrap">${esc(s.text)}</p></div>`).join('')
    : `<p class="dim">이 씬의 시나리오가 없습니다. <a href="#/scene/${enc(c.scene)}">씬 보드</a>의 "시나리오 넣기"나 <a href="#/settings">환경설정</a>의 시나리오 폴더로 넣으면 프롬프트를 만들 때 함께 읽힙니다.</p>`;
  put('cut-materials', `<div class="page"><section class="panel" aria-label="컷 자료"><header><h2>컷 자료</h2><span class="muted small">시나리오와 master-keyframe에서 읽어 온 콘티</span></header>${scenarioHtml}${materials}</section></div>`);
}

async function openGenerate(force = false) {
  const c = state.data.cut;
  const ui = cutUi();
  const draft = currentDraft(c, ui);
  const resolution = ui.draftMode ? '480p' : ui.resolution || c.estimate.resolution;
  const est = await run(() => api('GET', cutPath(`/estimate?resolution=${enc(resolution)}&seconds=${draft.seconds}${ui.draftMode ? '&draft=true' : ''}`)));
  if (!est) return;
  const over = est.daily_limit && est.spent_today + est.total > est.daily_limit;
  dialog.className = '';
  dialog.innerHTML = `<form method="dialog" class="stack">
    <h2 id="dialog-title">Morphic에서 생성${est.draft ? ' · 드래프트' : ''}</h2>
    ${est.draft ? '<p class="note">480p 미리보기로 빠르게 만듭니다. 마음에 들면 테이크의 "1080p로 완성"으로 같은 영상을 1080p로 만듭니다(14일 안, 완성은 따로 과금).</p>' : ''}
    <p class="muted">${esc(c.scene)} ${c.label} · 초안 v${draft.version} · ${esc(est.model)} · ${est.resolution} · ${est.seconds}초 · 21:9</p>
    <div class="sum"><span>출력 영상 ${est.seconds}초</span><span>${num(est.output)}</span>
      <span>레퍼런스 영상 (최소 4초 과금)</span><span>${num(est.reference_video)}</span>
      <span class="total">예상 합계</span><span class="total">${num(est.total)} 크레딧</span></div>
    ${est.quoted ? '<p class="small muted">같은 조건에서 Morphic이 알려 준 실제 가격입니다(앱의 계산보다 높았습니다).</p>' : ''}
    <p class="small muted">확인한 금액을 Morphic에 상한으로 보냅니다. 실제 가격이 이보다 높으면 과금 없이 거절되고, 그 가격으로 다시 확인받습니다.</p>
    <ul class="refs">${c.refs.map((r) => `<li><span class="t">${r.tag}</span><span>${esc(r.title)}</span></li>`).join('')}</ul>
    <p class="small muted">프로젝트 <strong>${esc(c.project.name)}</strong> · 오늘 사용 ${num(est.spent_today)}${est.daily_limit ? ` / 한도 ${num(est.daily_limit)}` : ''} 크레딧. 조직 크레딧에서 빠집니다.</p>
    ${over ? '<p class="note fail">하루 한도를 넘어 생성할 수 없습니다. 환경설정에서 한도를 바꿀 수 있습니다.</p>' : ''}
    ${force ? '<p class="note fail">레퍼런스 구성이 초안을 만든 때와 다릅니다. 프롬프트의 @image/@video 번호가 지금 순서와 맞는지 확인한 뒤 진행하세요.</p>' : ''}
    <div class="row end"><button class="btn" value="cancel">취소</button>
      <button class="btn primary" value="go"${over ? ' disabled' : ''}>${num(est.total)} 크레딧 사용하고 생성</button></div></form>`;
  dialog.returnValue = '';
  dialog.showModal();
  dialog.onclose = async () => {
    if (dialog.returnValue !== 'go') return;
    try {
      const result = await api('POST', cutPath('/generate'), { confirmed_credits: est.total, draft_version: draft.version, resolution: est.resolution, seconds: est.seconds, force_refs: force, draft_mode: !!est.draft });
      ui.sel = result.take.id;
      toast(`${result.take.id} 생성을 시작했습니다`);
      applyCut(result);
    } catch (error) {
      if (error.data?.refs_changed) openGenerate(true);
      else toast(error.message, true);
    }
  };
}

// 드래프트 1080p 완성 -------------------------------------------------------------
function finalHtml(t) {
  if (!t.draft) return '';
  const f = t.final || {};
  if (f.status === 'done') return `<p class="small dim">드래프트(480p)를 1080p로 완성했습니다. 이어보기·채택·내보내기는 1080p를 씁니다.${t.draft_url ? ` <a href="${esc(t.draft_url)}" target="_blank" rel="noopener">480p 드래프트 보기</a>` : ''}</p>`;
  if (f.status === 'queued' || f.status === 'running') return `<p class="note run row"><i class="spin"></i>${esc(f.stage || '1080p 완성 중')} · ${fmtSpan(f.created_at)} 경과</p>`;
  const failed = f.status === 'failed' ? `<p class="note fail">1080p 완성에 실패했습니다: ${esc(f.error || '')} 과금되지 않은 것으로 기록했습니다.</p>` : '';
  if (!t.can_finalize) return failed || (t.status === 'done' ? '<p class="small dim">드래프트 · 1080p로 완성할 수 있는 기한이 지났습니다.</p>' : '');
  const left = t.final_days_left != null ? ` · ${t.final_days_left}일 남음` : '';
  return `${failed}<div class="row"><span class="status review">드래프트 480p</span><button class="btn primary" data-act="finalize" data-id="${esc(t.id)}">1080p로 완성${left}</button><span class="small dim">같은 영상을 1080p로 만듭니다. 완성은 따로 과금됩니다.</span></div>`;
}

async function openFinalize(takeId) {
  const est = await run(() => api('GET', cutPath(`/takes/${enc(takeId)}/finalize`)));
  if (!est) return;
  const over = est.daily_limit && est.spent_today + est.total > est.daily_limit;
  dialog.className = '';
  dialog.innerHTML = `<form method="dialog" class="stack">
    <h2 id="dialog-title">${esc(takeId)} 1080p로 완성</h2>
    <p class="muted">드래프트(480p)와 같은 영상을 1080p로 만듭니다. ${est.seconds}초.</p>
    <div class="sum"><span class="total">${est.exact ? '예상' : '최대'}</span><span class="total">${num(est.total)} 크레딧</span></div>
    ${est.exact ? '' : '<p class="small muted">Morphic이 완성 단가를 미리 알려 주지 않아, 처음에는 1080p로 새로 생성하는 값(초당 85)을 상한으로 보냅니다. 실제 청구는 이보다 적을 수 있고, 넘으면 Morphic이 과금 없이 거절합니다. 한 번 완성하면 실제 단가로 예상합니다.</p>'}
    <p class="small muted">오늘 사용 ${num(est.spent_today)}${est.daily_limit ? ` / 한도 ${num(est.daily_limit)}` : ''} 크레딧</p>
    ${over ? '<p class="note fail">하루 한도를 넘어 완성할 수 없습니다.</p>' : ''}
    <div class="row end"><button class="btn" value="cancel">취소</button>
      <button class="btn primary" value="go"${over ? ' disabled' : ''}>${est.exact ? '' : '최대 '}${num(est.total)} 크레딧으로 완성</button></div></form>`;
  dialog.returnValue = '';
  dialog.showModal();
  dialog.onclose = async () => {
    if (dialog.returnValue !== 'go') return;
    const result = await run(() => api('POST', cutPath(`/takes/${enc(takeId)}/finalize`), { confirmed_credits: est.total }), `${takeId} 1080p 완성을 시작했습니다`);
    if (result) applyCut(result.cut);
  };
}

// 전체 기록 -------------------------------------------------------------------
async function loadLog(first, route = state.route) {
  const ui = (state.ui.log ||= { day: '', scene: '', status: '', query: '' });
  const d = state.data;
  if (first || !d.scenes) d.scenes = await api('GET', '/api/scenes').catch(() => ({ scenes: [] }));
  const params = Object.entries(ui).filter(([, v]) => v).map(([k, v]) => `${k}=${enc(v)}`).join('&');
  d.log = await api('GET', `/api/log?${params}`);
  if (route !== state.route) return;
  renderLog();
}

function renderLog() {
  const ui = state.ui.log;
  const { rows, summary: s } = state.data.log;
  shell(['log-head', 'log-body']);
  const scenes = state.data.scenes.scenes.filter((x) => x.worked).map((x) => `<option${ui.scene === x.code ? ' selected' : ''}>${esc(x.code)}</option>`).join('');
  const statuses = [['', '모든 상태'], ['picked', '채택'], ['done', '완료'], ['running', '생성 중'], ['failed', '실패']].map(([v, l]) => `<option value="${v}"${ui.status === v ? ' selected' : ''}>${l}</option>`).join('');
  put('log-head', `<div class="page" style="padding-bottom:0"><div class="title-row"><h1 class="plain">전체 기록</h1><p class="muted">이 PC에서 만든 생성 기록입니다. 다른 작업자의 기록은 여기 없습니다.</p></div>
    <div class="row">
      <label class="field">날짜<input type="date" id="f-day" data-change="log" data-key="day" value="${esc(ui.day)}" class="w-m"></label>
      <label class="field">씬<select id="f-scene" data-change="log" data-key="scene" class="w-m"><option value="">모든 씬</option>${scenes}</select></label>
      <label class="field">상태<select id="f-status" data-change="log" data-key="status" class="w-m">${statuses}</select></label>
      <label class="field" style="flex:1 1 220px">프롬프트 검색<input type="search" id="f-query" data-change="log" data-key="query" value="${esc(ui.query)}" placeholder="프롬프트에 들어간 말"></label>
    </div></div>`);
  const state2 = { picked: ['picked', '채택'], done: ['review', '완료'], failed: ['fail', '실패'], running: ['running', '생성 중'], queued: ['running', '대기'], cancelled: ['idle', '취소'] };
  const body = rows.map((r) => {
    const [cls, label] = state2[r.status] || ['idle', r.status];
    const cutNo = Number(r.cut.replace(/\D/g, ''));
    return `<tr><td class="nowrap">${esc(r.created_at.slice(0, 10))} ${fmtTime(r.created_at).slice(-5)}</td>
      <td class="nowrap"><a href="#/cut/${enc(r.scene)}/${cutNo}" class="mono">${esc(r.scene)} ${r.cut}</a></td><td class="mono">${r.take}</td>
      <td>${r.mode}</td><td class="nowrap">${r.resolution} · ${r.seconds}초</td>
      <td class="num">${r.credits_charged != null ? num(r.credits_charged) : `${num(r.credits_estimated)} (예상)`}${r.final_credits ? `<br><span class="small dim">+ 1080p 완성 ${num(r.final_credits)}${r.final_status === 'done' ? '' : ' (진행 중)'}</span>` : ''}</td>
      <td><span class="status ${cls}">${label}</span></td><td class="small muted">${esc(r.prompt_head)}</td></tr>`;
  }).join('');
  put('log-body', `<div class="page">
    <div class="stats">
      <div class="stat"><span class="dim">생성</span><b>${s.count}</b><span class="dim">v2v ${s.by_mode.v2v} · i2v ${s.by_mode.i2v}</span></div>
      <div class="stat"><span class="dim">사용 크레딧</span><b>${num(s.credits_charged)}</b><span class="dim">${s.credits_final ? `1080p 완성 ${num(s.credits_final)} 포함 · ` : ''}${s.credits_pending ? `진행 중 예상 ${num(s.credits_pending)}` : '과금 완료 기준'}</span></div>
      <div class="stat"><span class="dim">채택</span><b>${s.picked}</b><span class="dim">${s.credits_per_pick != null ? `채택 1건당 ${num(s.credits_per_pick)} 크레딧` : '아직 없음'}</span></div>
      <div class="stat"><span class="dim">실패</span><b>${s.failed}</b><span class="dim">과금 없음으로 기록</span></div>
    </div>
    ${rows.length ? `<div class="table-wrap"><table><thead><tr><th>시각</th><th>씬 · 컷</th><th>테이크</th><th>방식</th><th>해상도 · 길이</th><th style="text-align:right">크레딧</th><th>상태</th><th>프롬프트</th></tr></thead><tbody>${body}</tbody></table></div>`
      : '<p class="empty">조건에 맞는 기록이 없습니다.</p>'}</div>`);
}

// 환경설정 --------------------------------------------------------------------
async function loadSettings(first, route) {
  const d = state.data;
  if (first) {
    await loadConfig(true);
    [d.skills, d.connections] = await Promise.all([api('GET', '/api/skills'), api('GET', '/api/connections')]);
  }
  d.morphic = await api('GET', '/api/morphic/status');
  if (route !== state.route) return;
  renderSettings();
}

function renderSettings() {
  const d = state.data;
  const st = state.settings;
  const ui = (state.ui.settings ||= { query: '', projects: null, chosen: '', projectError: '' });
  shell(['set-head', 'set-project', 'set-cli', 'set-skills', 'set-conn']);
  put('set-head', '<div class="page" style="padding-bottom:0"><div class="title-row"><h1 class="plain">환경설정</h1><p class="muted">이 PC에만 저장됩니다. 바꾸면 바로 반영됩니다.</p></div></div>');

  // Morphic 프로젝트 -------------------------------------------------------------
  const mo = d.morphic;
  const current = st.morphic_project_id
    ? `<p>현재 프로젝트: <strong>${esc(st.morphic_project_name)}</strong> <span class="mono dim">${esc(st.morphic_project_id)}</span></p>`
    : '<p class="note fail">아직 정하지 않았습니다. 정하기 전에는 업로드와 생성을 할 수 없습니다.</p>';
  let login;
  if (mo.logged_in) login = `<p class="row"><span class="dot ok"></span>Morphic 로그인됨${mo.demo ? ' (데모)' : ''}<button class="btn sm" data-act="morphic-logout">로그아웃</button></p>`;
  else if (mo.login_in_progress) login = `<p class="note run row"><i class="spin"></i>브라우저에서 Morphic 로그인을 마쳐 주세요.${mo.login_url ? ` 창이 안 열렸으면 <a href="${esc(mo.login_url)}" target="_blank" rel="noopener">여기</a>를 누르세요.` : ''}</p>`;
  else login = `<p class="row"><span class="dot bad"></span>Morphic에 로그인하지 않았습니다.<button class="btn sm primary" data-act="morphic-login"${mo.configured ? '' : ' disabled'}>Morphic 로그인</button></p>${mo.login_error ? `<p class="note fail">로그인 실패: ${esc(mo.login_error)}</p>` : ''}`;
  const customClient = Boolean(st.morphic_client_id_url);
  const clientField = `<details class="sub"${customClient ? ' open' : ''}><summary class="dim">고급: Morphic 로그인용 앱 등록 주소${customClient ? ' (직접 넣은 주소 사용 중)' : ''}</summary>
    <div class="field"><label for="client-url">앱 등록 주소 (client metadata URL)</label>
    <input type="url" id="client-url" data-change="setting" data-key="morphic_client_id_url" value="${esc(st.morphic_client_id_url)}" placeholder="${esc(st.morphic_client_id_url_default)}">
    <span class="dim">비워 두면 팀 기본 주소를 씁니다. 팀에서 주소를 옮겼다고 안내받았을 때만 바꾸세요. README의 "Morphic 연결" 참고.</span></div></details>`;
  const list = ui.projects
    ? ui.projects.length
      ? `<div class="projects" role="radiogroup" aria-label="Morphic 프로젝트">${ui.projects.map((p) => `<label><input type="radio" name="project" value="${esc(p.id)}" data-change="project-choose"${ui.chosen === p.id ? ' checked' : ''}>
          <span>${esc(p.name)}</span><span class="dim" style="margin-left:auto">${p.selected ? '현재 선택' : esc((p.updated_at || '').slice(0, 10))}</span></label>`).join('')}</div>
        <div class="row"><button class="btn primary" data-act="project-set"${ui.chosen ? '' : ' disabled'}>이 프로젝트로 정하기</button><span class="dim">조직 전체 프로젝트가 나옵니다. 반드시 본인 이름의 프로젝트를 고르세요.</span></div>`
      : '<p class="dim">이름이 맞는 프로젝트가 없습니다.</p>'
    : '';
  put('set-project', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="Morphic 프로젝트">
    <header><h2>Morphic 프로젝트 <span class="status fail" style="margin-left:6px">필수</span></h2><span class="muted small">업로드와 생성 결과가 들어갈 곳. 프로젝트 이름이 아니라 ID로 저장해, 이름이 같은 다른 사람 프로젝트에 들어가지 않습니다.</span></header>
    ${current}${login}${mo.logged_in ? '' : clientField}
    <div class="cols">
      <form class="sub" data-submit="project-search"><span class="label">목록에서 고르기 (로그인 필요)</span>
        <div class="row"><input type="search" id="project-query" name="query" aria-label="프로젝트 이름" placeholder="본인 이름으로 찾기" data-input="query" value="${esc(ui.query)}" style="flex:1 1 180px"><button class="btn"${mo.logged_in ? '' : ' disabled'}>찾기</button></div>
        ${ui.projectError ? `<p class="note fail">${esc(ui.projectError)}</p>` : ''}${list}</form>
      <form class="sub" data-submit="project-manual"><span class="label">직접 입력</span>
        <div class="field"><label for="project-url">프로젝트 주소 또는 ID</label><input type="text" id="project-url" name="url" placeholder="https://studio.morphic.com/projects/…/files" required></div>
        <div class="field"><label for="project-name">프로젝트 이름 (화면 표시용)</label><input type="text" id="project-name" name="name" placeholder="본인 이름" required></div>
        <div class="row"><button class="btn">이 프로젝트로 정하기</button></div></form>
    </div></section></div>`);

  // CLI ------------------------------------------------------------------------
  const cards = state.clis.clis.map((c) => {
    const test = c.test ? `<p class="note${c.test.ok ? '' : ' fail'} small">${esc(c.test.message)}</p>` : '';
    // 저장된 모델이 목록에 없거나 작업자가 "직접 입력…"을 고르면 입력칸을 함께 보인다.
    const models = c.models || [];
    const listed = models.some((m) => m.value === c.model);
    const custom = !!(ui.customModel?.[c.id] || (c.model && !listed));
    const modelField = `<div class="field"><label for="model-${c.id}">모델</label>
      <div class="row" style="gap:6px"><select id="model-${c.id}" data-change="model-pick" data-cli="${c.id}" class="w-m">
        <option value=""${!custom && !c.model ? ' selected' : ''}>CLI 기본값</option>
        ${models.map((m) => `<option value="${esc(m.value)}"${!custom && c.model === m.value ? ' selected' : ''}>${esc(m.label)}</option>`).join('')}
        <option value="__custom__"${custom ? ' selected' : ''}>직접 입력…</option></select>
      ${custom ? `<input type="text" id="model-custom-${c.id}" aria-label="${esc(c.name)} 모델 이름" data-change="model" data-cli="${c.id}" value="${listed ? '' : esc(c.model)}" placeholder="CLI에 넘길 모델 이름" style="flex:1 1 160px">` : ''}</div></div>`;
    const efforts = c.efforts.length
      ? `<div class="field"><label for="effort-${c.id}">effort</label><select id="effort-${c.id}" data-change="effort" data-cli="${c.id}" class="w-m">
          <option value=""${c.effort ? '' : ' selected'}>CLI 기본값</option>
          ${c.efforts.map((e) => `<option value="${e}"${c.effort === e ? ' selected' : ''}>${e}</option>`).join('')}</select></div>`
      : '<p class="dim">이 CLI는 effort 설정이 없습니다.</p>';
    return `<div class="option${c.selected ? ' on' : ''}">
      <label class="pick"><input type="radio" name="cli" value="${c.id}" data-change="cli"${c.selected ? ' checked' : ''}${c.installed ? '' : ' disabled'}>${esc(c.name)}</label>
      <p class="row small"><span class="dot ${c.installed ? 'ok' : 'bad'}"></span>${c.installed ? `설치됨 · ${esc(c.version || '버전 확인 안 됨')}` : '설치되어 있지 않음'}</p>
      ${c.installed ? `<p class="dim mono" style="overflow-wrap:anywhere">${esc(c.path)}</p>` : `<p class="dim">설치: <span class="mono">${esc(c.install_hint)}</span></p>`}
      ${modelField}
      ${efforts}
      <p class="cmd">${esc(c.command)}</p>
      <div class="row"><button class="btn sm" data-act="cli-test" data-cli="${c.id}"${c.installed && ui.testing !== c.id ? '' : ' disabled'}>${ui.testing === c.id ? '확인 중…' : '로그인까지 확인'}</button></div>
      ${test}</div>`;
  }).join('');
  put('set-cli', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="프롬프트 CLI">
    <header><h2>프롬프트를 만드는 CLI</h2><span class="muted small">이 PC에 설치된 CLI가 본인 계정으로 스킬을 실행합니다. ${state.clis.checked_at ? `${fmtTime(state.clis.checked_at)} 확인` : ''}</span><button class="btn sm grow" data-act="cli-refresh">다시 확인</button></header>
    ${state.clis.pending ? '<p class="note run row"><i class="spin"></i>설치된 CLI를 확인하는 중…</p>' : `<div class="options">${cards}</div>`}</section></div>`);

  // 스킬, 기본값 -----------------------------------------------------------------
  const skillSelect = (mode) => `<label class="field">${mode} 스킬<select id="skill-${mode}" data-change="skill" data-mode="${mode}" class="w-m">${d.skills.map((s) => `<option${st.skills[mode] === s.name ? ' selected' : ''}>${esc(s.name)}</option>`).join('')}</select></label>`;
  put('set-skills', `<div class="page" style="padding-bottom:0"><section class="panel" aria-label="스킬과 생성 기본값">
    <header><h2>스킬과 생성 기본값</h2><span class="muted small">스킬 파일은 레포의 skills/ 폴더에 있습니다. 고치면 다음 실행부터 반영됩니다.</span></header>
    <div class="row" style="align-items:flex-end">${skillSelect('i2v')}${skillSelect('v2v')}
      <label class="field">기본 해상도<select id="def-res" data-change="setting" data-key="default_resolution" class="w-s">${['480p', '720p', '1080p'].map((r) => `<option${st.default_resolution === r ? ' selected' : ''}>${r}</option>`).join('')}</select></label>
      <label class="field">하루 크레딧 한도 (0 = 없음)<input type="number" id="def-limit" min="0" step="100" data-change="setting" data-key="daily_credit_limit" data-number="1" value="${esc(st.daily_credit_limit)}" class="w-m"></label></div>
    <div class="table-wrap"><table><thead><tr><th>스킬</th><th>기본 지정</th><th>고친 날</th><th>위치</th></tr></thead><tbody>
      ${d.skills.map((s) => `<tr><td class="mono">${esc(s.name)}</td><td>${s.default_for.join(', ') || '—'}</td><td class="nowrap">${esc(s.modified.slice(0, 10))}</td><td class="small muted mono">${esc(s.path)}</td></tr>`).join('')}
    </tbody></table></div></section></div>`);

  // 연결 ------------------------------------------------------------------------
  const conn = d.connections;
  const line = (entry) => `<p class="row small"><span class="dot ${entry.ok ? 'ok' : 'bad'}"></span>${esc(entry.message)}</p>`;
  put('set-conn', `<div class="page"><section class="panel" aria-label="연결">
    <header><h2>연결</h2><span class="muted small">사내망 서비스 주소와 작업 폴더</span><button class="btn sm grow" data-act="conn-refresh">연결 다시 확인</button></header>
    <div class="cols">
      <div class="field"><label for="mk-url">master-keyframe 주소</label><input type="url" id="mk-url" data-change="setting" data-key="mk_url" value="${esc(st.mk_url)}" placeholder="http://서버주소:5173">${line(conn.master_keyframe)}</div>
      <div class="field"><label for="d3d-url">depth-your-3d 주소</label><input type="url" id="d3d-url" data-change="setting" data-key="d3d_url" value="${esc(st.d3d_url)}" placeholder="http://서버주소:8003">${line(conn.depth_your_3d)}</div>
      <div class="field"><label for="scenario-dir">시나리오 폴더 (씬별 .txt, 선택)</label><input type="text" id="scenario-dir" data-change="setting" data-key="scenario_dir" value="${esc(st.scenario_dir || '')}" placeholder="예: H:\\BRS\\docs\\시나리오\\씬별">
        <p class="small dim">master-keyframe의 assets\\scenarios\\scenes와 같은 형식(S002_공연장_외곽_N.txt). 씬 보드에서 씬별로 넣은 시나리오가 먼저입니다.</p></div>
      <div class="field"><label for="work-dir">작업 폴더 (기록과 영상이 쌓이는 곳)</label><input type="text" id="work-dir" data-change="setting" data-key="work_dir" value="${esc(st.work_dir)}" placeholder="${esc(conn.work_dir.path)}">${line({ ok: conn.work_dir.ok, message: `${conn.work_dir.path} · ${conn.work_dir.message}` })}</div>
    </div></section></div>`);
}

async function saveSetting(changes, message = '저장했습니다') {
  const saved = await run(() => api('PUT', '/api/settings', changes), message);
  if (!saved) return false;
  state.settings = saved;
  if (!state.clis.pending) state.clis = await api('GET', '/api/clis');
  if (state.route.page === 'settings') renderSettings();
  loadHeader();
  return true;
}

// 이벤트 ----------------------------------------------------------------------
const actions = {
  filter: (el) => { state.ui.board.filter = el.dataset.key; renderBoard(); },
  'project-confirm': async (el) => {
    const saved = await run(() => api('POST', '/api/settings/project/confirm', { accept: Boolean(el.dataset.accept) }), el.dataset.accept ? '프로젝트를 바꿨습니다' : '요청을 거절했습니다');
    if (saved) { state.settings = saved; await refresh(true); }
  },
  // 컷
  materials: async (el) => { el.disabled = true; applyCut(await run(() => api('POST', cutPath('/materials')), '자료를 가져왔습니다')); el.disabled = false; },
  'open-folder': () => run(() => api('POST', cutPath('/open-folder'))),
  'draft-run': () => startDraft(false),
  'draft-fresh': () => startDraft(true),
  version: (el) => { const ui = cutUi(); ui.version = Number(el.dataset.v); ui.editing = false; renderCut(); ensureEstimate(); },
  'edit-start': () => { const ui = cutUi(); const d = currentDraft(state.data.cut, ui); Object.assign(ui, { editing: true, editEn: d.prompt_en, editKo: d.prompt_ko || '', editWhy: '' }); renderCut(); },
  'edit-cancel': () => { cutUi().editing = false; renderCut(); },
  'edit-save': async () => {
    const ui = cutUi();
    const base = currentDraft(state.data.cut, ui);
    const data = await run(() => api('POST', cutPath('/drafts'), { prompt_en: ui.editEn, prompt_ko: ui.editKo, instruction: ui.editWhy || '직접 수정', source: 'manual', base_version: base.version, seconds: base.seconds }), '새 버전으로 저장했습니다');
    if (data) { ui.editing = false; ui.version = null; applyCut(data); }
  },
  'gen-open': () => openGenerate(false),
  copy: async (el) => {
    const c = state.data.cut;
    const ui = cutUi();
    const text = el.dataset.what === 'draft' ? currentDraft(c, ui).prompt_en : c.takes.find((t) => t.id === ui.sel).prompt_en;
    try { await navigator.clipboard.writeText(text); toast('영문 프롬프트를 복사했습니다'); } catch { toast('복사하지 못했습니다. 직접 선택해 복사해 주세요.', true); }
  },
  take: (el) => { const ui = cutUi(); ui.sel = el.dataset.id; ui.memo = null; renderCut(); },
  pick: async () => {
    const c = state.data.cut;
    const ui = cutUi();
    const on = !c.picked.includes(ui.sel);
    const data = await run(() => api('PUT', cutPath('/pick'), { take: ui.sel, on }));
    if (!data) return;
    // 같은 샷을 담은 채택본이 있었으면 그쪽이 풀린다. 샷이 겹치지 않는 테이크는 함께 채택된다.
    toast(!on ? '채택을 풀었습니다' : data.pick_replaced.length ? `${ui.sel}을 채택했습니다. 같은 샷을 담은 ${data.pick_replaced.join(', ')}의 채택은 풀었습니다` : `${ui.sel}을 채택했습니다`);
    applyCut(data);
  },
  'base-take': () => { const ui = cutUi(); ui.baseTake = ui.sel; renderCut(); document.getElementById('instruction')?.focus(); },
  'base-clear': () => { cutUi().baseTake = null; renderCut(); },
  'memo-start': () => { const ui = cutUi(); ui.memo = state.data.cut.takes.find((t) => t.id === ui.sel).memo || ''; renderCut(); document.getElementById('memo')?.focus(); },
  'memo-cancel': () => { cutUi().memo = null; renderCut(); },
  'memo-save': async () => {
    const ui = cutUi();
    const data = await run(() => api('PUT', cutPath(`/takes/${ui.sel}/memo`), { text: ui.memo }), '메모를 저장했습니다');
    if (data) { ui.memo = null; applyCut(data); }
  },
  'shot-move': async (el) => {
    const labels = state.data.cut.shots.map((x) => x.label);
    const at = labels.indexOf(el.dataset.label);
    const to = at + Number(el.dataset.dir);
    if (at < 0 || to < 0 || to >= labels.length) return;
    [labels[at], labels[to]] = [labels[to], labels[at]];
    applyCut(await run(() => api('PUT', cutPath('/shots'), { order: labels })));
  },
  'shot-toggle': async (el) => applyCut(await run(() => api('PUT', cutPath('/shots'), { use: { [el.dataset.label]: el.getAttribute('aria-pressed') !== 'true' } }))),
  'shot-pick': (el) => openShotPicker(el.dataset.replace),
  'shot-import': async (el) => {
    const body = { from_cut: Number(el.dataset.cut), from_shot: el.dataset.shot, replace: el.dataset.replace || null };
    const where = `C${String(body.from_cut).padStart(2, '0')} 샷 ${body.from_shot}`;
    el.disabled = true;
    const data = await run(() => api('POST', cutPath('/shots/import'), body), body.replace ? `샷 ${body.replace}의 앵커샷을 ${where}의 것으로 바꿨습니다` : `${where}을 뒤에 붙였습니다`);
    el.disabled = false;
    if (data) { dialog.close(); applyCut(data); }
  },
  'dialog-close': () => dialog.close(),
  'scroll-top': () => window.scrollTo({ top: 0, behavior: 'smooth' }),
  'scroll-bottom': () => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'smooth' }),
  finalize: (el) => openFinalize(el.dataset.id),
  'scenario-open': () => openScenario(),
  'scenario-save': async () => {
    const code = state.data.code;
    const text = document.getElementById('scenario-text')?.value || '';
    if (!text.trim()) { toast('시나리오 내용이 비어 있습니다.', true); return; }
    if (await run(() => api('PUT', `/api/scenes/${enc(code)}/scenario`, { text }), `${code} 시나리오를 넣었습니다`)) { dialog.close(); await refresh(); }
  },
  'scenario-clear': async () => {
    const code = state.data.code;
    if (await run(() => api('DELETE', `/api/scenes/${enc(code)}/scenario`), '직접 넣은 시나리오를 지웠습니다')) { dialog.close(); await refresh(); }
  },
  'shot-remove': async (el) => applyCut(await run(() => api('PUT', cutPath('/shots'), { remove: el.dataset.label }), `샷 ${el.dataset.label}을 이 구성에서 지웠습니다. 다시 쓰려면 "샷 붙이기"에서 고릅니다`)),
  prep: async (el) => applyCut(await run(() => api('POST', cutPath('/prep'), { operation: el.dataset.op, input_id: el.dataset.id }), '전처리를 시작했습니다')),
  'input-remove': async (el) => applyCut(await run(() => api('DELETE', cutPath(`/inputs/${el.dataset.id}`)), '입력을 지웠습니다')),
  // 씬 이어보기
  'reel-go': (el) => reelShow(Number(el.dataset.i), true),
  'reel-take': (el) => {
    const ui = reelUi();
    const cur = reelItems()[ui.index];
    ui.over[cur.key] = el.dataset.id;
    reelShow(ui.index, true);
  },
  'reel-pick': async (el) => {
    // 재생이 다음 컷으로 넘어가는 순간에 눌러도, 버튼에 적혀 있던 컷과 테이크를 채택한다.
    const { cut, take, name } = el.dataset;
    const saved = await run(() => api('PUT', `/api/cuts/${enc(state.route.scene)}/${enc(cut)}/pick`, { take, on: true }), `${name}: ${take}을 채택했습니다`);
    if (saved) await refresh();
  },
  'reel-export': async () => {
    const ui = reelUi();
    ui.exporting = true;
    ui.result = null;
    renderReel();
    const result = await run(() => api('POST', `/api/scenes/${enc(state.route.scene)}/export`, { joined: ui.joined, include_unpicked: ui.unpicked }));
    ui.exporting = false;
    ui.result = result;
    renderReel();
  },
  'reel-open-folder': () => run(() => api('POST', `/api/scenes/${enc(state.route.scene)}/export/open-folder`)),
  // 환경설정
  'morphic-login': async () => { state.data.morphic = (await run(() => api('POST', '/api/morphic/login'))) || state.data.morphic; renderSettings(); },
  'morphic-logout': async () => { state.data.morphic = (await run(() => api('POST', '/api/morphic/logout'), '로그아웃했습니다')) || state.data.morphic; renderSettings(); },
  'project-set': async () => {
    const ui = state.ui.settings;
    const project = ui.projects.find((p) => p.id === ui.chosen);
    if (project && await saveSetting({ morphic_project_id: project.id, morphic_project_name: project.name }, `프로젝트를 ${project.name}(으)로 정했습니다`)) { ui.projects = null; ui.chosen = ''; renderSettings(); }
  },
  'cli-refresh': async () => { state.clis = (await run(() => api('GET', '/api/clis?refresh=true'), 'CLI 설치 상태를 다시 확인했습니다')) || state.clis; renderSettings(); },
  'cli-test': async (el) => {
    const ui = state.ui.settings;
    ui.testing = el.dataset.cli;
    renderSettings();
    await run(() => api('POST', `/api/clis/${el.dataset.cli}/test`));
    ui.testing = null;
    state.clis = await api('GET', '/api/clis');
    renderSettings();
  },
  'conn-refresh': async () => { state.data.connections = (await run(() => api('GET', '/api/connections'), '연결을 다시 확인했습니다')) || state.data.connections; renderSettings(); },
};

async function startDraft(fresh) {
  const ui = cutUi();
  const c = state.data.cut;
  if (!fresh && !ui.instruction.trim()) { toast('무엇을 고칠지 수정 요청에 적어 주세요.', true); document.getElementById('instruction')?.focus(); return; }
  const base = fresh ? {} : ui.baseTake ? { base_take: ui.baseTake } : { base_version: currentDraft(c, ui)?.version };
  // 이 컷에서 고른 모델·effort만 보낸다. 보내지 않으면 서버가 환경설정 값을 쓴다.
  const cli = state.settings.cli;
  const pick = {};
  if (ui.cliModel?.[cli] !== undefined) pick.model = ui.cliModel[cli];
  if (ui.cliEffort?.[cli] !== undefined) pick.effort = ui.cliEffort[cli];
  const data = await run(() => api('POST', cutPath('/drafts/run'), { instruction: ui.instruction, seconds: Number(ui.seconds) || null, fresh, new_conversation: !!ui.newConversation, ...pick, ...base }));
  if (!data) return;
  Object.assign(ui, { instruction: '', baseTake: null, version: null, editing: false, newConversation: false });
  applyCut(data);
}

// 컷 화면의 모델·effort 선택. 빈 값은 환경설정 값(고르지 않음), '__cli__'은 CLI 기본값(빈 문자열)이다. CLI마다 따로 기억한다.
function pickRun(key, el) {
  const ui = cutUi();
  const bag = (ui[key] ||= {});
  const cli = state.settings.cli;
  if (el.value === '') delete bag[cli];
  else bag[cli] = el.value === '__cli__' ? '' : el.value;
  renderCut();
}

const changes = {
  mode: async (el) => applyCut(await run(() => api('PUT', cutPath('/mode'), { mode: el.value }))),
  resolution: (el) => { cutUi().resolution = el.value; ensureEstimate(); },
  newconv: (el) => { cutUi().newConversation = el.checked; },
  'run-model': (el) => pickRun('cliModel', el),
  'run-effort': (el) => pickRun('cliEffort', el),
  draftmode: (el) => { const ui = cutUi(); ui.draftMode = el.checked; ui.estKey = null; ensureEstimate(); renderCut(); },
  'scenario-file': async (el) => {
    const file = el.files?.[0];
    if (!file) return;
    const box = document.getElementById('scenario-text');
    if (box) box.value = await file.text();
  },
  use: async (el) => applyCut(await run(() => api('PATCH', cutPath(`/inputs/${el.dataset.id}`), { use: el.checked }))),
  log: (el) => { state.ui.log[el.dataset.key] = el.value; loadLog(false); },
  setting: async (el) => {
    await saveSetting({ [el.dataset.key]: el.dataset.number ? Number(el.value || 0) : el.value.trim() });
    if (['mk_url', 'd3d_url', 'work_dir'].includes(el.dataset.key)) { state.data.connections = await api('GET', '/api/connections'); renderSettings(); }
    if (el.dataset.key === 'morphic_client_id_url') { state.data.morphic = await api('GET', '/api/morphic/status'); renderSettings(); }
  },
  cli: (el) => saveSetting({ cli: el.value }, `${CLI_NAME[el.value]}로 프롬프트를 만듭니다`),
  model: (el) => saveSetting({ models: { [el.dataset.cli]: el.value.trim() } }),
  'model-pick': (el) => {
    const cli = el.dataset.cli;
    const custom = (state.ui.settings.customModel ||= {});
    if (el.value === '__custom__') {
      custom[cli] = true;
      renderSettings();
      document.getElementById(`model-custom-${cli}`)?.focus();
      return;
    }
    custom[cli] = false;
    saveSetting({ models: { [cli]: el.value } });
  },
  effort: (el) => saveSetting({ efforts: { [el.dataset.cli]: el.value } }),
  skill: (el) => saveSetting({ skills: { [el.dataset.mode]: el.value } }),
  'project-choose': (el) => { state.ui.settings.chosen = el.value; renderSettings(); },
  'reel-opt': (el) => { reelUi()[el.dataset.key] = el.checked; renderReel(); },
};

const submits = {
  'open-cut': (form) => {
    // 컷 번호를 비우면 그 씬의 보드를 연다.
    const scene = enc(form.scene.value.trim().toUpperCase());
    location.hash = form.cut.value ? `#/cut/${scene}/${Number(form.cut.value)}` : `#/scene/${scene}`;
  },
  'shot-add': async (form) => {
    const data = await run(() => api('PUT', cutPath('/shots'), { add: form.label.value.trim(), note: form.note.value.trim() }), '샷을 추가했습니다');
    if (data) { dialog.close(); applyCut(data); }
  },
  'add-file': async (form) => {
    const body = new FormData(form);
    for (const key of ['shot', 'character_id']) if (!body.get(key)) body.delete(key);
    const data = await run(() => api('POST', cutPath('/files'), body), '파일을 추가했습니다');
    if (data) { form.reset(); applyCut(data); }
  },
  'project-search': async () => {
    const ui = state.ui.settings;
    try {
      ui.projects = await api('GET', `/api/morphic/projects?query=${enc(ui.query)}`);
      ui.projectError = '';
    } catch (error) {
      ui.projects = null;
      ui.projectError = error.message;
    }
    renderSettings();
  },
  'project-manual': async (form) => {
    const match = form.url.value.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i);
    if (!match) { toast('프로젝트 ID를 찾지 못했습니다. Morphic 프로젝트 화면의 주소를 그대로 붙여 넣어 주세요.', true); return; }
    if (await saveSetting({ morphic_project_id: match[0].toLowerCase(), morphic_project_name: form.name.value.trim() }, `프로젝트를 ${form.name.value.trim()}(으)로 정했습니다`)) form.reset();
  },
};

// 맨 위·맨 아래 버튼은 화면이 한 화면 반 이상 길 때만 보인다. 화면은 3초마다 다시 그려지므로 주기적으로도 확인한다.
function updateJump() {
  const jump = document.getElementById('jump');
  if (jump) jump.hidden = document.documentElement.scrollHeight <= window.innerHeight * 1.5;
}
window.addEventListener('resize', updateJump);
window.addEventListener('scroll', updateJump, { passive: true });
setInterval(updateJump, 1000);

document.addEventListener('click', (event) => {
  const el = event.target.closest('[data-act]');
  if (el && !el.disabled && actions[el.dataset.act]) actions[el.dataset.act](el);
});
document.addEventListener('change', (event) => {
  const el = event.target.closest('[data-change]');
  if (el && changes[el.dataset.change]) changes[el.dataset.change](el);
});
document.addEventListener('toggle', (event) => {
  const el = event.target;
  if (el instanceof HTMLDetailsElement && el.dataset.diff && state.route.page === 'cut') {
    (cutUi().diffOpen ||= {})[el.dataset.diff] = el.open;
    const hint = el.querySelector('summary .dim');
    if (hint) hint.textContent = hint.textContent.replace(' · 눌러서 보기', '') + (el.open ? '' : ' · 눌러서 보기');
  }
}, true);
document.addEventListener('input', (event) => {
  const el = event.target.closest('[data-input]');
  if (!el) return;
  const bag = state.route.page === 'cut' ? cutUi() : state.ui[state.route.page] || {};
  bag[el.dataset.input] = el.value;
});
document.addEventListener('submit', (event) => {
  const form = event.target.closest('[data-submit]');
  if (!form) return;
  event.preventDefault();
  submits[form.dataset.submit]?.(form);
});

// 주기적 갱신 -------------------------------------------------------------------
const loaders = { board: loadBoard, cut: loadCut, reel: loadReel, log: loadLog, settings: loadSettings };
let busy = false;

async function refresh(first = false) {
  if (busy && !first) return;
  busy = true;
  const route = state.route;
  try {
    await loadHeader();
    await loaders[route.page](first, route);
  } catch (error) {
    console.error(error);
    if (first && route === state.route) view.innerHTML = `<div class="page"><p class="note fail">${esc(error.message)}</p><p><a href="#/">씬 보드로</a></p></div>`;
  } finally {
    busy = false;
  }
}

function tick() {
  if (document.hidden || dialog.open) return;
  const page = state.route.page;
  const typing = ['TEXTAREA', 'INPUT', 'SELECT'].includes(document.activeElement?.tagName);
  if (page === 'settings') {
    if (state.data.morphic?.login_in_progress && !typing) refresh();
    else loadHeader();
    return;
  }
  // 컷 화면은 입력 내용과 커서를 지키며 다시 그리므로 쓰는 중에도 갱신한다.
  if (page === 'log' || (page === 'board' && typing)) { loadHeader(); return; }
  refresh();
}

window.addEventListener('hashchange', navigate);
document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
setInterval(tick, 3000);
navigate();
