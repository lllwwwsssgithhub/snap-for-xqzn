/* 背景壁纸：所有游戏页共用一套选择面板，选择结果存在 localStorage（site_bg），各页面通用。
   用法：给任意按钮加 data-bg-open 即可打开选择面板；各页面自行用 body.wp / --wp-img 定义样式。 */
(function () {
  const KEY = 'site_bg';
  const BGS = [1, 2, 3, 4, 5, 6, 7].map(i => ({ id: 'bg' + i, url: '/bg/bg' + i + '.jpg', label: '壁纸 ' + i }));
  let cur = '';
  try { cur = localStorage.getItem(KEY) || localStorage.getItem('ddz_bg') || ''; } catch (_) { }
  if (!BGS.some(b => b.id === cur)) cur = '';

  const CSS = `
#bgPanel{position:fixed;right:12px;top:64px;width:min(320px,calc(100vw - 24px));max-height:72vh;overflow:auto;background:#fff;color:#222;border-radius:14px;box-shadow:0 10px 34px #0006;padding:10px;z-index:30}
#bgPanel .bgh{display:flex;align-items:center;justify-content:space-between;font-weight:700;font-size:14px;margin-bottom:8px}
#bgPanel .bgh button{min-height:0;padding:2px 8px;font-size:13px;border-radius:8px}
#bgPanel .bgGrid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
#bgPanel .item{position:relative;height:62px;min-height:0;padding:0;border:2px solid transparent;border-radius:10px;overflow:hidden;background:#eef1f7;color:#444;font-size:13px;cursor:pointer}
#bgPanel .item img{width:100%;height:100%;object-fit:cover;display:block}
#bgPanel .item .lb{position:absolute;left:0;right:0;bottom:0;font-size:11px;color:#fff;background:#0007;padding:1px 4px;text-align:left}
#bgPanel .item.on{border-color:#4f7cff;box-shadow:0 0 0 2px #4f7cff44}
#bgPanel .item.none{display:flex;align-items:center;justify-content:center}
`;

  function ensurePanel() {
    if (document.getElementById('bgPanel')) return;
    const st = document.createElement('style');
    st.textContent = CSS;
    document.head.appendChild(st);
    const p = document.createElement('div');
    p.id = 'bgPanel';
    p.className = 'hidden';
    p.innerHTML = '<div class="bgh"><span>选择背景壁纸</span>' +
      '<button type="button" class="ghost" data-bg-close>关闭</button></div>' +
      '<div class="bgGrid" id="bgGrid"></div>';
    document.body.appendChild(p);
  }

  function renderGrid() {
    const g = document.getElementById('bgGrid');
    if (!g) return;
    g.innerHTML = `<button type="button" class="item none${cur ? '' : ' on'}" data-bg="">默认</button>` +
      BGS.map(b => `<button type="button" class="item${cur === b.id ? ' on' : ''}" data-bg="${b.id}">` +
        `<img src="${b.url}" alt="${b.label}" loading="lazy"><span class="lb">${b.label}</span></button>`).join('');
  }

  function applyBg(id) {
    const b = BGS.find(x => x.id === id);
    cur = b ? b.id : '';
    document.body.classList.toggle('wp', !!b);
    if (b) document.body.style.setProperty('--wp-img', 'url("' + b.url + '")');
    else document.body.style.removeProperty('--wp-img');
    try { localStorage.setItem(KEY, cur); } catch (_) { }
    renderGrid();
  }

  function close() {
    const p = document.getElementById('bgPanel');
    if (p) p.classList.add('hidden');
  }

  function toggle() {
    ensurePanel();
    const p = document.getElementById('bgPanel');
    p.classList.toggle('hidden');
    if (!p.classList.contains('hidden')) renderGrid();
  }

  document.addEventListener('click', e => {
    if (e.target.closest('[data-bg-open]')) { e.preventDefault(); toggle(); return; }
    if (e.target.closest('[data-bg-close]')) { close(); return; }
    const it = e.target.closest('#bgGrid .item');
    if (it) { applyBg(it.dataset.bg); return; }
    const p = document.getElementById('bgPanel');
    if (p && !p.classList.contains('hidden') && !e.target.closest('#bgPanel')) close();
  });

  function init() {
    ensurePanel();
    applyBg(cur);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
