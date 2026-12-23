/* 二次元壁纸加载器：横竖屏自适应，多源自动降级，加载成功淡入
 * 同一个标签页内复用同一张图：跳页时背景不再重新抽卡，配合视图过渡看起来是连续的 */
(function () {
  const KEY = 'panel-wallpaper';
  const TTL = 30 * 60 * 1000;              // 同一张图最多用 30 分钟，之后重新抽
  const isPortrait = matchMedia('(orientation: portrait)').matches;
  const sources = isPortrait
    ? ['https://www.loliapi.com/acg/pe/', 'https://www.dmoe.cc/random.php', 'https://api.paugram.com/wallpaper/', 'https://t.alcy.cc/ycy']
    : ['https://www.loliapi.com/acg/pc/', 'https://www.dmoe.cc/random.php', 'https://api.paugram.com/wallpaper/', 'https://t.alcy.cc/ycy'];

  function apply(url) {
    document.documentElement.style.setProperty('--wallpaper', `url("${url}")`);
    document.body.classList.add('wallpaper-on');
  }

  let saved = null;
  try { saved = JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch (e) {}
  const reusable = saved && saved.url && saved.portrait === isPortrait && (Date.now() - (saved.ts || 0) < TTL);

  // 复用的图大概率已在浏览器缓存里，onload 基本是同一帧触发，等于“瞬间出现”
  const queue = (reusable ? [saved.url] : []).concat(sources.map(b => b + (b.includes('?') ? '&' : '?') + '_=' + Date.now()));

  (async () => {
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
        return;
      } catch (e) { /* 换下一个源 */ }
    }
    // 全部失败：保持蒙版渐变底色，页面依旧可读
  })();
})();
