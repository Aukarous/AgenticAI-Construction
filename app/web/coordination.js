/**
 * @fileoverview 服务版工作台。复用现有导航、弹窗、图标和文本转义函数。
 * @typedef {{discipline:string,zone:string,issue_id:string,description:string,
 *     due_date:string,linked_document:?string}} Issue
 * @typedef {{discipline:string,zone:string,rfi_id:string,question:string,due_date:string}} Rfi
 * @typedef {{discipline:string,zone:string,open_issues:Issue[],overdue_issues:string[],
 *     unlinked_issues:string[]}} Group
 * @typedef {{as_of:string,open_issues:number,overdue_issues:number,unlinked_issues:number,
 *     open_rfis:number,new_issues:number,groups:Group[],rfis:Rfi[],citations:Reference[],
 *     unverified:string[],outdated:string[]}} Stats
 * @typedef {{issue_id:string,filename:string,version_id:number,revision:string,page:?number,
 *     ifc_id:?string,excerpt:string}} Reference
 * @typedef {{id:number,status:string,as_of:string,created_at:string}} Header
 * @typedef {{actor:string,occurred_at:string,action:string,task:string,tools_used:string[]}} EventLog
 * @typedef {{finding:string,sources:string[],risks:string[],assumptions:string[],
 *     confidence:string,recommended_action:string,wording:string,statistics:Stats}} Finding
 * @typedef {Header & {result:Finding,review:?{reviewer:string,comment:string},
 *     audit:EventLog[]}} Report
 */
(() => {
  'use strict';
  /** @type {Record<string, string>} */
  const labels = {pending:'待复核', approved:'已通过', rejected:'已退回', generated:'起草'};
  const entry = document.createElement('button');
  const mode = document.querySelector('.user .mode');
  const originalMode = mode.textContent;
  entry.textContent = '设计协调';
  document.querySelector('.nav [data-page="home"]').after(entry);
  // 每次刷新都分配序号，避免较慢的旧查询覆盖新日期的结果。
  let version = 0;
  let selectedDate = '';
  let generating = false;

  /**
   * 服务器校验错误只展示字段名和提示，不将原始用户输入拼进页面。
   * @template T
   * @param {string} path
   * @param {RequestInit} [options]
   * @return {Promise<T>}
   */
  async function request(path, options = {}) {
    const response = await fetch('/api/v1' + path, {cache:'no-store', ...options});
    if (!response.ok) {
      const detail = (await response.json().catch(() => ({}))).detail;
      if (Array.isArray(detail) && detail.length) {
        const problem = detail[0];
        throw new Error(problem.loc.slice(1).join('.') + ' ' + problem.msg);
      }
      throw new Error(typeof detail === 'string' ? detail : '服务暂时不可用，请重试');
    }
    return response.json();
  }

  /**
   * @template T
   * @param {string} path
   * @param {object} body
   * @return {Promise<T>}
   */
  function post(path, body) {
    // 复用工作台的请求头，周报与问答遵循相同的输入等级。
    return window.workbenchApi('/coordination' + path, 'POST', body);
  }

  /** @param {string} stamp @return {string} */
  function localTime(stamp) {
    return new Date(stamp).toLocaleString('zh-CN', {hour12:false});
  }

  /** @param {Stats} stats @return {string} */
  function metrics(stats) {
    const cards = [
      ['未关闭问题', stats.open_issues, '近 7 天新增 ' + stats.new_issues + ' 项'],
      ['已逾期', stats.overdue_issues, '截止日早于统计日'],
      ['缺少关联资料', stats.unlinked_issues, '另有 '+stats.unverified.length+' 项名称待核验'],
      ['待答复 RFI', stats.open_rfis, '未答复的信息请求']
    ];
    return `<div class="co-metrics">${cards.map(([name, value, note], i) => `
      <section class="panel"><span>${name}</span>
      <b class="${value && (i === 1 || i === 2) ? 'co-risk' : ''}">${value}</b>
      <small>${note}</small></section>`).join('')}</div>`;
  }

  /** @param {Stats} stats @param {Issue} item @param {boolean} frozen @return {string} */
  function references(stats,item,frozen) {
    const citations=stats.citations.filter(c=>c.issue_id===item.issue_id);
    const label=stats.unverified.includes(item.issue_id)?' · 资料名称待核验':'';
    const warning=stats.outdated.includes(item.issue_id)?'<em>关联版本待复核</em>':'';
    const links=citations.map(c=>`<div class="co-cite">
      <a href="/api/v1/document-versions/${c.version_id}/preview${c.page?'#page='+c.page:''}" target="_blank" rel="noopener">
        ${safe(c.filename)} · ${safe(c.revision)} · ${c.page?'第 '+c.page+' 页':safe(c.ifc_id)}</a>
      ${frozen?`<p>${safe(c.excerpt)}</p>`:''}</div>`).join('');
    const button=frozen?'':`<button class="kb-link" data-k="manage" data-issue="${safe(item.issue_id)}"
      data-query="${safe(item.description)}">${citations.length?'管理依据':'关联资料'}</button>
      <button class="kb-link" data-from-issue="${safe(item.issue_id)}" data-zone="${safe(item.zone)}"
        data-reason="${safe(item.description)}">发起变更审查</button>`;
    const name=item.linked_document || (citations.length?'已确认资料':'缺少关联资料');
    return `<small>截止 ${safe(item.due_date)} · ${safe(name)}${label}</small>${links}${warning}${button}`;
  }

  /** @param {Stats} stats @param {boolean} [frozen] @return {string} */
  function issues(stats,frozen=false) {
    return stats.groups.map(group => `<details class="co-group" open>
      <summary>${safe(group.discipline)} · ${safe(group.zone)}
        <span>${group.open_issues.length} 项</span></summary>
      ${group.open_issues.map(item => `<div class="co-line">
        <div><strong>${safe(item.issue_id)}</strong>　${safe(item.description)}</div>
        ${references(stats,item,frozen)}
        ${group.overdue_issues.includes(item.issue_id) ? '<em>逾期</em>' : ''}
      </div>`).join('')}</details>`).join('') || '<p class="empty">当前没有未关闭问题</p>';
  }

  /** @param {Rfi[]} items @return {string} */
  function rfis(items) {
    return items.map(item => `<div class="co-line">
      <div><strong>${safe(item.rfi_id)}</strong>　${safe(item.question)}</div>
      <small>${safe(item.discipline)} · ${safe(item.zone)} · 截止 ${safe(item.due_date)}</small>
    </div>`).join('') || '<p class="empty">当前没有待答复的信息请求</p>';
  }

  /** @param {Header[]} reports @return {string} */
  function historyList(reports) {
    return reports.map(row => `<button class="co-history" data-report="${row.id}">
      <span><strong>${row.as_of} 周报</strong>
      <small>编号 ${row.id} · ${localTime(row.created_at)}</small></span>
      <span class="co-tag ${row.status}">${labels[row.status]}</span>
      </button>`).join('') || '<p class="empty">生成第一份周报后，可在这里复核并查看历史记录。</p>';
  }

  /** 根据统计日读取服务端结果，离开页面后不再渲染旧请求。 @return {Promise<void>} */
  async function refresh() {
    const ticket = ++version;
    const target = document.getElementById('co-results');
    if (!target) return;
    target.setAttribute('aria-busy','true');
    const generate = document.getElementById('co-generate');
    generate.disabled = true;
    try {
      /** @type {[Stats, Header[], {demo:boolean}]} */
      const [stats, reports, health] = await Promise.all([
        request('/coordination/statistics' + (selectedDate ? '?as_of=' + selectedDate : '')),
        request('/coordination/reports'), request('/health')
      ]);
      if (ticket !== version || !target.isConnected) return;
      selectedDate = stats.as_of;
      document.getElementById('co-date').value = selectedDate;
      mode.textContent = health.demo ? '演示台账' : '项目台账';
      document.getElementById('co-source').textContent = health.demo
        ? '演示台账 · 本机保存，重启后保留' : '项目台账 · 本机保存';
      target.innerHTML = metrics(stats) + `<div id="co-field"></div><div class="co-layout">
        <section class="panel">
          <div class="section-head"><h2>协调台账</h2>
            <button class="link" id="co-import">导入台账 ${icon('plus')}</button></div>
          <div class="tabs">
            <button aria-pressed="true" data-ledger="issues">未关闭问题 ${stats.open_issues}</button>
            <button aria-pressed="false" data-ledger="rfis">信息请求 ${stats.open_rfis}</button>
          </div>
          <div id="co-items">${issues(stats)}</div>
        </section>
        <aside class="panel">
          <div class="section-head"><h2>周报记录</h2>
          <span class="co-tag pending">${reports.filter(item => item.status==='pending').length} 待复核</span></div>
          ${historyList(reports)}
        </aside></div>
        <p class="foot">按当前状态统计已提出的事项，包含以往未关闭的问题。复核仅针对周报，不自动分发。</p>`;
      window.siteWeekly(target.querySelector('#co-field'));
      target.querySelectorAll('[data-ledger]').forEach(button => {
        button.onclick = () => {
          target.querySelectorAll('[data-ledger]').forEach(tab => tab.setAttribute('aria-pressed', String(tab === button)));
          target.querySelector('#co-items').innerHTML = button.dataset.ledger === 'issues'
            ? issues(stats) : rfis(stats.rfis);
        };
      });
      target.querySelector('#co-import').onclick = importDialog;
      target.querySelectorAll('[data-report]').forEach(button => {
        button.onclick = () => openReport(Number(button.dataset.report));
      });
      generate.disabled = generating;
    } catch (error) {
      if (ticket === version) {
        target.innerHTML = `<p class="error" role="alert">${safe(error.message)}，请点击刷新。</p>`;
      }
    } finally {
      if (ticket === version) target.removeAttribute('aria-busy');
    }
  }

  /** @param {Report} report @return {void} */
  function reportDialog(report) {
    const result = report.result;
    const stats = result.statistics;
    const review = report.review;
    show(`设计协调周报 · ${report.as_of}`, `<div class="co-report">
      <div class="row"><b class="co-tag ${report.status}">${labels[report.status]}</b>
        <small>编号 ${report.id} · 置信度${result.confidence === 'High' ? '高' : '中'} · ${safe(result.wording)}</small></div>
      <h3>协调摘要</h3><p class="co-text">${safe(result.finding)}</p>
      ${result.risks.length ? `<div class="note">${result.risks.map(safe).join('<br>')}</div>` : ''}
      <p>${safe(result.recommended_action)}</p>
      <details class="co-group"><summary>统计依据与来源（${result.sources.length}）</summary>
        <p>${result.assumptions.map(safe).join('<br>')}</p>
        <p>${result.sources.map(safe).join('、')}</p>
        ${issues(stats,true)}${rfis(stats.rfis)}
      </details>
      <details class="co-group"><summary>操作记录</summary>
        ${report.audit.map(event => `<p>${localTime(event.occurred_at)} · ${safe(event.actor)} · ${labels[event.action]}<br>
          <small>${safe(event.task)}　${event.tools_used.map(safe).join(' · ')}</small></p>`).join('')}
      </details>
      ${review ? `<h3>复核人 · ${safe(review.reviewer)}</h3>
          <p class="co-text">${safe(review.comment || '复核通过')}</p>` :
        `<form id="co-review">
          <label class="label" for="co-reviewer">复核人</label>
          <input class="field" id="co-reviewer" name="reviewer" required maxlength="80" placeholder="请输入姓名">
          <label class="label" for="co-comment">复核意见</label>
          <textarea class="field" id="co-comment" name="comment" maxlength="1000" rows="2" placeholder="退回时请说明原因"></textarea>
          <p role="alert" class="error"></p>
          <div class="bottom">
            <button class="btn" type="submit" value="rejected">退回修改</button>
            <button class="btn primary" type="submit" value="approved">复核通过</button>
          </div>
        </form>`}</div>`);
    if (!review) {
      const form = document.getElementById('co-review');
      form.onsubmit = async event => {
        event.preventDefault();
        // 只接受明确提交的复核决定，服务器另有原子状态检查。
        const decision = event.submitter?.value;
        if (!decision) return;
        const reviewer = form.elements.reviewer.value.trim();
        const comment = form.elements.comment.value.trim();
        const feedback = form.querySelector('.error');
        if (!reviewer || (decision === 'rejected' && !comment)) {
          feedback.textContent = !reviewer ? '请填写复核人' : '退回时请填写复核意见';
          return;
        }
        form.querySelectorAll('button').forEach(button => {button.disabled = true;});
        try {
          /** @type {Report} */
          const updated = await post('/reports/' + report.id + '/review', {reviewer, comment, decision});
          if (modal.open && form.isConnected) reportDialog(updated);
        } catch (error) {
          feedback.textContent = error.message;
          form.querySelectorAll('button').forEach(button => {button.disabled = false;});
        } finally {
          await refresh();
        }
      };
    }
  }

  /** @param {number} id @return {Promise<void>} */
  async function openReport(id) {
    const ticket = ++detailRequest;
    try {
      /** @type {Report} */
      const report = await request('/coordination/reports/' + id);
      if (page === 'coordination' && !modal.open && ticket === detailRequest) reportDialog(report);
    } catch (error) {
      toast(error.message);
    }
  }

  /** @return {Promise<void>} */
  async function generateReport() {
    const button = document.getElementById('co-generate');
    if (generating || !selectedDate) return;
    generating = button.disabled = true;
    button.textContent = '正在起草…';
    try {
      /** @type {Report} */
      const report = await post('/reports', {as_of:selectedDate,...window.siteSelection()});
      if (button.isConnected && !modal.open) reportDialog(report);
    } catch (error) {
      toast(error.message);
    } finally {
      generating = false;
      button.textContent = '生成周报';
      await refresh();
    }
  }

  /** 向用户提供与服务端契约一致的 JSON 样例，文件只提交给同源服务。 @return {void} */
  function importDialog() {
    show('导入协调台账', `<form id="co-upload">
      <p>支持 JSON 和 Excel（.xlsx），每次最多 1,000 条、2 MiB。只追加新编号，遇到重复编号整批取消。</p>
      <p>Excel 工作表命名为 issues 或 rfis，首行使用对应英文字段名，日期格式为 YYYY-MM-DD。</p>
      <a class="promptlink" id="co-example" download="coordination.json">下载 JSON 样例</a>
      <label class="label" for="co-file">选择台账</label>
      <input class="field" id="co-file" type="file" accept=".json,.xlsx" required>
      <p role="alert" class="error"></p>
      <div class="bottom"><button type="submit" class="btn primary">确认导入</button></div>
    </form>`);
    const common = {discipline:'建筑',zone:'A 座',raised_date:selectedDate,due_date:selectedDate,status:'Open'};
    const sample = {
      issues:[{issue_id:'EX-001',...common,description:'核对入口雨棚尺寸',linked_document:'A-01'}],
      rfis:[{rfi_id:'EX-R01',...common,question:'请确认入口详图的版本'}]
    };
    document.getElementById('co-example').href =
      'data:application/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(sample, null, 2));
    const form = document.getElementById('co-upload');
    form.onsubmit = async event => {
      event.preventDefault();
      const file = form.querySelector('input').files[0];
      const submit = form.querySelector('button');
      submit.disabled = true;
      try {
        if (file.size > 2 * 1024 * 1024) throw new Error('文件上限为 2 MiB');
        /** @type {{issues:number,rfis:number}} */
        let result;
        if (/\.xlsx$/i.test(file.name)) {
          result = await request('/coordination/import/excel', {method:'POST',body:file});
        } else {
          result = await post('/import', JSON.parse(await file.text()));
        }
        if (form.isConnected) modal.close();
        toast(`已导入 ${result.issues} 项问题、${result.rfis} 项信息请求`);
        await refresh();
      } catch (error) {
        form.querySelector('.error').textContent =
          error instanceof SyntaxError ? '请检查 JSON 文件格式' : error.message;
        submit.disabled = false;
      }
    };
  }

  /** 复用工作台的导航状态，刷新链接时保留当前模块。 @return {void} */
  function enter() {
    navigate('coordination');
    entry.setAttribute('aria-current','page');
    history.replaceState(null, '', '#coordination');
    app.innerHTML = `<section class="co-page">
      <div class="page-top">
        <div><p class="eyebrow" id="co-source">正在读取台账…</p><h1>设计协调</h1></div>
        <div class="co-tools">
          <label>统计日 <input type="date" id="co-date" min="0001-01-01" max="9999-12-31" required></label>
          <button class="btn" id="co-refresh">刷新</button>
          <button class="btn primary" id="co-generate" disabled>生成周报</button>
        </div>
      </div>
      <div id="co-results" aria-live="polite"></div>
    </section>`;
    const picker = document.getElementById('co-date');
    picker.onchange = () => {
      if (!picker.checkValidity()) {
        picker.value = selectedDate;
        return;
      }
      selectedDate = picker.value;
      refresh();
    };
    document.getElementById('co-refresh').onclick = refresh;
    document.getElementById('co-generate').onclick = generateReport;
    refresh();
  }

  let detailRequest = 0;
  entry.onclick = enter;
  window.addEventListener('knowledge:linked', () => {
    if (page === 'coordination') refresh();
  });
  // 重启后沿用当前统计日重新查询，保留当前导航。
  window.addEventListener('workbench:restarted', () => {
    if (page === 'coordination') refresh();
  });
  document.addEventListener('click', () => {
    if (page !== 'coordination' && location.hash === '#coordination') {
      mode.textContent = originalMode;
      history.replaceState(null, '', location.pathname + location.search);
    }
    // 原工作台的弹窗操作可能重绘主视图，返回时恢复台账。
    if (page === 'coordination' && !document.getElementById('co-results')) enter();
  });
  if (location.hash === '#coordination') enter();
})();
