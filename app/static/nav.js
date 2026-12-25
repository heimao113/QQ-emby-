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

  /* 注入西方哥特暗夜美学动态装饰：左上角尖锐神秘黑月 + 右下角修长高冷黑猫望月 */
  function injectHeimaoScene() {
    if (document.getElementById('hm-moon-wrap')) return;

    const moon = document.createElement('div');
    moon.id = 'hm-moon-wrap';
    moon.setAttribute('aria-hidden', 'true');
    moon.innerHTML = `
      <svg viewBox="0 0 140 140" fill="none" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <radialGradient id="hm-eclipse" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stop-color="#c4b5fd" stop-opacity="0.28"/>
            <stop offset="55%" stop-color="#93c5fd" stop-opacity="0.12"/>
            <stop offset="100%" stop-color="#000000" stop-opacity="0"/>
          </radialGradient>
          <linearGradient id="hm-silver-rim" x1="20" y1="14" x2="115" y2="122" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#f8fafc" stop-opacity="0.92"/>
            <stop offset="50%" stop-color="#c4b5fd" stop-opacity="0.7"/>
            <stop offset="100%" stop-color="#64748b" stop-opacity="0.45"/>
          </linearGradient>
        </defs>
        <!-- 月蚀冷辉 -->
        <circle cx="70" cy="70" r="64" fill="url(#hm-eclipse)"/>
        <!-- 缓慢旋转的西方神秘星轨细环 -->
        <g class="hm-astral-ring" opacity="0.42">
          <circle cx="70" cy="70" r="54" stroke="#e2e8f0" stroke-width="0.8" stroke-dasharray="3 6"/>
          <circle cx="70" cy="16" r="1.8" fill="#f8fafc"/>
          <circle cx="124" cy="70" r="1.4" fill="#c4b5fd"/>
        </g>
        <!-- 西方纤细锐利黑色弯月（双尖角如镰刀新月） -->
        <path d="M84 18C55.5 20.5 34 44.2 34 73C34 103.2 58.6 127 88.8 126C98.2 125.7 107 122.7 114.4 117.8C93.8 121.6 72.2 110.2 63.4 90.2C54.2 69.2 61.8 42.4 84 18Z"
              fill="#070912" stroke="url(#hm-silver-rim)" stroke-width="1.8" stroke-linejoin="round"/>
        <!-- 西方尖锐四角星芒（Celestial Stars） -->
        <path class="hm-star s1" d="M98 34L100.2 44.5L110.5 46.8L100.2 49L98 59.5L95.8 49L85.5 46.8L95.8 44.5Z" fill="#f8fafc"/>
        <path class="hm-star s2" d="M24 34L25.4 40.5L32 42L25.4 43.4L24 50L22.6 43.4L16 42L22.6 40.5Z" fill="#ddd6fe"/>
        <path class="hm-star s3" d="M114 76L115 80.5L119.5 81.5L115 82.5L114 87L113 82.5L108.5 81.5L113 80.5Z" fill="#e2e8f0"/>
      </svg>`;

    const cat = document.createElement('div');
    cat.id = 'hm-cat-wrap';
    cat.innerHTML = `
      <div class="hm-meow-bubble" id="hm-meow">✦ 凝视黑月…</div>
      <svg id="hm-cat-svg" viewBox="0 0 220 220" fill="none" xmlns="http://www.w3.org/2000/svg" title="暗夜黑猫（点我互动）">
        <defs>
          <linearGradient id="hm-goth-rim" x1="40" y1="24" x2="195" y2="205" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="#e2e8f0" stop-opacity="0.72"/>
            <stop offset="50%" stop-color="#c4b5fd" stop-opacity="0.4"/>
            <stop offset="100%" stop-color="#070912" stop-opacity="0.08"/>
          </linearGradient>
          <radialGradient id="hm-eye-glow" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stop-color="#fef08a"/>
            <stop offset="65%" stop-color="#a3e635"/>
            <stop offset="100%" stop-color="#4d7c0f"/>
          </radialGradient>
        </defs>
        <!-- 暗夜地面长影 -->
        <ellipse cx="116" cy="204" rx="56" ry="7" fill="#05070e" opacity="0.42"/>
        <!-- 西方优雅超长黑丝绒 S 形卷尾 -->
        <g id="hm-cat-tail">
          <path d="M136 196C168 194 196 174 198 140C200 108 176 92 178 66C179 48 192 38 202 44C208 48 206 58 198 60"
                stroke="#070912" stroke-width="9.5" stroke-linecap="round"/>
          <path d="M136 196C168 194 196 174 198 140C200 108 176 92 178 66C179 48 192 38 202 44"
                stroke="url(#hm-goth-rim)" stroke-width="1.3" stroke-linecap="round" opacity="0.65"/>
        </g>
        <!-- 修长高冷的哥特坐姿猫身（挺拔流线剪影） -->
        <g id="hm-cat-body">
          <path d="M90 202C88 172 92 142 97 116C100 101 103 90 106 84C116 84 125 94 132 114C142 142 146 174 138 202Z"
                fill="#070912" stroke="url(#hm-goth-rim)" stroke-width="1.4" stroke-linejoin="round"/>
          <!-- 优雅并拢的前肢与猫爪 -->
          <path d="M92 202L88 199C84 199 81 201 82 203H108C109 200 106 198 102 198L99 148"
                fill="#070912" stroke="url(#hm-goth-rim)" stroke-width="1" stroke-linecap="round"/>
        </g>
        <!-- 高昂仰望左上角黑月的尖削猫首 -->
        <g id="hm-cat-head">
          <!-- 修长高耸的左尖耳（警觉轻抖） -->
          <path id="hm-cat-ear-l" d="M89 65L76 28L102 52Z" fill="#070912" stroke="url(#hm-goth-rim)" stroke-width="1.3" stroke-linejoin="round"/>
          <!-- 右尖耳 -->
          <path d="M104 53L116 22L123 58Z" fill="#070912" stroke="url(#hm-goth-rim)" stroke-width="1.3" stroke-linejoin="round"/>
          <!-- 纤细修长的仰首猫脸（微抬朝向左上黑月） -->
          <path d="M84 72C82 61 92 50 106 50C120 50 128 60 125 74C122 86 112 93 102 92C92 91 86 83 84 72Z"
                fill="#070912" stroke="url(#hm-goth-rim)" stroke-width="1.4"/>
          <!-- 精致微翘的吻部剪影（朝左上方） -->
          <path d="M86 68L76 70L85 77Z" fill="#070912"/>
          <!-- 西方暗夜幽光翡翠金竖瞳（望向左上） -->
          <g id="hm-cat-eyes">
            <path d="M87 64C90 61 96 61.5 98 64.5C95 67.5 89.5 67 87 64Z" fill="url(#hm-eye-glow)"/>
            <ellipse cx="92" cy="64" rx="1.1" ry="2.6" transform="rotate(-12 92 64)" fill="#070912"/>
            <path d="M103 62C106 59 112 59.5 114 62.5C111 65.5 105.5 65 103 62Z" fill="url(#hm-eye-glow)"/>
            <ellipse cx="108" cy="62" rx="1.1" ry="2.6" transform="rotate(-12 108 62)" fill="#070912"/>
          </g>
          <!-- 细长银丝胡须 -->
          <path d="M81 73L66 70M82 76L68 77" stroke="#e2e8f0" stroke-opacity="0.48" stroke-width="0.9" stroke-linecap="round"/>
        </g>
      </svg>`;

    document.body.appendChild(moon);
    document.body.appendChild(cat);

    const svg = cat.querySelector('#hm-cat-svg');
    const bubble = cat.querySelector('#hm-meow');
    const lines = ['✦ 凝视黑月…', '✦ 暗夜放映中', '✦ Midnight Cinema', '✦ 祝观影愉快'];
    let idx = 0;
    svg.addEventListener('click', () => {
      svg.classList.remove('meow-hop');
      void svg.offsetWidth;
      svg.classList.add('meow-hop');
      bubble.textContent = lines[idx++ % lines.length];
      bubble.classList.add('show');
      clearTimeout(bubble._t);
      bubble._t = setTimeout(() => bubble.classList.remove('show'), 2000);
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
