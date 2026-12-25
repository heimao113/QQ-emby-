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

  /* 注入 HEIMAO 专属动态装饰：左上角黑色弯月 + 右下角长尾黑猫仰望月亮 */
  function injectHeimaoScene() {
    if (document.getElementById('hm-moon-wrap')) return;

    const moon = document.createElement('div');
    moon.id = 'hm-moon-wrap';
    moon.setAttribute('aria-hidden', 'true');
    moon.innerHTML = `
      <svg viewBox="0 0 120 120" fill="none" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <radialGradient id="hm-halo" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stop-color="#f472b6" stop-opacity="0.32"/>
            <stop offset="55%" stop-color="#60a5fa" stop-opacity="0.16"/>
            <stop offset="100%" stop-color="#60a5fa" stop-opacity="0"/>
          </radialGradient>
          <linearGradient id="hm-moon-rim" x1="18" y1="16" x2="94" y2="100" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#fde68a" stop-opacity="0.85"/>
            <stop offset="50%" stop-color="#f472b6" stop-opacity="0.65"/>
            <stop offset="100%" stop-color="#93c5fd" stop-opacity="0.75"/>
          </linearGradient>
        </defs>
        <circle cx="58" cy="58" r="52" fill="url(#hm-halo)"/>
        <!-- 黑色弯月主体 + 微光描边 -->
        <path d="M72 20C50.5 22.2 34 40.3 34 62.2C34 85.4 52.8 104 76 104C84.2 104 91.8 101.6 98.2 97.5C82.4 98.6 67.4 89.2 61.5 73.6C55.4 57.5 60.4 39.6 72 20Z"
              fill="#0b0f1c" stroke="url(#hm-moon-rim)" stroke-width="2.2" stroke-linejoin="round"/>
        <!-- 闪烁星芒 -->
        <path class="hm-star s1" d="M26 28L28.2 33.8L34 36L28.2 38.2L26 44L23.8 38.2L18 36L23.8 33.8Z" fill="#fde68a"/>
        <path class="hm-star s2" d="M96 30L97.5 34L101.5 35.5L97.5 37L96 41L94.5 37L90.5 35.5L94.5 34Z" fill="#f9a8d4"/>
        <circle class="hm-star s3" cx="84" cy="54" r="2.2" fill="#bfdbfe"/>
      </svg>`;

    const cat = document.createElement('div');
    cat.id = 'hm-cat-wrap';
    cat.innerHTML = `
      <div class="hm-meow-bubble" id="hm-meow">喵~ 🌙</div>
      <svg id="hm-cat-svg" viewBox="0 0 180 180" fill="none" xmlns="http://www.w3.org/2000/svg" title="黑猫正在看月亮（点我互动）">
        <defs>
          <linearGradient id="hm-cat-rim" x1="25" y1="30" x2="155" y2="165" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#f9a8d4" stop-opacity="0.72"/>
            <stop offset="55%" stop-color="#93c5fd" stop-opacity="0.45"/>
            <stop offset="100%" stop-color="#0b0f1c" stop-opacity="0.1"/>
          </linearGradient>
        </defs>
        <!-- 地面柔影 -->
        <ellipse cx="98" cy="164" rx="46" ry="7" fill="#090d1a" opacity="0.32"/>
        <!-- 优雅长尾巴（绕到右侧向上翘起并摆动） -->
        <g id="hm-cat-tail">
          <path d="M122 152C146 150 164 134 162 110C160 88 144 74 150 56C153 47 161 44 166 48"
                stroke="#0b0f1c" stroke-width="11" stroke-linecap="round"/>
          <path d="M122 152C146 150 164 134 162 110C160 88 144 74 150 56C153 47 161 44 166 48"
                stroke="url(#hm-cat-rim)" stroke-width="1.6" stroke-linecap="round" opacity="0.65"/>
        </g>
        <!-- 黑猫坐姿身体 -->
        <g id="hm-cat-body">
          <path d="M68 162C63 138 66 108 80 92C92 79 112 84 120 102C128 120 128 146 122 162Z"
                fill="#0b0f1c" stroke="url(#hm-cat-rim)" stroke-width="1.6"/>
          <!-- 前爪 -->
          <path d="M74 162C74 154 78 148 84 148C89 148 91 154 90 162Z" fill="#0b0f1c"/>
          <ellipse cx="78" cy="162" rx="9" ry="4.5" fill="#0b0f1c"/>
          <!-- 樱花粉小项圈 + 金色小铃铛 -->
          <path d="M76 94C86 98 100 98 109 93" stroke="#f472b6" stroke-width="3.2" stroke-linecap="round"/>
          <circle cx="88" cy="99" r="3.4" fill="#fde68a"/>
        </g>
        <!-- 仰头望向左上角月亮的猫头 -->
        <g id="hm-cat-head">
          <!-- 左耳（会轻抖） -->
          <path id="hm-cat-ear-l" d="M64 62L55 37L78 51Z" fill="#0b0f1c" stroke="url(#hm-cat-rim)" stroke-width="1.4" stroke-linejoin="round"/>
          <path d="M64 58L59 43L73 52Z" fill="#f472b6" opacity="0.32"/>
          <!-- 右耳 -->
          <path d="M84 52L94 31L103 56Z" fill="#0b0f1c" stroke="url(#hm-cat-rim)" stroke-width="1.4" stroke-linejoin="round"/>
          <path d="M87 51L93 38L99 54Z" fill="#f472b6" opacity="0.28"/>
          <!-- 头部轮廓（微仰朝左上） -->
          <ellipse cx="83" cy="70" rx="23" ry="20" transform="rotate(-14 83 70)" fill="#0b0f1c" stroke="url(#hm-cat-rim)" stroke-width="1.6"/>
          <!-- 琥珀金望月双眸（朝左上看） -->
          <g id="hm-cat-eyes">
            <ellipse cx="70" cy="65" rx="3.4" ry="4.1" transform="rotate(-14 70 65)" fill="#fde68a"/>
            <ellipse cx="69" cy="64" rx="1.4" ry="2.4" transform="rotate(-14 69 64)" fill="#0b0f1c"/>
            <circle cx="68.3" cy="63" r="0.9" fill="#fff"/>
            <ellipse cx="84" cy="61.5" rx="3.4" ry="4.1" transform="rotate(-14 84 61.5)" fill="#fde68a"/>
            <ellipse cx="83" cy="60.5" rx="1.4" ry="2.4" transform="rotate(-14 83 60.5)" fill="#0b0f1c"/>
            <circle cx="82.3" cy="59.5" r="0.9" fill="#fff"/>
          </g>
          <!-- 精致小胡须 -->
          <path d="M58 72L47 71M59 76L49 78" stroke="#f9a8d4" stroke-opacity="0.55" stroke-width="1.2" stroke-linecap="round"/>
        </g>
      </svg>`;

    document.body.appendChild(moon);
    document.body.appendChild(cat);

    const svg = cat.querySelector('#hm-cat-svg');
    const bubble = cat.querySelector('#hm-meow');
    const lines = ['喵~ 🌙', '今晚月色真美 ✨', '来看番吧 🎬', '咕噜咕噜~ 🌸'];
    let idx = 0;
    svg.addEventListener('click', () => {
      svg.classList.remove('meow-hop');
      void svg.offsetWidth;
      svg.classList.add('meow-hop');
      bubble.textContent = lines[idx++ % lines.length];
      bubble.classList.add('show');
      clearTimeout(bubble._t);
      bubble._t = setTimeout(() => bubble.classList.remove('show'), 1800);
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    injectHeimaoScene();
    const el = document.getElementById('sidebar');
    if (!el) return;
    const page = document.body.dataset.page || '';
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
