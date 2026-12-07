/* V7.8: desktop-only quick OCR. Engine secrets stay in the reader config. */
(() => {
  'use strict';
  let settings, modal, models = [], busy = false, controller = null, activeJob = null;
  const api = () => window.pywebview && window.pywebview.api;
  const errorText = error => error && error.message || String(error);
  window.mikeQuickShowAiAssistant = () => {
    const chat = document.getElementById('aiChatWindow'), input = document.getElementById('chatInput');
    if (!chat || !input) return {ok:false, error:'AI助手尚未就绪'};
    if (getComputedStyle(chat).display === 'none') toggleAiChat();
    chat.classList.remove('minimized');
    input.focus();
    return {ok:getComputedStyle(chat).display !== 'none'};
  };
  // Open the existing assistant and prepare a draft only. No AI request here.
  window.mikeQuickOpenAiAssistant = selectedText => {
    if (typeof selectedText !== 'string' || !selectedText.trim()) return {ok:false, error:'请先选择文字'};
    if (typeof requireLoginForProtectedAction === 'function' && !requireLoginForProtectedAction()) return {ok:false, error:'请先在主程序登录'};
    const chat = document.getElementById('aiChatWindow'), input = document.getElementById('chatInput');
    if (!chat || !input || typeof toggleAiChat !== 'function') return {ok:false, error:'AI助手尚未就绪，请稍后重试'};
    if (getComputedStyle(chat).display === 'none') toggleAiChat();
    if (getComputedStyle(chat).display === 'none') return {ok:false, error:'未能打开AI助手'};
    chat.classList.remove('minimized');
    input.value = '\n\n“' + selectedText + '”';
    input.dispatchEvent(new Event('input', {bubbles:true}));
    input.focus();
    input.setSelectionRange(0, 0);
    input.scrollTop = 0;
    return {ok:true};
  };
  // Dispatch only: prompts, engine selection, streaming, punctuation and
  // collation remain in the reader's existing ocrApplyTool/ocrAiCheck functions.
  window.mikeQuickRunOriginalTool = async (kind, source) => {
    const editor = document.getElementById('ocrResultEditor');
    if (!editor || !['punct','poetry','check'].includes(kind)) return {ok:false,error:'AI功能尚未就绪'};
    // The isolated quick-tool page does not open the OCR panel, so the
    // selectors that normally get populated during panel initialization are
    // empty.  Rebuild them from the shared local configuration before
    // dispatching the existing OCR/AI implementation.
    try { if (typeof updateChatModelSelector === 'function') updateChatModelSelector(); } catch (_) {}
    try { if (typeof updateOcrApiList === 'function') updateOcrApiList(); } catch (_) {}
    editor.textContent = source;
    const range = document.createRange(); range.selectNodeContents(editor);
    const selected = getSelection(); selected.removeAllRanges(); selected.addRange(range);
    const previous = window.showOcrStatus, previousAlert = window.alert; let failure = '';
    window.showOcrStatus = (...args) => {if(args[1] === 'error')failure=String(args[0]);return previous(...args);};
    window.alert = value => {failure=String(value);};
    try {
      if (kind === 'check') await ocrAiCheck(); else await ocrApplyTool(kind);
      return failure ? {ok:false,error:failure} : {ok:true,html:editor.innerHTML};
    } catch(error) {return {ok:false,error:errorText(error)};}
    finally {window.showOcrStatus=previous;window.alert=previousAlert;}
  };
  const modelKey = m => JSON.stringify([m.provider, m.version, m.profile || '', m.pCfg && m.pCfg.provider || '']);
  const el = (tag, text, parent) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  };
  function refreshModels() {
    updateOcrApiList();
    models = (window.mikeQuickOcrModels || []).filter(m => !m.disabled);
  }
  function engineSelect(parent, value) {
    const select = el('select', undefined, parent);
    const placeholder = el('option', '请选择OCR引擎', select);
    placeholder.value = '';
    models.forEach(model => {
      const option = el('option', model.displayName, select);
      option.value = modelKey(model);
    });
    if (value && !models.some(m => modelKey(m) === value)) {
      const missing = el('option', '原引擎当前不可用，请重新选择', select);
      missing.value = value;
      missing.disabled = true;
    }
    select.value = value || '';
    return select;
  }
  function button(parent, text, action) {
    const node = el('button', text, parent);
    node.type = 'button';
    node.onclick = async () => {
      node.disabled = true;
      try { await action(); } catch (error) { alert(errorText(error)); }
      finally { node.disabled = node.dataset.locked === 'true'; }
    };
    return node;
  }
  async function openHistoryModal() {
    if (modal) { modal.remove(); modal = null; }
    if (typeof window.mikeOpenQuickOcrHistory !== 'function') {
      showToast('历史记录界面尚未加载', 'warning');
      return;
    }
    return window.mikeOpenQuickOcrHistory(api());
  }
  async function openSettings(kind) {
    if (!api() || !api().quick_settings) { showToast('请在V7.9桌面免安装版中使用此功能', 'warning'); return; }
    try {
      refreshModels();
      settings = await api().quick_settings();
      if (modal) modal.remove();
      modal = el('div', undefined, document.body);
      modal.className = 'quick-ocr-backdrop';
      const panel = el('section', undefined, modal);
      panel.className = 'quick-ocr-settings';
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-modal', 'true');
      const header = el('header', undefined, panel);
      el('h2', kind === 'menus' ? '右键OCR设置' : '截图OCR设置', header);
      const headerActions = el('div', undefined, header); headerActions.className = 'quick-ocr-header-actions';
      if (kind === 'screenshot') button(headerActions, '历史记录', openHistoryModal);
      button(headerActions, '关闭', () => modal.remove());
      if (kind === 'menus') renderMenus(panel); else renderScreenshot(panel);
    } catch (error) { alert(errorText(error)); }
  }
  function validateEngine(value) {
    if (!models.some(m => modelKey(m) === value)) throw new Error('请选择当前可用的OCR引擎');
  }
  function defaultMenuName(engine) {
    const model = models.find(item => modelKey(item) === engine);
    const engineName = String(model && model.displayName || '').replace(/^米壳OCR[·\s]*/, '').trim();
    return ('米壳OCR' + engineName).slice(0, 50);
  }
  function readMenu(fieldset, index) {
    const menu = Object.assign({}, settings.menus[index]);
    const suffix = fieldset.querySelector('[name=nameSuffix]').value.trim();
    menu.name = '米壳OCR' + suffix;
    menu.engine = fieldset.querySelector('select').value;
    menu.formats = Array.from(fieldset.querySelectorAll('[name=format]:checked')).map(n => n.value);
    menu.subfolder = fieldset.querySelector('[name=subfolder]').checked;
    return menu;
  }
  function menuSuffix(name) {
    return String(name || '').replace(/^米壳OCR[·\s]*/, '');
  }
  function lockMenu(fieldset, installed) {
    fieldset.querySelector('.quick-ocr-installed').textContent = installed ? '已添加' : '未添加';
    fieldset.querySelectorAll('input, select, .quick-ocr-add').forEach(node => {
      node.disabled = installed;
      node.dataset.locked = String(installed);
    });
    const addBtn = fieldset.querySelector('.quick-ocr-add');
    if (addBtn) addBtn.title = installed ? '已添加成功，不可修改，只可卸载' : '';
    fieldset.querySelector('.quick-ocr-menu-lock-tip').hidden = !installed;
  }
  async function saveMenu(fieldset, index, install) {
    const menu = readMenu(fieldset, index);
    if (install) validateEngine(menu.engine);
    menu.installed = install;
    if (install && menu.formats.includes('pdf-s') && !confirm('右键OCR的PDF·S使用近似坐标文字层，适合搜索，文字位置可能与原图不完全对应。是否保存此菜单？')) return;
    const proposed = JSON.parse(JSON.stringify(settings));
    proposed.menus[index] = menu;
    settings = await api().quick_save(proposed);
    lockMenu(fieldset, install);
    showToast(install ? '已添加至右键菜单' : '该右键菜单已卸载', 'success');
  }
  function renderMenus(panel) {
    el('p', '为PDF、JPG、PNG、TIFF等文件设置右键OCR菜单，可设置3个不同配置的菜单。', panel);
    const slots = el('div', undefined, panel), fieldsets = []; slots.className = 'quick-ocr-slots';
    let visibleCount = Math.max(1, ...settings.menus.map((menu, index) => menu.installed ? index + 1 : 0));
    settings.menus.forEach((menu, index) => {
      const fieldset = el('fieldset', undefined, slots);
      fieldset.id = 'quickOcrMenuSlot' + (index + 1);
      fieldset.hidden = index >= visibleCount;
      fieldsets.push(fieldset);
      const legend = el('legend', undefined, fieldset);
      el('span', '菜单 ' + (index + 1) + ' · ', legend);
      el('span', menu.installed ? '已添加' : '未添加', legend).className = 'quick-ocr-installed';
      const topRow = el('div', undefined, fieldset); topRow.className = 'quick-ocr-menu-top-row';
      const label = el('label', '菜单名称 ', topRow);
      const nameGroup = el('span', undefined, label); nameGroup.className = 'quick-ocr-menu-name';
      el('span', '米壳OCR', nameGroup).className = 'quick-ocr-name-prefix';
      const name = el('input', undefined, nameGroup); name.name = 'nameSuffix'; name.maxLength = 45; name.value = menuSuffix(menu.name);
      name.setAttribute('aria-label', '右键菜单名称后缀'); name.placeholder = '引擎名称或自定义后缀';
      const engine = el('label', 'OCR引擎 ', topRow);
      const selector = engineSelect(engine, menu.engine);
      let automaticName = !menu.installed && (/^\d*$/.test(name.value.trim()) || name.value === menuSuffix(defaultMenuName(menu.engine)));
      if (automaticName) name.value = menuSuffix(defaultMenuName(selector.value));
      name.oninput = () => { automaticName = !name.value.trim() || name.value === menuSuffix(defaultMenuName(selector.value)); };
      selector.onchange = () => {
        if (automaticName) name.value = menuSuffix(defaultMenuName(selector.value));
      };
      const formats = el('div', '导出格式 ', fieldset); formats.className = 'quick-ocr-formats';
      ['md', 'txt', 'docx', 'pdf-s'].forEach(fmt => {
        const label = el('label', undefined, formats);
        const checkbox = el('input', undefined, label); checkbox.type = 'checkbox'; checkbox.name = 'format';
        checkbox.value = fmt; checkbox.checked = menu.formats.includes(fmt);
        el('span', fmt === 'pdf-s' ? 'PDF·S（近似文字层）' : fmt.toUpperCase(), label);
      });
      const location = el('label', undefined, fieldset);
      const subfolder = el('input', undefined, location); subfolder.type = 'checkbox'; subfolder.name = 'subfolder'; subfolder.checked = menu.subfolder;
      el('span', '在原文件目录中新建“原文件名_OCR”文件夹（不勾选则直接同级保存）', location);
      const actions = el('div', undefined, fieldset); actions.className = 'quick-ocr-actions quick-ocr-menu-btn-row';
      button(actions, '添加至右键菜单', () => saveMenu(fieldset, index, true)).className = 'quick-ocr-add';
      button(actions, '卸载该右键菜单', async () => {
        const proposed = JSON.parse(JSON.stringify(settings));
        proposed.menus[index].installed = false;
        settings = await api().quick_save(proposed);
        lockMenu(fieldset, false);
        showToast('该右键菜单已卸载', 'success');
      });
      el('p', '此菜单已添加，设置已锁定。请先卸载该右键菜单，再修改并重新添加。', fieldset).className = 'quick-ocr-menu-lock-tip';
      lockMenu(fieldset, menu.installed);
    });
    const menuActions = el('div', undefined, panel); menuActions.className = 'quick-ocr-menu-actions';
    const more = button(menuActions, '添加更多右键OCR引擎', () => {
      if (visibleCount >= fieldsets.length) return;
      fieldsets[visibleCount++].hidden = false;
      more.hidden = visibleCount >= fieldsets.length;
    });
    more.hidden = visibleCount >= fieldsets.length;
    more.setAttribute('aria-controls', fieldsets.map(fieldset => fieldset.id).join(' '));
    button(menuActions, '卸载全部右键OCR菜单', async () => {
      if (!confirm('确定卸载本软件添加过的全部右键OCR菜单？包括改过名称的历史菜单。截图OCR设置将保留。')) return;
      const result = await api().quick_uninstall_all_menus();
      settings = result.settings;
      fieldsets.forEach(fieldset => lockMenu(fieldset, false));
      showToast('已卸载本软件添加的全部右键OCR菜单', 'success');
    }).className = 'quick-ocr-uninstall-all';
    el('p', '结果统一加 _OCR 后缀，同名文件自动加序号。右键菜单仅添加至当前Windows用户；移动或改名EXE后，请重新添加。Windows 11可在“显示更多选项”中查找菜单。', panel);
  }
  function renderScreenshot(panel) {
    const enabledLabel = el('label', undefined, panel); enabledLabel.className = 'quick-ocr-screenshot-enable';
    const enabled = el('input', undefined, enabledLabel); enabled.type = 'checkbox'; enabled.checked = settings.screenshot.enabled;
    enabled.setAttribute('aria-label', '启用全局截图');
    el('span', '启用全局截图', enabledLabel);
    el('span', '（关闭主窗口后缩到托盘，彻底退出请使用托盘菜单）', enabledLabel).className = 'quick-ocr-screenshot-hint';
    el('p', '建议选用百度OCR（高精度）或Deepseek，速度较快。', panel).className = 'quick-ocr-engine-tip';
    const engineRow = el('div', undefined, panel); engineRow.className = 'quick-ocr-form-row';
    const engine = el('label', 'OCR引擎 ', engineRow);
    const selector = engineSelect(engine, settings.screenshot.engine);
    const label = el('label', '全局快捷键 ', engineRow);
    const hotkey = el('input', undefined, label); hotkey.value = settings.screenshot.hotkey;
    label.title = hotkey.title = '推荐ALT+Z、ALT+A、ALT+Q、ALT+X、Shift+Z';
    const soundRow = el('div', undefined, panel); soundRow.className = 'quick-ocr-sound-row';
    const soundLabel = el('label', undefined, soundRow), soundEnabled = el('input', undefined, soundLabel);
    soundEnabled.type = 'checkbox'; soundEnabled.checked = !!settings.screenshot.sound_enabled;
    soundEnabled.setAttribute('aria-label', '识别完成提示音'); el('span', '识别完成提示音', soundLabel);
    const effectLabel = el('label', '音效 ', soundRow), effect = el('select', undefined, effectLabel);
    effect.setAttribute('aria-label', '音效');
    [['ding','清脆提示'],['chime','柔和提示'],['shutter','快门声']].forEach(([value,title]) => {const option=el('option',title,effect);option.value=value;});
    effect.value = settings.screenshot.sound_effect || 'ding';
    const volumeLabel = el('label', '音量 ', soundRow), volume = el('input', undefined, volumeLabel);
    volume.type='range';volume.min='0';volume.max='100';volume.step='1';volume.value=settings.screenshot.sound_volume ?? 50;
    volume.setAttribute('aria-label','音量');const volumeText=el('span',volume.value+'%',volumeLabel);
    volume.oninput=()=>volumeText.textContent=volume.value+'%';
    const previewSound=button(soundRow,'试听',()=>api().quick_preview_sound(effect.value,Number(volume.value)));
    const hotkeyFeedback = el('p', undefined, panel); hotkeyFeedback.className = 'quick-ocr-hotkey-feedback'; hotkeyFeedback.hidden = true; hotkeyFeedback.setAttribute('role', 'status');
    hotkey.onkeydown = event => {
      if (event.key === 'Tab') return;
      event.preventDefault();
      if (['Control', 'Alt', 'Shift', 'Meta'].includes(event.key)) return;
      if (!(event.altKey || event.ctrlKey || event.shiftKey) || !/^([A-Z0-9]|F([1-9]|1[0-2]))$/i.test(event.key)) {
        hotkeyFeedback.textContent = '快捷键至少包含Alt、Shift、Ctrl中的一种，并搭配字母、数字或F1至F12';
        hotkeyFeedback.hidden = false;
        return;
      }
      hotkeyFeedback.hidden = true;
      hotkey.value = [event.ctrlKey && 'Ctrl', event.altKey && 'Alt', event.shiftKey && 'Shift', event.metaKey && 'Win', event.key.toUpperCase()].filter(Boolean).join('+');
    };
    el('p', '按快捷键后拖动鼠标框选，Esc取消。识别完成自动复制文字并弹出结果窗口。', panel);
    const actions = el('div', undefined, panel); actions.className = 'quick-ocr-actions quick-ocr-screenshot-actions';
    button(actions, '保存设置', async () => {
      if (enabled.checked) validateEngine(selector.value);
      const proposed = JSON.parse(JSON.stringify(settings));
      proposed.screenshot = enabled.checked
        ? Object.assign({}, settings.screenshot, {enabled: true, hotkey: hotkey.value, engine: selector.value, sound_enabled:soundEnabled.checked, sound_effect:effect.value, sound_volume:Number(volume.value)})
        : Object.assign({}, settings.screenshot, {enabled: false});
      settings = await api().quick_save(proposed);
      showToast('截图OCR设置已保存', 'success');
      modal.remove();
    });
    button(actions, '打开截图OCR弹窗', async () => {
      if (modal) { modal.remove(); modal = null; }
      try { await api().quick_open_result_window(); }
      catch (error) { showToast('打开截图OCR弹窗失败：' + errorText(error), 'error'); }
    });
    const capture = button(actions, '立即截图', async () => {
      if (!settings.screenshot.engine) throw new Error('请先保存OCR引擎设置');
      modal.remove();
      await new Promise(resolve => setTimeout(resolve, 100));
      await api().quick_capture();
    });
    function updateEnabled() {
      selector.disabled = hotkey.disabled = capture.disabled = !enabled.checked;
      capture.dataset.locked = String(!enabled.checked);
      soundEnabled.disabled = !enabled.checked;
      effect.disabled = volume.disabled = previewSound.disabled = !enabled.checked || !soundEnabled.checked;
      previewSound.dataset.locked = String(previewSound.disabled);
    }
    soundEnabled.onchange = updateEnabled;
    enabled.onchange = updateEnabled;
    updateEnabled();
  }
  async function run(job) {
    refreshModels();
    const selected = models.find(m => modelKey(m) === job.engine);
    if (!selected) throw new Error('右键/截图OCR的引擎已不可用，请在设置中重新选择');
    if (typeof requireLoginForProtectedAction === 'function' && !requireLoginForProtectedAction()) throw new Error('请先在主程序完成登录，再重试快捷OCR');
    if (job.kind === 'screenshot' && api().quick_prepare_result) await api().quick_prepare_result(job.id, selected.displayName || selected.version || selected.provider);
    const config = Object.assign({}, selected.pCfg, {provider: selected.provider, version: selected.version, profile: selected.profile});
    if (selected.provider === 'ai_multimodal') config.realProvider = selected.pCfg.provider;
    const paths = [];
    for (let index = 0; index < job.pages; index++) {
      if (controller.signal.aborted) throw new Error('任务已取消');
      showToast('快捷OCR：' + job.name + ' 第' + (index + 1) + '/' + job.pages + '页');
      const image = await api().quick_page(job.id, index);
      let response = await callAI('识别图中全部文字，按阅读顺序输出原文并保留换行。竖排按从右向左逐列识别。不要解释或改写。', '你是专业OCR文字识别助手。', false, controller, {imageData: image, ocrConfig: config, isOcrTask: true});
      response = applyQuickOcrMainInterlinearPostprocess(response, config, selected.displayName || selected.version || selected.provider);
      if (controller.signal.aborted) throw new Error('任务已取消');
      const text = typeof response === 'string' ? response : response && (response.text || response.content);
      if (typeof text !== 'string') throw new Error('引擎未返回有效文字');
      await api().quick_page_done(job.id, index, text);
    }
    paths.push(...await api().quick_finish(job.id, selected.displayName || selected.version || selected.provider));
    if (paths.length) { showToast('右键OCR完成，已保存' + paths.length + '个文件', 'success'); alert('右键OCR已完成：\n' + paths.join('\n')); }
  }
  function applyQuickOcrMainInterlinearPostprocess(response, config, engineLabel) {
    if (!response || typeof response !== 'object' || !Array.isArray(response.results)) return response;
    // 与主界面共用同一套引擎白名单：非 PP-OCRv6 / 百度高精度含位置版 / 看典v2 一律不跑夹注后处理。
    if (typeof window.isInterlinearPostprocessModelSupported === 'function'
      && !window.isInterlinearPostprocessModelSupported(config)) return response;
    const provider = String(config && config.provider || '').toLowerCase();
    const version = String(config && (config.version || config.model) || '');
    if (provider === 'baidu' && /高精度含位置版|accurate.*location|baidu_location/i.test(version + ' ' + engineLabel)
      && !response.baiduInterlinearGeometryCorrected
      && typeof window.correctInterlinearBaiduGeometryOcrResult === 'function') {
      // Keep the same preliminary right-to-left column ordering as the main
      // OCR route before applying the geometry-based interlinear algorithm.
      const ordered = typeof window.orderBaiduVerticalLineResults === 'function'
        ? window.orderBaiduVerticalLineResults(response) : response;
      return window.correctInterlinearBaiduGeometryOcrResult(ordered, engineLabel || '百度 OCR');
    }
    if (provider === 'paddle' && /^PP-OCRv6(?:\s*\(本地\))?$/i.test(version)
      && !response.interlinearGeometryCorrected
      && typeof window.correctInterlinearPpOcrV6GeometryOcrResult === 'function') {
      return window.correctInterlinearPpOcrV6GeometryOcrResult(response, engineLabel || version);
    }
    return response;
  }
  async function poll() {
    if (busy || !api() || !api().quick_next || window.__mikeOcrStartInFlight) return;
    busy = true;
    try {
      const job = await api().quick_next();
      if (!job) return;
      busy = true; activeJob = job; window.__mikeQuickOcrBusy = true;
      controller = new AbortController();
      document.getElementById('quickOcrCancel').hidden = false;
      await run(job);
    } catch (error) {
      if (activeJob && activeJob.kind === 'screenshot' && api().quick_fail_result) await api().quick_fail_result(activeJob.id, errorText(error)).catch(() => {});
      if (activeJob) await api().quick_cancel(activeJob.id).catch(() => {});
      showToast('快捷OCR失败：' + errorText(error), 'error');
      alert('快捷OCR未完成：' + errorText(error));
    } finally {
      busy = false; activeJob = null; controller = null; window.__mikeQuickOcrBusy = false;
      const cancel = document.getElementById('quickOcrCancel'); if (cancel) cancel.hidden = true;
    }
  }
  function init() {
    const mode = new URLSearchParams(location.search);
    if (mode.get('quick_ai_tool') === '1') return;
    if (mode.get('quick_assistant') === '1') {
      const setup = async () => {
        try {
          const data = await api().assistant_data();
          const localCallAI = window.callAI;
          window.callAI = (prompt, system, isChat, controller, options = {}) => {
            if (!isChat) return localCallAI(prompt, system, isChat, controller, options);
            return api().assistant_call_ai(prompt, system, Object.assign({}, options, {
              provider:document.getElementById('chatModelSelector').value,
              model:document.getElementById('chatModelName').value
            }));
          };
          document.title = '米壳AI助手';
          if (['theme-dark','theme-scholar','theme-print','theme-qingjian'].includes(data.theme)) document.body.classList.add(data.theme);
          updateChatModelSelector(); syncChatHeaderAvatar(); loadChatHistory();
          const header = document.querySelector('#aiChatWindow .chat-header'); if(header)header.onmousedown=null;
          if (typeof data.draft === 'string') window.mikeQuickOpenAiAssistant(data.draft);
          else window.mikeQuickShowAiAssistant();
          await api().assistant_ready();
        } catch(error) {alert(errorText(error));}
      };
      const start = () => {if(document.readyState === 'complete')setup();else window.addEventListener('load',setup,{once:true});};
      if (api()) start(); else window.addEventListener('pywebviewready',start,{once:true});
      return;
    }
    const anchor = document.getElementById('ocrModeSelector');
    if (!anchor || document.getElementById('quickOcrButtons')) return;
    const group = el('div'); group.id = 'quickOcrButtons';
    anchor.parentElement.insertBefore(group, anchor);
    const menuButton = button(group, '右键OCR', () => openSettings('menus'));
    const captureButton = button(group, '截图OCR', () => openSettings('screenshot'));
    const pointerIcon = el('i'); pointerIcon.className = 'fas fa-mouse-pointer'; pointerIcon.setAttribute('aria-hidden', 'true'); menuButton.prepend(pointerIcon);
    const cropIcon = el('span'); cropIcon.setAttribute('aria-hidden', 'true');
    cropIcon.innerHTML = '<svg viewBox="0 0 448 512" style="width:1em;height:1em;fill:currentColor;display:inline-block;vertical-align:-0.125em"><path d="M64 96h176v40H104v160H64V96zM384 216v200H208v-40h136V216h40z"/></svg>';
    captureButton.prepend(cropIcon);
    const cancel = button(group, '取消快捷OCR', async () => { if (controller) controller.abort(); });
    cancel.id = 'quickOcrCancel'; cancel.hidden = true;
    setInterval(poll, 200);
  }
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', init) : init();
})();
