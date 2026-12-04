/* Shared screenshot OCR history dialog for the settings and result windows. */
(() => {
  'use strict';
  let historyModal = null;
  const create = (tag, value, parent) => {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    if (parent) parent.appendChild(node);
    return node;
  };
  const errorText = error => error && error.message || String(error);
  const notify = (value, type) => {
    if (typeof window.showToast === 'function') window.showToast(value, type);
    const message = document.getElementById('message');
    if (message) {
      message.textContent = value;
      message.title = value;
      message.classList.toggle('warning', type === 'warning' || type === 'error');
    }
  };
  const actionButton = (parent, label, action, onError) => {
    const node = create('button', label, parent);
    node.type = 'button';
    node.onclick = async () => {
      node.disabled = true;
      try {
        await action();
      } catch (error) {
        const message = errorText(error);
        notify(message, 'error');
        if (typeof onError === 'function') onError(message);
      } finally {
        // Keep a completed action visibly completed.  The old code always
        // re-enabled the button, which made a successful "查看全文" click
        // indistinguishable from a failed/no-op click.
        node.disabled = node.dataset.completed !== 'true';
      }
    };
    return node;
  };
  window.mikeOpenQuickOcrHistory = async function (serviceApi) {
    if (!serviceApi || typeof serviceApi.quick_history !== 'function') {
      notify('历史记录仅在桌面版中可用', 'warning');
      return;
    }
    if (historyModal) historyModal.remove();
    historyModal = create('div', undefined, document.body);
    historyModal.className = 'quick-ocr-history-backdrop';
    const panel = create('section', undefined, historyModal);
    panel.className = 'quick-ocr-history-panel';
    const header = create('header', undefined, panel);
    create('h2', '截图OCR历史记录', header);
    const headerActions = create('div', undefined, header);
    headerActions.className = 'quick-ocr-header-actions';
    actionButton(headerActions, '关闭', () => {
      if (historyModal) historyModal.remove();
      historyModal = null;
    });
    const controls = create('div', undefined, panel);
    controls.className = 'quick-ocr-history-controls';
    const date = create('select', undefined, controls);
    date.setAttribute('aria-label', '按日期筛选');
    const search = create('input', undefined, controls);
    search.placeholder = '搜索文字或OCR引擎';
    search.setAttribute('aria-label', '搜索历史记录');
    const format = create('select', undefined, controls);
    [['txt', 'TXT'], ['md', 'MD'], ['docx', 'DOCX']].forEach(([value, label]) => {
      const option = create('option', label, format);
      option.value = value;
    });
    actionButton(controls, '导出全部', async () => {
      const path = await serviceApi.quick_history_export(null, format.value);
      if (path) notify('历史记录已导出', 'success');
    });
    const locationRow = create('div', undefined, panel);
    locationRow.className = 'quick-ocr-history-location';
    create('strong', '保存位置', locationRow);
    const location = create('code', '正在读取…', locationRow);
    location.title = '截图OCR历史记录导出的默认目录';
    actionButton(locationRow, '选择文件夹', async () => {
      if (typeof serviceApi.quick_history_choose_dir !== 'function') throw new Error('当前版本不支持设置保存位置');
      const chosen = await serviceApi.quick_history_choose_dir();
      if (chosen) { location.textContent = chosen; notify('历史记录保存位置已更新', 'success'); }
    });
    const list = create('div', undefined, panel);
    list.className = 'quick-ocr-history-list';
    let records = [];
    const dateText = value => value ? new Date(value).toLocaleDateString('zh-CN') : '';
    const render = () => {
      const selected = date.value;
      const keyword = search.value.trim().toLowerCase();
      list.replaceChildren();
      const filtered = records.filter(item => (!selected || item.createdAt.slice(0, 10) === selected) &&
        (!keyword || (item.textPreview + ' ' + item.engineName).toLowerCase().includes(keyword)));
      if (!filtered.length) {
        create('p', '暂无符合条件的截图OCR记录。', list).className = 'quick-ocr-history-empty';
        return;
      }
      filtered.forEach(item => {
        const card = create('article', undefined, list);
        card.className = 'quick-ocr-history-card';
        const main = create('div', undefined, card);
        main.className = 'quick-ocr-history-main';
        const meta = create('div', undefined, main);
        meta.className = 'quick-ocr-history-meta';
        create('strong', dateText(item.createdAt) + ' ' + item.createdAt.slice(11, 19), meta);
        create('span', (item.engineName || '未记录引擎') + ' · ' + item.elapsed + '秒 · ' + item.length + '字', meta);
        const preview = create('p', item.textPreview || '', main);
        preview.className = 'quick-ocr-history-preview';
        const status = create('span', '', main);
        status.className = 'quick-ocr-history-card-status';
        const actions = create('div', undefined, card);
        actions.className = 'quick-ocr-history-card-actions';
        const detail = actionButton(actions, '查看全文', async () => {
          if (typeof serviceApi.quick_history_item !== 'function') {
            throw new Error('当前版本不支持查看历史记录全文，请重启软件后重试');
          }
          // pywebview normally returns an object, while older packaged
          // bridges may return a JSON string.  Accept both forms so the
          // result popup and the main window behave identically.
          let value = await serviceApi.quick_history_item(item.id);
          if (typeof value === 'string') {
            try { value = JSON.parse(value); }
            catch (_) { throw new Error('历史记录全文返回格式无效'); }
          }
          const content = value && typeof value.text === 'string' ? value.text : '';
          if (!content) throw new Error('该历史记录没有可显示的全文');
          preview.textContent = content;
          preview.classList.add('expanded');
          detail.textContent = '已展开';
          detail.dataset.completed = 'true';
          status.textContent = '已显示全文';
          status.classList.remove('error');
        }, error => {
          status.textContent = '查看失败：' + error;
          status.classList.add('error');
        });
        actionButton(actions, '导出文本', async () => {
          const path = await serviceApi.quick_history_export(item.id, format.value);
          if (path) notify('记录已导出', 'success');
        });
      });
    };
    const refresh = async () => {
      try {
        records = await serviceApi.quick_history(search.value.trim(), date.value);
        render();
      } catch (error) {
        list.replaceChildren();
        create('p', '历史记录加载失败：' + errorText(error), list).className = 'quick-ocr-history-empty';
      }
    };
    try {
      if (typeof serviceApi.quick_history_dir === 'function') location.textContent = await serviceApi.quick_history_dir();
      records = await serviceApi.quick_history('', '');
      const dates = [...new Set(records.map(item => item.createdAt.slice(0, 10)))];
      create('option', '全部日期', date).value = '';
      dates.forEach(value => {
        const option = create('option', value, date);
        option.value = value;
      });
      date.onchange = refresh;
      let searchTimer;
      search.oninput = () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(refresh, 180);
      };
      render();
    } catch (error) {
      create('p', '历史记录加载失败：' + errorText(error), list).className = 'quick-ocr-history-empty';
    }
    historyModal.onclick = event => {
      if (event.target === historyModal) {
        historyModal.remove();
        historyModal = null;
      }
    };
  };
})();
