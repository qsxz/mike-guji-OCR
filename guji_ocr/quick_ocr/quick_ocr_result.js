(() => {
  const $ = id => document.getElementById(id), editor = $('editor');
  let original = '', beforeMerge = null, history = [], selection = '', selectionRange = null, dialog = false, focused = false;
  let verticalLayout = false, convertToTraditional = true;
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
    resizeText(0);
    const image = $('screenshotImage'), viewport = $('imageViewport'), stage = $('imageStage');
    let scale = 1;
    async function loadResult() {
      const data = await api.result_data();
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
      if(['theme-dark','theme-scholar','theme-print','theme-qingjian'].includes(data.theme))document.body.classList.add(data.theme);
      $('viewScreenshot').disabled = !data.hasScreenshot;
      $('screenshotPane').hidden = true; $('viewScreenshot').textContent = '图文对照';
      image.removeAttribute('src');
      if (!data.pending) { editor.focus(); focused = true; }
    }
    window.mikeQuickResultLoad = () => action(loadResult);
    function zoom(value, anchor) {
      if (!image.naturalWidth) return;
      const before = image.getBoundingClientRect();
      const relative = anchor && {x:(anchor.x-before.left)/before.width, y:(anchor.y-before.top)/before.height};
      scale = Math.max(0.1, Math.min(8, value));
      image.style.width = image.naturalWidth * scale + 'px'; image.style.height = image.naturalHeight * scale + 'px';
      stage.style.width = image.naturalWidth * scale + 24 + 'px'; stage.style.height = image.naturalHeight * scale + 24 + 'px';
      $('imageZoom').textContent = Math.round(scale * 100) + '%';
      if(relative){const after=image.getBoundingClientRect();viewport.scrollLeft += after.left+relative.x*after.width-anchor.x;viewport.scrollTop += after.top+relative.y*after.height-anchor.y;}
    }
    function fitImage() { zoom(Math.min(1, (viewport.clientWidth-24)/image.naturalWidth, (viewport.clientHeight-24)/image.naturalHeight));viewport.scrollLeft=0;viewport.scrollTop=0; }
    image.onload = fitImage;
    image.onerror = () => message('截图加载失败，请稍后重试', true);
    $('imageFit').onclick = fitImage; $('imageActual').onclick = () => zoom(1);
    viewport.addEventListener('wheel', event => {event.preventDefault();zoom(scale*Math.exp(-event.deltaY*0.0015), {x:event.clientX,y:event.clientY});}, {passive:false});
    action(loadResult);
    $('viewScreenshot').onclick = () => action(async () => {
      const pane=$('screenshotPane'), show=pane.hidden;
      pane.hidden=!show;$('viewScreenshot').textContent=show?'隐藏对照':'图文对照';$('viewScreenshot').setAttribute('aria-expanded',String(show));
      if(show && !image.getAttribute('src')){const source=await api.result_screenshot();if(!source)throw new Error('本次结果没有可查看的截图');image.src=source;}
      else if(show) fitImage();
    });
    $('history').onclick = () => action(() => {
      if (typeof window.mikeOpenQuickOcrHistory !== 'function') throw new Error('历史记录界面尚未加载');
      return window.mikeOpenQuickOcrHistory(api);
    });
    editor.addEventListener('beforeinput', save);
    editor.addEventListener('input', count);
    $('merge').onclick = () => {
      save();
      if (beforeMerge === null) {
        const source = text();
        const merged = typeof window.mergeOnlyFullOcrLines === 'function'
          ? window.mergeOnlyFullOcrLines(source)
          : source.replace(/([^\n])\n(?!\n)/g, '$1');
        if (merged === source) { message('未发现符合条件的满行换行'); return; }
        beforeMerge = source; set(merged); $('merge').textContent = '复原'; message('已合行');
      } else {
        set(beforeMerge); beforeMerge = null; $('merge').textContent = '合行'; message('已复原');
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
        convertToTraditional = !convertToTraditional;
        $('convert').textContent = convertToTraditional ? '繁' : '简';
      }
    };
    $('undo').onclick = () => { if (history.length) set(history.pop()); };
    $('copy').onclick = () => action(async () => { await api.result_copy(text()); message('已复制全部文字'); });
    $('pin').onclick = () => action(async () => {
      $('pin').disabled = true;
      try {const pinned = await api.result_pin(); $('pin').classList.toggle('active', pinned); $('pin').textContent = pinned ? '取消置顶' : '窗口置顶';}
      finally {$('pin').disabled = false;}
    });
    $('export').onclick = () => action(async () => { dialog = true; try { const path=await api.result_export(text(), $('format').value); if(path) message('已保存：'+path); } finally { dialog=false; } });
    editor.oncontextmenu = event => {
      event.preventDefault();const selected=window.getSelection();selection=selected.toString();selectionRange=selected.rangeCount?selected.getRangeAt(0).cloneRange():null;
      ['read','explain','search','aiAnnotation','aiCollation','sendToAssistant','baidudict','zdic','guoxue','cutSelection','copySelection'].forEach(id=>$(id).disabled=!selection.trim());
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
        target.insertNode(target.createContextualFragment(html)); beforeMerge=null; count();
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
    $('cutSelection').onclick = () => action(async () => {await api.result_copy(selection);save();const range=restoreRange();range.deleteContents();range.collapse(true);selectionRange=range.cloneRange();count();message('所选文字已剪切');});
    $('pasteSelection').onclick = () => action(async () => {const value=await api.result_paste();if(!value){message('剪贴板没有文字');return;}save();const range=restoreRange();range.deleteContents();const node=document.createTextNode(value);range.insertNode(node);range.setStartAfter(node);range.collapse(true);selectionRange=range.cloneRange();const selected=window.getSelection();selected.removeAllRanges();selected.addRange(range);count();message('已粘贴');});
    ['search','baidudict','zdic','guoxue'].forEach(id=>$(id).onclick=()=>action(()=>api.result_lookup(id==='search'?'baidu':id,selection)));
    $('explain').onclick = () => action(async () => {
      const chosen=selection.trim(),position=text().indexOf(chosen),context=text().slice(Math.max(0,position-360),Math.max(0,position)+chosen.length+360);
      $('aiExplain').hidden=false;$('aiExplainText').textContent='正在解释，请稍候…';$('explain').disabled=true;
      try {const response=await api.result_explain(chosen,context);$('aiExplainText').textContent=response||'AI未返回解释';}
      catch(error){$('aiExplainText').textContent=error.message||String(error);throw error;}
      finally {$('explain').disabled=false;}
    });
    $('closeExplain').onclick=()=>$('aiExplain').hidden=true;
    $('read').onclick = () => action(async () => {
      const chosen=selection.trim();if(!chosen)return;
      const result=await api.result_read_aloud(chosen);
      if(!result || !result.ok){if(!window.speechSynthesis)throw new Error('当前系统没有可用的朗读引擎');window.speechSynthesis.cancel();const utterance=new SpeechSynthesisUtterance(chosen);utterance.lang='zh-CN';window.speechSynthesis.speak(utterance);}
      $('stopRead').hidden=false;message('正在朗读所选文字');
    });
    $('stopRead').onclick=()=>action(async()=>{if(window.speechSynthesis)window.speechSynthesis.cancel();await api.result_stop_reading();$('stopRead').hidden=true;message('朗读已停止');});
    document.addEventListener('click', () => $('context').style.display='none');
    window.addEventListener('focus', () => focused=true);
    window.addEventListener('blur', () => { if(focused && !dialog) action(() => api.result_blur()); });
    window.addEventListener('pagehide',()=>{if(window.speechSynthesis)window.speechSynthesis.cancel();});
  }
  window.addEventListener('pywebviewready', init, {once:true});
})();
