/** @fileoverview 工程审查与资料授权。界面只选择业务范围，最终身份在服务端取得。 */
(() => {
  'use strict';
  const panel=document.createElement('dialog');
  panel.id='review-desk';
  panel.setAttribute('aria-label','工程审查与授权');
  panel.innerHTML='<div class="rd-head rd-line"><strong>工程审查</strong><button class="btn" data-r="close">关闭</button></div><div id="rd-error" hidden role="alert"></div><div id="rd-body"></div>';
  document.body.append(panel);
  const inside=sel=>panel.querySelector(sel);
  const body=inside('#rd-body');
  const header=inside('.rd-head');
  const error=inside('#rd-error');
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const btn=(action,label,key='',primary=false)=>`<button type="button" class="btn ${primary?'primary':''}" data-r="${action}" data-id="${esc(key)}">${esc(label)}</button>`;
  const submit=label=>`<div class="rd-toolbar"><button type="submit" class="btn primary">${label}</button></div>`;
  const field=(key,label,value='',type='text',optional=false)=>`<label>${label}<input name="${key}" type="${type}" value="${esc(value)}" ${optional?'':'required'} ${type==='number'?'step="any"':''}></label>`;
  const select=(key,label,pairs)=>`<label>${label}<select name="${key}">${pairs.map(([v,t])=>`<option value="${esc(v)}">${esc(t)}</option>`).join('')}</select></label>`;
  const names=(keys,labels)=>keys.map((k,i)=>[k,labels[i]||k]);
  const api=window.workbenchApi, gov='/governance/', checks='/checks/';
  const original=(id,page)=>`<a href="/api/v1/document-versions/${Number(id)}/preview${page?'#page='+Number(page):''}" target="_blank" rel="noopener">${page?'第 '+Number(page)+' 页':'原件'}</a>`;
  const roles=['经办人','专业负责人','商务负责人','安全负责人','管理员'];
  const levels=['公开','内部','机密','受限'];
  const operations=['属性必填','明确确认','跨资料一致','上限','下限','区间','枚举'];
  const risk=['高','中','低'];
  const actions=['确认问题','排除误报','要求补证','复查关闭'];
  let me={},options,documents=[],rules=[],facts=[],previous=null,currentId=0,tab='',epoch=0;
  const message=err=>{error.hidden=false;error.textContent=err.message||String(err);};
  const pill=(v,bad=false)=>`<span class="rd-badge ${bad?'rd-risk':''}">${esc(v)}</span>`;
  const flatten=form=>Object.fromEntries(new FormData(form));
  const values=(form,name)=>new FormData(form).getAll(name).map(Number);
  const viewTab=[['launch','发起审查'],['runs','审查台账'],['rules','规则版本'],['access','成员与分级'],['approvals','模型审批'],['events','审计记录']];
  const tag=(list,labels,x)=>labels[list.indexOf(x)]||x;
  const level=x=>tag(options.levels,levels,x);
  const role=x=>tag(options.roles,roles,x);
  const fmt=x=>typeof x==='number'?new Date(x*1000).toLocaleString('zh-CN'):new Date(x).toLocaleString('zh-CN');
  const list=(rows,fn)=>rows.length?rows.map(fn).join(''):'<p>暂无记录</p>';

  /** 已启用身份时先登录，账号分配只通过管理员操作。 */
  async function open(view='launch',id=0) {
    if(!panel.open) panel.showModal();
    const stamp=++epoch;
    error.hidden=true;
    me=await api(gov+'me');
    const locked=me.configured&&!me.name;
    if(!locked) options=await api(checks+'options').catch(e=>{if(['access','approvals','events'].includes(view))return options;throw e;});
    if(stamp!==epoch)return;
    tab=locked?'access':view;
    header.innerHTML=`<strong>工程审查</strong>${btn('close','关闭')}<div class="rd-line">${viewTab.map(([k,l])=>btn(k,l)).join('')}</div>`;
    header.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(tab===b.dataset.r)));
    if(locked){
      body.innerHTML=`<section><h3>登录项目</h3><form data-form="login" class="rd-grid">${field('name','账号')}${field('password','密码','','password')}${submit('登录')}</form></section>`;
      return;
    }
    if(!options)options={roles:['operator','lead','commercial','security','admin'],levels:['public','internal','confidential','restricted']};
    if(tab==='access')return access();
    if(tab==='approvals')return approvals();
    if(tab==='events')return events();
    if(tab==='runs')return runs(id);
    if(tab==='rules')return rulePage();
    return launch(id);
  }

  /** 绑定明确的文件版本，复查时按资料编号匹配当前版本。 */
  async function launch(id) {
    const [files,templates]=await Promise.all([api('/documents'),api(checks+'rules')]);
    rules=templates;
    documents=(await Promise.all(files.map(async f=>f.current?f:(await api('/documents/'+f.document_id+'/versions')).find(v=>v.current)))).filter(Boolean);
    previous=id?await api(checks+'runs/'+id):null;
    facts=[];
    const previousCodes=previous?.snapshot.map(x=>x.code)||[];
    const picked=previous?.request.rules||[];
    body.innerHTML=`<section><h3>${id?'复查任务 #'+id:'选择审查依据'}</h3>
      <p><a href="/api/v1/checks/template">下载属性表模板</a> · 只列出已核验的在用版本。构件属性表使用 properties 工作表，表头按顺序填写 ${esc(options.table.join('、'))}。每行一项属性，数值和单位分列。</p>
      <form data-form="launch" id="rd-launch"><div class="rd-grid">
      <div><b>资料版本</b><div class="rd-box">${documents.length?documents.map(d=>`<label><input type="checkbox" name="versions" value="${d.id}" ${previousCodes.includes(d.code)?'checked':''}>${esc(d.code)} · ${esc(d.revision)} · ${esc(d.filename)}</label>`).join(''):'<p>请先在项目资料上传并核验原件。</p>'}</div></div>
      <div><b>审查规则</b><div class="rd-box">${rules.map(r=>`<label><input type="checkbox" name="rules" value="${r.id}" ${picked.includes(r.id)?'checked':''}>${esc(r.name)} · V${r.revision}</label>`).join('')}</div></div></div>
      ${field('objects','限定构件编号（逗号隔开，留空检查全部）',previous?.request.objects.join(',')||'','text',true)}
      <div id="rd-facts"></div>${submit('开始本地审查')}</form></section>
      <details><summary>从 PDF 选取和核对参数</summary>
      <p>使用相同构件编号匹配多份资料。可逐页核对扫描文字。模型建议需勾选确认后参与判定。</p>
      <form class="rd-grid" data-form="candidate">${select('version','来源',documents.filter(d=>d.kind==='pdf').map(d=>[d.id,d.filename]))}
      ${field('parameter','指标名称','传热系数')}${field('query','检索词（可选）','','text',true)}
      <label><input type="checkbox" name="semantic">本地语义召回</label>${submit('查找候选原文')}</form>
      <div id="rd-candidates"></div>
      <form data-form="fact"><div class="rd-grid">${field('object_id','对象编号')}${field('category','类别','外墙')}
      ${field('parameter','参数','传热系数')}${field('value','原始数值')}${field('unit','计量单位','W/(m²·K)','text',true)}
      <label>片段编号<input type="number" name="chunk_id" min="1" required></label></div>
      <label>含数值的原文摘录<textarea required name="excerpt" rows="3"></textarea></label>
      <label><input type="checkbox" name="confirmed">我已核对页码、对象和单位</label>${submit('加入本次审查')}</form></details>`;
  }

  /** 规则名称相同则追加版本。 */
  async function rulePage() {
    rules=await api(checks+'rules');
    body.innerHTML=`<section><h3>发布项目规则</h3><p>同名保存会追加新版本。参数支持项目自定义字段，内置名称包括 ${esc(Object.values(options.metrics).join('、'))}。</p>
      <form data-form="rule"><div class="rd-grid">
      ${field('name','规则名称')}${field('category','对象类别','门')}${field('parameter','检查参数',Object.keys(options.metrics)[2])}
      ${select('op','检查方式',names(options.ops,operations))}
      ${field('reference','依据与条款')}${field('owner','责任专业')}${select('severity','严重程度',names(options.severities,risk))}
      ${field('discipline','限定专业','','text',true)}${field('stage','限定阶段','','text',true)}
      ${field('condition','适用条件（布尔字段）','','text',true)}${field('unit','比较单位','','text',true)}
      ${field('limit','限值或下限','','number',true)}${field('upper','区间上限','','number',true)}
      ${field('choices','允许值（逗号分隔）','','text',true)}${field('tolerance','允许偏差',0,'number')}</div>
      ${submit('发布新版本')}</form></section>
      <section><h3>已登记版本</h3>${list(rules,r=>`<div class="rd-item"><b>${esc(r.name)} · V${r.revision}</b>
        <p>${esc([r.category,r.parameter,tag(options.ops,operations,r.op),r.limit,r.upper,r.unit,r.choices.join('、'),r.owner,r.reference].filter(v=>v!=null&&v!=='').join(' · '))}</p>
        ${btn('copy','编辑为新版本',r.id)}</div>`)}</section>`;
  }

  /** 展示记录与可回读的历史依据，按角色进行人工复核。 */
  async function runs(id) {
    const listRuns=await api(checks+'runs');
    body.innerHTML=`<section><div class="rd-line"><b>任务记录</b>${btn('runs','刷新',id)}</div>
      <div class="rd-box">${list(listRuns,item=>`<div class="rd-line rd-item"><b>#${item.id} · ${esc(item.applicant)} · ${fmt(item.created)}</b>${pill(({done:'已完成',failed:'失败',running:'执行中',queued:'排队中'})[item.status])}
        ${btn('runs','查看',item.id)}</div>`)}</div></section><div id="rd-report"></div>`;
    if(!listRuns.length)return;
    currentId=id||listRuns[0].id;
    const prefix=checks+'runs/'+currentId;
    const [run,steps]=await Promise.all([api(prefix),api(prefix+'/events')]);
    const report=inside('#rd-report');
    report.innerHTML=`<section><div class="rd-line"><h3>审查 #${currentId}</h3>${pill(run.valid?'版本有效':'依据已变化',!run.valid)}
        ${run.status==='done'?btn('launch','发起关联复查',currentId)+btn('export','导出证据报告',currentId):''}
        ${run.status==='failed'?btn('retry','重试',currentId):''}</div>
        <p>${esc(run.error||steps.map(e=>e.message).join(' → '))}</p>
        ${run.snapshot.map(s=>esc(s.code+' · '+s.revision)).join(' / ')}
        ${run.coverage.map(row=>`<div class="rd-item">${esc(row.rule.name)} · ${esc(row.rule.reference)}
          <p>${esc(Object.entries(row.counts).map(([k,v])=>k+' '+v).join('　'))}</p></div>`).join('')}
        </section>`;
    if(['running','queued'].includes(run.status)){
      const stamp=epoch;
      setTimeout(()=>{if(panel.open&&stamp===epoch) open('runs',currentId).catch(message);},1200);
      return;
    }
    report.insertAdjacentHTML('beforeend',`<section><h3>审查发现</h3><form data-form="filters" class="rd-line">
        ${field('owner','责任专业','','text',true)}${select('severity','严重程度',[['','全部'],...names(options.severities,risk)])}
        ${select('status','处理状态',[['','全部'],['open','未处理'],...names(options.review,actions)])}${submit('筛选')}</form><div id="rd-list"></div></section>`);
    await renderFindings('');
  }

  /** 证据定位采用版本与页面或构件路径，避免用文件名猜测位置。 */
  async function renderFindings(q) {
    const rows=await api(checks+'runs/'+currentId+'/findings?'+q);
    inside('#rd-list').innerHTML=list(rows,f=>`<article><div class="rd-line">
      ${pill(tag(options.severities,risk,f.severity),f.severity==='high')}<b>#${f.id} · ${esc(f.name)}</b>
      ${pill(f.status==='open'?f.state:tag(options.review,actions,f.status))}
      </div><p>${esc(f.reason)} · ${esc(f.owner)} · ${f.evidence.length} 条依据</p>
      <details><summary>核对证据和处理记录</summary><div class="rd-box">${f.evidence.map(e=>`<div class="rd-evidence">
        ${original(e.version_id,e.page)}　${esc([e.code,e.revision,e.date,e.object_id,e.storey,e.path,e.origin].filter(Boolean).join(' · '))}
        <p>${esc(e.excerpt||e.name||'')}${e.value!=null?'　'+esc(e.value+' '+e.unit):''}
        ${e.delta!=null?'　偏差 '+esc(e.delta+' '+e.target_unit):''}</p></div>`).join('')}</div>
        ${f.history.map(h=>`<p>${esc([h.actor,h.action,h.note,fmt(h.created)].join(' · '))}</p>`).join('')}
        <form data-form="review" data-id="${f.id}" class="rd-grid">
        ${select('action','复核决定',names(options.review,actions))}${field('reason','处理理由')}${field('child','关闭时填写复查编号','','number',true)}${submit('登记复核')}</form>
        <form data-form="link" data-id="${f.id}" class="rd-grid">${select('type','关联到',[['change_id','设计变更'],['issue_id','协调问题']])}
        ${field('ref','已登记编号')}${submit('确认关联')}</form></details></article>`);
  }
  /** 管理员和安全负责人能查看待分级来源及同一原件的实际等级。 */
  async function access(){
    if(!me.configured){
      body.innerHTML='<section><h3>本机演示 · 模型外发已锁定</h3><p>本地检查可直接使用。请在项目目录的终端运行以下命令初始化管理员，完成后刷新登录。</p><code>uv run python -m app.governance.access</code></section>';
      return;
    }
    body.innerHTML=`<section class="rd-line"><b>${esc(me.name)} · ${esc(role(me.role))}</b>
      ${pill(me.private?'已配置私有服务':'机密资料限本地')}${pill(me.internal_external?'内部允许审批后外发':'内部优先使用私有服务')}
      ${btn('logout','退出登录')}</section>`;
    body.insertAdjacentHTML('beforeend',`<section><h3>本次工作台输入等级</h3><p>用于问题与用户录入资料。服务端核对全部来源并使用最高等级。切换账号后恢复内部。</p>
        ${select('declared','问题与手填数据',names(options.levels,levels))}</section>`);
    const declared=inside('[name=declared]');
    declared.value=sessionStorage.getItem('sendLevel')||'internal';
    declared.onchange=()=>sessionStorage.setItem('sendLevel',declared.value);
    if(me.role==='admin'){
      const members=await api(gov+'members');
      body.insertAdjacentHTML('beforeend',`<details><summary>项目成员 · ${members.length}</summary>
        ${list(members,m=>`<div class="rd-item rd-line"><b>${esc(m.name)} · ${esc(role(m.role))}</b>${m.active?(m.name===me.name?'当前账号':btn('disable','停用',m.name)):'已停用'}</div>`)}
        <form class="rd-grid" data-form="member">${field('name','新成员')}${field('password','初始密码（至少 12 位）','','password')}${select('role','岗位',names(options.roles,roles))}${submit('创建账号')}</form></details>`);
    }
    if(['admin','security'].includes(me.role)){
      const items=await api(gov+'sources');
      body.insertAdjacentHTML('beforeend',`<section><h3>资料分级</h3>
        <p>相同原件按最高等级处理。未分级资料保留本地处理。单项目采用统一访问范围，资料级别升高后，权限不足的成员将无法读取项目业务页。</p>
        ${list(items,d=>`<form data-form="level" data-id="${d.id}" class="rd-item"><div class="rd-line">
        <b>${esc(d.code)} · ${esc(d.revision)} · 版本 ${d.id}</b>${pill(d.classified?level(d.level):'待分级',!d.classified)} ${original(d.id)}
        </div><div class="rd-grid">${select('level','核定等级',names(options.levels,levels).sort(([v])=>v===(d.classified?d.level:'internal')?-1:0))}
        ${field('reason','依据')}${submit('保存分级')}</div></form>`)}</section>`);
    }
  }

  /** 仅展示服务端允许处理的任务，资料原文不出现在审计面板。 */
  async function approvals(){
    const data=await api(gov+'approvals');
    const states={pending:'待审批',approved:'待申请人继续',used:'已领取',success:'已完成',failed:'调用失败',expired:'已过期',stale:'依据变化',rejected:'已拒绝',cancelled:'已撤销',revoked:'已作废',interrupted:'中断'};
    body.innerHTML=`<section><div class="rd-line"><h3>模型请求</h3>${btn('approvals','刷新')}</div>
      <p>批准仅对相同资料、内容、用途和目标生效一次。可继续的任务由原申请人点击执行，其他任务获批后在原页面重新提交。</p>
      ${list(data,a=>`<article><div class="rd-line">${pill(states[a.status]||a.status)}<b>${esc(a.purpose)} · ${esc(a.applicant)}</b>${esc(level(a.level))}</div>
        <p>${esc(a.target)} · ${esc(a.preview)} · 到期 ${fmt(a.expires)}<br>${esc(a.sources.map(s=>s.code+' '+s.revision+' (#'+s.id+')').join('、'))}</p>
        <small>${esc(a.id)} · ${esc(a.reviewer)} ${esc(a.reason)}</small>
        <div class="rd-toolbar">${a.can_decide?btn('approve','批准',a.id,true)+btn('reject','拒绝',a.id):''}
        ${a.can_resume?btn('resume','继续原任务',a.id,true):''}
        ${a.applicant===me.name&&['pending','approved'].includes(a.status)?btn('cancel','撤销申请',a.id):''}</div></article>`)}
        <div id="rd-result"></div></section>`;
  }

  /** 审计只接受后端限定的查询条件。 */
  function events(){
    body.innerHTML=`<section><h3>项目审计</h3><form class="rd-grid" data-form="events">
    ${field('user','操作账号','','text',true)}${field('task','任务编号','','text',true)}${field('source','资料版本 ID','','number',true)}
    ${field('since','从','','datetime-local',true)}${field('until','至','','datetime-local',true)}${submit('查阅记录')}</form>
    <div id="rd-logs"></div></section>`;
  }

  /** 表单处理器统一使用后端契约，确认选项独立于模型建议。 */
  async function save(form){
    const data=flatten(form),id=Number(form.dataset.id);
    switch(form.dataset.form){
      case 'login': sessionStorage.removeItem('sendLevel');await api(gov+'login','POST',data); location.reload();return;
      case 'member': await api(gov+'members','POST',data);return open('access');
      case 'level': await api('/document-versions/'+id+'/classification','PATCH',data);return open('access');
      case 'rule':
        for(const key of ['limit','upper'])if(data[key]==='')delete data[key];
        data.choices=data.choices.split(/[,，]/).map(v=>v.trim()).filter(Boolean);
        await api(checks+'rules','POST',data);return open('rules');
      case 'fact':
        facts.push({...data,chunk_id:Number(data.chunk_id),confirmed:!!data.confirmed});
        inside('#rd-facts').innerHTML=list(facts,(f,i)=>`<p>${esc(f.object_id+' · '+f.parameter+' '+f.value+f.unit+' · '+f.excerpt)} ${pill(f.confirmed?'已核对':'待核验')}${btn('remove','移除',i)}</p>`);
        form.reset();return;
      case 'candidate': {
        if(!data.version)throw Error('请先选用在用 PDF');
        const url=new URLSearchParams({parameter:data.parameter,query:data.query,semantic:!!data.semantic});
        const pages=await api(checks+'versions/'+data.version+'/candidates?'+url);
        const box=inside('#rd-candidates');
        box.innerHTML=list(pages,(p,i)=>`<div class="rd-item">${original(data.version,p.page)} · ${esc(p.extraction)}
          <p>${esc(p.excerpt)}</p>${btn('pick','填入原文',i)}${btn('suggest','申请模型辅助提取',i)}</div>`);
        const target=inside('[data-form=fact]').elements;
        box.onclick=async e=>{
          const b=e.target.closest('[data-r]');
          if(!b)return;
          const part=pages[Number(b.dataset.id)];
          let row=part;
          try{
            if(b.dataset.r==='suggest'){
              if(!confirm('申请将当前页前 4000 字发送给已核定的模型服务，继续？'))return;
              row=await api(checks+'versions/'+data.version+'/suggest?chunk_id='+part.chunk_id+'&parameter='+encodeURIComponent(data.parameter),'POST');
            }
            for(const [key,value] of Object.entries({chunk_id:part.chunk_id,parameter:data.parameter,excerpt:row.excerpt,value:row.value||part.values[0]||'',unit:row.unit||''}))target[key].value=value;
            target.confirmed.checked=false;
            target.object_id.focus();
          }catch(ex){message(ex);}
        };
        return;
      }
      case 'launch':{
        const params={versions:values(form,'versions'),rules:values(form,'rules'),facts,objects:data.objects.split(/[,，]/).map(v=>v.trim()).filter(Boolean),parent:previous?.id||null};
        if(!params.versions.length||!params.rules.length)throw Error('请选择在用版本和规则');
        const run=await api(checks+'runs','POST',params);
        return open('runs',run.id);
      }
      case 'filters':return renderFindings(new URLSearchParams(data));
      case 'review':
        data.child=Number(data.child)||null;
        await api(checks+'findings/'+id+'/review','POST',data);return open('runs',currentId);
      case 'link':
        await api(checks+'findings/'+id+'/link','POST',{[data.type]:data.type==='change_id'?Number(data.ref):data.ref});
        return open('runs',currentId);
      case 'events':{
        for(const k of ['since','until'])if(data[k])data[k]=Math.floor(Date.parse(data[k])/1000);
        for(const k in data)if(!data[k])delete data[k];
        const rows=await api(gov+'events?'+new URLSearchParams(data));
        inside('#rd-logs').innerHTML=list(rows,r=>`<div class="rd-item"><b>${fmt(r.created)} · ${esc(r.actor)} · ${esc(r.action)}</b><p>${esc(r.task)} · ${esc(r.detail)}</p></div>`);
        break;
      }
    }
  }

  /** 每个按钮只执行一次，禁止重复提交同一决定。 */
  async function action(button){
    const key=button.dataset.r,id=button.dataset.id;
    if(key==='close'){panel.close();return;}
    if(viewTab.some(t=>t[0]===key))return open(key,Number(id));
    if(key==='copy'){
      const r=rules.find(row=>row.id===Number(id));
      for(const field of body.querySelectorAll('form [name]'))field.value=r[field.name]??'';
      inside('input[name=name]').focus();
    }else if(key==='remove'){facts.splice(Number(id),1);button.parentNode.remove();inside('#rd-facts').querySelectorAll('button').forEach((b,i)=>b.dataset.id=i);}
    else if(key==='logout'){await api(gov+'logout','POST');location.reload();}
    else if(key==='disable'&&confirm('停用该账号并撤销未用授权？')){await api(gov+'members/'+encodeURIComponent(id)+'/disable','POST');await open('access');}
    else if(['approve','reject','cancel'].includes(key)){
      const reason=prompt('请填写'+({approve:'批准',reject:'驳回',cancel:'撤销'})[key]+'依据');
      if(!reason?.trim())return;
      await api(gov+'approvals/'+id+'/decision','POST',{decision:key,reason});
      await approvals();
    }else if(key==='resume'){
      const answer=await api(gov+'approvals/'+id+'/resume','POST');
      await approvals();
      inside('#rd-result').innerHTML=`<article><h3>任务结果</h3><p>${esc(answer.answer||answer.filename)} · ${esc(answer.method||answer.status)}</p>${(answer.citations||[]).map(h=>`<p>${original(h.version_id,h.page)} ${esc(h.excerpt)}</p>`).join('')}</article>`;
      inside('#rd-result').scrollIntoView();
    }else if(key==='retry'){const r=await api(checks+'runs/'+id+'/retry','POST');await open('runs',r.id);}
    else if(key==='export'){
      const data=await api(checks+'runs/'+id+'/export');
      const link=document.createElement('a');
      link.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
      link.download='工程审查-'+id+'.json';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),5000);
    }
  }
  async function perform(target,work){
    error.hidden=true;
    if(target?.disabled)return;
    if(target)target.disabled=true;
    try{await work();}catch(e){message(e);}finally{if(target)target.disabled=false;}
  }
  panel.addEventListener('submit',event=>{
    event.preventDefault();
    perform(event.submitter,()=>save(event.target));
  });
  panel.addEventListener('click',event=>{
    const button=event.target.closest('[data-r]');
    if(button)perform(button,()=>action(button));
  });
  document.addEventListener('click',event=>{
    const button=event.target.closest('[data-checks],.person,[data-resume-summary]');
    if(!button)return;
    event.preventDefault();event.stopImmediatePropagation();
    if(button.dataset.resumeSummary){
      api('/runs/'+button.dataset.resumeSummary+'/summary','POST').then(x=>{button.textContent=x.wording;if(x.narrative)button.parentNode.append(document.createTextNode(x.narrative));}).catch(e=>{button.textContent=e.message;});
      return;
    }
    perform(button,()=>open(button.matches('.person')?'access':'launch'));
  },true);
  const account=document.querySelector('.person');
  if(account){
    account.querySelector('.demo-mark')?.remove();
    account.title='项目账号与授权';
    account.setAttribute('aria-label',account.title);
    api(gov+'me').then(u=>{
      const avatar=account.querySelector('.avatar');
      if(avatar)avatar.textContent=u.name?.slice(0,1)||'我';
      if(u.configured&&!u.name)open('access').catch(message);
    }).catch(message);
  }
})();
