/**
 * @fileoverview 服务版资料中心。所有业务文本经转义后展示，原件按固定版本定位。
 * @typedef {{id:number,document_id:number,code:string,filename:string,discipline:string,
 *   status:string,stage:string,source:string,revision:string,owner:string,kind:string,
 *   date:string,current:boolean,ready:boolean,problems:string[],version_count:number,
 *   chunk_count:number,sha256:string}} Version
 * @typedef {{id:number,version_id:number,page:?number,ifc_id:?string,topic:string,
 *   storey:?string,text:string,extraction:string}} Piece
 * @typedef {{version_id:number,chunk_id:number,code:string,filename:string,revision:string,
 *   status:string,topic:string,excerpt:string,excerpt_start:number,score:number,page:?number,ifc_id:?string,
 *   storey:?string,discipline:string,source:string}} Evidence
 * @typedef {{documents:number,ready:number,chunks:number,review:number,
 *   model_available:boolean,embeddings_available:boolean,embedding_mode:string,pending_vectors:number}} Overview
 * @typedef {{issue_id:string,description:string,status:string}} Problem
 */
(() => {
  'use strict';
  const statusNames = {Draft:'草稿',Approved:'已批准','For Coordination':'协调用',
    Superseded:'已替代',Archived:'已归档'};
  const methods = {keyword:'全文检索', tfidf:'本地 TF-IDF', hybrid:'本地混合排序'};
  const formats = {pdf:'PDF',ifc:'IFC',json:'空间清单',xlsx:'构件属性表'};
  /** @type {Version[]} */
  let documents = [];
  /** @type {Piece[]} */
  let visibleParts = [];
  /** @type {Overview} */
  let overview;
  let view = 'files';
  let epoch = 0;
  let queryId = 0;
  const mode = document.querySelector('.user .mode');

  /**
   * @template T
   * @param {string} path
   * @param {string} [method]
   * @param {object|FormData} [payload]
   * @return {Promise<T>}
   */
  async function api(path, method='GET', payload) {
    const json = payload && !(payload instanceof FormData);
    const res = await fetch('/api/v1' + path, {method, cache:'no-store',mode:'same-origin',
      headers:{...(json?{'Content-Type':'application/json'}:{}),'X-Data-Level':sessionStorage.getItem('sendLevel')||'internal'},
      body:json ? JSON.stringify(payload) : payload});
    const data = await res.json().catch(() => null);
    if (!res.ok || data === null) {
      const detail = data?.detail;
      throw new Error(Array.isArray(detail) ? detail[0]?.msg : detail || '服务暂时不可用，请重试');
    }
    return data;
  }
  // 变更申请共用同源请求、文件上传和错误处理。
  window.workbenchApi=api;

  /** @param {Record<string,string>} items @param {string} [chosen] @return {string} */
  function options(items, chosen='') {
    return Object.entries(items).map(([id,name]) =>
      `<option value="${safe(id)}" ${chosen===id?'selected':''}>${safe(name)}</option>`).join('');
  }

  /** @param {Version} file @return {string} */
  function badge(file) {
    const state = file.current ? '在用' : file.ready ? '历史' :
      ['Superseded','Archived'].includes(file.status) ? statusNames[file.status] : '待检查';
    return `<span class="kb-state ${file.current?'live':state==='待检查'?'warn':''}">${state}</span>`;
  }

  /** @param {number} id @param {?number} [number] @param {string} [title] @return {string} */
  function original(id,number=null,title='查看原件') {
    return `<a class="kb-link" target="_blank" rel="noopener" href="/api/v1/document-versions/${id}/preview${number?'#page='+number:''}">${title}</a>`;
  }

  /** @param {Piece|Evidence} item @return {string} */
  function locator(item) {
    return item.page ? '第 '+item.page+' 页' : safe((item.storey || '楼层未提供')+' · '+item.ifc_id);
  }

  /** @param {Evidence[]} hits @return {string} */
  function results(hits) {
    return hits.map((hit,index) => `<article class="kb-result">
      <div class="kb-line"><strong>[${index+1}] ${safe(hit.filename)}</strong>
        <span class="kb-state live">${statusNames[hit.status]}</span></div>
      <small>${safe(hit.code)} · ${safe(hit.revision)} · ${locator(hit)} · ${safe(hit.topic)} · ${safe(hit.source)}</small>
      <p>${safe(hit.excerpt)}</p>
      <div class="kb-line"><small>排序分数 ${Number(hit.score).toPrecision(3)}</small>
        ${original(hit.version_id,hit.page,hit.page?'查看原文':'下载原件')}
        <button type="button" class="kb-link" data-k="link" data-id="${hit.chunk_id}" data-offset="${hit.excerpt_start}">关联问题</button></div></article>`
    ).join('') || '<div class="empty">没有匹配的有效依据。请调整关键词或检查资料版本。</div>';
  }

  /** @return {void} */
  function filesTable() {
    const panel = document.getElementById('kb-files');
    if (!panel) return;
    const filters = new FormData(document.getElementById('kb-filter'));
    const keyword = String(filters.get('keyword')).trim().toLowerCase();
    const rows = documents.filter(file =>
      [file.filename,file.code,file.owner].join(' ').toLowerCase().includes(keyword) &&
      ['discipline','status','kind'].every(field => !filters.get(field) || filters.get(field)===file[field]));
    panel.innerHTML = rows.map(file => `<div class="kb-file">
      <div class="kb-name"><span class="kb-format">${formats[file.kind]}</span>
        <div><button class="kb-title" data-k="detail" data-id="${file.id}">${safe(file.filename)}</button>
        <small>${safe(file.code)} · ${safe(file.discipline||'未填专业')} · ${file.date}</small></div></div>
      <div><b>${safe(file.revision || '缺少版本号')}</b><small>${file.chunk_count} 个片段 · ${statusNames[file.status]}</small></div>
      ${badge(file)}
      <div class="kb-line"><button class="kb-link" data-k="detail" data-id="${file.id}">查看</button>
        <button class="kb-link" data-k="versions" data-id="${file.document_id}">版本 (${file.version_count})</button></div>
      </div>`).join('') || `<div class="kb-empty">${icon('page')}<h3>${documents.length?'没有符合条件的资料':'上传第一份工程资料'}</h3>
        <p>${documents.length?'试试其他专业或状态。':'可上传 PDF、IFC 模型或预提取的空间清单。资料通过检查后即可检索和引用。'}</p>
        ${documents.length?'':'<button class="btn primary" data-k="new">上传资料</button>'}</div>`;
  }

  /** @return {Promise<void>} */
  async function paint() {
    const ticket=++epoch;
    const body=document.getElementById('kb-content');
    if (!body) return;
    try {
      const [stats, list, health] = await Promise.all([api('/knowledge/statistics'),api('/documents'),api('/health')]);
      if (!body.isConnected || ticket!==epoch) return;
      documents=list;
      overview=stats;
      mode.textContent=health.demo?'演示库':'项目库';
      document.getElementById('kb-origin').textContent=health.demo?'本机演示库 · 文件持久保存':'项目库 · 文件持久保存';
      const disciplines = Object.fromEntries([...new Set(list.map(f=>f.discipline).filter(Boolean))].map(d=>[d,d]));
      const filters = `<select name="discipline" aria-label="专业"><option value="">全部专业</option>${options(disciplines)}</select>
        <select name="kind" aria-label="类型"><option value="">全部类型</option>${options(formats)}</select>`;
      const metrics = [['资料总数',stats.documents],['在用版本',stats.ready],['可检索片段',stats.chunks],['最新版本待检查',stats.review]];
      body.innerHTML = `<div class="kb-metrics">${metrics.map(([label,n]) =>
        `<div class="panel"><span>${label}</span><b>${n}</b></div>`).join('')}</div>
        <section class="panel kb-panel"><div class="kb-line kb-bar">
          <div class="tabs"><button data-k="files" aria-pressed="${view==='files'}">资料目录</button>
          <button data-k="search" aria-pressed="${view==='search'}">资料检索</button></div>
          <button class="kb-link" data-k="models">模型管理</button>
          <span class="kb-hint">语义索引待同步 ${stats.pending_vectors||0} 份资料</span>
          <button class="kb-link" data-k="reindex">重建索引</button>
          ${stats.embeddings_available?'<button class="kb-link" data-k="vectors">生成语义索引</button>':''}</div>
          ${view==='files'?`<form id="kb-filter" class="kb-line kb-controls">
            <input type="search" name="keyword" aria-label="筛选资料" placeholder="搜索文件名、资料编号或负责人">
            ${filters}<select name="status" aria-label="资料状态"><option value="">全部状态</option>${options(statusNames)}</select></form>
            <p class="kb-hint">每份资料显示最新上传的版本。点击「版本」查看当前在用的原件。</p><div id="kb-files"></div>`:
          `<form id="kb-search"><div class="kb-line kb-controls">
            <input required maxlength="500" name="query" type="search" aria-label="检索内容" placeholder="输入关键词或问题，如地下车库的净高要求">
            <button class="btn primary" type="submit">检索</button><button class="btn" type="submit" value="ask">依据问答</button></div>
            <div class="kb-line kb-controls">${filters}
            <select name="status" aria-label="检索状态"><option value="">全部可用状态</option>${options({Approved:'已批准','For Coordination':'协调用'})}</select>
            <select name="mode" aria-label="检索方法">${options(stats.embeddings_available ?
              {...methods,vector:stats.embedding_mode==='local'?'本地语义检索':'语义检索（发送查询）',
                semantic:stats.embedding_mode==='local'?'本地语义混合':'语义混合（发送查询）'}:methods)}</select>
            <label>返回 <input name="top_k" type="number" value="5" min="1" max="30"> 条</label>
            ${stats.model_available?'<label><input type="checkbox" name="use_model"> 将问题与摘录发送给模型整理</label>':''}</div></form>
            <p class="kb-hint">仅检索当前在用且通过资料检查的版本。默认在本机处理，回答附带原文位置。
              ${stats.model_available?'':'模型问答未启用，依据问答显示原文摘录。'}
              ${stats.embeddings_available?'':'语义检索未配置，可用本地检索。'}</p>
            <div id="kb-hits" aria-live="polite" class="kb-hint"></div>`}
        </section>`;
      const form = body.querySelector('#kb-filter');
      if (form) {
        form.oninput=filesTable;
        form.onsubmit=e=>e.preventDefault();
        filesTable();
      } else {
        body.querySelector('#kb-search').onsubmit=runQuery;
      }
    } catch (error) {
      if (ticket===epoch) body.innerHTML=`<p role="alert" class="error">${safe(error.message)}</p>`;
    }
  }

  /** @param {SubmitEvent} event @return {Promise<void>} */
  async function runQuery(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const ticket = ++queryId;
    const values=Object.fromEntries(new FormData(form));
    const ask=event.submitter?.value==='ask';
    const target=document.getElementById('kb-hits');
    const payload={query:values.query, top_k:Number(values.top_k),discipline:values.discipline||null,
      kind:values.kind||null,status_in:values.status?[values.status]:null,mode:values.mode};
    if (ask) payload.use_model=!!values.use_model;
    target.className='';
    target.textContent='正在检索有效资料…';
    try {
      const data=await api(ask?'/knowledge/ask':'/knowledge/search','POST',payload);
      if (ticket!==queryId || !target.isConnected) return;
      target.innerHTML=ask ? `<section class="kb-answer"><b>${safe(data.method)}</b><p>${safe(data.answer)}</p></section>`+
        (data.citations.length?results(data.citations):'') : results(data);
    } catch (error) {
      if (ticket===queryId) target.textContent=error.message;
    }
  }

  /** @param {Version|null} file @param {boolean} edit @return {void} */
  function upload(file=null,edit=false) {
    const today = new Date();
    const date = new Date(today.getTime()-today.getTimezoneOffset()*60000).toISOString().slice(0,10);
    const fields = [
      ['code','资料编号',file?.code||'','如 A-001'],['revision','版本号',edit?file.revision:'','如 V1'],
      ['discipline','所属专业',file?.discipline||'','如 建筑'],['stage','项目阶段',file?.stage||'','如 施工图'],
      ['source','资料来源',file?.source||'','如 设计院'],['owner','负责人',file?.owner||'','登记人姓名']
    ];
    show(edit?'核验资料':file?'上传新版本':'上传资料',`<form id="kb-upload" class="kb-form">
      ${edit?`<p>${safe(file.filename)}</p>`:`<label>选择 PDF、IFC、构件属性 XLSX 或空间清单 JSON（上限 32 MiB）
        <input name="file" type="file" accept=".pdf,.ifc,.json,.xlsx" required></label>`}
      <div class="kb-pair">${fields.map(([key,label,value,hint])=>`<label>${label}
        <input name="${key}" value="${safe(value)}" placeholder="${hint}" maxlength="${key==='revision'?64:80}"
        ${(key==='code'&&file)||(key==='revision'&&edit&&file.revision)?'readonly':''} ${key==='code'?'required':''}></label>`).join('')}
        <label>文件日期<input name="date" type="date" value="${edit?file.date:date}" required></label>
        <label>资料状态<select name="status">${options(statusNames,edit?file.status:'Draft')}</select></label>
      </div>
      ${!edit&&overview?.model_available?'<label><input type="checkbox" name="vision">登记扫描草稿，分级后再到详情中识别</label>':''}
      <div class="note">仅「已批准」与「协调用」且资料齐全的版本会成为在用版本，替换先前依据。草稿可稍后补全。</div>
      <p class="error" role="alert"></p>
      <div class="bottom"><button class="btn primary" type="submit">${edit?'保存并核验':'上传并解析'}</button></div></form>`);
    const form=content.querySelector('form');
    form.onsubmit=async event=>{
      event.preventDefault();
      const button=form.querySelector('button');
      button.disabled=true;
      const label=button.textContent;
      button.textContent='正在处理…';
      const data=new FormData(form);
      if (file) data.delete('code');
      try {
        const item=edit ? await api('/document-versions/'+file.id,'PATCH',Object.fromEntries(data)):
          await api(file?'/documents/'+file.document_id+'/versions':'/documents/upload','POST',data);
        if (modal.open && form.isConnected) await detail(item.id);
        await paint();
      } catch(error) {
        form.querySelector('.error').textContent=error.message;
      } finally {
        button.disabled=false;
        button.textContent=label;
      }
    };
  }

  /** @param {number} id @return {Promise<void>} */
  async function versions(id) {
    /** @type {Version[]} */
    const list=await api('/documents/'+id+'/versions');
    show(list[0].code+' · 版本记录',`<p>各版本独立留存，只有在用版本参与检索。</p>
      ${list.map(file=>`<button class="kb-version" data-k="detail" data-id="${file.id}">
        <span><b>${safe(file.revision||'未填版本')} · ${safe(file.filename)}</b>
          <small>${file.date} · ${safe(file.owner||'未填负责人')} · ${statusNames[file.status]}</small></span>
        ${badge(file)}</button>`).join('')}
      <div class="bottom"><button class="btn primary" data-k="version" data-id="${list[0].id}">上传新版本</button></div>`);
  }

  /** @param {number} id @param {number} [offset] @return {Promise<void>} */
  async function detail(id,offset=0) {
    /** @type {[Version,Piece[]]} */
    const [file,parts]=await Promise.all([api('/document-versions/'+id+'/readiness'),
      api('/document-versions/'+id+'/chunks?limit=15&offset='+offset)]);
    visibleParts=parts;
    show(file.filename,`<section class="kb-detail">
      <div class="kb-line">${badge(file)}<strong>${safe(file.code)} · ${safe(file.revision||'未填版本')}</strong>
      ${original(id,null,file.kind==='pdf'?'查看 PDF':'下载原件')}</div>
      <p>${safe(file.discipline)} · ${safe(file.stage)} · ${statusNames[file.status]} · ${file.date}</p>
      <p>来源　${safe(file.source||'待补全')}　负责人　${safe(file.owner||'待补全')}</p>
      <small>SHA-256 · ${safe(file.sha256)}</small>
      <div class="note">${file.ready?(file.current?'检查通过，已纳入检索。':'检查通过，历史版本不参与检索。'):file.problems.map(safe).join('<br>')}</div>
      <div class="kb-line kb-actions"><button class="kb-link" data-k="edit" data-id="${id}">核验资料</button>
      <button class="kb-link" data-k="versions" data-id="${file.document_id}">版本记录</button>
      <button class="kb-link" data-k="parse" data-id="${id}">重新解析</button>
      ${overview?.model_available && file.kind==='pdf'?`<button class="kb-link" data-k="vision" data-id="${id}">识别扫描页</button>`:''}
      <button class="btn primary" data-k="version" data-id="${id}">上传新版本</button></div>
      <h3>原文与空间 · 共 ${file.chunk_count} 个片段</h3>
      ${parts.map(part=>`<article class="kb-result"><strong>${locator(part)} · ${safe(part.topic)}</strong>
        <small>${safe(part.extraction)}</small><p>${safe(part.text || '未提取到可用文本')}</p>
        <div class="kb-line">${part.page?original(id,part.page,'查看原页'):''}
        <button class="kb-link" data-k="edit-text" data-id="${part.id}" data-version="${id}">核对文字</button>
        ${overview?.model_available && part.page && (!part.text.trim() || part.extraction.includes('gpt-6.1-terra'))?
          `<button class="kb-link" data-k="recognize-page" data-id="${part.id}" data-version="${id}">识别本页</button>`:''}
        ${file.current?`<button class="kb-link" data-k="link" data-id="${part.id}">关联问题</button>`:''}</div></article>`).join('')}
      <div class="kb-line">${offset?`<button class="btn" data-k="detail" data-id="${id}" data-skip="${offset-15}">上一组</button>`:''}
      ${offset+15<file.chunk_count?`<button class="btn" data-k="detail" data-id="${id}" data-skip="${offset+15}">下一组</button>`:''}</div>
      </section>`);
  }

  /** @param {number} version @param {number} chunk @return {void} */
  function editText(version,chunk) {
    const part=visibleParts.find(item=>item.id===chunk);
    if (!part) return;
    show('核对识别文字',`<form class="kb-form"><p>保存后版本转为草稿，需要重新核验发布。</p>
      <div class="kb-compare">${part.page?`<div><b>原始页面</b>
        <iframe title="原始 PDF 第 ${part.page} 页" src="/api/v1/document-versions/${version}/preview#page=${part.page}"></iframe></div>`:''}
      <label>识别文字<textarea name="text" rows="16" maxlength="150000" required>${safe(part.text)}</textarea></label></div>
      <p role="alert" class="error"></p><div class="bottom"><button class="btn primary">保存核对结果</button></div></form>`);
    const form=content.querySelector('form');
    form.onsubmit=async e=>{
      e.preventDefault();
      try {
        await api('/document-versions/'+version+'/chunks/'+chunk,'PATCH',{text:form.elements.text.value});
        await detail(version);
        await paint();
      } catch(error) {form.querySelector('.error').textContent=error.message;}
    };
  }

  /** @return {Promise<void>} */
  async function modelDialog() {
    const status=await api('/models/status');
    // 配置只读，业务请求由服务端按资料等级选择可用服务。
    const targets=[['外部',status.external],['私有',status.private],['向量',status.vector]]
      .filter(([,host])=>host).map(([type,host])=>type+' · '+safe(host)).join('、');
    show('模型管理',`<div class="kb-form">
      <p>文本模型 · ${safe(status.text.name)} · ${status.text.configured?'已配置':'未配置'}
        <button class="kb-link" data-k="test-text" ${status.probe?'':'disabled'}>测试</button></p>
      <p>图文模型 · ${safe(status.vision.name)} · ${status.vision.configured?'已配置':'未配置'}
        <button class="kb-link" data-k="test-vision" ${status.probe?'':'disabled'}>测试</button></p>
      <p>向量模型 · ${safe(status.embedding.name)} · ${status.embedding.configured?'已下载':'未下载'}
        <button class="kb-link" data-k="test-embedding">测试</button></p>
      <p>向量数据库 · Qdrant 本地模式 · ${status.qdrant.configured?'已启用':'未启用'}</p>
      <p>业务调用 · ${safe(status.guidance)}</p>
      <p>${status.probe?`文本和图文测试只向${status.probe==='private'?'私有服务':'外部服务'}发送固定样例，可能产生费用。`:''}测试结果可在「工程审查 → 模型调用记录」查看。</p>
      <p class="note" role="status" id="kb-test-result" hidden></p>
      <p>目标服务 · ${targets||'暂无远程服务'}${status.vector?' · '+safe(status.vector_model):''}</p>
      <p>模型配置并启用后可直接调用。服务端按实际资料等级和版本检查，内部资料${status.internal_external?'允许发送到外部服务':'仅限本地或私有服务'}。受限资料仅在本机处理。</p></div>`);
  }

  /** @param {number} chunk @param {number} offset @return {Promise<void>} */
  async function linkDialog(chunk,offset) {
    /** @type {Problem[]} */
    const list=await api('/issues');
    const allowed=list.filter(item=>item.status!=='Closed');
    show('关联协调问题',allowed.length?`<form id="kb-associate" class="kb-form">
      <label>选择未关闭问题<select name="issue">${allowed.map(item=>`<option value="${safe(item.issue_id)}">${safe(item.issue_id)} · ${safe(item.description)}</option>`).join('')}</select></label>
      <p>确认后将该片段作为问题依据。上传新版本时不会自动转移关联。</p>
      <p role="alert" class="error"></p><div class="bottom"><button type="submit" class="btn primary">确认关联</button></div></form>`:
      '<p>暂无未关闭问题，请先在「设计协调」中导入问题。</p>');
    const form=content.querySelector('form');
    if (form) form.onsubmit=async e=>{
      e.preventDefault();
      try {
        await api('/issues/'+encodeURIComponent(form.elements.issue.value)+'/documents','POST',{chunk_id:chunk,excerpt_start:offset});
        modal.close();
        toast('已关联问题，后续周报将引用此依据');
        window.dispatchEvent(new Event('knowledge:linked'));
      } catch (error) {
        form.querySelector('.error').textContent=error.message;
      }
    };
  }

  /** 供协调页面发起检索，只在点击确认后写入链接。 @param {string} issue @param {string} query @return {Promise<void>} */
  async function manage(issue,query) {
    const path='/issues/'+encodeURIComponent(issue)+'/documents';
    /** @type {Piece[]} */
    const links=await api(path);
    const linked=await Promise.all(links.map(async item=>{
      const version=await api('/document-versions/'+item.version_id+'/readiness');
      return `<div class="kb-result">${badge(version)} ${safe(version.filename)} · ${safe(version.revision)} · ${locator(item)}
        <div class="kb-line">${original(item.version_id,item.page)}
        <button class="kb-link" data-unlink="${item.id}">解除关联</button></div></div>`;
    }));
    show(issue+' · 资料依据',`<div id="kb-manage">${linked.join('')||'<p>尚未关联片段。以下内容为检索建议，请核对后再确认。</p>'}
      <form class="kb-line kb-controls"><input required maxlength="500" type="search" aria-label="查找依据" value="${safe(query.slice(0,500))}">
      <button class="btn primary" type="submit">查找依据</button></form>
      <p role="alert" class="error"></p><div id="kb-suggest"></div></div>`);
    const box=content.querySelector('#kb-manage');
    const target=box.querySelector('#kb-suggest');
    const field=box.querySelector('input');
    let latest=0;
    /** @return {Promise<void>} */
    async function suggest() {
      const ticket=++latest;
      try {
        const hits=await api('/knowledge/search','POST',{query:field.value});
        if (ticket!==latest) return;
        target.innerHTML=results(hits.filter(hit=>!links.some(l=>l.id===hit.chunk_id)));
        target.querySelectorAll('[data-k="link"]').forEach(button=>{
          button.removeAttribute('data-k');
          button.dataset.attach=button.dataset.id;
          button.textContent='确认关联';
        });
      } catch(error) {target.textContent=error.message;}
    }
    box.querySelector('form').onsubmit=e=>{e.preventDefault();suggest();};
    box.onclick=async e=>{
      const button=e.target.closest('[data-unlink],[data-attach]');
      if (!button) return;
      button.disabled=true;
      try {
        const d=button.dataset;
        if (d.unlink) await api(path+'/'+d.unlink,'DELETE');
        else await api(path,'POST',{chunk_id:Number(d.attach),excerpt_start:Number(d.offset||0)});
        window.dispatchEvent(new Event('knowledge:linked'));
        if (box.isConnected && modal.open) await manage(issue,field.value);
      } catch(error) {
        box.querySelector('.error').textContent=error.message;
        button.disabled=false;
      }
    };
    if (field.value.trim()) await suggest();
  }

  /** @param {HTMLElement} button @return {Promise<void>} */
  async function handle(button) {
    const action=button.dataset.k;
    const id=Number(button.dataset.id);
    if (action==='files'||action==='search') {
      view=action;
      navigate('docs');
    } else if (action==='new') upload();
    else if (action==='detail') await detail(id,Number(button.dataset.skip||0));
    else if (action==='versions') await versions(id);
    else if (action==='models') await modelDialog();
    else if (action==='edit-text') editText(Number(button.dataset.version),id);
    else if (action==='recognize-page') {
      // 识别或刷新失败时恢复原标签，保留当前页供用户重试。
      const label=button.textContent;
      content.querySelector('[data-scan-error]')?.remove();
      button.textContent='识别中…';
      try {
        await api('/document-versions/'+Number(button.dataset.version)+'/chunks/'+id+'/recognize','POST');
        await detail(Number(button.dataset.version));
        await paint();
      } catch (error) {
        if (button.isConnected && modal.open) {
          const warning=document.createElement('p');
          warning.dataset.scanError='true';
          warning.setAttribute('role','alert');
          warning.className='error';
          warning.textContent=error.message+'。可重试或核对文字。';
          button.parentElement.after(warning);
        } else toast(error.message);
      } finally {
        button.textContent=label;
      }
    }
    else if (action==='test-text'||action==='test-vision'||action==='test-embedding') {
      const kind=action.substring(5);
      // 弹窗会遮挡后台提示，直接在测试按钮下方显示本次结果。
      const note=content.querySelector('#kb-test-result');
      // 串行执行固定样例，避免多个响应覆盖同一结果。
      const buttons=content.querySelectorAll('[data-k^="test-"]:enabled');
      buttons.forEach(el=>{el.disabled=true;});
      note.hidden=false;
      note.textContent='正在测试…';
      try {
        const result=await api('/models/'+kind+'/test','POST');
        note.textContent=result.success?'模型测试通过':'模型未返回结果，请重试';
      } catch(error) {
        note.textContent=error.message+'。请检查配置后重试。';
      } finally {
        buttons.forEach(el=>{el.disabled=false;});
      }
    }
    else if (action==='version'||action==='edit') {
      upload(await api('/document-versions/'+id+'/readiness'),action==='edit');
    } else if (action==='link') await linkDialog(id,Number(button.dataset.offset||0));
    else if (action==='manage') await manage(button.dataset.issue,button.dataset.query);
    else if (action==='parse'||action==='vision') {
      await api('/document-versions/'+id+'/parse?vision='+(action==='vision'),'POST');
      await detail(id);
      await paint();
    } else if (action==='reindex'||action==='vectors') {
      const data=await api('/knowledge/reindex?vectors='+(action==='vectors'),'POST');
      toast('已重建 '+data.chunks+' 个片段的索引'+(data.vectors?'，生成 '+data.vectors+' 个向量':''));
      await paint();
    }
  }

  document.addEventListener('click', async event=>{
    const button=event.target.closest('[data-k]');
    if (!button || button.disabled) return;
    button.disabled=true;
    try {await handle(button);} catch (error) {
      if (modal.open) {
        const warning=document.createElement('p');
        warning.className='error';
        warning.textContent=error.message;
        content.prepend(warning);
      } else toast(error.message);
    } finally {button.disabled=false;}
  });

  /** 卡片、搜索结果和点击跳转共用判断，避免把演示库中的真实功能标为未接入。
   * @param {number} index 智能体序号。
   * @return {boolean} 是否已接入服务。
   */
  function hasService(index) {
    return ['进度与质量','资料检索'].includes(agents[index]?.name)||Boolean(agents[index]?.service);
  }

  /** 标记只说明数据来源，保留演示操作和键盘导航。
   * @param {Element} target 入口或区域标题。
   * @param {string} [label] 狭窄处只显示图标。
   * @return {void}
   */
  function markDemo(target,label='演示') {
    const mark=document.createElement('i');
    mark.className='demo-mark';
    mark.title='仅供演示，未接入后端';
    mark.setAttribute('role','img');
    mark.setAttribute('aria-label',mark.title);
    mark.textContent=label?'🚫 '+label:'🚫';
    // 让列表末尾的跳转箭头保持右对齐。
    target.insertBefore(mark,target.querySelector(':scope > .ico:last-child'));
  }

  /** 只处理本次渲染的演示入口，避免给同名的周报复核、资料搜索打标。
   * @param {Element} root 刚绘制的页面、对话框或搜索结果。
   * @return {void}
   */
  function markEntries(root) {
    root.querySelectorAll('[data-agent]').forEach(button=>{
      if (!hasService(Number(button.dataset.agent))) markDemo(button);
    });
    root.querySelectorAll('[data-action="project"],[data-doc]').forEach(button=>markDemo(button,''));
    const project=root.querySelector('.name-line');
    if (project) markDemo(project,'示例项目');
    const footer=root.querySelector('.foot');
    if (footer) footer.textContent='标有 🚫 的内容仅供演示。协作申请和复核记录保存在当前项目库。';
  }

  // 在服务版中复用原导航和弹窗。独立 HTML 不加载本脚本，仍能离线展示。
  markEntries(app);
  const openDialog=window.show;
  /** @param {string} title @param {string} html @param {boolean} [gallery] @return {void} */
  window.show=(title,html,gallery=false)=>{
    openDialog(title,html,gallery);
    if (gallery || content.querySelector('[data-start],[data-action="new"],[data-action="project"]')) {
      markDemo(document.getElementById('dtitle'),'仅演示，未接入后端');
      markEntries(content);
      // 演示账号沿用离线模板，服务版的资料和周报实际会写入数据库。
      if (content.querySelector('[data-action="project"]')) {
        content.querySelector('h3+p').textContent='可提交设计变更申请、查阅分析结果和登记复核决定。演示账号不具备身份认证功能。';
        content.querySelector('.note').textContent='🚫 表示仅供演示。项目资料、协作任务和设计协调均已接入本机服务。';
      }
    }
  };
  const renderDemo=window.render;
  const agentDemo=window.agentDetail;
  /** @return {void} */
  window.render=()=>{
    renderDemo();
    if (page!=='docs') {
      markEntries(app);
      if (['#documents','#knowledge'].includes(location.hash)) {
        history.replaceState(null,'',location.pathname+location.search);
        mode.textContent='演示模式';
      }
      view='files';
      return;
    }
    history.replaceState(null,'',view==='search'?'#knowledge':'#documents');
    app.innerHTML=`<section class="kb-page"><div class="page-top">
      <div><div class="eyebrow" id="kb-origin">工程知识库</div><h1>${view==='files'?'项目资料':'资料检索'}</h1></div>
      <button class="btn" data-checks>工程审查</button>
      <button class="btn primary" data-k="new">${icon('plus')} 上传资料</button>
      </div><div id="kb-content" aria-live="polite"><p class="empty">正在读取资料…</p></div></section>`;
    paint();
  };
  /** @param {number} index @return {void} */
  window.agentDetail=index=>{
    if (agents[index]?.name==='进度与质量') return window.openSitePanel();
    if (agents[index]?.service) return window.openSpecialist(index);
    if (!hasService(index)) return agentDemo(index);
    view='search';
    navigate('docs');
  };
  document.querySelector('.nav [data-page="docs"]').addEventListener('click',()=>{view='files';});
  const localSearch=window.search;
  let timer=0;
  /** 顶部同时搜索已载入的协作任务、智能体与工程资料。 @param {string} input @return {void} */
  window.search=input=>{
    localSearch(input);
    const panel=document.getElementById('results');
    panel.querySelectorAll('[data-doc]').forEach(el=>el.remove());
    panel.querySelectorAll('h3').forEach(el=>{if(el.textContent==='项目资料') el.remove();});
    markEntries(panel);
    panel.querySelector('.empty')?.remove();
    const extra=document.createElement('section');
    panel.prepend(extra);
    clearTimeout(timer);
    timer=window.setTimeout(async()=>{
      try {
        const query=input.trim().slice(0,500);
        const rows=query?await api('/knowledge/search','POST',{query,top_k:4}):await api('/documents');
        if (!extra.isConnected) return;
        extra.innerHTML='<h3>项目资料</h3>'+rows.slice(0,4).map(item=>
          `<button class="docbutton" data-k="detail" data-id="${item.version_id||item.id}">${icon('page')}
          <span>${safe(item.filename)} · ${safe(item.revision)}<small>${query?locator(item):safe(item.code)}</small></span></button>`
        ).join('')+'<button class="promptlink" data-k="search">进入资料检索</button>';
      } catch(error) {extra.textContent=error.message;}
    },220);
  };
  window.addEventListener('workbench:restarted',()=>{if (page==='docs') paint();});
  if (['#documents','#knowledge'].includes(location.hash)) {
    view=location.hash==='#knowledge'?'search':'files';
    navigate('docs');
  }
})();
