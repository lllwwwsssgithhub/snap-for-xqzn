(function () {
  const css = `
  .presenceCard{margin-top:16px;background:#fff;border-radius:16px;padding:16px 18px;box-shadow:0 4px 20px #0001}
  .presenceCard h4,.presence-head b{margin:0 0 10px;font-size:15px;color:#333}
  .presence-list{display:flex;flex-direction:column;gap:6px;font-size:14px}
  .pRow{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:5px 0;border-bottom:1px solid #eef0f5}
  .pRow:last-child{border-bottom:none}
  .pRow b{font-weight:600;color:#222}
  .pRow.off{color:#999}
  .pRow.off b{color:#999;font-weight:500}
  .pHere{color:#15803d;background:#dcfce7;border-radius:999px;padding:1px 7px;font-size:12px}
  .pMeta{color:#666;font-size:13px;min-width:0;overflow-wrap:anywhere}
  .pRow.off .pMeta{color:#999}
  .inlinePresence{margin:0 0 12px!important;padding:10px 12px!important;background:#f7f8fc!important;box-shadow:none!important;border:1px solid #eef0f5}
  .inlinePresence h4{margin-bottom:4px}
  .inlinePresence .presence-list{font-size:13px;gap:2px}
  .inlinePresence .pRow{padding:4px 0}
  .presence-overlay{position:fixed;inset:0;background:#0007;z-index:9999;display:flex;align-items:center;justify-content:center;padding:12px}
  .presence-overlay.hidden{display:none}
  .presence-sheet{background:#fff;color:#222;border-radius:14px;padding:14px;width:min(400px,calc(100vw - 24px));max-height:80vh;max-height:80dvh;overflow:auto;-webkit-overflow-scrolling:touch;box-shadow:0 10px 40px #0004}
  .presence-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px}
  .presence-head b{margin:0;font-size:16px}
  .presence-close{min-height:36px;padding:0 12px;border-radius:8px;border:1px solid #d9dde8;background:#f7f8fc;color:#333;font-size:14px}
  `;
  const style = document.createElement('style');
  style.textContent = css;
  document.head.appendChild(style);

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function build() {
    if (document.getElementById('presenceOverlay')) return;
    const host = document.querySelector('#lobby, #login');
    if (host && !document.getElementById('presenceList')) {
      const box = document.createElement('div');
      box.className = 'presenceCard inlinePresence';
      box.innerHTML = '<h4>人员位置</h4><div class="presence-list">加载中…</div>';
      host.insertBefore(box, host.firstChild);
    }
    const top = document.getElementById('top');
    if (top) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'presenceBtn';
      btn.textContent = '谁在哪';
      btn.onclick = () => {
        const ov = document.getElementById('presenceOverlay');
        if (ov) {
          ov.classList.remove('hidden');
          refresh();
        }
      };
      top.appendChild(btn);
    }
    const ov = document.createElement('div');
    ov.id = 'presenceOverlay';
    ov.className = 'presence-overlay hidden';
    ov.innerHTML = '<div class="presence-sheet"><div class="presence-head"><b>人员位置</b>' +
      '<button type="button" class="presence-close">关闭</button></div>' +
      '<div class="presence-list">加载中…</div></div>';
    ov.addEventListener('click', e => {
      if (e.target === ov || e.target.closest('.presence-close')) ov.classList.add('hidden');
    });
    document.body.appendChild(ov);
  }

  function render(data) {
    const users = (data && data.users) || [];
    let html = '';
    for (const u of users) {
      if (!u.online || !u.locations || !u.locations.length) {
        html += '<div class="pRow off"><b>' + esc(u.name) + '</b><span class="pMeta">离线</span></div>';
        continue;
      }
      for (const loc of u.locations) {
        const room = loc.room_name || '大厅';
        const code = loc.room_code ? ' #' + esc(loc.room_code) : '';
        html += '<div class="pRow"><b>' + esc(u.name) + '</b><span class="pHere">在此</span>' +
          '<span class="pMeta">' + esc(loc.module) + ' · ' + esc(room) + code + '</span></div>';
      }
    }
    if (!html) html = '<div class="pMeta">暂无名单</div>';
    document.querySelectorAll('#presenceList, .presence-list').forEach(el => {
      el.innerHTML = html;
    });
  }

  let busy = false;
  async function refresh() {
    if (busy) return;
    busy = true;
    try {
      const r = await fetch('/api/presence', { cache: 'no-store' });
      if (r.ok) render(await r.json());
    } catch (e) {}
    busy = false;
  }

  build();
  refresh();
  setInterval(refresh, 4000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refresh();
  });
})();
