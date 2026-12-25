/* 二次元壁纸加载器 v8：横竖屏自适应、多源自动降级、同标签页复用 + 支持一键换壁纸 */
(function () {
  const KEY = 'panel-wallpaper';
  const TTL = 30 * 60 * 1000;
  const isPortrait = matchMedia('(orientation: portrait)').matches;
  const sources = isPortrait
    ? ['https://www.loliapi.com/acg/pe/', 'https://www.dmoe.cc/random.php', 'https://api.paugram.com/wallpaper/', 'https://t.alcy.cc/ycy']
    : ['https://www.loliapi.com/acg/pc/', 'https://www.dmoe.cc/random.php', 'https://api.paugram.com/wallpaper/', 'https://t.alcy.cc/ycy'];

  function apply(url) {
    document.documentElement.style.setProperty('--wallpaper', `url("${url}")`);
    document.body.classList.add('wallpaper-on');
  }

  async function loadWallpaper(forceNew) {
    let saved = null;
    if (!forceNew) {
      try { saved = JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch (e) {}
    }
    const reusable = !forceNew && saved && saved.url && saved.portrait === isPortrait && (Date.now() - (saved.ts || 0) < TTL);
    const queue = (reusable ? [saved.url] : []).concat(
      sources.map(b => b + (b.includes('?') ? '&' : '?') + '_=' + Date.now() + Math.random().toString(36).slice(2, 6))
    );

    for (const url of queue) {
      try {
        await new Promise((res, rej) => {
          const img = new Image();
          img.decoding = 'async';
          img.onload = res;
          img.onerror = rej;
          setTimeout(rej, reusable && url === saved.url ? 2500 : 8000);
          img.src = url;
        });
        apply(url);
        try { sessionStorage.setItem(KEY, JSON.stringify({ url, ts: Date.now(), portrait: isPortrait })); } catch (e) {}
        return true;
      } catch (e) { /* try next source */ }
    }
    return false;
  }

  window.refreshWallpaper = async function () {
    const ok = await loadWallpaper(true);
    if (window.showToast) window.showToast(ok ? '✨ 已切换新壁纸' : '壁纸源暂时繁忙，稍后再试', ok ? 'ok' : 'err');
  };

  loadWallpaper(false);
})();
