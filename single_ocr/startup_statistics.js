(() => {
  'use strict';
  let saving = false;
  async function refresh() {
    const checkbox = document.getElementById('startupStatisticsEnabled');
    const status = document.getElementById('startupStatisticsStatus');
    const api = window.pywebview && window.pywebview.api;
    if (!checkbox || !api || !api.startup_statistics_status) return;
    try {
      const value = await api.startup_statistics_status();
      checkbox.checked = value.enabled;
      checkbox.disabled = false;
      status.textContent = value.configured ? '更改后立即保存；随时可以关闭。' : '后台接收接口尚未配置，当前不会发送统计。';
    } catch (_) { status.textContent = '统计设置暂不可用，当前不会主动启用。'; }
  }
  function initialize() {
    const checkbox = document.getElementById('startupStatisticsEnabled');
    if (!checkbox) return;
    checkbox.onchange = async () => {
      if (saving) return;
      saving = true; checkbox.disabled = true;
      try {
        const value = await window.pywebview.api.set_startup_statistics_enabled(checkbox.checked);
        checkbox.checked = value.enabled;
      } catch (_) {
        document.getElementById('startupStatisticsStatus').textContent = '未能保存统计设置，请稍后重试。';
      } finally { saving = false; await refresh(); }
    };
    refresh();
    const modal = document.getElementById('configModal');
    if (modal) new MutationObserver(() => { if (!saving) refresh(); }).observe(modal, {attributes:true, attributeFilter:['style', 'class']});
  }
  window.addEventListener('pywebviewready', refresh);
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', initialize) : initialize();
})();
