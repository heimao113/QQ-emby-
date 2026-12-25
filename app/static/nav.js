window.jget = async u => (await fetch(u)).json();
window.esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

window.showToast = function (msg, type = 'ok') {
  let el = document.getElementById('panel-toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'panel-toast';
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.className = 'show ' + (type === 'err' ? 'err' : 'ok');
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = ''; }, 2400);
};

/* 明暗主题（遵循 Modern Web Guidance） */
(function () {
  const KEY = 'panel-theme';
  function getSys() { return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'; }
  function ensureMeta() {
    let m = document.querySelector('meta[name="color-scheme"]');
    if (!m) { m = document.createElement('meta'); m.name = 'color-scheme'; m.content = 'light dark'; document.head.appendChild(m); }
    return m;
  }
  function applyTheme(stored) {
    const resolved = stored || getSys();
    document.documentElement.classList.toggle('dark', resolved === 'dark');
    ensureMeta().content = stored || 'light dark';
    const tb = document.getElementById('theme-btn');
    if (tb) tb.textContent = resolved === 'dark' ? '☀️' : '🌙';
  }
  let initial = null;
  try { initial = localStorage.getItem(KEY); } catch (e) {}
  applyTheme(initial);

  window.panelToggleTheme = function () {
    let stored = null;
    try { stored = localStorage.getItem(KEY); } catch (e) {}
    const current = stored || getSys();
    const target = current === 'dark' ? 'light' : 'dark';
    const nextStored = target === getSys() ? null : target;
    try {
      if (nextStored) localStorage.setItem(KEY, nextStored);
      else localStorage.removeItem(KEY);
    } catch (e) {}
    applyTheme(nextStored);
  };
  window.addEventListener('storage', e => { if (e.key === KEY) applyTheme(e.newValue); });
})();

/* 全新顶置悬浮灵动导航栏 */
(function () {
  const META_KEY = 'panel-meta';
  const TTL = 10 * 60 * 1000;

  const MAIN_ITEMS = [
    ['index', '🏠', '首页', '/'],
    ['media', '🎬', '媒体库', '/media.html'],
    ['lines', '🌐', '线路', '/lines.html'],
    ['requests', '✨', '求片', '/requests.html'],
    ['me', '👤', '我的', '/me.html'],
  ];
  const ADMIN_ITEMS = [
    ['admin', '🛠️', '用户管理', '/admin.html'],
    ['admin-requests', '📝', '求片管理', '/admin-requests.html'],
    ['admin-traffic', '📊', '播放与流量', '/admin-traffic.html'],
    ['admin-media', '📥', '下载与云盘', '/admin-media.html'],
    ['admin-settings', '⚙️', '站点设置', '/admin-settings.html'],
    ['admin-api', '🔌', '接口说明', '/admin-api.html'],
  ];

  const prefetched = new Set();
  function prefetch(href) {
    if (!href || !href.startsWith('/') || prefetched.has(href)) return;
    prefetched.add(href);
    const l = document.createElement('link');
    l.rel = 'prefetch'; l.href = href; l.as = 'document';
    document.head.appendChild(l);
  }
  function readMeta() {
    try {
      const c = JSON.parse(sessionStorage.getItem(META_KEY) || 'null');
      if (c && Date.now() - (c.ts || 0) < TTL) return c.data || null;
    } catch (e) {}
    return null;
  }
  function writeMeta(me, site) {
    try { sessionStorage.setItem(META_KEY, JSON.stringify({ ts: Date.now(), data: { me, site } })); } catch (e) {}
  }

  function renderBar(el, page, me, siteName) {
    const isAdminPage = page.startsWith('admin');
    const navLinks = MAIN_ITEMS.map(([id, icon, label, href]) =>
      `<a href="${href}" data-id="${id}" class="${id === page ? 'active' : ''}"><span>${icon}</span><span class="lbl">${label}</span></a>`
    ).join('');

    const adminDropdown = (me && me.is_admin) ? `
      <div class="admin-wrap" id="admin-wrap">
        <button type="button" class="admin-trigger ${isAdminPage ? 'active' : ''}" id="admin-trigger">
          <span>⚙️</span><span class="lbl">管理 ▾</span>
        </button>
        <div class="admin-menu">
          ${ADMIN_ITEMS.map(([id, icon, label, href]) =>
            `<a href="${href}" data-id="${id}" class="${id === page ? 'active' : ''}"><span>${icon}</span>${label}</a>`
          ).join('')}
        </div>
      </div>` : '';

    const initialChar = me ? window.esc((me.username || 'U').slice(0, 1).toUpperCase()) : '游';
    const rightHtml = `
      <div class="top-right">
        <button class="icon-pill" id="wp-btn" type="button" title="切换二次元壁纸">🖼️</button>
        <button class="icon-pill" id="theme-btn" type="button" title="切换明暗主题">${document.documentElement.classList.contains('dark') ? '☀️' : '🌙'}</button>
        ${me
          ? `<a class="user-pill" href="/me.html"><span class="av">${initialChar}</span>${window.esc(me.username)}</a>
             <button class="logout-pill" id="nav-logout" type="button">退出</button>`
          : `<a class="login-pill" href="/login">登录 / 注册</a>`}
      </div>`;

    el.innerHTML = `
      <a class="top-brand" href="/">🌸 ${window.esc(siteName)}</a>
      <nav class="top-nav">${navLinks}${adminDropdown}</nav>
      ${rightHtml}`;

    el.querySelector('#theme-btn')?.addEventListener('click', () => window.panelToggleTheme());
    el.querySelector('#wp-btn')?.addEventListener('click', () => window.refreshWallpaper && window.refreshWallpaper());
    el.querySelector('#nav-logout')?.addEventListener('click', async () => {
      try { await fetch('/api/auth/logout', { method: 'POST' }); } catch (e) {}
      try { sessionStorage.removeItem(META_KEY); } catch (e) {}
      location.href = '/login';
    });

    const aw = el.querySelector('#admin-wrap');
    const at = el.querySelector('#admin-trigger');
    if (aw && at) {
      at.addEventListener('click', (e) => { e.stopPropagation(); aw.classList.toggle('open'); });
      document.addEventListener('click', () => aw.classList.remove('open'));
    }

    el.querySelectorAll('a[href^="/"]').forEach(a => {
      a.addEventListener('pointerenter', () => prefetch(a.getAttribute('href')), { passive: true });
    });

    document.title = document.title.split('·')[0].trim() + ' · ' + siteName;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const el = document.getElementById('sidebar');
    if (!el) return;
    const page = document.body.dataset.page || '';
    if (page.startsWith('admin')) {
      const main = document.querySelector('.main');
      if (main && !main.querySelector('.admin-subnav')) {
        const sub = document.createElement('div');
        sub.className = 'admin-subnav';
        sub.innerHTML = ADMIN_ITEMS.map(([id, icon, label, href]) =>
          `<a href="${href}" class="${id === page ? 'active' : ''}"><span>${icon}</span>${label}</a>`
        ).join('');
        main.insertBefore(sub, main.firstChild);
      }
    }
    const cached = readMeta();
    renderBar(el, page, cached?.me || null, cached?.site?.site_name || 'HEIMAOのEMBY');

    (async () => {
      let me = null, site = null;
      try { me = (await window.jget('/api/me')).data || null; } catch (e) {}
      try { site = (await window.jget('/api/site')).data || null; } catch (e) {}
      const siteName = site?.site_name || 'HEIMAOのEMBY';
      writeMeta(me, site);
      if (!!(cached?.me?.is_admin) !== !!(me && me.is_admin) || (cached?.site?.site_name || '') !== siteName || (cached?.me?.username || '') !== (me?.username || '') || !cached) {
        renderBar(el, page, me, siteName);
      }
    })();
  });
})();
