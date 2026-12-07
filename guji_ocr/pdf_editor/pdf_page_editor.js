/* V7.8: native PDF transactions; the normal reader still renders and recognizes. */
(() => {
  'use strict';
  const actions = {rotate:'旋转页面',insert:'插入页面',delete:'删除页面',resize:'统一PDF尺寸',crop:'PDF边缘裁剪',split:'拆分PDF对开页',fragment:'导出PDF片段',reorder:'调整PDF次序'};
  const cacheKeys = ['pageOcrText','pageResults','pageCoordModes','pageTextOrientations','pageOcrEngines','pageVpSizes','pageOcrCoordSizes','pageRawOcrData'];
  let state=null, modal=null, busy=false, internal=false, generation=0, submenu, group, exportItem, closeTimer;
  const api=()=>window.pywebview&&window.pywebview.api;
  const err=e=>e&&e.message||String(e);
  const el=(tag,text,parent,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;if(parent)parent.appendChild(n);return n;};
  const button=(parent,text,fn)=>{const b=el('button',text,parent);b.type='button';b.onclick=()=>Promise.resolve().then(fn).catch(e=>showToast(err(e),'error'));return b;};
  const isPdf=()=>!!(ocrState.pdf&&ocrState.currentFile&&(/\.pdf$/i.test(ocrState.currentFile.name||'')||ocrState.currentFile.type==='application/pdf'));
  const page=()=>Math.max(1,Number(ocrState.renderedPage||ocrState.currentPage)||1);
  function base64(bytes){let s='';for(let i=0;i<bytes.length;i+=32768)s+=String.fromCharCode(...bytes.subarray(i,i+32768));return btoa(s);}
  function bytes(s){return Uint8Array.from(atob(s),c=>c.charCodeAt(0));}
  function message(ui,text,error=false){ui.status.textContent=text;ui.status.classList.toggle('error',error);}
  function refreshMenu(){
    if(!group)return;
    const enabled=isPdf()&&api()&&api().pdf_edit_begin&&!busy;
    group.classList.toggle('pdf-menu-disabled',!enabled);group.setAttribute('aria-disabled',String(!enabled));
    const changed=enabled&&state&&state.file===ocrState.currentFile&&state.info.modified;
    exportItem.classList.toggle('pdf-menu-disabled',!changed);exportItem.setAttribute('aria-disabled',String(!changed));
  }
  function closeMenus(){document.getElementById('ocrLeftContextMenu').classList.add('hidden');submenu.classList.add('hidden');}
  function beforeFileChange(file){
    if(internal)return true;
    if(busy){showToast('正在编辑PDF，请等待操作完成','warning');return false;}
    if(!state||state.file===file)return true;
    if(state.info.unsaved&&!confirm('当前PDF有未导出的修改，继续打开或移除文件将放弃这些修改。是否继续？'))return false;
    if(modal)modal.remove();modal=null;
    const token=state.id;state=null;generation++;
    api().pdf_edit_close(token).catch(()=>{});refreshMenu();return true;
  }
  async function upload(file,status){
    const token=await api().pdf_edit_begin(file.name,file.size);
    try{
      for(let offset=0;offset<file.size;offset+=1024*1024){
        const data=new Uint8Array(await file.slice(offset,offset+1024*1024).arrayBuffer());
        await api().pdf_edit_append(token,offset,base64(data));
        status('正在建立PDF编辑副本：'+Math.min(100,Math.round((offset+data.length)/file.size*100))+'%');
      }
      let password='';
      for(;;){try{return {id:token,info:await api().pdf_edit_ready(token,password),file};}
        catch(e){if(!/密码|加密/.test(err(e)))throw e;password=prompt('请输入此PDF的编辑密码（只用于本次文档）：');if(password===null)throw new Error('已取消PDF编辑');}}
    }catch(e){await api().pdf_edit_close(token).catch(()=>{});throw e;}
  }
  async function ensure(status){
    if(!isPdf())throw new Error('请先打开PDF文档');
    if(!api()||!api().pdf_edit_begin)throw new Error('请在V7.9桌面免安装版中使用PDF页面编辑');
    if(state&&state.file===ocrState.currentFile)return state;
    const original=ocrState.currentFile,token=++generation;
    let file=original;
    if(!(file instanceof Blob))file=new File([await ocrState.pdf.getData()],original.name||'文档.pdf',{type:'application/pdf'});
    const created=await upload(file,status);
    if(token!==generation||ocrState.currentFile!==original){await api().pdf_edit_close(created.id);throw new Error('当前文件已改变，请重试');}
    created.file=original;state=created;refreshMenu();return state;
  }
  function snapshot(){
    const editor=document.getElementById('ocrResultEditor');
    if(editor)saveOcrEditorPages(editor);
    return Object.fromEntries(cacheKeys.map(k=>[k,structuredClone(ocrState[k]||{})]));
  }
  function restoreCaches(caches,info){
    const map=info.mapping||Array.from({length:info.pages},(_,i)=>i+1),changed=new Set(info.geometry_changed||[]);
    for(const key of cacheKeys){
      const output={};
      map.forEach((old,i)=>{
        if(!old||!Object.prototype.hasOwnProperty.call(caches[key]||{},old))return;
        const geometric=changed.has(i+1),isText=['pageOcrText','pageOcrEngines','pageTextOrientations'].includes(key);
        if(geometric&&(!isText||info.clear_text))return;
        output[i+1]=structuredClone(caches[key][old]);
      });ocrState[key]=output;
    }
  }
  async function readFile(info,status){
    const chunks=[];
    for(let offset=0;offset<info.size;offset+=1024*1024){
      chunks.push(bytes(await api().pdf_edit_read(state.id,info.revision,offset,Math.min(1024*1024,info.size-offset))));
      status('正在更新阅读器：'+Math.min(100,Math.round((offset+chunks[chunks.length-1].length)/info.size*100))+'%');
    }
    return new File(chunks,state.info.name,{type:'application/pdf',lastModified:Date.now()});
  }
  async function loadFile(file,target,caches,info){
    internal=true;
    try{state.file=file;processOcrFile(file,{restoreLastFile:true,restorePage:target});restoreCaches(caches,info);}
    finally{internal=false;}
    const deadline=Date.now()+45000;
    while(Date.now()<deadline){
      if(ocrState.currentFile!==file)throw new Error('当前文件已改变');
      if(ocrState.pdf&&ocrState.totalPages===info.pages&&Number(ocrState.renderedPage)===target)return;
      await new Promise(r=>setTimeout(r,80));
    }
    throw new Error('修改后的PDF预览加载超时');
  }
  async function exportPdf(fragment,ui){
    const result=await api().pdf_edit_export(state.id,state.info.revision,fragment);
    if(!result.cancelled){state.info=result.info;if(ui){updateHeader(ui);message(ui,'已导出：'+result.path);}showToast('PDF已导出：'+result.path,'success');}
    refreshMenu();return result;
  }
  function updateHeader(ui){
    ui.summary.textContent='共 '+state.info.pages+' 页 · '+(state.info.modified?(state.info.unsaved?'已修改，未导出':'已修改，已导出'):'未修改');
    ui.previewPage.max=state.info.pages;ui.previewPage.value=Math.max(1,Math.min(Number(ui.previewPage.value)||1,state.info.pages));
    ui.export.disabled=!state.info.modified||busy;
  }
  function value(ui,key,initial){const values=ui.values[ui.action]||(ui.values[ui.action]={});if(!(key in values))values[key]=initial;return values[key];}
  function input(ui,key,title,initial,type='text',parent=ui.form){
    const label=el('label',undefined,parent,'pdf-field');el('span',title,label);
    const n=el('input',undefined,label);n.type=type;n.value=value(ui,key,initial);n.name=key;
    if(type==='number'){n.min='0';n.max='2000';n.step='.1';}
    n.oninput=()=>{ui.values[ui.action][key]=n.value;overlay(ui);};return n;
  }
  function select(ui,key,title,options,initial,parent=ui.form){
    const label=el('label',undefined,parent,'pdf-field');el('span',title,label);const n=el('select',undefined,label);
    options.forEach(([v,t])=>{const o=el('option',t,n);o.value=v;});n.value=value(ui,key,initial);n.name=key;
    n.onchange=()=>{ui.values[ui.action][key]=n.value;overlay(ui);};return n;
  }
  function targetPages(ui, initial){
    const row=el('div',undefined,ui.form,'pdf-page-selector');
    const label=el('label',undefined,row,'pdf-field');el('span','目标页码',label);
    const select=el('select',undefined,label);select.name='pageMode';
    [['all','全部页码'],['odd','奇数页'],['even','偶数页'],['custom','自定义页码']].forEach(([value,text])=>{const option=el('option',text,select);option.value=value;});
    const custom=el('input',undefined,row);custom.type='text';custom.name='pagesCustom';custom.placeholder='例如：1+3+6-7';custom.setAttribute('aria-label','自定义页码');
    const values=ui.values[ui.action]||(ui.values[ui.action]={});
    const saved=values.pagesMode||initial.mode||'all';select.value=['all','odd','even','custom'].includes(saved)?saved:'custom';custom.value=values.pagesCustom||initial.custom||'';
    const sync=()=>{values.pagesMode=select.value;values.pagesCustom=custom.value;custom.hidden=select.value!=='custom';custom.disabled=select.value!=='custom';overlay(ui);};
    select.onchange=sync;custom.oninput=()=>{values.pagesCustom=custom.value;overlay(ui);};sync();
    ui.pageSpec=()=>select.value==='custom'?custom.value:select.value;ui.pageSelect=select;ui.pageCustom=custom;
    return row;
  }
  function form(ui,action){
    ui.action=action;ui.form.replaceChildren();ui.tabs.querySelectorAll('button').forEach(b=>b.classList.toggle('active',b.dataset.action===action));
    ui.pageSpec=null;ui.pageSelect=null;ui.pageCustom=null;
    const total=state.info.pages,current=Number(ui.previewPage.value)||page();
    const isTarget=['rotate','insert','resize','crop','split'].includes(action);
    let spec;
    if(isTarget){
      const initial=['resize','crop','split'].includes(action)?{mode:'all',custom:''}:{mode:'custom',custom:String(current)};
      targetPages(ui,initial);
    }else{
      spec=input(ui,'pages',action==='reorder'?'页面次序':'目标页码',action==='reorder'?'1-'+total:(action==='delete'?String(current):'全部'));
      spec.placeholder='例如：1+3+6-7；或全部页码';
    }
    el('p',action==='reorder'?'填写每个页码一次；也可拖动下方页码调整顺序。':'页码选择支持全部页码、奇数页、偶数页；自定义支持 1+3+6-7、逗号、顿号及中英文分隔符。',ui.form,'pdf-note');
    if(action==='rotate')select(ui,'degrees','旋转角度',[['90','顺时针90°'],['180','旋转180°'],['270','逆时针90°']],'90');
    if(action==='insert'){
      const sourceMode=select(ui,'source_mode','来源',[['file','从文件'],['current','当前打开的PDF'],['blank','插入空白页']],'file');
      const sourceBox=el('div',undefined,ui.form,'pdf-insert-source');
      const drawSource=()=>{
        sourceBox.replaceChildren();ui.foreignFile=null;
        if(sourceMode.value==='file'){
          const label=el('label',undefined,sourceBox,'pdf-field');el('span','来源PDF',label);
          const f=el('input',undefined,label);f.type='file';f.accept='.pdf,application/pdf';f.name='source';
          ui.sourceName=el('p','未选择来源PDF',sourceBox,'pdf-note');
          f.onchange=()=>{ui.foreignFile=f.files[0]||null;ui.sourceName.textContent=ui.foreignFile?ui.foreignFile.name:'未选择来源PDF';};
        }else if(sourceMode.value==='current'){
          el('p','将从当前打开的PDF复制页面。',sourceBox,'pdf-note');
        }else{
          const preset=select(ui,'blank_preset','页面规格',[['a4','A4（210×297 mm）'],['b5','B5（176×250 mm）'],['letter','Letter（215.9×279.4 mm）'],['custom','自定义']],'a4',sourceBox);
          const dimensions=el('div',undefined,sourceBox,'pdf-two-fields');
          const w=input(ui,'blank_width_mm','宽（mm）','210','number',dimensions),h=input(ui,'blank_height_mm','高（mm）','297','number',dimensions);
          const orientation=select(ui,'blank_orientation','方向',[['portrait','纵向'],['landscape','横向']],'portrait',sourceBox);
          const count=input(ui,'blank_count','数量','1','number',sourceBox);count.min='1';count.max='100';
          const applyPreset=()=>{const pairs={a4:[210,297],b5:[176,250],letter:[215.9,279.4]};if(pairs[preset.value]){[w.value,h.value]=pairs[preset.value];w.oninput();h.oninput();}overlay(ui);};
          preset.onchange=applyPreset;
          orientation.onchange=()=>{if(orientation.value==='landscape'&&Number(w.value)<Number(h.value)||orientation.value==='portrait'&&Number(w.value)>Number(h.value)){[w.value,h.value]=[h.value,w.value];w.oninput();h.oninput();}overlay(ui);};
        }
      };
      sourceMode.onchange=()=>{ui.values[ui.action].source_mode=sourceMode.value;drawSource();overlay(ui);};
      ui.values[ui.action].source_mode=sourceMode.value;drawSource();
      if(sourceMode.value!=='blank')input(ui,'source_pages','来源页码','全部');
      select(ui,'side','插入到',[['before','指定页之前'],['after','指定页之后']],'after');
    }
    if(action==='resize'){
      const preset=select(ui,'preset','页面规格',[['a4','A4（210×297 mm）'],['a3','A3（297×420 mm）'],['b5','B5（176×250 mm）'],['letter','Letter（215.9×279.4 mm）'],['custom','自定义']],'a4');
      const row=el('div',undefined,ui.form,'pdf-two-fields');
      const w=input(ui,'width_mm','宽（mm）','210','number',row),h=input(ui,'height_mm','高（mm）','297','number',row);w.min=h.min=5;
      preset.onchange=()=>{const pairs={a4:[210,297],a3:[297,420],b5:[176,250],letter:[215.9,279.4]};ui.values[action].preset=preset.value;if(pairs[preset.value]){[w.value,h.value]=pairs[preset.value];w.oninput();h.oninput();}overlay(ui);};
      button(ui.form,'交换宽高（横向/竖向）',()=>{[w.value,h.value]=[h.value,w.value];w.oninput();h.oninput();preset.value='custom';ui.values[action].preset='custom';});
      el('p','原有内容按比例缩放并居中，保留PDF文字与图像对象，不将页面转成扫描图片。',ui.form,'pdf-note');
    }
    if(action==='crop'){
      const row=el('div',undefined,ui.form,'pdf-two-fields');
      for(const [key,title] of [['left','左边距'],['right','右边距'],['top','上边距'],['bottom','下边距']])input(ui,key,title+'（mm）','5','number',row);
      const bar=el('div',undefined,ui.form,'pdf-inline-actions');
      for(const [title,n] of [['四边清零',0],['四边5mm',5]])button(bar,title,()=>{for(const k of ['left','right','top','bottom']){ui.values[action][k]=String(n);ui.form.querySelector('[name='+k+']').value=n;}overlay(ui);});
      el('p','拖动右侧蓝框边缘、角点或框内区域；边距数值与蓝框同步。裁剪只调整可见边界，保留底层PDF内容。',ui.form,'pdf-note');
    }
    if(action==='split'){
      select(ui,'axis','切分方向',[['vertical','竖切：从右到左'],['horizontal','横切：从上到下']],'vertical');
      const equal=select(ui,'segments','均分预设',[['2','2页（1条线）'],['3','3页（2条线）'],['4','4页（3条线）']],'2');
      button(ui.form,'应用均分',()=>{ui.cuts=Array.from({length:Number(equal.value)-1},(_,i)=>(i+1)/Number(equal.value));ui.cutIndex=0;overlay(ui);});
      const cutList=el('select',undefined,ui.form,'pdf-cut-list');ui.cutList=cutList;cutList.setAttribute('aria-label','当前切线');cutList.onchange=()=>{ui.cutIndex=Number(cutList.value);};
      const bar=el('div',undefined,ui.form,'pdf-inline-actions');
      button(bar,'添加切线',()=>{if(ui.cuts.length>=3)throw new Error('最多3条切线');const boundaries=[0,...ui.cuts,1];let best=0;for(let i=1;i<boundaries.length-1;i++)if(boundaries[i+1]-boundaries[i]>boundaries[best+1]-boundaries[best])best=i;ui.cuts.push((boundaries[best]+boundaries[best+1])/2);ui.cuts.sort((a,b)=>a-b);overlay(ui);});
      button(bar,'删除选中',()=>{if(ui.cuts.length<=1)throw new Error('至少保留1条切线');ui.cuts.splice(ui.cutIndex,1);ui.cutIndex=0;overlay(ui);});
      el('p','在右图拖动红线调整位置，空白处单击可添加切线。仅拆分选定页，其他页顺序保留。',ui.form,'pdf-note');
    }
    if(action==='reorder'){
      const list=el('div',undefined,ui.form,'pdf-order-list');ui.order=Array.from({length:total},(_,i)=>i+1);
      const draw=()=>{list.replaceChildren();ui.order.forEach((n,index)=>{const b=el('button','第 '+n+' 页',list);b.type='button';b.draggable=true;b.onclick=()=>{ui.previewPage.value=n;preview(ui);};b.ondragstart=e=>e.dataTransfer.setData('text/plain',String(index));b.ondragover=e=>e.preventDefault();b.ondrop=e=>{e.preventDefault();const from=Number(e.dataTransfer.getData('text/plain'));if(!Number.isInteger(from)||from<0||from>=ui.order.length)return;const item=ui.order.splice(from,1)[0];ui.order.splice(index,0,item);spec.value=ui.order.join(',');ui.values[action].pages=spec.value;draw();};});};
      spec.oninput=()=>{ui.values[action].pages=spec.value;};
      button(ui.form,'反转全部次序',()=>{ui.order.reverse();spec.value=ui.order.join(',');ui.values[action].pages=spec.value;draw();});draw();
    }
    if(action==='fragment')el('p','将选定页面另存为新PDF，不删除当前文档页面，也不改变当前PDF的修改状态。',ui.form,'pdf-note');
    if(action==='delete')el('p','删除后先更新编辑副本，原文件不变；至少保留一页。',ui.form,'pdf-note');
    ui.execute.textContent=action==='fragment'?'导出PDF片段…':'执行'+actions[action];overlay(ui);
  }
  async function preview(ui){
    const ticket=++ui.previewToken;
    try{
      const p=await api().pdf_edit_preview(state.id,state.info.revision,Number(ui.previewPage.value)||1);
      if(ticket!==ui.previewToken||!modal)return;
      ui.measure=p;ui.previewPage.value=p.page;ui.image.src=p.image;ui.image.onload=()=>overlay(ui);overlay(ui);
    }catch(e){if(ticket===ui.previewToken)message(ui,err(e),true);}
  }
  function overlay(ui){
    if(!ui.measure)return;
    const m=ui.measure,values=ui.values[ui.action]||{},target=ui.action==='resize'?{width_mm:Number(values.width_mm)||210,height_mm:Number(values.height_mm)||297}:m;
    const w=Math.max(100,ui.stage.clientWidth-20),h=Math.max(100,ui.stage.clientHeight-20),ratio=target.width_mm/target.height_mm;
    ui.holder.style.width=Math.min(w,h*ratio)+'px';ui.holder.style.height=Math.min(h,w/ratio)+'px';
    ui.layers.replaceChildren();ui.details.textContent=m.width_mm.toFixed(1)+' × '+m.height_mm.toFixed(1)+' mm';
    if(ui.action==='resize')ui.details.textContent='目标：'+target.width_mm.toFixed(1)+' × '+target.height_mm.toFixed(1)+' mm';
    if(ui.action==='crop'){
      const l=Number(values.left)||0,r=Number(values.right)||0,t=Number(values.top)||0,b=Number(values.bottom)||0;
      const box=el('div',undefined,ui.layers,'pdf-crop-box');Object.assign(box.style,{left:100*l/m.width_mm+'%',top:100*t/m.height_mm+'%',width:Math.max(0,100*(1-(l+r)/m.width_mm))+'%',height:Math.max(0,100*(1-(t+b)/m.height_mm))+'%'});
      box.onpointerdown=e=>dragCrop(e,ui,'move');
      for(const handle of ['nw','n','ne','e','se','s','sw','w']){const n=el('span',undefined,box,'pdf-crop-handle '+handle);n.onpointerdown=e=>{e.stopPropagation();dragCrop(e,ui,handle);};}
      ui.details.textContent='保留：'+Math.max(0,m.width_mm-l-r).toFixed(1)+' × '+Math.max(0,m.height_mm-t-b).toFixed(1)+' mm';
    }
    if(ui.action==='split'){
      const vertical=values.axis!=='horizontal';ui.cuts.sort((a,b)=>a-b);
      for(let i=0;i<ui.cuts.length;i++){
        const line=el('div',undefined,ui.layers,'pdf-split-line '+(vertical?'vertical':'horizontal'));line.style[vertical?'left':'top']=ui.cuts[i]*100+'%';
        const handle=el('span',String(i+1),line);handle.onpointerdown=line.onpointerdown=e=>{e.preventDefault();e.stopPropagation();ui.cutIndex=i;dragCut(e,ui,i);};
      }
      if(ui.cutList){ui.cutList.replaceChildren();ui.cuts.forEach((c,i)=>{const o=el('option','切线 '+(i+1)+'　'+(c*100).toFixed(1)+'%',ui.cutList);o.value=i;});ui.cutList.value=Math.min(ui.cutIndex,ui.cuts.length-1);}
      ui.layers.onclick=e=>{if(e.target!==ui.layers||ui.cuts.length>=3)return;const r=ui.holder.getBoundingClientRect(),v=vertical?(e.clientX-r.left)/r.width:(e.clientY-r.top)/r.height;if(v>.03&&v<.97&&!ui.cuts.some(c=>Math.abs(c-v)<.03)){ui.cuts.push(v);overlay(ui);}};
      ui.details.textContent=(vertical?'从右到左':'从上到下')+'，每页拆为 '+(ui.cuts.length+1)+' 页';
    }else ui.layers.onclick=null;
  }
  function dragCrop(event,ui,handle){
    event.preventDefault();const rect=ui.holder.getBoundingClientRect(),m=ui.measure,v=ui.values.crop;
    const old={left:Number(v.left)||0,right:Number(v.right)||0,top:Number(v.top)||0,bottom:Number(v.bottom)||0},start={x:event.clientX,y:event.clientY};
    const move=e=>{const dx=(e.clientX-start.x)/rect.width*m.width_mm,dy=(e.clientY-start.y)/rect.height*m.height_mm,n={...old};
      if(handle==='move'){const x=Math.max(-old.left,Math.min(old.right,dx)),y=Math.max(-old.top,Math.min(old.bottom,dy));n.left+=x;n.right-=x;n.top+=y;n.bottom-=y;}
      else{if(handle.includes('w'))n.left=Math.max(0,Math.min(m.width_mm-old.right-1,old.left+dx));if(handle.includes('e'))n.right=Math.max(0,Math.min(m.width_mm-old.left-1,old.right-dx));if(handle.includes('n'))n.top=Math.max(0,Math.min(m.height_mm-old.bottom-1,old.top+dy));if(handle.includes('s'))n.bottom=Math.max(0,Math.min(m.height_mm-old.top-1,old.bottom-dy));}
      for(const [key,value]of Object.entries(n)){v[key]=value.toFixed(1);ui.form.querySelector('[name='+key+']').value=v[key];}overlay(ui);};
    pointerDrag(event,ui.holder,move);
  }
  function dragCut(event,ui,index){const rect=ui.holder.getBoundingClientRect(),vertical=ui.values.split.axis!=='horizontal';pointerDrag(event,ui.holder,e=>{const v=vertical?(e.clientX-rect.left)/rect.width:(e.clientY-rect.top)/rect.height,low=index?ui.cuts[index-1]+.03:.03,high=index<ui.cuts.length-1?ui.cuts[index+1]-.03:.97;ui.cuts[index]=Math.max(low,Math.min(high,v));overlay(ui);});}
  function pointerDrag(event,holder,move){try{holder.setPointerCapture(event.pointerId);}catch(e){}document.addEventListener('pointermove',move);const end=()=>{document.removeEventListener('pointermove',move);document.removeEventListener('pointerup',end);document.removeEventListener('pointercancel',end);try{holder.releasePointerCapture(event.pointerId);}catch(e){}};document.addEventListener('pointerup',end,{once:true});document.addEventListener('pointercancel',end,{once:true});}
  async function execute(ui){
    if(busy)return;
    if(window.__mikeOcrStartInFlight||window.__mikeQuickOcrBusy||ocrAbortController)throw new Error('请等待OCR/AI任务完成后编辑PDF');
    const request={...ui.values[ui.action],action:ui.action,cuts:ui.cuts};
    if(ui.pageSpec)request.pages=ui.pageSpec();
    if(ui.action==='fragment'){await exportPdf(request.pages,ui);return;}
    if(ui.action==='delete'&&!confirm('确认删除所选页面？原文件不会被覆盖，完成后需另存修改后的PDF。'))return;
    const oldFile=state.file,oldInfo={...state.info},oldPage=page(),caches=snapshot();let foreign=null;
    busy=true;ui.root.querySelectorAll('button,input,select').forEach(n=>n.disabled=true);refreshMenu();
    try{
      if(ui.action==='insert'){
        const sourceMode=ui.values.insert.source_mode||'file';request.source_mode=sourceMode;
        if(sourceMode==='file'){if(!ui.foreignFile)throw new Error('请选择来源PDF');foreign=await upload(ui.foreignFile,t=>message(ui,t));request.source_id=foreign.id;}
      }
      message(ui,'正在编辑PDF，请稍候…');
      const info=await api().pdf_edit_apply(state.id,oldInfo.revision,request);
      if(!info.changed){message(ui,'参数未改变PDF，未产生修改');return;}
      try{
        const file=await readFile(info,t=>message(ui,t)),mapped=info.mapping.indexOf(oldPage)+1,target=mapped||Math.min(oldPage,info.pages);
        await loadFile(file,target,caches,info);state.info=info;ui.previewPage.value=target;
      }catch(e){await api().pdf_edit_rollback(state.id,oldInfo.revision);state.info=oldInfo;await loadFile(oldFile,oldPage,caches,oldInfo);throw e;}
      await api().pdf_edit_release(state.id,oldInfo.revision);
      message(ui,actions[ui.action]+'完成，原文件未覆盖；请导出修改后的PDF。');
      showToast('PDF已修改，请通过“导出修改后的PDF”另存','success');
      await preview(ui);
    }catch(e){message(ui,err(e),true);}
    finally{if(foreign)await api().pdf_edit_close(foreign.id).catch(()=>{});busy=false;ui.root.querySelectorAll('button,input,select').forEach(n=>n.disabled=false);updateHeader(ui);refreshMenu();}
  }
  function build(root,initial){
    root.replaceChildren();const ui={root,values:{},cuts:[.5],cutIndex:0,previewToken:0,action:initial};
    const header=el('header',undefined,root);el('h2','PDF页面编辑',header);button(header,'关闭',()=>{if(!busy){modal.remove();modal=null;}});
    const title=el('div',undefined,root,'pdf-document');const name=el('strong',state.info.name,title);name.title=state.info.name;ui.summary=el('span','',title);
    ui.tabs=el('nav',undefined,root,'pdf-edit-tabs');ui.tabs.setAttribute('aria-label','PDF页面编辑操作');
    Object.entries(actions).forEach(([key,text])=>{const b=button(ui.tabs,text,()=>form(ui,key));b.dataset.action=key;});
    const content=el('div',undefined,root,'pdf-editor-content');ui.form=el('section',undefined,content,'pdf-editor-fields');
    const right=el('aside',undefined,content,'pdf-editor-preview');el('strong','PDF页面预览（只读）',right);
    const pager=el('div',undefined,right,'pdf-preview-pager');button(pager,'上一页',()=>{ui.previewPage.value=Math.max(1,Number(ui.previewPage.value)-1);preview(ui);});ui.previewPage=el('input',undefined,pager);ui.previewPage.type='number';ui.previewPage.min=1;ui.previewPage.value=page();ui.previewPage.setAttribute('aria-label','PDF预览页码');ui.previewPage.onchange=()=>preview(ui);button(pager,'下一页',()=>{ui.previewPage.value=Math.min(state.info.pages,Number(ui.previewPage.value)+1);preview(ui);});
    ui.stage=el('div',undefined,right,'pdf-preview-stage');ui.holder=el('div',undefined,ui.stage,'pdf-preview-image-holder');ui.image=el('img',undefined,ui.holder);ui.image.alt='PDF页面只读预览';ui.image.draggable=false;ui.layers=el('div',undefined,ui.holder,'pdf-preview-layers');ui.details=el('p','',right,'pdf-preview-details');
    const footer=el('div',undefined,root,'pdf-editor-footer');ui.status=el('span','原文件保持不变，所有修改仅在编辑副本中进行。',footer,'pdf-editor-status');
    const controls=el('div',undefined,footer);ui.export=button(controls,'导出修改后的PDF…',()=>exportPdf(null,ui));ui.execute=button(controls,'执行操作',()=>execute(ui));ui.execute.className='pdf-primary';
    form(ui,initial);updateHeader(ui);preview(ui);new ResizeObserver(()=>{if(modal)overlay(ui);}).observe(ui.stage);return ui;
  }
  async function open(action){
    if(busy)return;
    closeMenus();if(!isPdf())throw new Error('请先打开PDF文档');
    if(modal)modal.remove();modal=el('div',undefined,document.body,'quick-ocr-backdrop pdf-editor-backdrop');
    const root=el('section',undefined,modal,'quick-ocr-settings pdf-editor-modal');root.setAttribute('role','dialog');root.setAttribute('aria-modal','true');root.setAttribute('aria-label','PDF页面编辑');
    const head=el('header',undefined,root);el('h2','PDF页面编辑',head);const close=button(head,'关闭',()=>{if(!busy){modal.remove();modal=null;}});const status=el('p','正在准备PDF…',root);
    busy=true;close.disabled=true;
    try{await ensure(t=>status.textContent=t);busy=false;build(root,action);}
    catch(e){status.textContent=err(e);close.disabled=false;busy=false;}
    finally{refreshMenu();}
  }
  function showSubmenu(){
    clearTimeout(closeTimer);refreshMenu();if(group.getAttribute('aria-disabled')==='true')return;
    document.querySelector('.ocr-selection-submenu')?.classList.add('hidden');
    submenu.classList.remove('hidden');submenu.style.display='block';const rect=group.getBoundingClientRect();
    submenu.style.left=(rect.right+submenu.offsetWidth+6<innerWidth?rect.right-2:Math.max(4,rect.left-submenu.offsetWidth+2))+'px';submenu.style.top=Math.max(4,Math.min(rect.top,innerHeight-submenu.offsetHeight-6))+'px';
  }
  function installSelectionSubmenu(menu){
    const first=menu.querySelector('[onclick="startRegionOcr()"]'),end=menu.querySelector('[onclick="cancelCenterlineMarks()"]');
    if(!first||!end)return;
    const separator=end.previousElementSibling,entry=el('div',undefined,undefined,'ocr-context-menu-item pdf-page-edit-group ocr-selection-group');
    entry.setAttribute('role','menuitem');entry.setAttribute('aria-haspopup','menu');entry.tabIndex=0;
    el('i',undefined,entry,'fas fa-object-group');el('span','选区OCR',entry);el('span','›',entry,'pdf-submenu-arrow');menu.insertBefore(entry,first);
    const popup=el('div',undefined,document.body,'ocr-context-menu hidden pdf-page-submenu ocr-selection-submenu');popup.setAttribute('role','menu');popup.setAttribute('aria-label','选区OCR');
    let node=first,timer;
    while(node&&node!==separator){const next=node.nextElementSibling;popup.appendChild(node);if(node.classList.contains('ocr-context-menu-item')){node.setAttribute('role','menuitem');node.tabIndex=0;node.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();e.currentTarget.click();}};}node=next;}
    const items=()=>[...popup.querySelectorAll('[role=menuitem]')].filter(n=>getComputedStyle(n).display!=='none');
    const show=()=>{
      clearTimeout(timer);submenu?.classList.add('hidden');popup.classList.remove('hidden');
      const r=entry.getBoundingClientRect();popup.style.left=(r.right+popup.offsetWidth+6<innerWidth?r.right-2:Math.max(4,r.left-popup.offsetWidth+2))+'px';popup.style.top=Math.max(4,Math.min(r.top,innerHeight-popup.offsetHeight-6))+'px';
    };
    const hide=()=>popup.classList.add('hidden');
    entry.onmouseenter=show;entry.onclick=e=>{e.stopPropagation();show();};entry.onmouseleave=()=>timer=setTimeout(hide,160);
    popup.onmouseenter=()=>clearTimeout(timer);popup.onmouseleave=()=>timer=setTimeout(hide,160);
    entry.onkeydown=e=>{if(['ArrowRight','Enter',' '].includes(e.key)){e.preventDefault();show();items()[0]?.focus();}};
    popup.addEventListener('keydown',e=>{const nodes=items(),i=nodes.indexOf(document.activeElement);if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();nodes[(i+(e.key==='ArrowDown'?1:-1)+nodes.length)%nodes.length]?.focus();}else if(e.key==='Escape'||e.key==='ArrowLeft'){hide();entry.focus();}});
    document.addEventListener('click',hide);menu.addEventListener('scroll',hide);
    new MutationObserver(()=>{if(menu.classList.contains('hidden')||menu.style.display==='none')hide();}).observe(menu,{attributes:true,attributeFilter:['class','style']});
  }
  function init(){
    const menu=document.getElementById('ocrLeftContextMenu');if(!menu)return;
    installSelectionSubmenu(menu);
    const centerlineItem=menu.querySelector('[onclick="cancelCenterlineMarks()"]');
    const anchor=centerlineItem&&centerlineItem.previousElementSibling&&centerlineItem.previousElementSibling.classList.contains('ocr-context-menu-sep')?centerlineItem.previousElementSibling:centerlineItem;
    const menuSep=el('div',undefined,menu,'ocr-context-menu-sep');group=el('div',undefined,menu,'ocr-context-menu-item pdf-page-edit-group');group.setAttribute('role','menuitem');group.tabIndex=0;group.setAttribute('aria-haspopup','menu');
    el('i',undefined,group,'fas fa-file-pdf');el('span','PDF页面编辑',group);el('span','›',group,'pdf-submenu-arrow');
    exportItem=el('div',undefined,menu,'ocr-context-menu-item');exportItem.setAttribute('role','menuitem');exportItem.tabIndex=0;el('i',undefined,exportItem,'fas fa-file-export');el('span','导出修改后的PDF',exportItem);
    if(anchor){menu.insertBefore(menuSep,anchor);menu.insertBefore(group,anchor);menu.insertBefore(exportItem,anchor);}
    submenu=el('div',undefined,document.body,'ocr-context-menu hidden pdf-page-submenu');submenu.setAttribute('role','menu');
    Object.entries(actions).forEach(([key,title])=>{const item=el('button',title,submenu,'ocr-context-menu-item');item.type='button';item.setAttribute('role','menuitem');item.onclick=e=>{e.stopPropagation();open(key).catch(error=>showToast(err(error),'error'));};});
    group.onmouseenter=showSubmenu;group.onclick=e=>{e.stopPropagation();showSubmenu();};group.onmouseleave=()=>{closeTimer=setTimeout(()=>submenu.classList.add('hidden'),160);};submenu.onmouseenter=()=>clearTimeout(closeTimer);submenu.onmouseleave=()=>{closeTimer=setTimeout(()=>submenu.classList.add('hidden'),160);};
    group.onkeydown=e=>{if(['ArrowRight','Enter',' '].includes(e.key)){e.preventDefault();showSubmenu();submenu.querySelector('button').focus();}};
    submenu.onkeydown=e=>{const items=[...submenu.querySelectorAll('button')],i=items.indexOf(document.activeElement);if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();items[(i+(e.key==='ArrowDown'?1:-1)+items.length)%items.length].focus();}else if(e.key==='Escape'||e.key==='ArrowLeft'){submenu.classList.add('hidden');group.focus();}};
    exportItem.onclick=()=>{if(exportItem.getAttribute('aria-disabled')!=='true')exportPdf(null).catch(e=>showToast(err(e),'error'));};exportItem.onkeydown=e=>{if(e.key==='Enter')exportItem.click();};
    document.addEventListener('click',()=>submenu.classList.add('hidden'));
    new MutationObserver(()=>{if(menu.classList.contains('hidden')||menu.style.display==='none')submenu.classList.add('hidden');}).observe(menu,{attributes:true,attributeFilter:['class','style']});
    menu.addEventListener('scroll',()=>submenu.classList.add('hidden'));
    refreshMenu();
  }
  window.mikePdfEditor={open,refreshMenu,beforeFileChange,hasUnsaved:()=>!!(state&&state.info.unsaved)};
  document.readyState==='loading'?document.addEventListener('DOMContentLoaded',init):init();
})();
