window.jget = async u => (await fetch(u)).json();
window.esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
/* 主题：head 阶段立即应用，避免闪烁；手动切换记忆在 localStorage */
(function(){
  const saved = localStorage.getItem('panel-theme');
  const sys = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  if ((saved || sys) === 'dark') document.documentElement.classList.add('dark');
  window.panelToggleTheme = function(){
    const dark = document.documentElement.classList.toggle('dark');
    localStorage.setItem('panel-theme', dark ? 'dark' : 'light');
    const tb = document.getElementById('theme-btn');
    if (tb) tb.textContent = dark ? '☀️' : '🌙';
  };
})();

/* 侧边栏：按「独立内容」分组，并把登录状态缓存起来，跳页时先用缓存立刻画出，
 * 再后台刷新 —— 避免每次点击都要等两个接口才看到导航 */
(function () {
  const META_KEY = 'panel-meta';
  const TTL = 10 * 60 * 1000;

  const BROWSE = { title: '浏览', items: [
    ['index', '🏠', '首页', '/'],
    ['media', '🎬', '媒体库', '/media.html'],
    ['lines', '🌐', 'Emby网址', '/lines.html'],
    ['me', '👤', '我的', '/me.html'],
  ]};
  const SERVICE = { title: '服务', items: [
    ['requests', '🎬', '求片', '/requests.html'],
  ]};
  const ADMIN = { title: '管理', items: [
    ['admin', '🛠️', '用户管理', '/admin.html'],
    ['admin-requests', '📝', '求片管理', '/admin-requests.html'],
    ['admin-traffic', '📊', '播放与流量', '/admin-traffic.html'],
    ['admin-media', '📥', '下载与云盘', '/admin-media.html'],
    ['admin-settings', '⚙️', '站点设置', '/admin-settings.html'],
    ['admin-api', '🔌', '接口说明', '/admin-api.html'],
  ]};

  let prefetched = new Set();
  function prefetch(href) {
    if (!href || !href.startsWith('/') || prefetched.has(href)) return;
    prefetched.add(href);
    const l = document.createElement('link');
    l.rel = 'prefetch';
    l.href = href;
    l.as = 'document';
    document.head.appendChild(l);
  }
  /* Chromium 原生预取：鼠标悬停约 200ms 就先取下一页，点击时基本是瞬开 */
  function speculation() {
    try {
      if (!(HTMLScriptElement.supports && HTMLScriptElement.supports('speculationrules'))) return;
      const s = document.createElement('script');
      s.type = 'speculationrules';
      s.textContent = JSON.stringify({ prefetch: [{
        source: 'document',
        where: { href_matches: '/*' },
        eagerness: 'moderate',
      }]});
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
    html += `</nav><div class="foot"><div class="who" id="nav-who">${me ? '🌸 ' + window.esc(me.username) : '游客'}</div>
    <button class="theme-toggle" id="theme-btn" title="切换明暗主题">🌙</button>
    <a href="${me ? '#' : '/login'}" id="nav-login" class="nav-cta ${me ? 'alt' : ''}" title="${me ? '退出登录' : '登录 / 注册'}">
    <span>${me ? '🚪' : '🔑'}</span>${me ? '退出登录' : '登录 / 注册'}</a>
    </div>`;
    return html;
  }

  function bind(el, page, me) {
    const tb = el.querySelector('#theme-btn');
    if (tb) {
      tb.textContent = document.documentElement.classList.contains('dark') ? '☀️' : '🌙';
      tb.addEventListener('click', () => window.panelToggleTheme());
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
        // 点击立刻高亮，配合浏览器原生的跳转，体感上“点了就有反应”
        a.addEventListener('click', (e) => {
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) return;
          if (a.dataset.id === page) {
            e.preventDefault();               // 点当前页不重新加载，直接回到顶部
            window.scrollTo({ top: 0, behavior: 'smooth' });
            return;
          }
          links.forEach(x => x.classList.remove('active'));
          a.classList.add('active');
        });
      });
      // 空闲时把其余页面也预取好，第一次点的菜单同样是瞬开
      const warm = () => links.forEach(a => prefetch(a.getAttribute('href')));
      if ('requestIdleCallback' in window) requestIdleCallback(warm, { timeout: 2500 });
      else setTimeout(warm, 1500);
    }
  }

  function paint(el, page, me, siteName) {
    el.innerHTML = navHTML(page, me, siteName);
    bind(el, page, me);
    document.title = document.title.split('·')[0] + '· ' + siteName;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const el = document.getElementById('sidebar');
    if (!el) return;
    const page = document.body.dataset.page || '';
    const cached = readMeta();
    // 第一帧：有缓存就用缓存（管理员菜单也在），没有就先画游客菜单，绝不留空侧栏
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
