(() => {
  const $ = id => document.getElementById(id), editor = $('editor');
  let original = '', beforeMerge = null, history = [], selection = '', selectionRange = null, dialog = false, focused = false;
  let verticalLayout = false, convertToTraditional = true;
  let draftTimer = 0;
  const text = () => editor.innerText.replace(/\r/g, '');
  const count = () => $('count').textContent = text().replace(/\s/g, '').length + '字';
  const save = () => { history.push(text()); if (history.length > 40) history.shift(); };
  const escapeHtml = value => String(value || '').replace(/[&<>"']/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[character]));
  const compactInterlinearEngine = engineName => {
    const value = String(engineName || '');
    return (/百度.*高精度.*(?:含位置|位置)/i.test(value)
      || /PP[-\s]?OCRv6/i.test(value));
  };
  const renderCompactInterlinearNotes = (value, engineName) => {
    if (!compactInterlinearEngine(engineName)) return '';
    const source = String(value || '');
    // A geometry-corrected note can contain an explicit line break when its
    // two small-text columns are reconstructed.  Match through that break so
    // the whole bracketed note receives one compact style.
    const pattern = /〔[^〕]{1,500}〕|［[^］]{1,500}］|【[^】]{1,500}】|\[[^\]]{1,500}\]/g;
    let html = '', cursor = 0, matched = false, match;
    const plain = text => escapeHtml(text).replace(/\r\n?/g, '\n').replace(/\n/g, '<br>');
    while ((match = pattern.exec(source)) !== null) {
      matched = true;
      html += plain(source.slice(cursor, match.index));
      html += '<span class="quick-ocr-interlinear-note" title="夹注">' + plain(match[0]) + '</span>';
      cursor = match.index + match[0].length;
    }
    return matched ? html + plain(source.slice(cursor)) : '';
  };
  const set = (value, engineName = '') => {
    const marked = renderCompactInterlinearNotes(value, engineName);
    if (marked) editor.innerHTML = marked;
    else editor.textContent = value;
    count();
  };
  const message = (value, warning = false) => { $('message').textContent = value; $('message').title = value; $('message').classList.toggle('warning', warning); };
  async function action(callback) { try { return await callback(); } catch(error) { message(error.message || String(error), true); } }
  function init() {
    const api = window.pywebview.api;
    let resultReading = false, resultReadingRunId = '', resultReadingPoll = 0, browserUtterance = null;
    const titlebar = $('resultTitlebar');
    let windowDrag = null, moveFrame = 0, pendingWindowPosition = null;
    titlebar.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target.closest('button')) return;
      windowDrag = {pointerId:event.pointerId, screenX:event.screenX, screenY:event.screenY, x:window.screenX, y:window.screenY};
      titlebar.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    titlebar.addEventListener('pointermove', event => {
      if (!windowDrag || event.pointerId !== windowDrag.pointerId) return;
      pendingWindowPosition = {x:Math.round(windowDrag.x + event.screenX - windowDrag.screenX), y:Math.round(windowDrag.y + event.screenY - windowDrag.screenY)};
      if (!moveFrame) moveFrame = requestAnimationFrame(() => {
        moveFrame = 0;
        if (pendingWindowPosition) Promise.resolve(api.result_move(pendingWindowPosition.x, pendingWindowPosition.y)).catch(() => {});
      });
      event.preventDefault();
    });
    const finishWindowDrag = event => {
      if (!windowDrag || (event && event.pointerId !== windowDrag.pointerId)) return;
      if (moveFrame) { cancelAnimationFrame(moveFrame); moveFrame = 0; }
      if (pendingWindowPosition) Promise.resolve(api.result_move(pendingWindowPosition.x, pendingWindowPosition.y)).catch(() => {});
      windowDrag = null; pendingWindowPosition = null;
    };
    titlebar.addEventListener('pointerup', finishWindowDrag);
    titlebar.addEventListener('pointercancel', finishWindowDrag);
    titlebar.addEventListener('lostpointercapture', finishWindowDrag);
    function updateMaximizeButton(maximized) {
      const button = $('maximize'), icon = button.firstElementChild;
      icon.className = maximized ? 'fas fa-window-restore' : 'far fa-square';
      button.title = maximized ? '还原窗口' : '最大化';
      button.setAttribute('aria-label', button.title);
    }
    $('maximize').onclick = () => action(async () => updateMaximizeButton(await api.result_toggle_maximize()));
    titlebar.addEventListener('dblclick', event => {
      if (event.target.closest('button')) return;
      action(async () => updateMaximizeButton(await api.result_toggle_maximize()));
    });
    function saveDraftSoon(value = text()) {
      if (draftTimer) clearTimeout(draftTimer);
      draftTimer = setTimeout(() => {
        draftTimer = 0;
        if (api.result_draft) Promise.resolve(api.result_draft(value)).catch(() => {});
      }, 100);
    }
    const resizeGrip = $('windowResizeGrip');
    if (resizeGrip) {
      let resizeDrag = null, resizeFrame = 0, pendingSize = null;
      const applyWindowSize = (size, commit) => Promise.resolve(api.result_resize(size.width, size.height, !!commit))
        .catch(error => message(error.message || '调整窗口大小失败', true));
      resizeGrip.addEventListener('pointerdown', event => {
        if (event.button !== 0) return;
        resizeDrag = {
          pointerId: event.pointerId, x: event.screenX, y: event.screenY,
          width: window.outerWidth || window.innerWidth,
          height: window.outerHeight || window.innerHeight
        };
        resizeGrip.setPointerCapture(event.pointerId);
        document.body.style.userSelect = 'none';
        event.preventDefault();
      });
      resizeGrip.addEventListener('pointermove', event => {
        if (!resizeDrag || event.pointerId !== resizeDrag.pointerId) return;
        const maxWidth = Math.max(420, Math.min(4096, screen.availWidth || 4096));
        const maxHeight = Math.max(280, Math.min(4096, screen.availHeight || 4096));
        pendingSize = {
          width: Math.max(420, Math.min(maxWidth, Math.round(resizeDrag.width + event.screenX - resizeDrag.x))),
          height: Math.max(280, Math.min(maxHeight, Math.round(resizeDrag.height + event.screenY - resizeDrag.y)))
        };
        if (!resizeFrame) resizeFrame = requestAnimationFrame(() => {
          resizeFrame = 0;
          if (pendingSize) applyWindowSize(pendingSize, false);
        });
        event.preventDefault();
      });
      const finishResize = event => {
        if (!resizeDrag || (event && event.pointerId !== resizeDrag.pointerId)) return;
        if (resizeFrame) { cancelAnimationFrame(resizeFrame); resizeFrame = 0; }
        const finalSize = pendingSize || { width: resizeDrag.width, height: resizeDrag.height };
        resizeDrag = null; pendingSize = null;
        document.body.style.userSelect = '';
        applyWindowSize(finalSize, true);
      };
      resizeGrip.addEventListener('pointerup', finishResize);
      resizeGrip.addEventListener('pointercancel', finishResize);
      resizeGrip.addEventListener('lostpointercapture', finishResize);
      resizeGrip.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
        const width = window.outerWidth || window.innerWidth, height = window.outerHeight || window.innerHeight;
        const step = event.shiftKey ? 60 : 20;
        const next = {
          width: Math.max(420, Math.min(screen.availWidth || 4096, width + (event.key === 'ArrowRight' ? step : event.key === 'ArrowLeft' ? -step : 0))),
          height: Math.max(280, Math.min(screen.availHeight || 4096, height + (event.key === 'ArrowDown' ? step : event.key === 'ArrowUp' ? -step : 0)))
        };
        applyWindowSize(next, true); event.preventDefault();
      });
    }
    let fontSize = 18;
    function resizeText(delta) {
      fontSize = Math.max(12, Math.min(40, fontSize + delta));
      editor.style.fontSize = fontSize + 'px';
      $('fontDecrease').disabled = fontSize === 12;
      $('fontIncrease').disabled = fontSize === 40;
      $('fontDecrease').title = '缩小文字字号（当前' + fontSize + 'px）';
      $('fontIncrease').title = '放大文字字号（当前' + fontSize + 'px）';
    }
    $('fontDecrease').onclick = () => resizeText(-2);
    $('fontIncrease').onclick = () => resizeText(2);
    editor.addEventListener('wheel', event => {
      if (!event.ctrlKey) return;
      event.preventDefault();
      if (event.deltaY) resizeText(event.deltaY < 0 ? 2 : -2);
    }, {passive:false});
    resizeText(0);
    const image = $('screenshotImage'), viewport = $('imageViewport'), stage = $('imageStage');
    let scale = 1, imageFitMode = true, imageRecognitionPending = false, resultOcrPending = false;
    async function loadResult() {
      const keepScreenshotVisible = !$('screenshotPane').hidden;
      const data = await api.result_data();
      resultOcrPending = !!data.pending;
      original = data.text || ''; beforeMerge = null; history = []; selection = ''; selectionRange = null;
      set(data.pending ? '正在OCR中…' : original, data.pending ? '' : data.engineName); editor.classList.toggle('loading', !!data.pending); editor.contentEditable = data.pending ? 'false' : 'true';
      verticalLayout = false; editor.classList.remove('vertical'); $('layout').textContent = '竖排';
      convertToTraditional = true; $('convert').textContent = '繁';
      $('merge').textContent = '合行';
      if (data.pending) $('count').textContent = '';
      $('resultEngine').textContent = data.engineName ? '引擎：' + data.engineName : '';
      $('resultEngine').title = data.engineName || '';
      $('elapsed').textContent = data.pending ? '识别中…' : '耗时：' + data.elapsed + '秒';
      message(data.pending ? '正在OCR中…' : (data.warning || '文字已自动复制'), !!data.warning);
      if (!data.pending) imageRecognitionPending = false;
      $('recognizeImage').disabled = !data.hasScreenshot || resultOcrPending || imageRecognitionPending;
      $('pin').classList.toggle('active', !!data.pinned);
      $('pin').setAttribute('aria-pressed', String(!!data.pinned));
      $('pin').title = data.pinned ? '取消窗口置顶' : '窗口置顶';
      $('pin').setAttribute('aria-label', $('pin').title);
      updateMaximizeButton(!!data.maximized);
      if(['theme-dark','theme-scholar','theme-print','theme-qingjian'].includes(data.theme))document.body.classList.add(data.theme);
      $('viewScreenshot').disabled = !data.hasScreenshot;
      $('screenshotPane').hidden = !(keepScreenshotVisible && data.hasScreenshot);
      $('viewScreenshot').textContent = $('screenshotPane').hidden ? '图文对照' : '隐藏对照';
      $('viewScreenshot').setAttribute('aria-expanded', String(!$('screenshotPane').hidden));
      imageFitMode = true;
      image.removeAttribute('src');
      if (!$('screenshotPane').hidden) image.src = await api.result_screenshot();
      if (!data.pending) { editor.focus(); focused = true; }
    }
    window.mikeQuickResultLoad = () => action(loadResult);
    function zoom(value, anchor, keepFitMode = false) {
      if (!image.naturalWidth) return;
      if (!keepFitMode) imageFitMode = false;
      const before = image.getBoundingClientRect();
      const relative = anchor && {x:(anchor.x-before.left)/before.width, y:(anchor.y-before.top)/before.height};
      scale = Math.max(0.1, Math.min(8, value));
      image.style.width = image.naturalWidth * scale + 'px'; image.style.height = image.naturalHeight * scale + 'px';
      stage.style.width = image.naturalWidth * scale + 24 + 'px'; stage.style.height = image.naturalHeight * scale + 24 + 'px';
      $('imageZoom').textContent = Math.round(scale * 100) + '%';
      if(relative){const after=image.getBoundingClientRect();viewport.scrollLeft += after.left+relative.x*after.width-anchor.x;viewport.scrollTop += after.top+relative.y*after.height-anchor.y;}
    }
    function fitImage() {
      if (!image.naturalWidth || $('screenshotPane').hidden || viewport.clientWidth < 1 || viewport.clientHeight < 1) return;
      imageFitMode = true;
      zoom(Math.min(8, (viewport.clientWidth-24)/image.naturalWidth, (viewport.clientHeight-24)/image.naturalHeight), null, true);
      viewport.scrollLeft=0;viewport.scrollTop=0;
    }
    image.onload = () => { if (imageFitMode) fitImage(); };
    image.onerror = () => message('截图加载失败，请稍后重试', true);
    $('imageFit').onclick = fitImage; $('imageActual').onclick = () => zoom(1);
    if (window.ResizeObserver) {
      const imageViewportObserver = new ResizeObserver(() => {
        if (imageFitMode && !imageRecognitionPending) fitImage();
      });
      imageViewportObserver.observe(viewport);
    }
    let imagePan = null;
    viewport.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target.closest('button')) return;
      imagePan = {pointerId:event.pointerId, x:event.clientX, y:event.clientY, left:viewport.scrollLeft, top:viewport.scrollTop};
      viewport.setPointerCapture(event.pointerId);
      viewport.classList.add('dragging');
      event.preventDefault();
    });
    viewport.addEventListener('pointermove', event => {
      if (!imagePan || event.pointerId !== imagePan.pointerId) return;
      viewport.scrollLeft = imagePan.left - (event.clientX - imagePan.x);
      viewport.scrollTop = imagePan.top - (event.clientY - imagePan.y);
      event.preventDefault();
    });
    const finishImagePan = event => {
      if (!imagePan || (event && event.pointerId !== imagePan.pointerId)) return;
      imagePan = null;
      viewport.classList.remove('dragging');
    };
    viewport.addEventListener('pointerup', finishImagePan);
    viewport.addEventListener('pointercancel', finishImagePan);
    viewport.addEventListener('lostpointercapture', finishImagePan);
    async function submitScreenshotForRecognition(dataUrl) {
      if (!dataUrl) throw new Error('本次结果没有可重新识别的截图');
      if (imageRecognitionPending) return;
      if (draftTimer) { clearTimeout(draftTimer); draftTimer = 0; }
      if (api.result_save_draft) await api.result_save_draft(text());
      imageRecognitionPending = true;
      $('recognizeImage').disabled = true;
      imageFitMode = true;
      image.src = dataUrl;
      if (image.complete && image.naturalWidth) fitImage();
      message('正在重新识别当前图片…');
      try {
        await api.result_recognize_image(dataUrl);
        message('图片已提交识别，正在等待结果…');
      } catch (error) {
        imageRecognitionPending = false;
        $('recognizeImage').disabled = false;
        throw error;
      }
    }
    $('recognizeImage').onclick = () => action(async () => {
      const source = await api.result_screenshot();
      await submitScreenshotForRecognition(source);
    });
    viewport.addEventListener('wheel', event => {
      event.preventDefault();
      const delta = event.deltaMode === 1 ? event.deltaY * 16
        : event.deltaMode === 2 ? event.deltaY * viewport.clientHeight : event.deltaY;
      zoom(scale * Math.pow(1.05, -delta / 120), {x:event.clientX,y:event.clientY});
    }, {passive:false});
    action(loadResult);
    $('viewScreenshot').onclick = () => action(async () => {
      const pane=$('screenshotPane'), show=pane.hidden;
      pane.hidden=!show;$('viewScreenshot').textContent=show?'隐藏对照':'图文对照';$('viewScreenshot').setAttribute('aria-expanded',String(show));
      if(show && !image.getAttribute('src')){const source=await api.result_screenshot();if(!source)throw new Error('本次结果没有可查看的截图');image.src=source;}
      else if(show) fitImage();
        $('recognizeImage').disabled = !show || resultOcrPending || imageRecognitionPending;
    });
    $('history').onclick = () => action(() => {
      if (typeof window.mikeOpenQuickOcrHistory !== 'function') throw new Error('历史记录界面尚未加载');
      return window.mikeOpenQuickOcrHistory(api);
    });
    editor.addEventListener('beforeinput', save);
    editor.addEventListener('input', () => { count(); saveDraftSoon(); });
    $('merge').onclick = () => {
      save();
      if (beforeMerge === null) {
        const source = text();
        const merged = typeof window.mergeOnlyFullOcrLines === 'function'
          ? window.mergeOnlyFullOcrLines(source)
          : source.replace(/([^\n])\n(?!\n)/g, '$1');
        if (merged === source) { message('未发现符合条件的满行换行'); return; }
        beforeMerge = source; set(merged); saveDraftSoon(text()); $('merge').textContent = '复原'; message('已合行');
      } else {
        set(beforeMerge); saveDraftSoon(text()); beforeMerge = null; $('merge').textContent = '合行'; message('已复原');
      }
    };
    $('layout').onclick = () => {
      verticalLayout = !verticalLayout;
      editor.classList.toggle('vertical', verticalLayout);
      $('layout').textContent = verticalLayout ? '横排' : '竖排';
      message(verticalLayout ? '已切换至竖排' : '已切换至横排');
    };
    function convert(direction) {
      save();
      // Same local dictionaries as the reader; ambiguous characters use phrase rules first.
      const value = text(), mapping = direction === 's2t' ? window.scToTcMap : window.tcToScMap;
      if (!mapping) { message('繁简字表未加载'); return false; }
      let output = '';
      for (let i=0;i<value.length;i++) {
        const character=value[i], candidate=mapping[character];
        if (Array.isArray(candidate)) {
          const rules=(window.oneSimpleManyTraditionalRules || {})[character] || {};
          const context=value.slice(Math.max(0,i-10),i+11);
          const match=Object.keys(rules).find(key => (rules[key].phrases || []).some(phrase => context.includes(phrase)));
          output += match || candidate[0] || character;
        } else output += candidate || character;
      }
      set(output); message(direction==='s2t' ? '已转为规范繁体' : '已转为规范简体');
      return true;
    }
    $('convert').onclick = () => {
      const succeeded = convert(convertToTraditional ? 's2t' : 't2s');
      if (succeeded !== false) {
        saveDraftSoon(text());
        convertToTraditional = !convertToTraditional;
        $('convert').textContent = convertToTraditional ? '繁' : '简';
      }
    };
    $('undo').onclick = () => { if (history.length) { set(history.pop()); saveDraftSoon(text()); } };
    $('copy').onclick = () => action(async () => { await api.result_copy(text()); message('已复制全部文字'); });
    $('pin').onclick = () => action(async () => {
      $('pin').disabled = true;
      try {
        const pinned = await api.result_pin();
        $('pin').classList.toggle('active', pinned);
        $('pin').setAttribute('aria-pressed', String(pinned));
        $('pin').title = pinned ? '取消窗口置顶' : '窗口置顶';
        $('pin').setAttribute('aria-label', $('pin').title);
      }
      finally {$('pin').disabled = false;}
    });
    $('minimize').onclick = () => action(() => api.result_minimize());
    $('closeWindow').onclick = () => action(async () => {
      if (draftTimer) { clearTimeout(draftTimer); draftTimer = 0; }
      await api.result_close(text());
    });
    function hideExportMenu() { $('exportMenu').hidden = true; $('export').setAttribute('aria-expanded', 'false'); }
    $('export').onclick = event => {
      event.stopPropagation();
      const menu = $('exportMenu'), opening = menu.hidden;
      hideExportMenu();
      if (!opening) return;
      menu.hidden = false;
      $('export').setAttribute('aria-expanded', 'true');
      const rect = $('export').getBoundingClientRect();
      menu.style.left = Math.max(4, Math.min(rect.left, innerWidth - menu.offsetWidth - 8)) + 'px';
      menu.style.top = Math.max(4, Math.min(rect.bottom + 4, innerHeight - menu.offsetHeight - 8)) + 'px';
    };
    $('exportMenu').addEventListener('click', event => {
      const option = event.target.closest('[data-format]');
      if (!option) return;
      const format = option.dataset.format;
      hideExportMenu();
      action(async () => { dialog = true; try { const path = await api.result_export(text(), format); if (path) message('已保存：' + path); } finally { dialog = false; } });
    });
    editor.oncontextmenu = event => {
      event.preventDefault();const selected=window.getSelection();selection=selected.toString();selectionRange=selected.rangeCount?selected.getRangeAt(0).cloneRange():null;
      ['read','explain','search','aiAnnotation','aiCollation','sendToAssistant','baidudict','zdic','guoxue','cutSelection','copySelection'].forEach(id=>$(id).disabled=id==='read'?(!selection.trim()&&!resultReading):!selection.trim());
      const menu=$('context');menu.style.display='block';menu.style.left=Math.max(4,Math.min(event.clientX,innerWidth-menu.offsetWidth-8))+'px';menu.style.top=Math.max(4,Math.min(event.clientY,innerHeight-menu.offsetHeight-8))+'px';
    };
    function restoreRange() {
      editor.focus();const selected=window.getSelection();selected.removeAllRanges();
      if(selectionRange && editor.contains(selectionRange.commonAncestorContainer))selected.addRange(selectionRange);
      else {const range=document.createRange();range.selectNodeContents(editor);range.collapse(false);selected.addRange(range);}
      return selected.getRangeAt(0);
    }
    $('copySelection').onclick = () => action(async () => {await api.result_copy(selection);message('所选文字已复制');});
    $('sendToAssistant').onclick = () => action(async () => {await api.result_send_to_assistant(selection);message('已放入AI助手输入框，请在首行输入命令后发送');});
    async function originalTool(kind, title) {
      if (!selection.trim() || editor.contentEditable === 'false') return;
      const target = selectionRange && selectionRange.cloneRange();
      if (!target || !editor.contains(target.commonAncestorContainer)) return;
      const selectedBefore = target.toString();
      // The Python bridge creates a hidden WebView for the original AI tool.
      // Keep the result window in its dialog state while that WebView briefly
      // receives focus, otherwise the global blur handler minimizes this
      // window before the result can be applied.
      dialog = true;
      editor.contentEditable = 'false'; message('正在执行' + title + '…');
      ['aiPunctuation','aiAnnotation','aiCollation'].forEach(id=>$(id).disabled=true);
      try {
        const html = await api.result_original_tool(kind, selection);
        // Checking the whole editor's innerText is too strict: WebView focus
        // changes can normalize line breaks without changing the selected
        // source.  The range itself is the authoritative edit target; reject
        // only when that target was detached or its source text really changed.
        if (!editor.contains(target.commonAncestorContainer) || target.toString() !== selectedBefore)
          throw new Error('编辑内容已变化，未覆盖原文，请重新选择后重试');
        save(); target.deleteContents();
        target.insertNode(target.createContextualFragment(html)); beforeMerge=null; count(); saveDraftSoon(text());
        message(title + '处理完成');
      } finally {
        editor.contentEditable='true';
        ['aiPunctuation','aiAnnotation','aiCollation'].forEach(id=>$(id).disabled=false);
        dialog = false;
      }
    }
    $('aiPunctuation').onmousedown = event => event.preventDefault();
    $('aiPunctuation').onclick = () => action(() => {
      const selected = window.getSelection();
      const range = selected.rangeCount && selected.getRangeAt(0);
      if (range && !range.collapsed && editor.contains(range.commonAncestorContainer)) selectionRange = range.cloneRange();
      else {selectionRange = document.createRange();selectionRange.selectNodeContents(editor);}
      selection = selectionRange.toString();
      return originalTool('punct', 'AI标点');
    });
    [['aiAnnotation','poetry','AI笺注'],['aiCollation','check','AI理校']].forEach(([id,kind,title])=>$(id).onclick=()=>action(()=>originalTool(kind,title)));
    $('cutSelection').onclick = () => action(async () => {await api.result_copy(selection);save();const range=restoreRange();range.deleteContents();range.collapse(true);selectionRange=range.cloneRange();count();saveDraftSoon(text());message('所选文字已剪切');});
    $('pasteSelection').onclick = () => action(async () => {
      const clipboard = await api.result_paste();
      if (!clipboard) { message('剪贴板没有文字或图片'); return; }
      if (clipboard.kind === 'image' && clipboard.dataUrl) {
        const pane = $('screenshotPane');
        pane.hidden = false;
        $('viewScreenshot').disabled = false;
        $('viewScreenshot').textContent = '隐藏对照';
        $('viewScreenshot').setAttribute('aria-expanded', 'true');
        $('recognizeImage').disabled = imageRecognitionPending;
        await submitScreenshotForRecognition(clipboard.dataUrl);
        message('图片已粘贴，正在自动OCR…');
        return;
      }
      const value = typeof clipboard === 'string' ? clipboard : clipboard.text;
      if (!value) { message('剪贴板没有文字'); return; }
      save();const range=restoreRange();range.deleteContents();const node=document.createTextNode(value);range.insertNode(node);range.setStartAfter(node);range.collapse(true);selectionRange=range.cloneRange();const selected=window.getSelection();selected.removeAllRanges();selected.addRange(range);count();saveDraftSoon(text());message('已粘贴');
    });
    ['search','baidudict','zdic','guoxue'].forEach(id=>$(id).onclick=()=>action(()=>api.result_lookup(id==='search'?'baidu':id,selection)));
    $('explain').onclick = () => action(async () => {
      const chosen=selection.trim(),position=text().indexOf(chosen),context=text().slice(Math.max(0,position-360),Math.max(0,position)+chosen.length+360);
      $('aiExplain').hidden=false;$('aiExplainText').textContent='正在解释，请稍候…';$('explain').disabled=true;
      try {const response=await api.result_explain(chosen,context);$('aiExplainText').textContent=response||'AI未返回解释';}
      catch(error){$('aiExplainText').textContent=error.message||String(error);throw error;}
      finally {$('explain').disabled=false;}
    });
    $('closeExplain').onclick=()=>$('aiExplain').hidden=true;
    function updateReadMenu() {
      const button = $('read'), active = resultReading;
      button.querySelector('i').className = active ? 'fas fa-stop' : 'fas fa-volume-up';
      $('readLabel').textContent = active ? '停止朗读' : '朗读';
      button.setAttribute('aria-label', active ? '停止朗读' : '朗读');
    }
    function finishResultReading() {
      if (resultReadingPoll) clearTimeout(resultReadingPoll);
      resultReadingPoll = 0;
      resultReading = false;
      resultReadingRunId = '';
      browserUtterance = null;
      updateReadMenu();
    }
    async function pollResultReading(runId) {
      if (!resultReading || resultReadingRunId !== runId) return;
      try {
        const events = await api.result_reading_events(runId);
        const terminal = Array.isArray(events) && events.find(event => ['end','cancelled','error'].includes(event.type));
        if (terminal) {
          finishResultReading();
          message(terminal.type === 'end' ? '朗读完成' : terminal.type === 'error' ? (terminal.message || '朗读失败') : '朗读已停止', terminal.type === 'error');
          return;
        }
      } catch (error) {
        finishResultReading();
        message(error.message || '读取朗读状态失败', true);
        return;
      }
      if (resultReading && resultReadingRunId === runId) resultReadingPoll = setTimeout(() => pollResultReading(runId), 350);
    }
    $('read').onclick = () => action(async () => {
      if (resultReading) {
        const utterance = browserUtterance;
        finishResultReading();
        if (utterance && window.speechSynthesis) window.speechSynthesis.cancel();
        await api.result_stop_reading();
        message('朗读已停止');
        return;
      }
      const chosen=selection.trim();if(!chosen)return;
      const result=await api.result_read_aloud(chosen);
      if(!result || !result.ok){
        if(!window.speechSynthesis)throw new Error('当前系统没有可用的朗读引擎');
        window.speechSynthesis.cancel();
        const utterance=new SpeechSynthesisUtterance(chosen);utterance.lang='zh-CN';
        browserUtterance=utterance;resultReading=true;updateReadMenu();
        utterance.onend=()=>{if(browserUtterance===utterance){finishResultReading();message('朗读完成');}};
        utterance.onerror=()=>{if(browserUtterance===utterance){finishResultReading();message('朗读已结束');}};
        window.speechSynthesis.speak(utterance);
      } else {
        resultReading=true;resultReadingRunId=String(result.runId || '');updateReadMenu();
        if (resultReadingRunId) pollResultReading(resultReadingRunId);
      }
      message('正在朗读所选文字');
    });
    document.addEventListener('click', () => { $('context').style.display='none'; hideExportMenu(); });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') { $('context').style.display='none'; hideExportMenu(); } });
    window.addEventListener('focus', () => focused=true);
    window.addEventListener('blur', () => { if(focused && !dialog) action(() => api.result_blur()); });
    window.addEventListener('pagehide',()=>{if(resultReadingPoll)clearTimeout(resultReadingPoll);if(window.speechSynthesis)window.speechSynthesis.cancel();if(api.result_draft)api.result_draft(text());});
  }
  window.addEventListener('pywebviewready', init, {once:true});
})();
