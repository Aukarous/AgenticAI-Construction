/** @fileoverview 个人试用、变更依据及本机快查。展示与导出使用同一份报告。 */
(() => {
  'use strict';
  const root = '/evaluation/scenarios';
  const byId = (id) => document.querySelector('#ev #' + id);
  const fields = (node) => Object.fromEntries(new FormData(node));
  function download(filename, value) {
    const a = document.createElement('a');
    const u = URL.createObjectURL(
      new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }),
    );
    a.href = u;
    a.download = filename + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(u), 1500);
  }
  window.showEvidence = async (tab, context) => {
    const { api, post, html: h, raw, render, options, samples, flows, name, trace } = context;
    const action = (k, label, id = '') =>
      '<button type="button" data-proof="' + k + '" data-key="' + h(id) + '">' + h(label) + '</button>';
    const table = (head, lines) =>
      '<div class="ev-scroll"><table><thead><tr>' +
      head.map((v) => '<th>' + h(v) + '</th>').join('') +
      '</tr></thead><tbody>' +
      lines.map((row) => '<tr>' + row.map((v) => '<td>' + h(v) + '</td>').join('') + '</tr>').join('') +
      '</tbody></table></div>';
    const select = (k, t, rows) =>
      '<label>' + t + '<select name="' + k + '">' + options(rows) + '</select></label>';
    const text = (k, t, value = '', type = 'text') =>
      '<label>' + t + '<input name="' + k + '" type="' + type + '" value="' + h(value) + '"></label>';
    const available = (await api('/workflows')).map((x) => [x.key, x.name]);
    const choices = (items) => [
      ['', '请选择业务版本'],
      ...items.map((x) => [x.id, '#' + x.id + ' ' + x.name]),
    ];
    let result, rendered;
    if (tab === 'local') {
      const refs = await api(root + '/sources');
      rendered =
        '<h3>本机快查</h3><p>只从已登记的台账读取。点击查询后可核对编号、版本、日期和依据。</p>' +
        '<div class="ev-grid"><section><h3>未关闭设计问题</h3><form>' +
        text('zone', '区域（留空查全部）') +
        text('as_of', '核对日期', '', 'date') +
        action('open-issues', '列出未结问题') +
        '</form></section>' +
        '<section><h3>规划约束</h3><form>' +
        select('version', '条款集版本', choices(refs.rules)) +
        action('planning-constraints', '核对条款与原页') +
        '</form></section>' +
        '<section><h3>外墙造价变动</h3><form>' +
        select('version', '含基准的测算', choices(refs.costs)) +
        text('code', '清单行号（留空按构件名称筛选）') +
        action('facade-cost-movement', '查看量价变动') +
        '</form></section></div>';
    }
    if (tab === 'coverage') {
      const a = await api('/workflows/coverage');
      const values = a.backlog.map((t) => [t.id, '#' + t.id + ' ' + t.inputs.name]);
      rendered =
        '<h3>个人试用筛选</h3><p>先登记用途、频率和风险。缺少人工基线时保留补测任务。级别从 1 到 5，未填表示尚未自测。</p>' +
        '<form id="ev-fit">' +
        select('parent', '重新测量', [['', '新建候选'], ...values]) +
        select('workflow', '业务流程', available) +
        text('name', '任务名称') +
        text('inputs', '可用输入') +
        text('purpose', '预计用途') +
        text('measure', '效果衡量方式') +
        '<div class="ev-grid">' +
        Object.entries({
          monthly: ['每月次数', 2],
          manual: ['人工分钟 / 件', ''],
          risk: ['风险', 2],
          effort: ['投入', 3],
          target: ['目标技能等级', 3],
        })
          .map(([k, [label, v]]) => text(k, label, v, 'number'))
          .join('') +
        '</div>' +
        '<label><input type="checkbox" name="review" checked>由本人核对</label>' +
        '<details><summary>个人技能自测</summary><div class="ev-grid">' +
        a.skills.map((v, i) => text('skill' + i, v, '', 'number')).join('') +
        '</div></details>' +
        action('screen', '保存并筛选') +
        '</form>' +
        '<h3>优先试用顺序</h3><p>优先验证已具备输入、可核定输出、可计量且风险较低的任务。</p>' +
        (a.backlog
          .map(
            (r) =>
              '<section><strong>' +
              h(r.inputs.name) +
              ' · ' +
              h(r.stage) +
              '</strong><p>优先分 ' +
              h(r.priority) +
              ' · ' +
              h(r.task) +
              '</p>' +
              raw('技能差距及改进建议', r.gaps) +
              context.btn('add', '登记样本', r.workflow) +
              trace(r.trace) +
              '</section>',
          )
          .join('') || '<p>尚无候选</p>') +
        '<h3>覆盖情况</h3><p>每项按 10 个条件计分，缺项逐项列出。工作流有登记记录时仍需验证实际结果。</p>' +
        table(
          ['工作流', '阶段', '核对人', '实测份数', '覆盖率', '待补项'],
          a.items.map((x) => [
            x.name,
            x.phase,
            x.role,
            x.tests,
            x.coverage + '%',
            x.gaps.join('、') || '齐备',
          ]),
        ) +
        raw('全部核验指标和技能历史', a) +
        '<a download href="/api/v1/roadmap/export">下载路线图 CSV</a>';
      render(tab, rendered + '<div id="ev-evidence-output"></div>');
      byId('ev-fit').elements.parent.onchange = (event) => {
        const parent = a.backlog.find((x) => x.id === +event.target.value);
        const f = byId('ev-fit');
        if (!parent) {
          f.reset();
          return;
        }
        for (const [k, v] of Object.entries(parent.inputs))
          if (k !== 'parent' && f.elements[k]) f.elements[k].value = v ?? '';
        f.elements.review.checked = parent.inputs.review;
        a.skills.forEach((s, i) => (f.elements['skill' + i].value = parent.inputs.skills[s] || ''));
      };
      byId('ev-fit').dataset.skills = JSON.stringify(a.skills);
    }
    if (tab === 'scenarios') {
      const a = await api(root);
      const candidates = samples.filter(
        (x) => x.latest && !['equipment', 'manufacturing'].includes(x.workflow),
      );
      const runs = a.choices;
      rendered =
        '<h3>材料替换 · 变更推演</h3><p>隔离环境内重算，不改变申请、签署、采购或现场台账。缺项会列入核查清单。</p>' +
        '<form id="ev-chain">' +
        text('name', '场景名称') +
        select('run', '设计变更与当前批次', [
          ['', '请选择已完成专业计算的变更'],
          ...runs.map((x) => [x.id, '#' + x.change_id + ' · ' + x.title + ' · 修订 ' + x.revision]),
        ]) +
        '<p>从样本库为每个环节勾选一条。造价、碳和采购需与当前变更关联。</p>' +
        candidates
          .map(
            (x) =>
              '<label><input type="checkbox" name="sampleId" value="' +
              x.id +
              '"> ' +
              h(name(x.workflow)) +
              ' · 样本 #' +
              x.id +
              ' · 依据 #' +
              x.source +
              ' ' +
              h(x.subject?.slice(0, 50)) +
              '</label>',
          )
          .join('') +
        text('note', '关联说明及核对范围') +
        action('register', '登记推演') +
        '</form>' +
        '<h3>推演历史</h3>' +
        a.items
          .map(
            (x) =>
              '<section>#' +
              x.id +
              ' · ' +
              h(x.title) +
              ' · 申请 #' +
              x.change_id +
              ' ' +
              action('replay', '隔离复算', x.id) +
              action('evidence', '查看证据', x.id) +
              '</section>',
          )
          .join('');
      render(tab, rendered + '<div id="ev-evidence-output"></div>');
      const form = byId('ev-chain');
      form.dataset.choices = JSON.stringify(runs);
      if (context.runId) {
        const current = runs.find((row) => row.id === context.runId);
        if (!current) throw Error('历史审查已换版，请选择最新批次');
        form.elements.namedItem('run').value = current.id;
        form.elements.namedItem('name').value = current.title;
      }
    }
    if (tab === 'local') render(tab, rendered + '<div id="ev-evidence-output"></div>');
    const output = byId('ev-evidence-output');
    const view = output.parentElement;
    // 仅处理当前内容，导航后保留全局委托按钮。
    // 响应仅写入当前报告容器。
    view.onclick = async (event) => {
      const b = event.target.closest('[data-proof]');
      if (!b || b.disabled || !output.isConnected) return;
      b.disabled = true;
      const { proof: k, key: id } = b.dataset;
      const form = b.closest('form');
      const data = form ? fields(form) : {};
      try {
        if (k === 'screen') {
          const skills = {};
          JSON.parse(form.dataset.skills).forEach((s, i) => {
            if (data['skill' + i]) skills[s] = +data['skill' + i];
            delete data['skill' + i];
          });
          data.skills = skills;
          data.manual = data.manual ? +data.manual : null;
          data.parent = +data.parent || null;
          data.review = !!data.review;
          await post('/pilots/screen', data);
          return await window.showEvidence(tab, context);
        }
        if (k === 'register') {
          const run = JSON.parse(form.dataset.choices).find((x) => x.id === data.run);
          if (!run) throw Error('请选择本次申请的实际批次');
          const saved = await post(root, {
            change: run.change_id,
            run: data.run,
            name: data.name,
            note: data.note,
            samples: new FormData(form).getAll('sampleId').map(Number),
          });
          await window.showEvidence(tab, context);
          byId('ev-evidence-output').innerHTML =
            '<p>已登记场景 #' + saved.id + '</p>' + action('replay', '隔离复算', saved.id);
          return;
        }
        if (k === 'save') {
          if (result) download('evidence-' + id, result);
          return;
        }
        if (tab === 'local') {
          for (const k of Object.keys(data)) if (!data[k].trim()) delete data[k];
          result = await api('/local/' + k + '?' + new URLSearchParams(data));
          const rows = result.rows;
          const values = rows.map((x) =>
            k === 'open-issues'
              ? [x.issue_id, x.zone, x.description, x.due_date, x.overdue ? '逾期' : '跟进', x.source]
              : k === 'planning-constraints'
                ? [x.metric, x.op, x.limit, x.unit, x.source, x.excerpt || '人工条款']
                : [
                    x.code,
                    x.status,
                    x.delta,
                    x.quantity_effect,
                    x.price_effect,
                    x.current?.rate_source || x.original?.rate_source,
                  ],
          );
          output.innerHTML =
            '<section><h3>查询结果 · ' +
            rows.length +
            ' 条</h3><p>' +
            h(result.as_of) +
            ' · ' +
            h(result.scope || result.name || '造价版本 #' + result.version) +
            '</p>' +
            (k === 'facade-cost-movement'
              ? '<p>差额 ' + h(result.total ?? '口径不全或没有匹配行') + ' ' + h(result.unit) + '</p>'
              : '') +
            table(
              k === 'open-issues'
                ? ['编号', '区域', '内容', '期限', '状态', '来源']
                : k === 'planning-constraints'
                  ? ['指标', '方向', '限值', '单位', '出处', '原文']
                  : ['清单', '可比性', '差额', '量差', '价差', '出处'],
              values,
            ) +
            raw('核对版本及原始证据', result) +
            action('save', '导出查询', 'local') +
            '</section>';
        } else {
          const path = root + '/' + id;
          if (k === 'replay') await post(path + '/runs', {});
          const prev = k === 'compare' ? byId('ev-contrast').value : '';
          result = await api(path + '/evidence' + (prev ? '?previous=' + prev : ''));
          const r = result.result;
          output.innerHTML =
            '<section><h3>证据报告 #' +
            id +
            ' · 修订 ' +
            result.revision +
            ' · 现行 ' +
            result.latest_revision +
            '</h3>' +
            '<p>' +
            h(result.inputs.note) +
            '</p>' +
            raw('历史意见与处置记录', { review: result.original, audit: result.audit }) +
            (result.run
              ? '<p class="ev-report">回放 #' +
                result.run +
                ' · ' +
                h(r.conclusion) +
                ' · ' +
                h(r.mode) +
                '</p>' +
                r.problems.map((v) => '<p class="ev-warning">' + h(v) + '</p>').join('') +
                r.stages
                  .map(
                    (s) =>
                      '<section><h3>' +
                      h(name(s.workflow)) +
                      ' · 来源 #' +
                      s.source +
                      ' · ' +
                      h(s.actual.status || '待核查') +
                      '</h3><p>' +
                      h(s.issues.join(' · ')) +
                      '</p>' +
                      raw('核算、差异与原始依据', s) +
                      context.btn('inspect', '查看冻结样本', s.sample) +
                      trace(s.trace) +
                      '</section>',
                  )
                  .join('') +
                raw('专业意见与分歧', r.review) +
                raw('专业逐项依据和资料等级', r.specialists) +
                raw('治理与版本', r.documents) +
                '<label>对照复算<select id="ev-contrast">' +
                options([
                  ['', '选择前一份结果'],
                  ...result.history
                    .filter((x) => x.id !== result.run)
                    .map((x) => [x.id, '#' + x.id + ' · ' + x.created]),
                ]) +
                '</select></label>' +
                action('compare', '对比变化', id) +
                raw('变更差异', result.changes) +
                trace(result.history[0].trace)
              : '<p>尚未复算</p>') +
            action('save', '下载证据包', id) +
            '</section>';
          if (prev) byId('ev-contrast').value = prev;
        }
        output.scrollIntoView({ block: 'start' });
      } catch (error) {
        output.innerHTML = '<p role="alert">' + h(error.message) + '</p>';
        output.scrollIntoView({ block: 'start' });
      } finally {
        b.disabled = false;
      }
    };
  };
})();
