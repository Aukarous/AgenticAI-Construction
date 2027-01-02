/** @fileoverview 同源台账、设备诊断及只读工艺核查。文本和附件只按纯文本渲染。 */
(() => {
  'use strict';
  const api = window.workbenchApi,
    post = (u, d = {}) => api(u, 'POST', d),
    e = (v) =>
      safe(String(v ?? ''))
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
  const pane = document.createElement('dialog');
  pane.id = 'industry';
  pane.setAttribute('aria-labelledby', 'in-heading');
  pane.innerHTML =
    '<header><h2 id="in-heading"></h2><button type="button" data-industry="exit">关闭面板</button></header><nav></nav><p role="alert"></p><article></article>';
  document.body.append(pane);
  const el = (q) => pane.querySelector(q),
    body = el('article'),
    notice = el('[role=alert]');
  const home = {
    operations: '设备台账',
    readings: '导入读数',
    diagnose: '故障诊断',
    tickets: '维修工单',
  };
  const build = { fabrication: '制造批次', logs: '日志导入', inspect: '风险分析', issues: '现场整改' };
  const shared = { archive: '历史与导出', benchmark: '本地评测' };
  const kinds = {
    fm_asset: '设备版本',
    fm_readings: '运行读数',
    fm_diagnosis: '运行诊断',
    fm_ticket: '维修工单',
    fm_closed: '关闭',
    fm_event: '维修记录',
    fm_change: '关联变更',
    fm_follow: '追加依据',
    fab_batch: '制造批次',
    fab_log: '分层日志',
    fab_run: '风险记录',
    fab_proposal: '参数建议',
    fab_note: '本人取舍',
    fab_issue: '制造问题',
    fab_follow: '整改记录',
    industry_summary: '模型整理',
    industry_test: '本地评测',
  };
  const labels = {
    code: '编号',
    registry: '台账编号',
    point: '楼控点位',
    model: '设备型号',
    region: '所在区域',
    source: '原始依据',
    region_id: '区域 ID',
    warranty_start: '起保日',
    warranty_end: '到期日',
    terms: '保修限制',
    ifc_id: '模型构件标识',
    fan_limit: '风机上限 %',
    flow_min: '风量下限 m³/s',
    pressure_max: '压差上限 Pa',
    period: '采样周期 min',
    window: '统计窗口 min',
    basis: '筛查值依据',
    manual_id: '批准手册版本',
    version: '设备版号',
    asset: '设备或点位',
    end: '截止时刻（留空取最新）',
    time: '完成时间（含时区）',
    note: '记录内容',
    component: '构件编号',
    activity: '计划活动编号',
    zone: '区段',
    mix: '配合比批号',
    device: '设备编号',
    revision: '参数版号',
    open_minutes: '材料开放时间 min',
    target_mm: '目标层高 mm',
    tolerance_mm: '允许偏差 mm',
    min_temp: '环境温度下限 °C',
    max_slope: '泵压趋势上限 bar/层',
    ratio: '间隔比上限',
    datum: '基准温度 °C',
    required: '成熟度目标 °C·h',
    speed: '打印速度 mm/s',
    accelerator: '促凝剂 %',
    pause: '停歇 min',
    max_gap: '最大采样间隔 min',
    plan_id: '计划版本',
    mapping_id: '构件关联版本',
    batch_id: '批次',
    log_id: '日志版本',
    repaired_at: '整改完成时间（含时区，默认当前）',
    run_id: '分析版本',
    layer: '起始层',
    until: '截止层（含）',
    parameter: '拟调整项',
    value: '拟用值',
    reason: '依据与原因',
    decision: '本人取舍',
    fan: '风机',
    flow_m3s: '风量',
    pressure_pa: '压差',
    pump: '泵压',
    height: '层高',
    ambient: '环境温度',
    temperature: '材料温度',
    interval: '层间间隔',
    valid: '采样有效',
    status: '状态',
    author: '登记人',
    created: '登记时间',
    action: '动作',
    advice: '建议',
    review: '复核',
    signals: '超限信号',
    expected: '预期',
    actual: '实测',
    delta: '差值',
    id: '编号',
    minutes: '分钟',
    increment: '增量 °C·h',
    start: '起点',
    origin: '来源批次',
    report: '复测编号',
    code_id: '编号',
  };
  for (const [base, name] of Object.entries({ speed: '速度', dose: '掺量', pause: '停歇' }))
    for (const [suffix, title] of Object.entries({ min: '下限', max: '上限', step: '单次变化 %' }))
      labels[base + '_' + suffix] = name + title;
  let mode = 'operations',
    config,
    history,
    seq = 0,
    preview = null;
  const btn = (k, label, id = '', primary = false) =>
    `<button type="button" class="${primary ? 'main' : ''}" data-industry="${k}" data-ref="${e(id)}">${e(label)}</button>`;
  const box = (title, content) => `<section class="in-card"><h3>${e(title)}</h3>${content}</section>`;
  const chosen = (k) => history.filter((r) => r.kind === k);
  const caption = (r) => `#${r.id} · ${kinds[r.kind]} · ${r.title} · ${r.created}`;
  const pick = (k, list, v = '', allow = false) =>
    `<select name="${k}">${allow ? '<option value="">无关联</option>' : ''}${list.map(([id, title]) => `<option value="${e(id)}" ${String(id) === String(v) ? 'selected' : ''}>${e(title)}</option>`).join('')}</select>`;
  const number = (v) => (typeof v === 'number' ? Number(v.toFixed(5)) : (v ?? '—'));
  const raw = (v, title = '查阅明细与证据') =>
    `<details><summary>${e(title)}</summary><pre>${e(JSON.stringify(v, null, 2))}</pre></details>`;
  const table = (rows, keys) => {
    if (!rows.length) return '<p>暂无记录</p>';
    keys = keys || Object.keys(rows[0]);
    return `<div class="in-scroll"><table><thead><tr>${keys.map((k) => '<th>' + e(labels[k] || k) + '</th>').join('')}</tr></thead><tbody>${rows
      .slice(0, 200)
      .map(
        (v) =>
          '<tr>' +
          keys
            .map(
              (k) =>
                '<td>' +
                e(typeof v[k] === 'object' && v[k] ? JSON.stringify(v[k]) : number(v[k])) +
                '</td>',
            )
            .join('') +
          '</tr>',
      )
      .join('')}</tbody></table></div>`;
  };
  const evidence = (key) =>
    `<div class="in-bar"><a download href="/api/v1/industry/records/${key}/export">导出 JSON</a><a download href="/api/v1/industry/records/${key}/export?format=xlsx">下载 Excel</a>${btn('record', '查看证据链', key)}</div>`;
  function fields(model, defaults = {}, skip = []) {
    const selectors = { batch_id: 'fab_batch', log_id: 'fab_log', run_id: 'fab_run' };
    return (
      '<div class="in-grid" data-box="' +
      model +
      '">' +
      Object.entries(config.forms[model])
        .filter(([k]) => !skip.includes(k))
        .map(([key, spec]) => {
          const f = spec.anyOf?.[0] || spec;
          const val = defaults[key] ?? spec.default ?? '';
          let input;
          if (key === 'asset')
            input = pick(
              key,
              [...new Set(chosen('fm_asset').map((r) => r.title))].map((t) => [t, t]),
              val,
            );
          else if (key === 'manual_id')
            input = pick(
              key,
              config.manuals.map((v) => [
                v.version_id,
                '#' + v.version_id + ' ' + v.code + ' ' + v.revision,
              ]),
              val,
              true,
            );
          else if (key in selectors)
            input = pick(
              key,
              chosen(selectors[key]).map((v) => [v.id, caption(v)]),
              val,
              model === 'Follow',
            );
          else if (['mapping_id', 'plan_id'].includes(key))
            input = pick(
              key,
              config.links
                .filter((x) => x.kind === (key === 'plan_id' ? 'snapshot' : 'mapping'))
                .map((x) => [x.id, '#' + x.id + ' ' + x.title]),
              val,
              true,
            );
          else if (f.enum)
            input = pick(
              key,
              f.enum.map((k) => [k, labels[k] || k]),
              val,
            );
          else {
            const type = ['integer', 'number'].includes(f.type)
              ? 'number'
              : f.format === 'date'
                ? 'date'
                : 'text';
            input = `<input name="${key}" type="${type}" step="any" value="${e(val)}" placeholder="${key === 'time' || key === 'end' ? '2026-03-01T08:00:00+08:00' : ''}">`;
          }
          return `<label>${e(model === 'Batch' && key === 'window' ? '滚动窗口（层）' : labels[key] || key)}${input}</label>`;
        })
        .join('') +
      '</div>'
    );
  }
  function values(root = body) {
    const item = {};
    for (const field of root.querySelectorAll('[name]')) {
      const val = field.value.trim();
      if (val)
        item[field.name] = field.type === 'number' || field.name.endsWith('_id') ? Number(val) : val;
    }
    return item;
  }
  function imports(kind) {
    return `<div class="in-bar"><a download href="/api/v1/industry/template/${kind}">下载 CSV 模板</a><input aria-label="选择文件" type="file" accept=".csv,.json,.xlsx" data-preview="${kind}"></div><p>CSV 请用 UTF-8。工作表名为 ${kind}。日期时间需含时区，文件上限 2 MiB。</p><div id="in-count"></div>`;
  }
  function listing(rows) {
    return (
      '<div class="in-list">' +
      (rows.map((r) => btn('view', caption(r), r.id)).join('') || '<p>尚无记录</p>') +
      '</div>'
    );
  }
  function summary(key) {
    return config.model
      ? btn('summary', '使用已配置模型整理指标', key)
      : '<p>本地规则 · 模型整理未启用</p>';
  }
  function strips(values) {
    return (
      '<div class="in-grid">' +
      Object.entries(values)
        .map(([name, v]) => `<div class="in-stat">${e(name)}<b>${e(number(v))}</b></div>`)
        .join('') +
      '</div>'
    );
  }
  function trend(rows, key, title, limit) {
    // 缺值断开，不插补，保留全部异常点。
    const vals = rows.map((r) => (r.valid === false ? null : r[key]));
    const numbers = vals.filter((v) => v != null);
    if (!numbers.length) return '';
    const low = Math.min(limit, ...numbers),
      hi = Math.max(limit, ...numbers);
    const y = (v) => 76 - (62 * (v - low)) / (hi - low || 1);
    let path = '',
      gap = true;
    vals.forEach((v, i) => {
      if (v == null) {
        gap = true;
        return;
      }
      path += (gap ? 'M' : 'L') + (5 + (i * 300) / (vals.length - 1 || 1)) + ',' + y(v);
      gap = false;
    });
    return `<div class="in-stat">${e(title)}<svg viewBox="0 0 310 90" role="img" aria-label="${e(title)}"><path stroke="#ca6130" stroke-dasharray="4 3" d="M5 ${y(limit)} H305"/><path fill="none" stroke="#16796c" stroke-width="2" d="${path}"/></svg>橙线 · ${e(limit)}</div>`;
  }
  function diagnosis(d) {
    const id = d.id;
    return `<button data-sample="equipment" data-source="${id}">加入评测</button><h3>运行诊断 #${id} · ${e(d.code)}</h3><p class="in-signal">${e(d.status)} · ${e(d.hypothesis)}</p><p>${e(d.start)} 至 ${e(d.end)} · ${d.count}/${d.expected} 条 · ${e(d.rule)}</p>
 ${strips({ 保修: d.warranty, 异常信号: d.signals.length, 待补依据: d.missing.length, 在办工单: d.open_tickets.length })}
 <p>${e(d.asset.terms || '保修条件待核')} · ${e(d.asset.source)} · ${e(d.asset.basis)}</p>
 <p class="in-warn">${e([...d.signals, ...d.missing].join(' · '))}</p>
 <div class="in-grid">${Object.entries(d.metrics)
   .map(([k, m]) => trend(d.rows, k, m.label + ' · ' + m.unit, m.limit))
   .join('')}</div>
 ${table(Object.values(d.metrics), ['label', 'mean', 'unit', 'limit', 'direction', 'count', 'longest_minutes'])}
 ${box('已批准手册', d.citations.map((c) => '<p>' + e(c.code + ' ' + c.revision + ' · 页 ' + c.page + ' · 片段 #' + c.chunk_id) + '</p><p>' + e(c.excerpt) + '</p>').join('') || '待补手册依据')}
 <details><summary>设备维修历史</summary>${table(d.history || [], ['id', 'created', 'status', 'repairs'])}</details>
 <div class="in-bar">${d.status === '异常' ? btn('ticket', d.open_tickets.length ? '关联在办工单' : '生成维修工单', id, true) : ''}${d.open_tickets.map((k) => btn('ticketView', '工单 #' + k, k)).join('')}${summary(id)}</div>
 ${evidence(id)}<details><summary>查看原始时间序列</summary>${table(d.rows)}</details>`;
  }
  function repairs(v) {
    const id = v.id,
      closed = v.status === '已关闭';
    return `<h3>维修 #${id} · ${e(v.code)} · ${e(v.status)}</h3><p>${e(v.instruction)} · ${e(v.dispatch)}</p>
 ${table(
   v.events.map((t) => ({ ...t.data, author: t.author, created: t.created })),
   ['created', 'status', 'author', 'time', 'note', 'report', 'signals'],
 )}
 ${v.events
   .filter((t) => t.data.report)
   .map((t) => btn('readReport', '复测依据 #' + t.data.report, t.data.report))
   .join('')}
 ${v.related.map((t) => btn('readReport', '关联诊断 #' + t.data.diagnosis, t.data.diagnosis)).join('')}
 ${
   closed
     ? ''
     : box(
         '实际完成记录',
         (!['待复测'].includes(v.status) ? fields('Repair') + btn('repair', '登记维修', id) : '') +
           (v.events.length ? btn('recheck', '用最新读数复测', id, true) : '') +
           (v.status === '复测通过' ? btn('finish', '关闭工单', id, true) : '') +
           btn('draft', '转设计变更草稿', id),
       )
 }
 ${v.changes.map((x) => btn('change', '变更 #' + x.data.change_id, x.data.change_id)).join('')}
 ${evidence(id)}${raw(v.diagnosis, '原始诊断与保修依据')}${raw(v.events, '维修和复测明细')}`;
  }
  function report(d) {
    const id = d.id;
    return `<button data-sample="manufacturing" data-source="${id}">加入评测</button><h3>分层筛查 #${id} · ${e(d.batch.code)}</h3><p class="in-signal">${e(d.status)} · ${e(d.advice)}</p><p>第 ${d.layer}–${d.until} 层 · ${e(d.batch.source)} · ${e(d.rule)}</p>
 ${strips({ '成熟度 °C·h': d.maturity, '批次目标 °C·h': d.batch.required, 风险项: d.flags.length, 缺项: d.missing.length })}
 <p class="in-warn">${e([...d.flags, ...d.missing].join(' · '))}</p>
 ${table(Object.values(d.metrics), ['label', 'value', 'unit', 'limit', 'direction', 'layer', 'source'])}
 <div class="in-grid">${trend(d.window, 'pump', '泵压 bar · 近期分层趋势', d.window[0].pump || 0)}${trend(d.window, 'height', '层高 mm', d.batch.target_mm)}${trend(d.window, 'ambient', '环境温度 °C', d.batch.min_temp)}</div>
 <details><summary>温度积分与层记录</summary>${table(d.trace)}${table(d.window)}</details>
 ${d.status !== '未触发' ? btn('issue', '转现场整改', id, true) : ''}${summary(id)}
 ${box('单项建议核验 · 仅保留本机草稿', fields('Proposal', { run_id: id }, ['run_id']) + btn('proposal', '核验建议', id) + '<div id="in-proposal"></div>')}
 ${evidence(id)}`;
  }
  function reviewIssue(v) {
    const done = v.status === '已关闭';
    const ok = v.status === '复核通过';
    const waiting = v.status === '待复核';
    const form = fields('Follow', {}, waiting || ok ? ['action', 'repaired_at'] : ['action', 'run_id']);
    const correction = waiting ? btn('verify', '以新监测记录复核', v.id, true) : btn('correct', '登记整改', v.id, true);
    const closing = ok ? btn('verify', '依据更新后重新复核', v.id) + btn('archiveIssue', '关闭异常', v.id) : '';
    return `<h3>制造异常 #${v.id} · ${e(v.status)}</h3><p>${e([v.record, v.component, v.activity_id, v.zone_id, v.advice].join(' · '))}</p><p>${e([...v.flags, ...v.missing].join(' · '))}</p>
 ${table(
   v.events.map((t) => ({ ...t.data, author: t.author, created: t.created })),
   ['created', 'author', 'status', 'note', 'run_id'],
 )}
 ${btn('readRun', '查看分析依据', v.run_id)}
 ${done ? '' : box('登记处理', form + correction + closing)}
 ${evidence(v.id)}`;
  }
  function exportsOf(row) {
    const d = row.data;
    const copy = ['fab_batch', 'fm_asset'].includes(row.kind)
      ? btn('version', '以此为基础登记新版', row.id)
      : '';
    return (
      '<h3>#' +
      row.id +
      ' · ' +
      e(kinds[row.kind]) +
      ' · ' +
      e(row.title) +
      '</h3>' +
      copy +
      (row.kind === 'fm_asset' && d.ifc_id ? btn('locate', '在模型中定位', row.id) : '') +
      evidence(row.id) +
      raw(d, '完整原始登记') +
      (d.rows?.length ? table(d.rows) : '')
    );
  }

  // 服务器是状态的唯一来源，每次动作完成后重新读取；历史只读。
  function view(row) {
    const key = row.id;

    if (row.kind === 'fm_diagnosis') return diagnosis({ ...row.data, id: key });
    if (row.kind === 'fab_run') return report({ ...row.data, id: key });
    if (row.kind === 'fab_proposal') return proposal({ ...row.data, id: key });
    return exportsOf(row);
  }
  function proposal(d) {
    return box(
      '建议 #' + d.id + ' · ' + d.status,
      '<p>' +
        e(d.action) +
        ' · ' +
        e(labels[d.parameter]) +
        ' · ' +
        e(d.current) +
        ' → ' +
        e(d.value) +
        '</p><p>范围 ' +
        e(d.min) +
        ' 至 ' +
        e(d.max) +
        ' · 单次 ' +
        e(d.step) +
        '%</p><p class="in-warn">' +
        e(d.reasons.join(' · ')) +
        '</p>' +
        (history.some((r) => r.kind === 'fab_note' && r.parent === d.id)
          ? '<p>取舍已保存，请查历史记录。</p>'
          : pick(
              'decision',
              (d.blocked ? ['放弃', '退回补证'] : ['采纳为草稿', '放弃', '退回补证']).map((x) => [x, x]),
            ) +
            '<label>取舍说明<input name="note"></label>' +
            btn('decide', '登记本人取舍', d.id)) +
        evidence(d.id) +
        raw(d.sources, '日志与限值出处'),
    );
  }
  function form(tab, defaults = {}) {
    preview = null;
    const list = (actions) => listing(history.filter((r) => actions.includes(r.kind)));
    if (tab === 'operations')
      return (
        box(
          '设备登记 · 按版号保存',
          '<p>编码、台账、楼控点名或模型标识均可定位。阈值由设备依据确定，原始读数与阈值分别留存。</p>' +
            fields('Asset', defaults) +
            btn('asset', '登记设备', '', true),
        ) +
        box('批量导入', imports('assets')) +
        box(
          '手册定位',
          '<label>检索已批准资料<input name="search" placeholder="设备型号或滤网"></label>' +
            btn('search', '搜索手册') +
            '<div id="in-hits"></div>',
        ) +
        list(['fm_asset'])
      );
    if (tab === 'readings')
      return box(
        '楼控读数 · 先预览后入账',
        '<p>风机 %、风量 m³/s 或 m³/h、压差 Pa 或 kPa。时间示例 2026-04-05T06:00:00+08:00。有效值填 true 或 false。</p>' +
          imports('readings'),
      );
    if (tab === 'diagnose')
      return (
        box(
          '运行窗口 · 复盘',
          fields('Query') + btn('compute', '诊断运行窗口', '', true) + btn('trend', '查看近期趋势'),
        ) + list(['fm_diagnosis'])
      );
    if (tab === 'tickets') return box('维修工单 · 按设备合并', list(['fm_ticket']));
    if (tab === 'fabrication')
      return (
        box(
          '制造参数 · 固定项目依据',
          '<p>记录经项目核定的测算参数，复核结果仅保存在本机。所有间隔用分钟，温度用 °C，成熟度用 °C·h。</p>' +
            fields('Batch', defaults) +
            btn('batch', '登记批次', '', true),
        ) + list(['fab_batch'])
      );
    if (tab === 'logs')
      return box(
        '分层日志 · 每个版本独立复算',
        fields('Log', {}, ['rows']) +
          '<p>层号唯一，时刻须有时区。泵压 bar，层高 mm，层间间隔 min。缺值留空并标明数据来源。</p>' +
          imports('logs'),
      );
    if (tab === 'inspect')
      return (
        box(
          '制造异常筛查',
          '<p>本地计算四项指标和分段成熟度，结果仅供内部复查。</p>' +
            fields('Run') +
            btn('calculate', '分析日志', '', true),
        ) + list(['fab_run', 'fab_proposal'])
      );
    if (tab === 'issues') return box('制造问题 · 现场联动', list(['fab_issue']));
    if (tab === 'benchmark')
      return box(
        '样本核对',
        '<p>对诊断、监测或参数建议登记预期结论。按版本逐条核对，指标仅存在本地。</p>' +
          history
            .filter((r) => ['fm_diagnosis', 'fab_run', 'fab_proposal'].includes(r.kind))
            .map(
              (r) =>
                pick(
                  r.id,
                  r.kind === 'fm_diagnosis'
                    ? ['', '正常', '异常', '缺证'].map((x) => [x, x || '不评测'])
                    : r.kind === 'fab_run'
                      ? ['', '异常', '待补证', '未触发'].map((x) => [x, x || '不评测'])
                      : ['', '已拦截', '待本机记录取舍'].map((x) => [x, x || '不评测']),
                ) +
                ' ' +
                e(caption(r)),
            )
            .join('<br>') +
          btn('evaluate', '生成本地评测', '', true),
      );
    return (
      '<h3>运行历史 · 按编号倒序</h3><label>搜索编号、对象或时间<input type="search" id="in-filter"></label><div id="in-rows">' +
      listing(history) +
      '</div>'
    );
  }
  async function refresh() {
    config = await api('/industry/options');
    history = config.index;
    // 批次引用表单只需一项版本选择，和工作簿的行数据分开。
    config.forms.Log = { batch_id: { type: 'integer' } };
    if (!config.index.length) notice.textContent = '可先登记设备或制造批次，再导入实测数据';
  }
  function render(tab, defaults = {}) {
    const tabs = { ...(mode === 'operations' ? home : build), ...shared };
    el('nav').innerHTML = Object.entries(tabs)
      .map(([k, label]) => btn(k, label, '', tab === k))
      .join('');
    body.innerHTML = '<div id="in-result">' + form(tab, defaults) + '</div>';
    body.scrollTop = 0;
  }
  const output = (html) => {
    body.innerHTML = '<div id="in-result">' + html + '</div>';
    body.scrollTop = 0;
  };
  async function show(key) {
    const row = history.find((t) => t.id === Number(key));
    if (!row) throw Error('记录已变化，请刷新');

    if (row.kind === 'fm_ticket') return output(repairs(await api('/operations/tickets/' + key)));
    if (row.kind === 'fab_issue') return output(reviewIssue(await api('/fabrication/issues/' + key)));
    const data = await api('/industry/records/' + key);
    output(view(data.record) + raw(data.events, '关联记录与取舍'));
  }
  async function navigate(k, id, button) {
    notice.textContent = '';
    if (k === 'exit') {
      pane.close();
      return;
    }
    if (!pane.open) {
      mode = k === 'operations' ? 'operations' : 'fabrication';
      pane.showModal();
      el('h2').textContent = mode === 'operations' ? '设施运维 · 设备与工单' : '现场质量 · 制造监测';
      await refresh();
      if (k === 'view') render('issues');
    }
    if (['archive', 'issues'].includes(k)) {
      // 新列表就绪前移除旧记录入口，防止用户点击上一页同名的“查看”。
      const previous = body.firstElementChild;
      if (previous) previous.hidden = true;
      try {
        await refresh();
      } catch (error) {
        if (previous) previous.hidden = false;
        throw error;
      }
    }
    if (k in home || k in build || k in shared) {
      render(k);
      return;
    }
    const p = '/fabrication/',
      u = '/operations/',
      base = u + 'tickets/' + id + '/';
    const v = values();
    if (k === 'asset' || k === 'batch') {
      const data = await post(
        k === 'asset' ? u + 'assets/import' : p + 'batches',
        k === 'asset' ? { rows: [values(el('[data-box=Asset]'))] } : v,
      );
      await refresh();
      notice.textContent = '已登记 #' + data.id;
      render(k === 'asset' ? 'operations' : 'fabrication');
      return;
    }
    if (k === 'version') {
      const { record } = await api('/industry/records/' + id);
      render(record.kind === 'fm_asset' ? 'operations' : 'fabrication', record.data);
      notice.textContent = '请填写新版本号并核对关联依据';
      return;
    }
    if (k === 'import') {
      if (!preview) throw Error('请先选择文件');
      const data = { rows: preview.rows };
      if (preview.kind === 'logs') data.batch_id = v.batch_id;
      const result = await post(
        preview.kind === 'logs' ? p + 'logs/import' : u + preview.kind + '/import',
        data,
      );
      await refresh();
      notice.textContent = '已导入 ' + preview.count + ' 条 · #' + result.id;
      render(preview.kind === 'logs' ? 'logs' : preview.kind === 'assets' ? 'operations' : 'readings');
      return;
    }
    if (k === 'search') {
      const data = await api(u + 'handbooks?query=' + encodeURIComponent(v.search || ''));
      el('#in-hits').innerHTML =
        data.hits
          .map(
            (v) =>
              '<p>' +
              btn('link', '绑定手册 #' + v.version_id, v.version_id) +
              e(v.code + ' · ' + v.revision + ' · ' + v.page + ' · ' + v.excerpt) +
              '</p>',
          )
          .join('') || '未命中已批准手册';
      return;
    }
    if (k === 'link') {
      el('[name=manual_id]').value = id;
      notice.textContent = '已选定，请登记设备版本';
      return;
    }
    if (k === 'locate') {
      const row = await api('/industry/records/' + id);
      const data = await api('/operations/assets/' + encodeURIComponent(row.record.title) + '/model');
      output(
        box(
          '当前模型 · ' + row.record.title,
          (data.ambiguous ? '多个版本匹配，请核对。' : '') +
            (data.hits.length
              ? table(data.hits, ['code', 'revision', 'ifc_id', 'storey', 'excerpt'])
              : '无有效构件依据'),
        ),
      );
      return;
    }
    if (k === 'trend') {
      const data = await api(u + 'assets/' + encodeURIComponent(v.asset) + '/trend');
      output(box('原始读数 · ' + data.asset.title, table(data.rows)) + raw(data.asset));
      return;
    }
    if (k === 'compute' || k === 'calculate') {
      const response = await post(k === 'compute' ? u + 'diagnoses' : p + 'runs', v);
      await refresh();
      output(k === 'compute' ? diagnosis(response) : report(response));
      return;
    }
    if (k === 'view') {
      await show(id);
      return;
    }
    if (k === 'record') {
      const data = await api('/industry/records/' + id);
      output(
        '<h3>版本依据 #' +
          Number(id) +
          '</h3>' +
          btn('view', '回到详情', id) +
          raw(data, '查看完整来源与事件'),
      );
      return;
    }
    if (k === 'ticketView' || k === 'ticket') {
      const t =
        k === 'ticket' ? await post(u + 'diagnoses/' + id + '/tickets') : await api(u + 'tickets/' + id);
      await refresh();
      output(repairs(t));
      return;
    }
    if (k === 'readReport') {
      output(diagnosis(await api(u + 'diagnoses/' + id)));
      return;
    }
    if (k === 'readRun') {
      output(report(await api(p + 'runs/' + id)));
      return;
    }
    if (['repair', 'recheck', 'finish'].includes(k)) {
      const t = await post(
        base + { repair: 'repairs', recheck: 'recheck', finish: 'close' }[k],
        k === 'repair' ? v : {},
      );
      await refresh();
      output(repairs(t));
      return;
    }
    if (k === 'draft' || k === 'change') {
      const num = k === 'draft' ? (await post(base + 'change-draft')).id : Number(id);
      pane.close();
      await window.openDesignChange(num);
      return;
    }
    if (k === 'proposal') {
      const data = await post(p + 'proposals/check', {
        ...values(el('[data-box=Proposal]')),
        run_id: Number(id),
      });
      await refresh();
      el('#in-proposal').innerHTML = proposal(data);
      return;
    }
    if (k === 'decide') {
      const data = await post(p + 'proposals/' + id + '/decision', values(button.closest('.in-card')));
      await refresh();
      await show(data.id);
      return;
    }
    if (k === 'issue') {
      const issue = await post(p + 'runs/' + id + '/issues');
      await refresh();
      output(reviewIssue(issue));
      return;
    }
    if (['correct', 'verify', 'archiveIssue'].includes(k)) {
      const data = await post(p + 'issues/' + id + '/events', {
        ...v,
        note:v.note || (k==='archiveIssue'?'关闭异常':''),
        run_id: k==='verify'?v.run_id:undefined,
        action: { correct: 'repair', verify: 'recheck', archiveIssue: 'close' }[k],
      });
      await refresh();
      output(reviewIssue(data));
      return;
    }
    if (k === 'summary') {
      const note = await post('/industry/records/' + id + '/summary');
      output(
        box(
          '模型整理 · 以原始指标为准',
          '<p>' + e(note.text) + '</p>' + btn('view', '查看原始结论', id) + evidence(note.id),
        ),
      );
      return;
    }
    if (k === 'evaluate') {
      const score = await post('/industry/benchmark', v);
      await refresh();
      output(
        strips({
          样本数: score.count,
          异常样本: score.critical,
          误放行: score.false_pass,
          误放率: score.rate,
        }) +
          table(score.differences) +
          evidence(score.id),
      );
      return;
    }
  }
  document.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-industry]');
    if (!button || button.disabled) return;
    const k = button.dataset.industry;
    if (k === 'exit') {
      pane.close();
      seq++;
      return;
    }
    if (pane.getAttribute('aria-busy') === 'true') return;
    const ticket = ++seq;
    button.disabled = true;
    pane.setAttribute('aria-busy', 'true');
    navigate(k, button.dataset.ref, button)
      .catch((error) => {
        if (ticket === seq) notice.textContent = error.message;
      })
      .finally(() => {
        button.disabled = false;
        if (ticket === seq) pane.removeAttribute('aria-busy');
      });
  });
  pane.addEventListener('close', () => {
    seq++;
    pane.removeAttribute('aria-busy');
    body.innerHTML = '';
    preview = null;
  });
  pane.addEventListener('input', (event) => {
    if (event.target.id === 'in-filter') {
      const q = event.target.value.trim().toLowerCase();
      el('#in-rows').innerHTML = listing(history.filter((r) => caption(r).toLowerCase().includes(q)));
    }
  });
  pane.addEventListener('change', async (event) => {
    const input = event.target,
      f = input.files?.[0];
    if (!f) return;
    const marker = seq;
    preview = null;
    el('#in-count').innerHTML = '';
    notice.textContent = '';
    if (f.size > 2097152) {
      notice.textContent = '文件超过 2 MiB，请拆分';
      input.value = '';
      return;
    }
    input.disabled = true;
    try {
      const data = new FormData();
      data.append('file', f);
      const kind = input.dataset.preview;
      const result = await post('/industry/preview/' + kind, data);
      if (!input.isConnected || marker !== seq) return;
      preview = { kind, ...result };
      el('#in-count').innerHTML =
        '已识别 ' +
        result.count +
        ' 条 · 前五条' +
        table(result.rows.slice(0, 5)) +
        btn('import', '确认导入', '', true);
    } catch (err) {
      notice.textContent = err.message;
    } finally {
      input.value = '';
      input.disabled = false;
    }
  });
})();
