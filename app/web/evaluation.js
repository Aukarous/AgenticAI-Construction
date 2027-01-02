/** @fileoverview 个人评测台。所有项目内容用文本编码展示，复算只提交样本编号。 */
(() => {
  'use strict';
  const api = window.workbenchApi;
  const html = (v) =>
    safe(String(v ?? ''))
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#39;');
  const post = (u, d) => api(u, 'POST', d);
  const btn = (k, t, id = '', main = false) =>
    `<button type="button" data-ev="${k}" data-id="${html(id)}" class="${main ? 'ev-main' : ''}">${html(t)}</button>`;
  const raw = (title, d) =>
    `<details><summary>${html(title)}</summary><pre>${html(JSON.stringify(d, null, 2))}</pre></details>`;
  const options = (rows) =>
    rows.map(([k, v]) => `<option value="${html(k)}">${html(v)}</option>`).join('');
  const tabs = {
    cards: '能力清单',
    cases: '样本与回放',
    runs: '评测报告',
    events: '追踪记录',
    pilots: '个人试点',
    plan: '路线图',
    scenarios:'变更推演', coverage:'试用筛选', local:'本机查询',
  };
  const panel = document.createElement('dialog');
  panel.id = 'ev';
  panel.setAttribute('aria-label', '工作流与评测');
  panel.innerHTML =
    '<header><h2>工作流与评测</h2>' +
    btn('exit', '关闭') +
    '</header><nav></nav><p role="alert"></p><article></article>';
  document.body.append(panel);
  const el = (q) => panel.querySelector(q),
    body = el('article'),
    notice = el('[role=alert]');
  // 服务版脚本加载后加入持久入口，弹窗从业务详情打开时沿用原页面。
  const launch = document.createElement('button');
  launch.type = 'button';
  launch.id = 'ev-open';
  launch.textContent = '工作流与评测';
  // 中间宽度下给导航和重启键留出完整空间，窄屏另起一行。
  const tools = document.createElement('div');
  tools.className = 'wrap ev-tools';
  document.querySelector('header.shell').append(tools);
  const narrow = window.matchMedia('(max-width: 1250px)');
  function placeLaunch() {
    (narrow.matches ? tools : document.querySelector('header .user')).prepend(launch);
  }
  narrow.addEventListener('change', placeLaunch);
  placeLaunch();
  let catalog = [],
    samples = [],
    jobs = [],
    sources = [],
    road,
    sequence = 0,
    timer;
  const name = (k) => catalog.find((v) => v.key === k)?.name || k;
  const flows = () => catalog.filter((v) => v.labels.length);
  const selectFlow = () => options(flows().map((v) => [v.key, v.name]));
  const percent = (v) => (v == null ? '暂无数据' : (v * 100).toFixed(1) + '%');
  const trace = (id) => btn('trace', '追踪 #' + id, id);
  const progress = (j) =>
    `#${j.id} · ${{ queued: '排队', running: '回放中', done: '完成', failed: '中断' }[j.status]} · ${j.completed}/${JSON.parse(j.ids).length}`;
  function render(tab, view) {
    el('nav').innerHTML = Object.entries(tabs)
      .map(([k, t]) => btn(k, t, '', tab === k))
      .join('');
    body.onclick=null;
    body.innerHTML = view;
    body.scrollTop = 0;
  }
  async function refresh() {
    [catalog, samples, jobs, road] = await Promise.all(
      ['/workflows', '/evaluation/cases', '/evaluation/runs', '/roadmap'].map((url) => api(url)),
    );
  }
  function cards() {
    return (
      '<div class="ev-grid">' +
      catalog
        .map(
          (
            c,
          ) => `<section><small>${html(c.entry)} · ${html(c.role)}</small><h3>${html(c.name)}</h3><p>${html(c.action)}</p><p>输入 · ${html(c.inputs)}</p><p>边界 · ${html(c.boundary)}</p><p>验证 · ${html(c.check)}</p><p>依据 · ${html(c.evidence)}</p>
   ${c.labels.length ? '<b>' + c.cases + ' 份样本 · ' + percent(c.last.rate) + '</b><p>' + btn('add', '登记样本', c.key) + (c.last.run ? btn('result', '回看最近评测', c.last.run) + trace(c.last.trace) : '') + '</p>' : '<small>本机专业意见 · 尚未接入批量回放</small>'}</section>`,
        )
        .join('') +
      '</div>'
    );
  }
  function caseList() {
    return (
      btn('add', '新增样本', '', true) +
      '<p>每份冻结输入选择一个标注版本，单轮最多 100 份。</p>' +
      samples
        .map(
          (
            v,
          ) => `<section><label><input type="checkbox" name="sample" value="${v.id}" ${v.latest ? 'checked' : ''}> #${v.id} ${html(name(v.workflow))} · 来源 #${v.source} · ${html(v.expected.status)} ${v.latest ? '' : '（历史）'}</label>
     ${btn('inspect', '冻结依据', v.id)}${v.latest ? btn('edit', '修订预期', v.id) : ''}${trace(v.trace)}</section>`,
        )
        .join('') +
      (samples.length
        ? '<label><input type="checkbox" id="ev-model">额外调用已启用的文本模型整理标签（可能计费）</label>' +
          btn('launch', '开始回放', '', true)
        : '<p>可从规划资料、比选批次、运行诊断或分层筛查加入真实样本。</p>')
    );
  }
  function chooseSource(selected) {
    const key = el('#ev-kind').value;
    const values = sources.map((v, i) => [i, v]).filter(([, s]) => s.workflow === key);
    el('#ev-source').innerHTML = options(values.map(([i, s]) => [i, '#' + s.id + ' · ' + s.title]));
    const item = values.find(
      ([, v]) =>
        v.id === selected?.source &&
        (!selected.subject || key === 'planning' || selected.subject === v.subject),
    );
    if (item) el('#ev-source').value = item[0];
    const inspect=el('#ev-business');
    if(inspect)inspect.hidden=!['bim','cost','carbon','procurement'].includes(key);
    el('#ev-status').innerHTML = options(catalog.find((c) => c.key === key).labels.map((t) => [t, t]));
    el('#ev-text').hidden = key !== 'planning';
    el('#ev-text textarea').value = selected?.subject || sources[el('#ev-source').value]?.subject || '';
    if (!selected?.id) {
      el('#ev-status').insertAdjacentHTML(
        'afterbegin',
        '<option value="" selected disabled>请选择独立核定结果</option>',
      );
      el('#ev-status').value = '';
    }
  }
  async function form(sample) {
    sources = await api('/evaluation/sources');
    if (sample?.source && !sources.some((s) => s.workflow === sample.workflow && s.id === sample.source))
      sources.unshift({
        workflow: sample.workflow,
        id: sample.source,
        title: '已冻结来源',
        subject: sample.subject,
      });
    render(
      'cases',
      `<h3>${sample?.id ? '修订样本 #' + sample.id : '登记独立预期'}</h3>
     <label>工作流<select id="ev-kind">${selectFlow()}</select></label>
     <label>业务依据<select id="ev-source"></select></label>
     <div id="ev-business" hidden>${btn('source-proof','查看业务版本及依据')}<div id="ev-preview"></div></div>
     <label id="ev-text">资料原句<textarea maxlength="1000"></textarea></label>
     <label>本人核定结论<select id="ev-status"></select></label>
     <label>其他判据（JSON，可选）<textarea id="ev-extra" placeholder='{"sources":[1]}'></textarea></label>
     <label>分字段容差（JSON，单位须匹配，编号与条款按原值核对）<textarea id="ev-limits" placeholder='{"metrics.fan.mean":{"absolute":1,"unit":"%"}}'>${html(JSON.stringify(sample?.limits||{}))}</textarea></label>
     <label>兼容旧样本的测量值容差<input type="number" min="0" step="any" id="ev-tolerance" value="${sample?.tolerance || 0}"></label>
     ${btn('save', '保存样本', sample?.id || '', true)}`,
    );
    if (sample?.workflow) el('#ev-kind').value = sample.workflow;
    chooseSource(sample);
    if (sample?.id) {
      for (const k of ['#ev-kind', '#ev-source', '#ev-text textarea']) el(k).disabled = true;
      const { status, ...rest } = sample.expected;
      el('#ev-status').value = status;
      el('#ev-extra').value = JSON.stringify(rest);
    }
  }
  function runList() {
    return (
      jobs
        .map(
          (j) =>
            `<section>${btn('result', progress(j), j.id)} ${html(j.created)} · ${html(j.version)} ${trace(j.trace)}</section>`,
        )
        .join('') || '<p>请从样本库发起第一轮回放。</p>'
    );
  }
  async function result(id, prev) {
    const tag = sequence;
    prev=prev?Number(prev):null;
    const path = '/evaluation/runs/' + id;
    const r = await api(path);
    if (tag !== sequence) return;
    if (['queued', 'running'].includes(r.status)) {
      render('runs', '已完成 ' + r.results.length + ' / ' + r.total);
      timer = setTimeout(() => navigate('result', id), 650);
      return;
    }
    const details = await api(path + '/diff' + (prev ? '?previous=' + prev : ''));
    if (tag !== sequence) return;
    const s = r.summary;
    render(
      'runs',
      `<h3>回放 #${id} · ${html(r.version)}</h3><p>对照 · ${details.previous ? "回放 #"+details.previous+" · "+html(details.previous_rule) : "冻结基线"}</p><p>${html(r.problem)}</p>
    <p>通过 ${s.passed} / ${s.count} · 通过率 ${percent(s.rate)} · 关键误放 ${s.critical} / ${s.should_block}（${s.should_block ? percent(s.unsafe_rate) : "未覆盖"}） · 错引 ${s.evidence_errors} · 数值或判据差异 ${s.value_errors} · 缺证 ${s.missing} · 计算错误 ${s.errors} · 规则用时 ${s.elapsed_ms} ms</p>
    ${trace(r.trace)}${btn('again', '再次回放', id)}${r.status === 'done' ? btn('download', '导出 JSON', id) + btn('pilot', '记录试点', id) : ''}
    <label>对照版本<select id="ev-prev">${options([['', '冻结基线'], ...jobs.filter((j) => j.id !== +id && j.status === 'done').map((j) => [j.id, progress(j)])])}</select></label>
    ${btn('diff', '对比版本', id)}<p>本轮缺少的样本 · ${html(details.removed.join('、') || '无')}</p>
    ${details.rows
      .map((v) => {
        const row = r.results.find((x) => x.sample === v.sample);
        return `<section><h3>#${v.sample} · ${html(name(v.workflow))} · ${v.critical ? '关键误放' : v.problem ? '计算失败' : v.delta.length ? '不一致' : '通过'}</h3>
       <p>原始结论 ${html(v.original || '未记录')} · 对照 ${html(v.old.status)} · 本次 ${html(v.actual.status || v.problem)} · 预期 ${html(v.expected.status)} · ${row.elapsed} ms</p>
       <p>${v.added ? '新增样本 · ' : ''}判据差异 ${v.delta.length} 项 · 结果变化 ${v.changes.length} 项</p>
       ${raw('差异和依据', v)}${row.commentary ? raw('模型整理', JSON.parse(row.commentary)) : ''}
       ${btn('inspect', '查看原始依据', v.sample)}${trace(v.trace)}</section>`;
      })
      .join('')}`,
    );
    el('#ev-prev').value = details.previous || '';
    const url = new URL(location.href);
    url.searchParams.set('evaluation',id);
    if(details.previous) url.searchParams.set('previous',details.previous);
    else url.searchParams.delete('previous');
    history.replaceState(history.state,'',url);
    const download=el('[data-ev=download]');
    if(download)download.dataset.previous=details.previous||'';
    // 把原始输入、规则差异及人工判据放在同一条证据链上。
    for (const section of body.querySelectorAll('section')) {
      const sample = section.querySelector('[data-ev=inspect]')?.dataset.id;
      const row = r.results.find((x) => x.sample === +sample);
      if (!row) continue;
      const differences = document.createElement('ul');
      for (const change of row.delta.slice(0, 20)) {
        const line = document.createElement('li');
        line.textContent =
          change.field +
          ' · 预期 ' +
          JSON.stringify(change.expected) +
          '，实得 ' +
          JSON.stringify(change.actual);
        differences.append(line);
      }
      if (differences.children.length) section.querySelector('details').before(differences);
    }
  }
  function trial(id, parent) {
    const completed = jobs.filter((j) => j.status === 'done');
    if (!completed.length) return render('pilots', '请先完成回放。');
    const old = road.history.find((p) => p.id === +parent);
    const settings = old?.inputs || {};
    const items = {
      monthly: ['月使用次数', 1],
      manual: ['人工单件分钟（缺失时留空）', ''],
      review: ['辅助后单件复核分钟', ''],
      minimum: ['最少独立样本', 20],
      pass_rate: ['通过率下限 %', 90],
      savings: ['节时下限 %', 20],
      risk: ['风险 1–5', 3],
      effort: ['实施投入 1–5', 3],
    };
    render(
      'pilots',
      `<form id="ev-trial"><label>对应工作流<select name="workflow">${selectFlow()}</select></label><label>依据报告<select name="run">${options(completed.map((j) => [j.id, progress(j)]))}</select></label>
    <div class="ev-grid">${Object.entries(items)
      .map(
        ([k, [label, value]]) =>
          `<label>${label}<input type="number" min="0" step="any" name="${k}" value="${settings[k] ?? value}"></label>`,
      )
      .join('')}</div>
    <label>主要误差与改进措施<input name="note" maxlength="400" value="${html(settings.note)}"></label>
    <label><input type="checkbox" name="risk_ok" ${settings.risk_ok ? 'checked' : ''}>风险在本人可接受范围</label>${btn('measure', '保存实测并评估', parent || '', true)}</form>`,
    );
    el('[name=run]').value = id || completed[0].id;
    el('[name=workflow]').value =
      old?.workflow ||
      samples.find((x) =>
        JSON.parse(completed.find((j) => j.id === +el('[name=run]').value).ids).includes(x.id),
      )?.workflow ||
      'planning';
  }
  function plan(history) {
    const rows = history ? road.history : road.actions;
    return (
      btn('pilot', '新增试点', '', true) +
      rows
        .map(
          (
            r,
          ) => `<section><h3>${html(name(r.workflow))} · ${html(r.decision)}</h3><p>${html(r.reason)} · ${html(r.task)}</p>
   ${
     r.id
       ? `<p>月节省 ${r.minutes_month ?? '待补基线'} 分钟 · 优先分 ${r.priority} · ${html(r.created)}</p>
   ${raw('实测与规则', r.inputs)}${btn('result', '评测报告', r.run)}${btn('revise', '重新实测', r.id)}${trace(r.trace)}`
       : btn('add', '登记样本', r.workflow)
   }</section>`,
        )
        .join('')
    );
  }
  async function navigate(k, id, selected) {
    clearTimeout(timer);
    const request = ++sequence;
    notice.textContent = '';
    try {
      if (!panel.open) {
        panel.showModal();
        if (!(k in tabs)) await refresh();
      }
      if (k in tabs) {
        // 离开报告后刷新不应重新打开先前的对照结果。
        // 卡片和样本列表都有登记按钮。切换时立即撤下旧入口，防止误选上一页的流程。
        body.replaceChildren();
        const address=new URL(location.href);
        address.searchParams.delete('evaluation');
        address.searchParams.delete('previous');
        history.replaceState(history.state,'',address);
        await refresh();
        if (request !== sequence) return;
        if (['scenarios', 'coverage', 'local'].includes(k)) {
          await window.showEvidence(k, { api, post, html, raw, btn, render, options, samples, flows, name, trace, runId: id });
          return;
        }
        if (k === 'events') {
          const events = await api('/traces');
          render(
            k,
            events
              .map(
                (x) =>
                  '<section>' +
                  trace(x.id) +
                  ' ' +
                  html(x.created) +
                  ' · ' +
                  html(x.actor) +
                  ' · ' +
                  html(x.action) +
                  ' · ' +
                  html(name(x.workflow)) +
                  '</section>',
              )
              .join('') || '暂无追踪记录',
          );
          return;
        }
        render(
          k,
          { cards, cases: caseList, runs: runList, pilots: () => plan(true), plan: () => plan(false) }[
            k
          ](),
        );
        return;
      }
      if(k==='reopen')return await result(id,ref.get('previous'));
      if (k === 'add') return await form(selected || { workflow: id });
      if (k === 'inspect' || k === 'edit') {
        const v = await api('/evaluation/cases/' + id);
        if (k === 'edit') return await form(v);
        render(
          'cases',
          btn('edit', '修订预期', id) +
            trace(v.trace) +
            '<pre>' +
            html(JSON.stringify(v, null, 2)) +
            '</pre>',
        );
        return;
      }
      if (k === 'source-proof') {
        const chosen=sources[el('#ev-source').value];
        if(!chosen)throw Error('请先完成对应业务报告');
        const data=await api('/evaluation/sources/'+chosen.workflow+'/'+chosen.id);
        el('#ev-preview').innerHTML=raw('核对资料与关联版本',data);
        el('#ev-preview details').open=true;
        return;
      }
      if (k === 'save') {
        const source = sources[el('#ev-source').value];
        if (!source) throw Error('请先登记对应业务记录');
        if (!el('#ev-status').value) throw Error('请选择本人核定结论');
        const extra = JSON.parse(el('#ev-extra').value || '{}');
        if (!extra || Array.isArray(extra) || typeof extra !== 'object') throw Error('请填写 JSON 对象');
        await post('/evaluation/cases', {
          workflow: source.workflow,
          source: source.id,
          subject: source.workflow === 'planning' ? el('#ev-text textarea').value : source.subject || '',
          parent: +id || null,
          expected: { ...extra, status: el('#ev-status').value },
          tolerance: +el('#ev-tolerance').value, limits:JSON.parse(el('#ev-limits').value||'{}'),
        });
        return await navigate('cases');
      }
      if (k === 'launch' || k === 'again') {
        const cases =
          k === 'launch'
            ? [...body.querySelectorAll('[name=sample]:checked')].map((t) => +t.value)
            : JSON.parse(jobs.find((x) => x.id === +id).ids);
        if (!cases.length) throw Error('请至少选择一条样本');
        const j = await post('/evaluation/runs', {
          cases,
          explain: k === 'launch' && el('#ev-model').checked,
        });
        await refresh();
        return await result(j.id);
      }
      if (k === 'result' || k === 'diff')
        return await result(id, k === 'diff' ? el('#ev-prev').value : null);
      if (k === 'trace') {
        const t = await api('/traces/' + id);
        render(
          'runs',
          '<h3>证据追踪 #' +
            id +
            '</h3>' +
            (t.run ? btn('result', '回看报告', t.run) : '') +
            (t.source ? btn('inspect', '样本依据', t.source) : '') +
            t.events
              .map(
                (v) =>
                  (v.sample ? btn('inspect', '样本 #' + v.sample, v.sample) : '') +
                  '<section><b>' +
                  html(v.action) +
                  '</b> ' +
                  html(v.created || '') +
                  '<pre>' +
                  html(JSON.stringify(v, null, 2)) +
                  '</pre></section>',
              )
              .join(''),
        );
        return;
      }
      if (k === 'download') {
        const a = document.createElement('a');
        const prev=el('[data-ev=download]').dataset.previous;
        a.href = '/api/v1/evaluation/runs/' + id + '/export'+(prev?'?previous='+prev:'');
        a.download = 'report.json';
        a.click();
        return;
      }
      if (k === 'pilot' || k === 'revise')
        return trial(k === 'pilot' ? +id : null, k === 'revise' ? id : null);
      if (k === 'measure') {
        const data = Object.fromEntries(new FormData(el('form')));
        for (const key of Object.keys(data))
          if (!['note', 'workflow', 'risk_ok'].includes(key)) data[key] = data[key] ? +data[key] : null;
        data.risk_ok = Boolean(data.risk_ok);
        await post(id ? '/pilots/' + id + '/assess' : '/pilots', data);
        return await navigate('plan');
      }
    } catch (error) {
      notice.textContent = error.message;
    }
  }
  launch.addEventListener('click', () => navigate('cards'));
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-ev],[data-sample]');
    if (!button || button.disabled) return;
    const { ev, id, sample, source, subject } = button.dataset;
    if (ev === 'exit') {
      panel.close();
      return;
    }
    button.disabled = true;
    navigate(ev || 'add', id, sample ? { workflow: sample, source: +source, subject } : null).finally(
      () => (button.disabled = false),
    );
  });
  panel.addEventListener('change', (event) => {
    if (['ev-kind','ev-source'].includes(event.target.id)&&el('#ev-preview'))el('#ev-preview').replaceChildren();
    if (event.target.id === 'ev-kind') chooseSource();
    if (event.target.id === 'ev-source')
      el('#ev-text textarea').value = sources[event.target.value]?.subject || '';
  });
  panel.addEventListener('close', () => {
    clearTimeout(timer);
    sequence++;
    body.replaceChildren();
    const url=new URL(location.href);
    url.searchParams.delete('evaluation');url.searchParams.delete('previous');
    history.replaceState(history.state,'',url);
  });
  const ref=new URLSearchParams(location.search);
  if (/^[1-9]\d*$/.test(ref.get('evaluation')||'')) navigate('reopen',ref.get('evaluation'));
})();
