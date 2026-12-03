(function () {
  'use strict';

  var STORAGE_KEY = 'mk_desktop_feedback';
  var MAX_RECORDS = 100;
  var activeRequests = Object.create(null);

  function newId(prefix) {
    prefix = prefix || 'feedback';
    return (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : prefix + '-' + Date.now() + '-' + Math.random().toString(16).slice(2);
  }

  function normalizeRecord(item) {
    if (!item || typeof item !== 'object') return null;
    var content = String(item.content || '').trim();
    if (!content) return null;
    return {
      id: String(item.id || newId()),
      remoteId: item.remoteId == null ? (item.remote_id == null ? null : item.remote_id) : item.remoteId,
      content: content,
      email: String(item.email || ''),
      meta: item.meta && typeof item.meta === 'object' ? item.meta : {},
      ts: String(item.ts || item.created_at || new Date().toISOString()),
      status: String(item.status || '待提交'),
      reply: String(item.reply || ''),
      replied_at: String(item.replied_at || item.repliedAt || ''),
      error: String(item.error || '')
    };
  }

  function readQueue() {
    try {
      var value = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
      if (!Array.isArray(value)) return [];
      return value.map(normalizeRecord).filter(Boolean).slice(-MAX_RECORDS);
    } catch (_) { return []; }
  }

  function writeQueue(queue) {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(queue.slice(-MAX_RECORDS))); } catch (_) {}
  }

  function statusText(message, kind, silent) {
    var node = document.getElementById('aboutFeedbackStatus') || document.getElementById('desktopFeedbackStatus');
    if (node) node.textContent = message;
    if (!silent && window.showToast) window.showToast(message, kind || 'info');
  }

  function updateCount() {
    var input = document.getElementById('aboutFeedbackMessage') || document.getElementById('desktopFeedbackMessage');
    var count = document.getElementById('aboutFeedbackCount') || document.getElementById('desktopFeedbackCount');
    if (input && count) count.textContent = String(input.value.length) + ' / 2000';
  }

  function historyHost() { return document.getElementById('desktopFeedbackHistory'); }

  function displayDate(value) {
    var date = new Date(value);
    return isNaN(date.getTime()) ? String(value || '') : date.toLocaleString();
  }

  function removeRecord(id) {
    var queue = readQueue().filter(function (item) { return item.id !== id; });
    writeQueue(queue);
    renderHistory();
    statusText('已删除本机反馈记录', 'success');
  }

  function renderHistory() {
    var host = historyHost();
    if (!host) return;
    var queue = readQueue();
    host.replaceChildren();
    if (!queue.length) {
      var empty = document.createElement('div');
      empty.className = 'about-feedback-thread-empty';
      empty.textContent = '暂无本机反馈记录。';
      host.appendChild(empty);
      return;
    }
    queue.slice().reverse().forEach(function (item) {
      var row = document.createElement('article');
      row.className = 'desktop-feedback-record';
      var head = document.createElement('div');
      head.className = 'desktop-feedback-record-head';
      var date = document.createElement('span');
      date.textContent = displayDate(item.ts);
      var state = document.createElement('strong');
      state.textContent = item.status || '待提交';
      head.append(date, state);
      var content = document.createElement('div');
      content.className = 'desktop-feedback-record-content';
      content.textContent = item.content || '';
      row.append(head, content);
      if (item.reply) {
        var reply = document.createElement('div');
        reply.className = 'about-feedback-reply';
        reply.textContent = '后台回复：' + item.reply + (item.replied_at ? '\n' + displayDate(item.replied_at) : '');
        row.appendChild(reply);
      }
      if (item.status !== '已提交' && !activeRequests[item.id]) {
        var retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'about-action-btn about-action-primary desktop-feedback-retry';
        retry.textContent = '重新提交';
        retry.addEventListener('click', function () { transmitRecord(item.id, retry); });
        row.appendChild(retry);
      }
      var del = document.createElement('button');
      del.type = 'button';
      del.className = 'about-action-btn desktop-feedback-delete';
      del.textContent = '删除';
      del.addEventListener('click', function () {
        if (window.confirm && !window.confirm('确定删除这条本机反馈记录吗？')) return;
        removeRecord(item.id);
      });
      row.appendChild(del);
      host.appendChild(row);
    });
  }

  function withTimeout(promise, ms) {
    return new Promise(function (resolve, reject) {
      var timer = setTimeout(function () { reject(new Error('timeout')); }, ms);
      promise.then(function (value) { clearTimeout(timer); resolve(value); }, function (error) { clearTimeout(timer); reject(error); });
    });
  }

  function readMeta() {
    return withTimeout(fetch('/api/feedback/meta', { cache: 'no-store' }), 800).then(function (response) {
      return response.ok ? response.json() : {};
    }).catch(function () { return {}; });
  }

  function requestSubmit(record) {
    var payload = { content: record.content, meta: record.meta || {} };
    if (record.email) payload.email = record.email;
    return withTimeout(fetch('/api/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }), 5200).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (data) {
        return { response: response, data: data };
      });
    });
  }

  function updateRecord(id, update) {
    var queue = readQueue();
    var item = queue.find(function (record) { return record.id === id; });
    if (!item) return null;
    Object.keys(update || {}).forEach(function (key) {
      if (update[key] !== undefined) item[key] = update[key];
    });
    writeQueue(queue);
    return item;
  }

  function transmitRecord(id, button) {
    if (activeRequests[id]) return;
    var record = readQueue().find(function (item) { return item.id === id; });
    if (!record) return;
    activeRequests[id] = true;
    if (button) { button.disabled = true; button.textContent = '正在提交…'; }
    updateRecord(id, { status: '提交中…', error: '' });
    renderHistory();
    readMeta().then(function (meta) {
      var current = readQueue().find(function (item) { return item.id === id; });
      if (!current) throw new Error('record_removed');
      if (meta && typeof meta === 'object') current.meta = Object.assign({}, meta, current.meta || {});
      writeQueue(readQueue().map(function (item) { return item.id === id ? current : item; }));
      return requestSubmit(current);
    }).then(function (result) {
      var response = result.response || {};
      var data = result.data || {};
      if (data.ok === true && response.ok) {
        updateRecord(id, { status: '已提交', remoteId: data.id == null ? null : data.id, ts: data.ts || undefined, error: '' });
        statusText('已提交；后台回复会在历史记录中自动同步', 'success');
      } else if (response.status === 400) {
        updateRecord(id, { status: '提交失败', error: data.error || '反馈内容不符合要求' });
        statusText(data.error || '反馈内容不符合要求', 'warning');
      } else if (response.status === 429) {
        updateRecord(id, { status: '待重试', error: '今日反馈次数已达上限' });
        statusText('今日反馈次数已达上限', 'warning');
      } else {
        updateRecord(id, { status: '待重试', error: data.error || '网络暂时不可用' });
        statusText('已保存到本机，联网后可重新提交', 'warning');
      }
      renderHistory();
    }).catch(function (error) {
      if (error && error.message === 'record_removed') return;
      updateRecord(id, { status: '待重试', error: '网络暂时不可用' });
      statusText('已保存到本机，联网后可重新提交', 'warning');
      renderHistory();
    }).finally(function () {
      delete activeRequests[id];
      renderHistory();
    });
  }

  function mergeRemoteHistory(payload) {
    var rows = payload && Array.isArray(payload.rows) ? payload.rows :
      (payload && Array.isArray(payload.feedback) ? payload.feedback : []);
    if (!rows.length) return;
    var queue = readQueue();
    rows.forEach(function (remote) {
      if (!remote || typeof remote !== 'object') return;
      var content = String(remote.content || '').trim();
      if (!content) return;
      var remoteId = remote.id == null ? null : remote.id;
      var item = (remoteId != null && queue.find(function (local) { return String(local.remoteId) === String(remoteId); })) ||
        queue.find(function (local) { return local.content === content; });
      if (!item) {
        item = normalizeRecord({ id: 'remote-' + (remoteId == null ? newId('row') : remoteId), remoteId: remoteId, content: content, ts: remote.ts, status: '已提交' });
        queue.push(item);
      }
      item.remoteId = remoteId == null ? item.remoteId : remoteId;
      item.status = '已提交';
      if (remote.ts || remote.created_at) item.ts = String(remote.ts || remote.created_at);
      var replyValue = remote.reply != null ? remote.reply :
        (remote.reply_text != null ? remote.reply_text :
          (remote.admin_reply != null ? remote.admin_reply : remote.response));
      if (replyValue != null && String(replyValue).trim()) item.reply = String(replyValue);
      var repliedAt = remote.replied_at || remote.repliedAt || remote.reply_at || remote.reply_time;
      if (repliedAt) item.replied_at = String(repliedAt);
    });
    writeQueue(queue);
  }

  function syncRemoteHistory() {
    return withTimeout(fetch('/api/feedback/mine', { cache: 'no-store' }), 2800).then(function (response) {
      return response.ok ? response.json() : null;
    }).then(function (payload) {
      if (payload && payload.ok !== false) {
        mergeRemoteHistory(payload);
        renderHistory();
      }
      return payload;
    }).catch(function () { return null; });
  }

  function sendFeedback() {
    var input = document.getElementById('aboutFeedbackMessage') || document.getElementById('desktopFeedbackMessage');
    var emailInput = document.getElementById('aboutFeedbackEmail') || document.getElementById('desktopFeedbackEmail');
    var content = String(input && input.value || '').trim();
    var email = String(emailInput && emailInput.value || '').trim();
    if (!content) { statusText('请先填写问题或建议', 'warning'); if (input) input.focus(); return; }
    if (content.length > 2000) { statusText('反馈内容不能超过2000字', 'warning'); return; }
    if (email.length > 120) { statusText('联系方式不能超过120字', 'warning'); return; }
    var record = normalizeRecord({ id: newId(), content: content, email: email, ts: new Date().toISOString(), status: '提交中…' });
    var queue = readQueue();
    queue.push(record);
    writeQueue(queue);
    if (input) input.value = '';
    updateCount();
    renderHistory();
    statusText('已记录，正在后台提交…', 'info', true);
    // Do not make the About dialog wait for metadata or the remote HTTPS hop.
    setTimeout(function () { transmitRecord(record.id); }, 0);
  }

  window.sendAboutFeedback = sendFeedback;
  window.sendDesktopFeedback = sendFeedback;
  window.loadDesktopFeedbackHistory = function () { renderHistory(); syncRemoteHistory(); };
  window.refreshDesktopFeedbackHistory = syncRemoteHistory;
  window.addEventListener('mike-cloud-auth-state', function () {
    setTimeout(syncRemoteHistory, 0);
  });
  document.addEventListener('input', function (event) {
    if (event.target && (event.target.id === 'aboutFeedbackMessage' || event.target.id === 'desktopFeedbackMessage')) updateCount();
  });
  document.addEventListener('DOMContentLoaded', function () {
    updateCount();
    renderHistory();
    setTimeout(syncRemoteHistory, 100);
    setInterval(syncRemoteHistory, 30000);
  });
  window.addEventListener('focus', function () { syncRemoteHistory(); });
  updateCount();
  renderHistory();
})();
