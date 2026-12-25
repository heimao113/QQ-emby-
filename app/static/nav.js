window.jget = async u => (await fetch(u)).json();
window.esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

/* 全局轻提示 Toast */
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

/* 主题切换（遵循 Modern Web Guidance：同步 <meta name="color-scheme"> 与 html.dark，支持系统跟随与跨标签页同步） */
(function () {
  const KEY = 'panel-theme';
  function getSys() { return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'; }
  function ensureMeta() {
    let m = document.querySelector('meta[name="color-scheme"]');
    if (!m) {
      m = document.createElement('meta');
      m.name = 'color-scheme';
      m.content = 'light dark';
      document.head.appendChild(m);
    }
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

  window.addEventListener('storage', (e) => {
    if (e.key === KEY) applyTheme(e.newValue);
  });
})();

/* 悬浮毛玻璃侧边栏 */
(function () {
  const META_KEY = 'panel-meta';
  const TTL = 10 * 60 * 1000;

  const BROWSE = { title: '浏览', items: [
    ['index', '🏠', '首页', '/'],
    ['media', '🎬', '媒体库', '/media.html'],
    ['lines', '🌐', 'Emby 网址', '/lines.html'],
    ['me', '👤', '我的', '/me.html'],
  ]};
  const SERVICE = { title: '服务', items: [
    ['requests', '✨', '求片', '/requests.html'],
  ]};
  const ADMIN = { title: '管理', items: [
    ['admin', '🛠️', '用户管理', '/admin.html'],
    ['admin-requests', '📝', '求片管理', '/admin-requests.html'],
    ['admin-traffic', '📊', '播放与流量', '/admin-traffic.html'],
    ['admin-media', '📥', '下载与云盘', '/admin-media.html'],
    ['admin-settings', '⚙️', '站点设置', '/admin-settings.html'],
    ['admin-api', '🔌', '接口说明', '/admin-api.html'],
  ]};

  const prefetched = new Set();
  function prefetch(href) {
    if (!href || !href.startsWith('/') || prefetched.has(href)) return;
    prefetched.add(href);
    const l = document.createElement('link');
    l.rel = 'prefetch';
    l.href = href;
    l.as = 'document';
    document.head.appendChild(l);
  }
  function speculation() {
    try {
      if (!(HTMLScriptElement.supports && HTMLScriptElement.supports('speculationrules'))) return;
      const s = document.createElement('script');
      s.type = 'speculationrules';
      s.textContent = JSON.stringify({ prefetch: [{ source: 'document', where: { href_matches: '/*' }, eagerness: 'moderate' }] });
      document.head.appendChild(s);
    } catch (e) {}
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

  function navHTML(page, me, siteName) {
    const groups = [BROWSE, SERVICE];
    if (me && me.is_admin) groups.push(ADMIN);
    let html = `<div class="logo">🌸 ${window.esc(siteName)}</div><nav>`;
    for (const g of groups) {
      html += `<div class="nav-group-title">${g.title}</div>`;
      for (const [id, icon, label, href] of g.items) {
        html += `<a href="${href}" data-id="${id}" class="${id === page ? 'active' : ''}"><span>${icon}</span>${label}</a>`;
      }
    }
    html += `</nav><div class="foot">
      <div class="who" id="nav-who">${me ? '🌸 ' + window.esc(me.username) : '游客模式'}</div>
      <div class="foot-tools">
        <button class="theme-toggle" id="theme-btn" type="button" title="切换明暗主题">🌙</button>
        <button class="wp-toggle" id="wp-btn" type="button" title="换一张二次元壁纸">🖼️</button>
      </div>
      <a href="${me ? '#' : '/login'}" id="nav-login" class="nav-cta ${me ? 'alt' : ''}" title="${me ? '退出登录' : '登录 / 注册'}">
        <span>${me ? '🚪' : '🔑'}</span>${me ? '退出登录' : '登录 / 注册'}
      </a>
    </div>`;
    return html;
  }

  function bind(el, page, me) {
    const tb = el.querySelector('#theme-btn');
    if (tb) {
      tb.textContent = document.documentElement.classList.contains('dark') ? '☀️' : '🌙';
      tb.addEventListener('click', () => window.panelToggleTheme());
    }
    const wb = el.querySelector('#wp-btn');
    if (wb) {
      wb.addEventListener('click', () => window.refreshWallpaper && window.refreshWallpaper());
    }
    el.querySelector('#nav-login').addEventListener('click', async (e) => {
      e.preventDefault();
      if (!me) { location.href = '/login'; return; }
      try { await fetch('/api/auth/logout', { method: 'POST' }); } catch (e2) {}
      try { sessionStorage.removeItem(META_KEY); } catch (e2) {}
      location.href = '/login';
    });
    const nav = el.querySelector('nav');
    if (nav) {
      const links = nav.querySelectorAll('a[href^="/"]');
      links.forEach(a => {
        a.addEventListener('pointerenter', () => prefetch(a.getAttribute('href')), { passive: true });
        a.addEventListener('touchstart', () => prefetch(a.getAttribute('href')), { passive: true });
        a.addEventListener('focus', () => prefetch(a.getAttribute('href')));
        a.addEventListener('click', (e) => {
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) return;
          if (a.dataset.id === page) {
            e.preventDefault();
            window.scrollTo({ top: 0, behavior: 'smooth' });
            return;
          }
          links.forEach(x => x.classList.remove('active'));
          a.classList.add('active');
        });
      });
      const warm = () => links.forEach(a => prefetch(a.getAttribute('href')));
      if ('requestIdleCallback' in window) requestIdleCallback(warm, { timeout: 2500 });
      else setTimeout(warm, 1500);
    }
  }

  function paint(el, page, me, siteName) {
    el.innerHTML = navHTML(page, me, siteName);
    bind(el, page, me);
    document.title = document.title.split('·')[0].trim() + ' · ' + siteName;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const el = document.getElementById('sidebar');
    if (!el) return;
    const page = document.body.dataset.page || '';
    const cached = readMeta();
    paint(el, page, cached?.me || null, cached?.site?.site_name || 'HEIMAO EMBY');
    speculation();

    (async () => {
      let me = null, site = null;
      try { me = (await window.jget('/api/me')).data || null; } catch (e) {}
      try { site = (await window.jget('/api/site')).data || null; } catch (e) {}
      const siteName = site?.site_name || 'HEIMAO EMBY';
      writeMeta(me, site);
      const adminChanged = !!(cached?.me?.is_admin) !== !!(me && me.is_admin);
      const nameChanged = (cached?.site?.site_name || '') !== (site?.site_name || '');
      const whoChanged = (cached?.me?.username || '') !== (me?.username || '');
      if (adminChanged || nameChanged || whoChanged || !cached) paint(el, page, me, siteName);
    })();
  });
})();
