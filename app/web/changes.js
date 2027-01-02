/**
 * @fileoverview 服务版协作任务。卡片、搜索、待办和概览共用当前项目的申请列表。
 * @typedef {{key:string,name:string,role:string,capability:string,available:boolean}} Expert
 * @typedef {{id:number,title:string,zone:string,status:string,current:?string,agents:string[],updated_at:string}} TaskInfo
 * @typedef {{id:number,revision:number,current:?string,change:object,runs:object[]}} Application
 */
(() => {
  'use strict';
  const api=window.workbenchApi;
  const statuses={draft:'待启动',running:'分析中',ready:'待复核',pending:'待复核',
    reviewing:'分析中',approved:'已完成',rejected:'已退回',failed:'失败'};
  states['已退回']={ink:'#984626',bg:'#fff0e6',chart:'#dd795b'};
  states['失败']={ink:'#a8313f',bg:'#ffeaf0',chart:'#be4a63'};
  const labels={ready:'待常规审批',pending:'待专项复核',approved:'已通过',rejected:'已退回',
    reviewing:'正在签署',failed:'执行失败',running:'分析中',draft:'草稿'};
  const confidence={Low:'低',Medium:'中',High:'高'};
  /** @type {Expert[]} */
  let experts=[];
  let model=false, sequence=0, detailSeq=0, ready=false;
  /** @type {?EventSource} */
  let stream=null;
  let timer=0;
  // 移除离线任务。服务加载失败时也不能用演示结果代替项目记录。
  tasks.length=0;
  const agentViews={
    bim:[1,'协调问题与空间核对'],cost:[2,'造价台账与量价差分析'],procurement:[3,'采购评估与供应商比选'],
    operations:[5,'维护与更换条件'],sustainability:[2,'隐含碳核算与方案比较'],planning_risk:[0,'规划申报影响核对']
  };
  const templates=agents.map(a=>({...a}));
  const draw=window.art;
  // 造价和规划使用专属图形，避免与碳排及资料检索重复。
  icons.cost='<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0"/>';
  icons.planning_risk='<path d="m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3ZM9 3v15M15 6v15"/>';
  const symbols={
    cost:'<path fill="#c67b16" d="M6 35h43v11a21.5 9 0 0 1-43 0Z"/><ellipse cx="27.5" cy="35" rx="21.5" ry="9" fill="#ffe29c"/><path fill="#e99b22" d="M6 24h43v10a21.5 9 0 0 1-43 0Z"/><ellipse cx="27.5" cy="24" rx="21.5" ry="9" fill="#fff0c2"/><path fill="#f2ad30" d="M6 15h43v9a21.5 9 0 0 1-43 0Z"/><ellipse cx="27.5" cy="15" rx="21.5" ry="9" fill="#ffda78"/><path d="m21 11 7 4 7-4m-7 4v5m-6-4h12" stroke="#b06a08" stroke-width="2" fill="none"/>',
    planning_risk:'<path fill="#50baca" d="M4 16 21 8v38L4 54Z"/><path fill="#157890" d="m21 8 17 8v38l-17-8Z"/><path fill="#81d9de" d="M38 16 55 8v38l-17 8Z"/><path d="m5 41 14-8 18 8 17-13" fill="none" stroke="white" stroke-width="3"/><path fill="#3264b9" d="M30 36Q5 5 30 3q25 2 0 33"/><circle fill="white" cx="30" cy="15" r="5"/>'
  };
  /** @param {number} i @param {string} scope @return {string} */
  window.art=(i,scope)=>{
    const symbol=symbols[agents[i]?.service];
    return symbol?`<svg aria-hidden="true" class="art" viewBox="0 0 60 60">${symbol}</svg>`:draw(agents[i]?.artwork??i,scope+'slot'+i);
  };
  /** @param {Expert[]} entries @return {void} */
  function register(entries) {
    experts=entries.filter(e=>e.available);
    const cards=experts.map(e=>{
      const [style,desc]=agentViews[e.key]||[1,e.role];
      const special=symbols[e.key]?{icon:e.key}: {};
      if(e.key==='cost') Object.assign(special,{ink:'#995916',soft:'#fff3cd'});
      return {...templates[style],...special,name:e.name,short:desc,intro:e.capability,artwork:style,service:e.key};
    });
    // 现场与资料检索分别使用独立入口，保持设计变更的默认专业集合。
    agents.splice(0,agents.length,templates[0],...cards,{...templates[4],artwork:4});
  }

  /** @param {string} key @return {string} */
  const nameOf=key=>experts.find(e=>e.key===key)?.name||'全部专业';
  /** @param {string} stamp @return {string} */
  const timeOf=stamp=>new Date(stamp).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  /** @param {TaskInfo} row @return {object} */
  function task(row) {
    const ids=row.agents.map(key=>agents.findIndex(a=>a.service===key)).filter(i=>i>=0);
    return {id:row.id,name:row.title,agents:ids.length?ids:[0],time:timeOf(row.updated_at),
      status:statuses[row.status],raw:row,doc:''};
  }
  /** @param {object} t @return {string} */
  window.taskRow=t=>`<button class="task" data-change="${t.id}">
    <span class="task-title">${badge(t.agents[0],'task-symbol')}<span>${safe(t.name)}</span></span>
    <span class="iconset">${t.raw.agents.length?t.agents.slice(0,2).map(i=>badge(i)).join('')+
      (t.agents.length>2?'<small>+'+(t.agents.length-2)+'</small>':''):'待选择'}</span>
    ${pill(t.status)}<span class="time">${safe(t.time)}</span></button>`;
  const previousRender=window.render;
  /** @return {void} */
  window.render=()=>{
    previousRender();
    if (page==='tasks') {
      history.replaceState(null,'','#changes');
      app.querySelector('.eyebrow').textContent='设计变更审查';
      const tabs=app.querySelector('.tabs');
      for(const s of ['已退回','失败']) {
        if(count(s)||filter===s) tabs.insertAdjacentHTML('beforeend',`<button data-filter="${s}" aria-pressed="${filter===s}">${s} ${count(s)}</button>`);
      }
      tabs.insertAdjacentHTML('beforeend','<button data-reload>刷新</button>');
    } else if(location.hash==='#changes') history.replaceState(null,'',location.pathname+location.search);
    if(page==='agents') app.querySelector('.eyebrow').textContent='专业能力与适用范围';
    if(page==='tasks'||page==='home') {
      const empty=app.querySelector('.empty');
      if(empty && !tasks.length) empty.innerHTML=ready?'还没有变更申请，点击「发起协作」开始。':'正在读取协作任务…';
      if(!tasks.length && page==='home'){
        app.querySelector('.donut svg').innerHTML='<circle cx="60" cy="60" r="49" fill="none" stroke="#edf2f4" stroke-width="12"/>';
        app.querySelector('.summary-legend').innerHTML='<span class="kb-hint">暂无协作任务</span>';
      }
      app.querySelectorAll('.thead span:last-child').forEach(el=>el.textContent='更新时间');
    }
  };
  /** @return {Promise<void>} */
  async function refresh() {
    const ticket=++sequence;
    clearTimeout(timer);
    try {
      const [list,available,stats]=await Promise.all([api('/changes'),api('/agents'),api('/knowledge/statistics')]);
      if(ticket!==sequence) return;
      register(available);
      model=stats.model_available;
      tasks.splice(0,tasks.length,...list.map(task));
      ready=true;
      if (['home','tasks','agents'].includes(page)) render();
      document.getElementById('notify').classList.toggle('alert',count('待复核')>0);
      if(list.some(r=>['running','reviewing'].includes(r.status))) timer=setTimeout(refresh,3000);
    } catch(error) {
      if(ticket!==sequence) return;
      const empty=app.querySelector('.lower .empty,.wide .empty');
      if(empty) empty.innerHTML='<button class="kb-link" data-reload>无法读取协作任务，点击重试</button>';
      toast(error.message);
    }
  }

  /** @param {number} index @return {void} */
  window.openSpecialist=index=>{
    const profile=agents[index];
    const expert=experts.find(e=>e.key===profile.service);
    const rows=tasks.filter(t=>t.raw.agents.includes(expert.key));
    const ledgerTitle={cost:'造价台账',sustainability:'隐含碳核算',procurement:'采购评估'}[expert.key];
    show(expert.name,`${art(index,'profile')}<p>${safe(expert.capability)}</p>
      <p class="muted">专业复核 · ${safe(expert.role)}</p><h3>相关协作 · ${rows.length}</h3>
      ${rows.map(t=>`<button class="docbutton" data-change="${t.id}">${safe(t.name)} · ${labels[t.raw.status]}</button>`).join('')}
      <div class="bottom">
      ${expert.key==='planning_risk'?'<button class="btn" data-design="home">可行性与方案比选</button>':''}
      ${expert.key==='operations'?'<button class="btn" data-industry="operations">设备与工单</button>':''}
      ${ledgerTitle?`<button class="btn" data-measure="${expert.key}">${ledgerTitle}</button>`:''}
      <button class="btn primary" data-specialist="${expert.key}">发起专项分析</button></div>`);
  };
  /** @param {string} name @param {string} label @param {string|number} [value]
   * @param {string} [attrs] @return {string} */
  function field(name,label,value='',attrs='') {
    return `<label>${label}<input class="field" name="${name}" value="${safe(String(value??''))}" ${attrs}></label>`;
  }
  /** @param {string} name @param {string} label @param {boolean} on @return {string} */
  function check(name,label,on) {
    return `<label class="dc-check"><input type="checkbox" name="${name}" ${on?'checked':''}>${label}</label>`;
  }
  /** @param {object} [s] @return {string} */
  function supplier(s={}) {
    return `<div class="dc-supplier">${field('supplier','供应商',s.name,'required maxlength="80"')}
      ${field('weeks','交期（周）',s.weeks,'required type="number" min="1" max="520"')}
      ${field('notes','风险说明',s.notes)}${check('confirmed','已确认产能',s.confirmed)}
      <button type="button" class="kb-link" data-drop>移除</button></div>`;
  }
  /** @param {object} p @return {string} */
  function parameters(p) {
    const num='type="number" min="0" step="0.0001"';
    const whole='type="number" min="1" step="1"';
    return `<details class="dc-block"><summary>工程量与造价</summary><div class="dc-grid">
      ${field('area','两方案面积（m²）',p.area,num)}
      <label>币种<select name="currency" class="field">${['CNY','GBP','USD','EUR'].map(v=>`<option ${v===p.currency?'selected':''}>${v}</option>`).join('')}</select></label>
      ${field('price_a','原单价 / m²',p.price_a,num)}${field('price_b','拟用单价 / m²',p.price_b,num)}
      ${field('cost_source','成本依据或报价编号',p.cost_source)}${check('rate_confirmed','报价已确认',p.rate_confirmed)}
    </div></details>
    <details class="dc-block"><summary>隐含碳与使用寿命</summary><div class="dc-grid">
      ${field('carbon_a','原方案（kgCO₂e/m²）',p.carbon_a,num)}${field('carbon_b','拟变更（kgCO₂e/m²）',p.carbon_b,num)}
      ${field('life_a','原使用寿命（年）',p.life_a,whole)}${field('life_b','新使用寿命（年）',p.life_b,whole)}
      ${field('carbon_scope','共同核算边界',p.carbon_scope)}${check('epd_confirmed','产品专属 EPD 已核实',p.epd_confirmed)}
    </div></details>
    <details class="dc-block"><summary>采购与交期</summary><div class="dc-grid">
      ${field('base_weeks','基准交期（周）',p.base_weeks,whole)}<button type="button" class="kb-link" data-supplier>＋ 添加供应商</button></div>
      <div id="dc-suppliers">${(p.suppliers||[]).map(supplier).join('')}</div></details>
    <details class="dc-block"><summary>规划与运维</summary><div class="dc-grid">
      ${field('planning_ref','规划申报文件编号',p.planning_ref)}${field('planning_note','规划影响说明',p.planning_note)}
      ${check('planning_confirmed','已由规划顾问确认',p.planning_confirmed)}
      ${check('requires_fm_review','需要运维复核',p.requires_fm_review!==false)}
      ${field('operations_note','维护与更换条件',p.operations_note)}
    </div></details>`;
  }
  /** @param {HTMLFormElement} form @return {object} */
  function inputs(form) {
    const result={};
    form.querySelectorAll('#dc-params [name]').forEach(el=>{
      if(el.closest('.dc-supplier')) return;
      if(el.type==='checkbox') result[el.name]=el.checked;
      else if(el.value.trim()) result[el.name]=el.value.trim();
    });
    result.suppliers=Array.from(form.querySelectorAll('.dc-supplier'),row=>({
      name:row.querySelector('[name=supplier]').value,weeks:row.querySelector('[name=weeks]').value,
      confirmed:row.querySelector('[name=confirmed]').checked,notes:row.querySelector('[name=notes]').value}));
    return result;
  }
  /** @param {object} doc @return {string} */
  const locationOf=doc=>doc.page?'第 '+doc.page+' 页':'空间 '+doc.ifc_id;
  /** @param {HTMLFormElement} form @param {object[]} refs @return {void} */
  function attachDocuments(form,refs) {
    const picked=form.querySelector('#dc-picked');
    const matches=form.querySelector('#dc-matches');
    const query=form.elements.evidence;
    const target=form.elements.scope;
    /** @return {void} */
    function update(){
      picked.innerHTML=refs.map((r,i)=>`<div class="dc-row"><span>${safe(r.label||'片段 #'+r.chunk_id)} · ${safe(nameOf(r.agent))}</span>
        <button type="button" class="kb-link" data-unpick="${i}">移除</button></div>`).join('');
    }
    picked.onclick=event=>{
      const key=event.target.closest('[data-unpick]')?.dataset.unpick;
      if(key!==undefined){refs.splice(Number(key),1);update();}
    };
    update();
    form.querySelector('[data-lookup]').onclick=async()=>{
      if(!query.value.trim()) {matches.textContent='请输入名称、编号或内容关键词';return;}
      matches.textContent='正在查询…';
      try {
        const hits=await api('/knowledge/search','POST',{query:query.value.trim(),top_k:8});
        matches.innerHTML=hits.map((h,i)=>`<button type="button" class="dc-hit" data-pick="${i}"><b>＋ ${safe(h.filename)} · ${safe(h.revision)} · ${safe(locationOf(h))}</b><small>${safe(h.excerpt.slice(0,135))}</small></button>`).join('')||'未命中可用资料，请先上传并核验。';
        matches.onclick=event=>{
          const id=event.target.closest('[data-pick]')?.dataset.pick;
          if(id===undefined) return;
          const h=hits[Number(id)];
          const agent=target.value||null;
          if(!refs.some(r=>r.chunk_id===h.chunk_id&&r.agent===agent&&r.excerpt_start===h.excerpt_start))
            refs.push({chunk_id:h.chunk_id,excerpt_start:h.excerpt_start,agent,label:h.filename+' · '+h.revision+' · '+locationOf(h)});
          update();
        };
      } catch(error){matches.textContent=error.message;}
    };
    query.onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();form.querySelector('[data-lookup]').click();}};
  }
  /** @param {?Application} [item] @param {string[]} [keys] @param {object} [preset] @return {void} */
  function edit(item=null,keys=[],preset={}) {
    if(!ready){toast('正在读取专业配置，请稍后重试');refresh();return;}
    const v=item?.change||preset;
    if(!keys.length) keys=v.specialists||[];
    const refs=(v.documents||[]).map(r=>({...r}));
    show(item?'修订变更申请':'发起协作',`<form class="dc-form" id="dc-create">
      <div class="dc-row"><b>设计变更协同审查</b><small>存入当前项目库</small></div>
      <div class="dc-grid"><div class="dc-wide">${field('title','任务名称',v.title,'required maxlength="1000" placeholder="例如，入口遮阳板换材"')}</div>
      ${field('zone','变更区域',v.zone,'list="dc-zones" required maxlength="80" placeholder="与问题台账的区域一致"')}
      ${field('requested_by','申请人',v.requested_by,'required maxlength="80"')}
      ${field('option_a','原方案',v.option_a,'required maxlength="1000"')}
      ${field('option_b','拟变更方案',v.option_b,'required maxlength="1000"')}
      ${field('reason','变更原因',v.reason,'maxlength="1000"')}
      ${check('high_risk','标记为高风险变更',v.high_risk)}</div><datalist id="dc-zones"></datalist>
      <h3>参与专业</h3>
      <div class="dc-experts">${experts.map(e=>`<label title="${safe(e.capability)}"><input name="specialist" type="checkbox" value="${e.key}" ${!keys.length||keys.includes(e.key)?'checked':''}> ${safe(e.name)}</label>`).join('')}</div>
      <div class="dc-row"><h3>专业数据</h3><label class="kb-link">导入 JSON / Excel<input type="file" accept=".json,.xlsx" hidden id="dc-file"></label></div>
      <p class="kb-hint" id="dc-import-note">缺项将在审查中列出。导入会替换下方专业数据，保存后生效。</p>
      <div id="dc-analyses"></div><div id="dc-site"></div>
      <div id="dc-params">${parameters(v.inputs||{})}</div>
      <details class="dc-block" ${refs.length?'open':''}><summary>关联项目资料</summary>
        <div id="dc-picked"></div><div class="kb-line kb-controls">
        <input type="search" name="evidence" placeholder="搜索在用资料或空间" maxlength="500" aria-label="证据关键词">
        <select name="scope" aria-label="提供给专业"><option value="">全部专业</option>${experts.map(e=>`<option value="${e.key}">${safe(e.name)}</option>`).join('')}</select>
        <button type="button" class="kb-link" data-lookup>查找资料</button></div><div id="dc-matches"></div>
      </details>
      <div class="dc-row"><label>执行方式 <select name="execution" class="field"><option value="parallel">并行分析</option><option value="serial">串行分析</option></select></label>
        ${model?check('use_model','将专业结论发送给文字模型整理',false):'<small>本地计算 · 模型整理未启用</small>'}</div>
      <div role="alert" class="error"></div>
      <div class="bottom"><button type="submit" value="save" class="btn">保存草稿</button>
      <button type="submit" value="run" class="btn primary">启动协同分析</button></div></form>`);
    const form=document.getElementById('dc-create');
    const choices=Promise.all([window.ledgerChoices(form,v.analysis_ids||[],item?.id),window.siteChoices(form,v)]);
    form.elements.execution.value=v.parallel===false?'serial':'parallel';
    const warning=form.querySelector('.error');
    const params=form.querySelector('#dc-params');
    let saved=item;
    attachDocuments(form,refs);
    api('/issues').then(rows=>{
      form.querySelector('#dc-zones').innerHTML=[...new Set(rows.map(r=>r.zone))].map(s=>`<option value="${safe(s)}"></option>`).join('');
    }).catch(()=>{warning.textContent='暂时无法读取台账，请手动填写区域。';});
    params.onclick=event=>{
      if(event.target.closest('[data-supplier]')) form.querySelector('#dc-suppliers').insertAdjacentHTML('beforeend',supplier());
      if(event.target.closest('[data-drop]')) event.target.closest('.dc-supplier').remove();
    };
    form.querySelector('#dc-file').onchange=async event=>{
      const file=event.target.files[0];
      if(!file) return;
      const data=new FormData(); data.append('file',file);
      warning.textContent='';
      form.querySelectorAll('[type=submit]').forEach(b=>b.disabled=true);
      try {
        const result=await api('/changes/parse-inputs','POST',data);
        params.innerHTML=parameters(result);
        params.querySelector('details').open=true;
        form.querySelector('#dc-import-note').textContent='已读取 '+file.name+'，请检查后保存。';
      } catch(error){warning.textContent=error.message;}
      finally {event.target.value='';form.querySelectorAll('[type=submit]').forEach(b=>b.disabled=false);}
    };
    form.addEventListener('invalid',event=>{
      const section=event.target.closest('details');
      if(section) section.open=true;
    },true);
    form.onsubmit=async event=>{
      event.preventDefault();
      await choices;
      const data=new FormData(form);
      const selected=data.getAll('specialist');
      const launch=event.submitter?.value==='run';
      if (!selected.length){warning.textContent='至少选择一个专业。';return;}
      const change={maintenance_id:v.maintenance_id||null,design_id:v.design_id||null,report_refs:data.getAll('report_ref').filter(Boolean).map(Number),issue_refs:data.getAll('issue_ref').filter(Boolean).map(Number),analysis_ids:data.getAll('analysis').filter(Boolean).map(Number),inputs:inputs(form),high_risk:data.has('high_risk'),specialists:selected,
        parallel:data.get('execution')==='parallel',
        documents:refs.map(({chunk_id,excerpt_start,agent})=>({chunk_id,excerpt_start,agent}))};
      for(const name of ['title','zone','requested_by','option_a','option_b','reason']) change[name]=data.get(name);
      warning.textContent='';
      form.querySelectorAll('[type=submit]').forEach(b=>b.disabled=true);
      try {
        saved=await api(saved?'/changes/'+saved.id+'?revision='+saved.revision:'/changes',saved?'PATCH':'POST',change);
        let started=null;
        if(launch) {
          started=await api('/changes/'+saved.id+'/runs','POST',{revision:saved.revision,agents:selected,
            parallel:data.get('execution')==='parallel',use_model:data.has('use_model')});
        }
        refresh();
        if(form.isConnected&&modal.open) {
          if(launch) await openChange(saved.id,started.id,started);
          else {navigate('tasks');toast('草稿已保存');}
        }
      } catch(error) {warning.textContent=error.message;}
      finally {form.querySelectorAll('[type=submit]').forEach(b=>b.disabled=false);}
    };
  }

  /** @param {string} label @param {string[]} rows @return {string} */
  function group(label,rows) {
    return rows.length?`<div class="dc-group"><b>${label}</b><ul>${rows.map(r=>'<li>'+safe(r)+'</li>').join('')}</ul></div>`:'';
  }
  /** @param {object} p @return {string} 只显示本批次登记过的参数。 */
  function inputSummary(p) {
    const fields={area:'工程量（m²）',currency:'币种',price_a:'原单价',price_b:'拟用单价',
      rate_confirmed:'报价已确认',cost_source:'成本依据',carbon_a:'原碳因子（kgCO₂e/m²）',
      carbon_b:'拟用碳因子（kgCO₂e/m²）',life_a:'原寿命（年）',life_b:'新寿命（年）',
      carbon_scope:'核算边界',epd_confirmed:'产品 EPD 已核实',base_weeks:'基准交期（周）',
      planning_ref:'申报资料',planning_note:'规划影响',planning_confirmed:'顾问已确认',
      operations_note:'运维说明',requires_fm_review:'需要运维复核'};
    const rows=Object.entries(fields).filter(([k])=>p[k]!=null&&p[k]!=='').map(([k,label])=>
      label+' · '+(typeof p[k]==='boolean'?(p[k]?'是':'否'):p[k]));
    return group('专业数据',rows)+group('供应商',p.suppliers.map(s=>s.name+' · '+s.weeks+' 周 · '+(s.confirmed?'已确认':'待确认')+' '+s.notes));
  }
  /** @param {object} run @return {string} */
  function findings(run) {
    const ctx=run.context;
    const report=run.assessment;
    const n=Object.keys(run.findings).length;
    const documents=ctx.documents.map(doc=>`<p><a class="kb-link" target="_blank" rel="noopener"
      href="/api/v1/document-versions/${doc.version_id}/preview${doc.page?'#page='+doc.page:''}">${safe(doc.filename)} · ${safe(doc.revision)} · ${safe(locationOf(doc))}</a>
      · ${safe(nameOf(doc.agent))}</p><p>${safe(doc.excerpt)}</p>`).join('');
    return `<div class="dc-row"><h3>专业审查 · ${ctx.parallel?'并行':'串行'}</h3><b id="dc-count">${n} / ${ctx.agents.length}</b></div>
      <progress id="dc-progress" value="${n}" max="${ctx.agents.length}"></progress><p id="dc-feed" aria-live="polite"></p>
      ${run.error?'<p class="error">'+safe(run.error)+'</p>':''}
      ${ctx.agents.map(key=>{
        const f=run.findings[key];
        if(!f) return `<div class="dc-row"><b>${safe(nameOf(key))}</b><small data-wait="${key}">${run.error?'未完成':'分析中'}</small></div>`;
        return `<details class="dc-block" data-result="${key}"><summary>${safe(f.agent)}　<small class="dc-tone ${f.confidence}">${confidence[f.confidence]}置信度</small></summary>
          ${ctx.analyses?.[key]?`<button class="kb-link" ${key==='planning_risk'?'data-design="record" data-key':'data-analysis'}="${Number(ctx.analyses[key].id)}">查看测算 #${Number(ctx.analyses[key].id)} · 原始依据</button>`:''}
          <p>${safe(f.finding)}</p>${group('风险',f.risks)}${group('待补证据',f.missing)}${group('假设',f.assumptions)}${group('依据',f.sources)}
          <p>${safe(f.recommended_action)}</p><small>复核角色 · ${safe(f.reviewer_role)}</small></details>`;
      }).join('')}
      ${window.siteLinks(ctx.change)}
      ${report?`<section class="dc-assessment"><h3>${report.route==='human_review'?'专项复核依据':'常规审批依据'}</h3>
        ${group('转审原因',report.reasons)}${group('专业分歧与权衡',report.conflicts)}${group('待补证据',report.missing_evidence)}
        <h3>综合审查报告</h3><button type="button" class="kb-link" data-ev="scenarios" data-id="${safe(run.id)}">回放本次变更</button><p class="dc-lines">${safe(report.summary)}</p>
        ${report.narrative?'<h3>模型整理</h3><p>'+safe(report.narrative)+'</p>':''}<small>${safe(report.wording)}</small>
        ${["ready","pending"].includes(run.status) && run.context.use_model && !report.narrative?`<button class="kb-link" data-resume-summary="${safe(run.id)}">继续整理摘要</button>`:''}</section>`:''}
      <details class="dc-block"><summary>冻结的审查依据 · ${ctx.documents.length} 份引用</summary>
        ${documents} ${group('区域台账',ctx.issues.map(i=>i.issue_id+' · '+i.status+' · '+i.description))}
        ${inputSummary(ctx.change.inputs)}
      </details>
      <details class="dc-block"><summary>操作记录 · ${run.audit.length}</summary>
        ${run.audit.map(e=>`<p><small>${safe(timeOf(e.occurred_at))} · ${safe(e.actor)}</small> ${safe(e.message)}</p>`).join('')}
      </details>
      ${run.decision?`<div class="note">${labels[run.status]} · ${safe(run.decision.reviewer_role)} · ${safe(run.decision.reviewer)}<br>${safe(run.decision.comment)}</div>`:''}`;
  }
  /** @param {number} id @param {object} run @param {number} ticket @return {void} */
  function follow(id,run,ticket) {
    const source=new EventSource('/api/v1/runs/'+run.id+'/events');
    stream=source;
    const seen=new Set(Object.values(run.findings).map(f=>f.agent));
    source.onmessage=event=>{
      if(ticket!==detailSeq) return;
      const entry=JSON.parse(event.data);
      content.querySelector('#dc-feed').textContent=entry.actor+' · '+entry.message;
      if(entry.action==='finding'){
        seen.add(entry.actor);
        content.querySelector('#dc-count').textContent=seen.size+' / '+run.context.agents.length;
        content.querySelector('#dc-progress').value=seen.size;
        const key=experts.find(e=>e.name===entry.actor)?.key;
        const label=content.querySelector('[data-wait="'+key+'"]');
        if(label) label.textContent='已完成';
      }
    };
    source.addEventListener('settled',()=>{
      source.close();
      if(ticket===detailSeq){refresh();openChange(id,run.id);}
    });
    source.onerror=()=>{
      if(ticket===detailSeq) content.querySelector('#dc-feed').textContent='连接中断，正在重新连接…';
    };
  }
  /** @param {number} id @param {?string} [batch] @param {?object} [started] @return {Promise<void>} */
  async function openChange(id,batch=null,started=null) {
    const ticket=++detailSeq;
    stream?.close();
    show('设计变更审查','<p class="empty">正在读取申请…</p>');
    try {
      const item=await api('/changes/'+id);
      const runId=batch||item.current;
      // 启动时使用受理快照订阅事件，极快的批次也能按顺序回放。
      const run=started||(runId?await api('/runs/'+runId):null);
      if(ticket!==detailSeq||!modal.open) return;
      const v=run?run.context.change:item.change;
      const current=item.current===runId;
      const canReview=current&&['pending','ready'].includes(run?.status);
      const canEdit=current&&['draft','approved','rejected','failed'].includes(item.status);
      const review=canReview?`<form id="dc-review" class="dc-form">
         <h3>人工复核</h3><p class="kb-hint">仅登记本批次决定，不下发指令或更改问题台账。</p>
         <div class="dc-grid">${field('reviewer','复核人','','required maxlength="80"')}
         ${field('reviewer_role','复核角色','设计负责人','required maxlength="80"')}</div>
         <label>复核意见<textarea name="comment" class="field" maxlength="1000" rows="2" placeholder="退回或专项复核通过时必填"></textarea></label>
         <p class="error" role="alert"></p><div class="bottom">
           <button type="submit" class="btn" value="rejected">退回补充</button>
           <button type="submit" class="btn primary" value="approved">确认通过</button></div></form>`:'';
      show('设计变更审查 · #'+id,`<section id="dc-detail">
        <div class="dc-row"><small>${safe(v.zone)} · ${safe(v.requested_by)} · 第 ${run?.context.revision||item.revision} 版</small>
        <b class="kb-state ${canReview?'warn':'live'}" id="dc-status">${labels[run?.status||'draft']}</b></div>
        <h2>${safe(v.title)}</h2>
        <div class="dc-options"><div><small>原方案</small>${safe(v.option_a)}</div><div><small>拟变更方案</small>${safe(v.option_b)}</div></div>
        <p>${safe(v.reason)}</p>
        ${item.runs.length?`<label class="dc-row">审查记录<select id="dc-runs">
          ${!item.current?'<option value="">当前草稿</option>':''}
          ${item.runs.map((r,i)=>`<option value="${r.id}" ${r.id===runId?'selected':''}>第 ${item.runs.length-i} 次 · ${timeOf(r.created_at)} · ${labels[r.status]}</option>`).join('')}</select></label>`:''}
        ${run?findings(run):'<div class="note">申请已保存，编辑后可启动审查。</div>'+group('拟参与专业',(v.specialists||experts.map(e=>e.key)).map(nameOf))+inputSummary(v.inputs)}
        ${review}
        ${canEdit?`<div class="bottom"><button class="btn primary" id="dc-edit">${run?'修订并重新分析':'编辑并启动'}</button></div>`:''}
      </section>`);
      const select=content.querySelector('#dc-runs');
      if(select) select.onchange=()=>openChange(id,select.value||null);
      if(canEdit) content.querySelector('#dc-edit').onclick=()=>edit(item,run?.context.agents||[]);
      if(run&&['running','reviewing'].includes(run.status)) follow(id,run,ticket);
      if(canReview) {
        const form=content.querySelector('#dc-review');
        form.onsubmit=async event=>{
          event.preventDefault();
          const data=Object.fromEntries(new FormData(form));
          data.decision=event.submitter.value;
          if((data.decision==='rejected'||run.status==='pending')&&!data.comment.trim()){
            form.querySelector('.error').textContent='请填写复核意见。';return;
          }
          form.querySelectorAll('button').forEach(b=>b.disabled=true);
          try {
            await api('/runs/'+run.id+'/review','POST',data);
            refresh();
            if(form.isConnected&&modal.open) await openChange(id,run.id);
          }catch(error){form.querySelector('.error').textContent=error.message;}
          finally{form.querySelectorAll('button').forEach(b=>b.disabled=false);}
        };
      }
    } catch(error){if(ticket===detailSeq) content.innerHTML='<p class="error">'+safe(error.message)+'</p>';}
  }

  // 统一替换离线入口，刷新时由数据库重建列表，禁止使用本地模拟审批。
  actions.new=()=>edit();
  actions.inbox=()=>{navigate('tasks','待复核');refresh();};
  window.openDesignChange=async id=>{await refresh();await openChange(id);};
  window.taskDetail=index=>openChange(tasks[index].id);
  window.create=index=>edit(null,agents[index]?.service?[agents[index].service]:[]);
  const originalDetail=window.agentDetail;
  /** @param {number} index @return {void} */
  window.agentDetail=index=>{
    // 首屏先画出内置卡片。专业目录尚在请求时，仍能打开已接通的运维面板。
    if (!ready && agents[index]?.name === '设施运维') {
      show('设施运维', '<p>查看本项目的设备、运行记录和维修依据。</p>' +
        '<button type="button" class="btn primary" data-industry="operations">设备与工单</button>');
      return;
    }
    originalDetail(index);
    if (!agents[index]?.service&&index!==0) content.querySelector('[data-start]')?.remove();
  };
  document.addEventListener('click',event=>{
    const button=event.target.closest('button');
    if(!button) return;
    const d=button.dataset;
    if(d.change) openChange(Number(d.change));
    if(d.specialist) edit(null,[d.specialist]);
    if(d.fromIssue) edit(null,['bim'],{zone:d.zone,title:'变更审查 · '+d.fromIssue,reason:d.reason});
    if(d.reload!==undefined||d.page==='tasks'||d.page==='home') refresh();
  });
  modal.addEventListener('close',()=>{if(!modal.open){++detailSeq;stream?.close();}});
  window.addEventListener('workbench:restarted',refresh);
  window.addEventListener('focus',()=>{if(!modal.open&&['home','tasks','agents'].includes(page)) refresh();});
  if(location.hash==='#changes') navigate('tasks');
  else if(['home','tasks','agents'].includes(page)) render();
  refresh();
})();
