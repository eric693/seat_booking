// 新版前台（時段制）— 資料全部來自原本後台
'use strict';

const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const money = n => 'NT$ ' + Number(n || 0).toLocaleString();
const WD = ['日', '一', '二', '三', '四', '五', '六'];

const S = {
  site: {}, rooms: [], cfg: null, me: null,
  roomId: null, date: null, blocks: new Set(), dayCfg: null, quote: null,
};

async function getJSON(url, opt) {
  const r = await fetch(url, { credentials: 'include', ...(opt || {}) });
  let d = {};
  try { d = await r.json(); } catch {}
  return { ok: r.ok, status: r.status, data: d };
}
function postJSON(url, body) {
  return getJSON(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
}
function toast(msg) {
  const t = $('toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove('show'), 2600);
}
function showErr(id, msg) { const el = $(id); el.textContent = msg || ''; el.hidden = !msg; }
function twToday() {
  const d = new Date(Date.now() + 8 * 3600e3);
  return d.toISOString().slice(0, 10);
}
function addDays(ds, n) {
  const d = new Date(ds + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
function wd(ds) { return WD[new Date(ds + 'T00:00:00Z').getUTCDay()]; }
function crossDay(b) { return b.end <= b.start; }
function timeLabel(b) { return `${b.start.slice(0, 2)}–${b.end.slice(0, 2)}${b.end.slice(3) !== '00' ? ':' + b.end.slice(3) : ''}`; }
function roomPhotos(r) { return (r.photos && r.photos.length ? r.photos : (r.photo_url ? [r.photo_url] : [])); }
// Cloudinary 圖片自動壓縮（格式、品質、尺寸依裝置），其他來源原樣使用
function imgOpt(url, w = 1200) {
  url = String(url || '');
  if (url.includes('res.cloudinary.com') && url.includes('/image/upload/') && !url.includes('/upload/f_auto'))
    return url.replace('/image/upload/', `/image/upload/f_auto,q_auto,c_limit,w_${w}/`);
  return url;
}
function bg(el, url, w = 1400) { if (el && url) el.style.backgroundImage = `url("${imgOpt(url, w).replace(/"/g, '%22')}")`; }

// ══ 初始化 ══
document.addEventListener('DOMContentLoaded', async () => {
  window.addEventListener('scroll', () => $('hdr').classList.toggle('scrolled', scrollY > 8), { passive: true });
  document.addEventListener('click', e => { if (!e.target.closest('.me')) $('me-menu').classList.remove('open'); });
  $('rv-date-input').min = twToday();
  $('rv-date-input').addEventListener('change', e => e.target.value && pickDate(e.target.value));

  const [site, rooms, cfg, me] = await Promise.all([
    getJSON('/api/site-content'), getJSON('/api/rooms'), getJSON('/api/block-config'), getJSON('/api/members/me'),
  ]);
  S.site = site.data || {};
  S.rooms = (Array.isArray(rooms.data) ? rooms.data : []).filter(r => r.allow_block !== false);   // 只列出開放時段預約的空間
  S.cfg = cfg.data || { blocks: [], combos: [] };
  S.me = me.ok ? me.data : null;
  handlePaymentReturn();
  initLine();

  renderSite();
  renderSpaces();
  renderFeatures();
  renderPricing();
  renderReserve();
  renderMe();
  syncTick(); setInterval(syncTick, 5000);
});

// ══ 網站文字 ══
function renderSite() {
  const c = S.site;
  const title = c.site_title || '線上預約';
  document.title = title;
  $('brand-name').textContent = title;
  if (c.logo_url) $('brand-logo').innerHTML = `<img src="${esc(c.logo_url)}" alt="">`;
  $('hero-badge').textContent = c.hero_badge || '線上預約';
  $('hero-title').textContent = c.hero_title || title;
  $('hero-sub').textContent = c.site_subtitle || '';
  $('hero-meta').textContent = [c.service_hours, c.contact_phone, c.contact_email].filter(Boolean).join('．');
  $('hero-desc').textContent = c.site_description || '';
  const ph = S.rooms.flatMap(r => roomPhotos(r));
  document.body.classList.toggle('no-photo', !ph.length);   // 沒有空間照片時收起照片區
  bg($('hp-main'), ph[0]); bg($('hp-left'), ph[1] || ph[0]); bg($('hp-right'), ph[2] || ph[1] || ph[0]);
  bg($('feat-photo'), ph[3] || ph[1] || ph[0]);

  const notices = ['notice_1', 'notice_2', 'notice_3', 'notice_4', 'notice_5', 'notice_6', 'notice_7', 'notice_8', 'notice_9', 'notice_10'].map(k => c[k]).filter(Boolean);
  $('notice-list').innerHTML = (notices.length ? notices : ['預約成功後將寄送確認通知', '取消請於使用前 2 小時辦理'])
    .map(n => `<li>${esc(n)}</li>`).join('');

  $('ftr-brand').textContent = title;
  $('ftr-meta').innerHTML = [c.service_hours, c.contact_phone, c.contact_email].filter(Boolean).map(x => `<span>${esc(x)}</span>`).join('');
  $('ftr-text').textContent = c.footer_text || `© ${new Date().getFullYear()} ${title}`;
}

// ══ 空間 ══
let _spaceTab = '全部';
function renderSpaces() {
  const types = ['全部', ...new Set(S.rooms.map(r => r.room_type).filter(Boolean))];
  $('space-tabs').innerHTML = types.length > 2
    ? types.map(t => `<button class="tab ${t === _spaceTab ? 'on' : ''}" data-t="${esc(t)}">${esc(t)}</button>`).join('') : '';
  $('space-tabs').querySelectorAll('.tab').forEach(b => b.onclick = () => { _spaceTab = b.dataset.t; renderSpaces(); });
  const list = S.rooms.filter(r => _spaceTab === '全部' || r.room_type === _spaceTab);
  $('space-list').innerHTML = list.length ? list.map(r => {
    const p = imgOpt(roomPhotos(r)[r.cover_index || 0] || roomPhotos(r)[0], 700);
    const meta = [r.capacity_label || (r.capacity ? r.capacity + ' 人' : ''), r.floor].filter(Boolean).join('．');
    return `<article class="space" data-id="${r.id}">
      <div class="space-ph" ${p ? `style="background-image:url('${esc(p)}')"` : ''}>${p ? '' : esc((r.name || '').slice(0, 1))}</div>
      <div class="space-name">${esc(r.name)}</div>
      <div class="space-meta">${esc(meta)}</div>
      ${(r.amenities || []).length ? `<div class="space-tags">${r.amenities.slice(0, 5).map(a => `<span>${esc(a)}</span>`).join('')}</div>` : ''}
      <div class="space-go">預約這個空間 →</div>
    </article>`;
  }).join('') : '<div class="muted">目前沒有可預約的空間</div>';
  $('space-list').querySelectorAll('.space').forEach(el => el.onclick = () => {
    pickRoom(+el.dataset.id); $('reserve').scrollIntoView({ behavior: 'smooth' });
  });
}

// ══ 設施 ══
function renderFeatures() {
  const count = {};
  S.rooms.forEach(r => (r.amenities || []).forEach(a => count[a] = (count[a] || 0) + 1));
  const top = Object.entries(count).sort((a, b) => b[1] - a[1]).slice(0, 5).map(x => x[0]);
  $('feat-list').innerHTML = (top.length ? top : ['穩定 Wi-Fi', '座位插座', '安靜空間', '彈性時段', '線上預約'])
    .map(a => `<li>${esc(a)}</li>`).join('');
}

// ══ 價格 ══
function blockMap(cfg) { return Object.fromEntries((cfg.blocks || []).map(b => [b.id, b])); }
function renderPricing() {
  const cfg = S.cfg;
  $('price-title').textContent = cfg.title || '想待多久，就選適合你的時段';
  $('price-desc').textContent = cfg.desc || '';
  const bm = blockMap(cfg);
  $('price-menu').innerHTML = (cfg.blocks || []).map(b => `
    <div class="prow"><span class="circ">${esc(b.name)}</span><span class="lbl">${esc(timeLabel(b))}</span><span class="dots"></span><span class="amt">$${esc(b.price)}</span></div>`).join('');
  $('price-combo').innerHTML = (cfg.combos || []).length ? cfg.combos.map(c => `
    <div class="prow"><span class="lbl">${esc(c.name)}</span>
      <span class="combo-blks">${c.blocks.map(id => `<span class="circ">${esc(bm[id]?.name || '?')}</span>`).join('<span class="plus">＋</span>')}</span>
      <span class="dots"></span>${(() => { const orig = c.blocks.reduce((t, id) => t + Number(bm[id]?.price || 0), 0);
        return orig > Number(c.price) ? `<span class="orig">$${orig}</span>` : ''; })()}<span class="amt">$${esc(c.price)}</span></div>`).join('')
    : '<div class="muted">目前沒有組合優惠</div>';
  $('price-note').hidden = !S.rooms.some(r => r.block_prices);
}

// ══ 預約 ══
function renderReserve() {
  $('rv-rooms').innerHTML = S.rooms.map(r =>
    `<button class="chip" data-id="${r.id}">${esc(r.name)}${r.capacity ? `<small>${esc(r.capacity_label || r.capacity + ' 人')}</small>` : ''}</button>`).join('')
    || '<div class="muted">目前沒有可預約的空間</div>';
  $('rv-rooms').querySelectorAll('.chip').forEach(b => b.onclick = () => pickRoom(+b.dataset.id));
  const t = twToday();
  const minD = parseInt(S.site.booking_min_days_ahead) || 0, maxD = parseInt(S.site.booking_max_days_ahead) || 0;
  const span = maxD ? Math.min(7, maxD - minD + 1) : 7;
  const first = addDays(t, minD);
  $('rv-dates').innerHTML = Array.from({ length: Math.max(1, span) }, (_, i) => addDays(first, i)).map((d) =>
    `<button class="chip" data-d="${d}"><b>${+d.slice(8)}</b><span>${d === t ? '今天' : '週' + wd(d)}</span></button>`).join('');
  $('rv-dates').querySelectorAll('.chip').forEach(b => b.onclick = () => pickDate(b.dataset.d));
  $('rv-date-input').min = first;
  if (maxD) $('rv-date-input').max = addDays(t, maxD); else $('rv-date-input').removeAttribute('max');
  if (S.rooms.length === 1) pickRoom(S.rooms[0].id);
  pickDate(first);
}

S.closed = new Set();
async function loadClosed(id) {
  const { ok, data } = await getJSON(`/api/rooms/${id}/closed-dates?days=180`);
  if (!ok || S.roomId !== id) return;
  S.closed = new Set(data.closed || []);
  $('rv-dates').querySelectorAll('.chip').forEach(b => { b.disabled = S.closed.has(b.dataset.d); b.classList.toggle('off', b.disabled); });
  if (S.date && S.closed.has(S.date)) loadBlocks();
}
function pickRoom(id) {
  S.roomId = id;
  S.closed = new Set(); loadClosed(id);
  $('rv-rooms').querySelectorAll('.chip').forEach(b => b.classList.toggle('on', +b.dataset.id === id));
  const r = S.rooms.find(x => x.id === id);
  $('s-room').textContent = r ? r.name : '—';
  loadBlocks();
}
function pickDate(ds) {
  if (S.closed.has(ds)) { toast('這天不開放預約'); return; }
  S.date = ds;
  $('rv-dates').querySelectorAll('.chip').forEach(b => b.classList.toggle('on', b.dataset.d === ds));
  $('rv-date-input').value = $('rv-dates').querySelector(`.chip[data-d="${ds}"]`) ? '' : ds;
  $('s-date').textContent = `${ds.replace(/-/g, '/')}（${wd(ds)}）`;
  loadBlocks();
}

let _blkSeq = 0;
async function loadBlocks() {
  S.blocks.clear(); S.dayCfg = null; updateSummary();
  if (!S.roomId || !S.date) return;
  const seq = ++_blkSeq;
  $('rv-blocks').innerHTML = '<div class="muted">查詢中…</div>';
  const { ok, data } = await getJSON(`/api/rooms/${S.roomId}/blocks?date=${S.date}`);
  if (seq !== _blkSeq) return;
  if (!ok) { $('rv-blocks').innerHTML = '<div class="muted">查詢失敗，請稍後再試</div>'; return; }
  S.dayCfg = data;
  $('rv-blocks').innerHTML = (data.blocks || []).map(b => `
    <button class="blk" data-id="${esc(b.id)}" ${b.available ? '' : 'disabled'}>
      <span class="circ">${esc(b.name)}</span>
      <span><div class="blk-t">${esc(b.start)}–${esc(b.end)}${crossDay(b) ? '<small>（隔日）</small>' : ''}</div>
      <div class="blk-p">$${esc(b.price)}${b.available ? '' : '．' + (({closed: '不開放', booked: '已額滿', past: '已過時間'})[b.status] || '不開放')}</div></span>
    </button>`).join('') || '<div class="muted">尚未設定時段</div>';
  $('rv-blocks').querySelectorAll('.blk').forEach(b => b.onclick = () => {
    const id = b.dataset.id;
    S.blocks.has(id) ? S.blocks.delete(id) : S.blocks.add(id);
    b.classList.toggle('on', S.blocks.has(id));
    updateSummary();
  });
}

let _quoteSeq = 0;
async function updateSummary() {
  showErr('rv-err', '');
  const bm = S.dayCfg ? blockMap(S.dayCfg) : {};
  const ids = [...S.blocks].sort((a, b) => (bm[a]?.start || '').localeCompare(bm[b]?.start || ''));
  $('s-blocks').textContent = ids.length ? ids.map(id => `${bm[id].name} ${bm[id].start}–${bm[id].end}`).join('、') : '—';
  S.quote = null;
  if (!ids.length) { $('s-price').textContent = money(0); $('s-applied').innerHTML = ''; return; }
  const seq = ++_quoteSeq;
  const { ok, data } = await getJSON(`/api/rooms/${S.roomId}/block-quote?date=${S.date || ''}&blocks=${encodeURIComponent(ids.join(','))}`);
  if (seq !== _quoteSeq || !ok) return;
  S.quote = data;
  $('s-price').textContent = money(data.total ?? data.price);
  const single = ids.reduce((s, id) => s + Number(bm[id].price || 0), 0);
  $('s-applied').innerHTML = `<div><span>${esc((data.applied || []).join('＋'))}</span>${single > data.price ? `<span>省 ${money(single - data.price)}</span>` : ''}</div>`;
  if (data.discount) $('s-applied').innerHTML += `<div><span>${esc(data.discount_label)}</span><span>省 ${money(data.discount)}</span></div>`;
}

function fillContact() {
  const m = S.me;
  [['f-name', m?.name], ['f-phone', m?.phone], ['f-email', m?.email]].forEach(([id, v]) => {
    const el = $(id);
    if (v) { el.value = v; el.readOnly = true; } else { el.readOnly = false; }
  });
  $('s-foot').textContent = m ? `以 ${m.name} 的帳號預約` : '送出前需先登入';
}

async function submitBooking() {
  showErr('rv-err', '');
  if (!S.me) { openAuth('login'); return; }
  if (!S.roomId) return showErr('rv-err', '請選擇空間');
  if (!S.date) return showErr('rv-err', '請選擇日期');
  if (!S.blocks.size) return showErr('rv-err', '請選擇至少一個時段');
  const body = {
    room_id: S.roomId, date: S.date, blocks: [...S.blocks],
    name: $('f-name').value.trim(), phone: $('f-phone').value.trim(), email: $('f-email').value.trim(),
    attendees: parseInt($('f-attendees').value) || 1, purpose: $('f-purpose').value.trim(), note: $('f-note').value.trim(),
  };
  if (!body.name || !body.phone || !body.email) return showErr('rv-err', '請填寫姓名、手機與 Email');
  if (!/^\+?[0-9]{8,15}$/.test(body.phone.replace(/[-\s]/g, ''))) return showErr('rv-err', '手機號碼格式不正確（例：0912345678）');
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(body.email)) return showErr('rv-err', 'Email 格式不正確');
  if (body.attendees < 1 || body.attendees > 1000) return showErr('rv-err', '人數請填 1 以上');
  const btn = $('rv-submit'); btn.disabled = true; btn.textContent = '送出中…';
  const { ok, data } = await postJSON('/api/book', body);
  btn.disabled = false; btn.textContent = '確認預約';
  if (!ok || !data.success) { showErr('rv-err', data.error || '預約失敗，請稍後再試'); loadBlocks(); return; }
  const b = data.booking || {};
  if (data.payment_url) {   // 需線上付款：前往付款頁
    toast('預約已建立，前往付款…');
    setTimeout(() => { location.href = data.payment_url; }, 900);
    return;
  }
  toast(b.status === 'confirmed' ? '預約成功！' : '預約已送出，待確認');
  $('f-note').value = ''; $('f-purpose').value = '';
  loadBlocks();
  openMyBookings(b.booking_number);
}

// ══ 即時同步：每 5 秒比對資料版本，有變動才更新，並保留已選的時段與填寫中的內容 ══
let _syncSeen = null, _syncBusy = false;
async function syncBlocks() {
  if ($('rv-submit').disabled) return false;   // 送出中：下次再更新
  const keep = [...S.blocks];
  if (S.roomId) await loadClosed(S.roomId);
  await loadBlocks();
  let lost = false;
  keep.forEach(id => {
    const b = [...$('rv-blocks').querySelectorAll('.blk')].find(x => x.dataset.id === id);
    if (b && !b.disabled) { if (!S.blocks.has(id)) b.click(); } else lost = true;
  });
  if (lost) showErr('rv-err', '您選的時段剛被預約或關閉，請重新選擇');
  return true;
}
async function syncSite() {
  const [site, rooms, cfg] = await Promise.all([getJSON('/api/site-content'), getJSON('/api/rooms'), getJSON('/api/block-config')]);
  if (!site.ok || !rooms.ok || !cfg.ok) return;
  S.site = site.data; S.cfg = cfg.data;
  S.rooms = rooms.data.filter(r => r.allow_block !== false);
  renderSite(); renderSpaces(); renderFeatures(); renderPricing();
  const room = S.roomId, date = S.date, blocks = [...S.blocks];
  renderReserve();   // 重畫空間與日期選項後，還原原本的選擇
  if (date && date >= $('rv-date-input').min) pickDate(date);
  if (S.rooms.some(r => r.id === room)) { S.blocks = new Set(blocks); $('rv-rooms').querySelectorAll('.chip').forEach(b => b.classList.toggle('on', +b.dataset.id === room)); S.roomId = room; $('s-room').textContent = S.rooms.find(r => r.id === room).name; }
  else { S.roomId = null; $('s-room').textContent = '—'; $('rv-blocks').innerHTML = '<div class="muted">請先選擇空間</div>'; }
  if (S.rooms.length === 1 && !S.roomId) pickRoom(S.rooms[0].id);
}
async function syncTick() {
  if (document.hidden || _syncBusy) return;
  _syncBusy = true;
  try {
    const { ok, data: now } = await getJSON('/api/sync');
    if (!ok) return;
    const old = _syncSeen; _syncSeen = { ...now };
    if (!old) return;
    if (now.slots !== old.slots) {
      if ($('rv-submit').disabled) { _syncSeen = old; return; }
      if (now.settings !== old.settings || now.rooms !== old.rooms) await syncSite();
      await syncBlocks();
    }
    if (now.me && old.me && now.me !== old.me && $('mybk').classList.contains('open')) openMyBookings();
  } catch (e) { console.warn('sync', e); } finally { _syncBusy = false; }
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) syncTick(); });

// ══ 會員 ══
function renderMe() {
  const m = S.me;
  $('btn-login').hidden = !!m;
  $('me').hidden = !m;
  if (m) { $('me-av').textContent = (m.name || '我').slice(0, 1); $('me-name').textContent = m.name || ''; }
  fillContact();
}
function toggleMeMenu(e) { e.stopPropagation(); $('me-menu').classList.toggle('open'); }
async function logout() {
  await postJSON('/api/members/logout');
  try { if (_liffReady && liff.isLoggedIn() && !liff.isInClient()) liff.logout(); } catch {}
  S.me = null; renderMe(); $('me-menu').classList.remove('open'); toast('已登出');
}

// ══ LINE 登入（LIFF）══
let _liffReady = false;
async function initLine() {
  const liffId = S.site.liff_id;
  if (!liffId || !window.liff) { $('btn-line').hidden = true; return; }
  try {
    await liff.init({ liffId });
    _liffReady = true;
    // 從 LINE 登入頁返回、或在 LINE App 內開啟：自動完成登入
    if (!S.me && liff.isLoggedIn()) await lineLogin(true);
  } catch (e) {
    console.warn('LIFF init failed', e);
  }
}
async function lineLogin(silent) {
  if (!_liffReady) { if (!silent) showErr('l-err', 'LINE 登入暫時無法使用，請改用帳號密碼'); return; }
  if (!liff.isLoggedIn()) {
    liff.login({ redirectUri: location.href.split('#')[0] });
    return;
  }
  const token = liff.getAccessToken();
  const { ok, data } = await postJSON('/api/members/line-login', { access_token: token });
  if (!ok) {
    if (!silent) { authTab('login'); showErr('l-err', data.error || 'LINE 登入失敗'); }
    return;
  }
  const me = await getJSON('/api/members/me');
  S.me = me.ok ? me.data : data.member;
  renderMe(); closeModal('auth');
  toast(data.member.created ? `歡迎加入，${S.me.name}` : `歡迎回來，${S.me.name}`);
  if (data.member.needs_contact) setTimeout(() => toast('預約時請填寫手機與 Email，之後會自動帶入'), 2700);
}

function openModal(id) { $(id).classList.add('open'); document.body.style.overflow = 'hidden'; }
function closeModal(id) { $(id).classList.remove('open'); document.body.style.overflow = ''; }

let _regMemberId = null;
function openAuth(tab) { if (S.me) { openMyBookings(); return; } authTab(tab || 'login'); openModal('auth'); }
function authTab(tab) {
  ['login', 'register', 'verify'].forEach(t => $('ap-' + t).hidden = t !== tab);
  $('at-login').classList.toggle('on', tab === 'login');
  $('at-reg').classList.toggle('on', tab === 'register');
  ['l-err', 'r-err', 'v-err'].forEach(id => showErr(id, ''));
}
async function doLogin() {
  const account = $('l-acc').value.trim(), password = $('l-pw').value;
  if (!account || !password) return showErr('l-err', '請輸入帳號與密碼');
  const { ok, data } = await postJSON('/api/members/login', { account, password });
  if (!ok) return showErr('l-err', data.error || '登入失敗');
  const me = await getJSON('/api/members/me');
  S.me = me.ok ? me.data : data.member;
  renderMe(); closeModal('auth'); toast(`歡迎回來，${S.me.name}`);
  $('l-pw').value = '';
}
async function doRegister() {
  const body = { name: $('r-name').value.trim(), email: $('r-email').value.trim(), phone: $('r-phone').value.trim(), password: $('r-pw').value };
  if (!body.name || !body.email || !body.phone || !body.password) return showErr('r-err', '請填寫所有欄位');
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(body.email)) return showErr('r-err', 'Email 格式不正確');
  if (!/^09[0-9]{8}$/.test(body.phone.replace(/[-\s]/g, ''))) return showErr('r-err', '手機號碼格式不正確（例：0912345678）');
  if (body.password.length < 6) return showErr('r-err', '密碼至少 6 碼');
  if (!$('r-agree').checked) return showErr('r-err', '請先閱讀並同意隱私權政策');
  body.privacy_agree = true;
  const { ok, data } = await postJSON('/api/members/register', body);
  if (!ok) return showErr('r-err', data.error || '註冊失敗');
  _regMemberId = data.member_id;
  authTab('verify');
  $('v-msg').textContent = data.message || '註冊成功！';
  $('v-code-wrap').hidden = $('v-btn').hidden = !data.needs_phone_verify;
}
async function doVerifyPhone() {
  const code = $('v-code').value.trim();
  if (!code) return showErr('v-err', '請輸入驗證碼');
  const { ok, data } = await postJSON('/api/members/verify-phone', { member_id: _regMemberId, code });
  if (!ok) return showErr('v-err', data.error || '驗證失敗');
  $('v-msg').textContent = '手機驗證完成！' + (data.message ? '' : '完成 Email 驗證後即可登入。');
  $('v-code-wrap').hidden = $('v-btn').hidden = true;
}

const ST = { pending: '待確認', confirmed: '已確認', completed: '已完成', cancelled: '已取消', no_show: '未到' };
async function openMyBookings(highlight) {
  $('me-menu').classList.remove('open');
  if (!S.me) { openAuth('login'); return; }
  openModal('mybk');
  $('mybk-list').innerHTML = '<div class="muted">載入中…</div>';
  const { ok, data } = await getJSON('/api/bookings/by-member');
  if (!ok) { $('mybk-list').innerHTML = '<div class="muted">載入失敗</div>'; return; }
  const today = twToday();
  const list = (data || []).sort((a, b) => (b.date + b.start_time).localeCompare(a.date + a.start_time));
  $('mybk-list').innerHTML = list.length ? list.map(b => {
    let segs = [];
    try { segs = b.segments ? JSON.parse(b.segments) : []; } catch {}
    const times = segs.length ? segs.map(s => `${s.start}–${s.end}`).join('、') : `${b.start_time}–${b.end_time}`;
    const canCancel = ['pending', 'confirmed'].includes(b.status) && b.date >= today;
    const unpaid = b.payment_status === 'unpaid' && b.status === 'pending';
    const payTag = b.payment_status === 'paid' ? `<span class="bk-pay paid">已付款 ${money(b.payment_amount)}</span>`
      : unpaid ? `<span class="bk-pay unpaid">待付款 ${money(b.payment_amount)}</span>`
      : b.payment_status === 'refunded' ? '<span class="bk-pay">已退款</span>' : '';
    return `<div class="bk" ${b.booking_number === highlight ? 'style="outline:2px solid var(--gold)"' : ''}>
      <div class="bk-t">${esc(b.room_name)}</div><span class="bk-st ${esc(b.status)}">${esc(ST[b.status] || b.status)}</span>
      <div class="bk-s">${esc(b.date)}（${wd(b.date)}）${esc(times)}．${money(b.total_price)} ${payTag}<br>訂單編號 ${esc(b.booking_number)}</div>
      ${unpaid ? `<button class="bk-x" style="color:var(--gold-d)" onclick="payBooking(${b.id})">前往付款</button>` : ''}
      ${canCancel ? `<button class="bk-x" onclick="cancelBooking(${b.id})">取消預約</button>` : ''}
    </div>`;
  }).join('') : '<div class="muted">尚無預約紀錄</div>';
}
async function payBooking(id) {
  const { ok, data } = await getJSON(`/api/bookings/${id}/pay-url`);
  if (!ok) { alert(data.error || '無法付款'); openMyBookings(); return; }
  location.href = data.payment_url;
}
// 從綠界付款頁返回：顯示結果
function handlePaymentReturn() {
  const q = new URLSearchParams(location.search);
  const r = q.get('pay');
  if (!r) return;
  history.replaceState(null, '', location.pathname);
  if (r === 'success') { toast('付款完成，預約已確認！'); if (S.me) setTimeout(() => openMyBookings(q.get('bn')), 600); }
  else toast('付款未完成，可在「我的預約」重新付款');
}

async function cancelBooking(id) {
  if (!confirm('確定要取消這筆預約嗎？')) return;
  const { ok, data } = await postJSON(`/api/bookings/${id}/cancel`);
  if (!ok) { alert(data.error || '取消失敗'); return; }
  toast('已取消預約'); openMyBookings(); loadBlocks();
}
