/** @fileoverview 单项目现场工作台，保留各批次依据，所有动态原文经过 HTML 转义。 */
(() => {
  'use strict';
  const api = window.workbenchApi,
    post = (path, data) => api(path, 'POST', data);
  const f = '/field',
    p = '/progress';
  const e = (x) => safe(String(x ?? ''));
  const opts = (rows, chosen) =>
    rows
      .map(
        ([k, v]) =>
          `<option value="${e(k)}" ${String(k) === String(chosen) ? 'selected' : ''}>${e(v)}</option>`,
      )
      .join('');
  const btn = (key, label, id = '', primary = false) =>
    `<button type="button" class="btn ${primary ? 'primary' : ''}" data-site="${key}" data-id="${e(id)}">${e(label)}</button>`;
  const stamp = (row) => '#' + row.id + ' · ' + row.title;
  const names = {
    activity_id: '活动编号',
    zone_id: '区域',
    data_date: '统计日期',
    work_package: '施工包',
    revision: '计划版次',
    cost_code: '成本编码',
    planned_pct: '计划完成率 %',
    observed_pct: '实测完成率 %',
    evidence_ref: '日志编号及位置',
    verified: '现场已核实',
    note: '备注',
    document_id: '资料版本号',
    crew: '班组人数',
    shifts: '受阻班次',
    move: '拟转移人数',
    capacity: '可接收人数',
    rate: '每人每班待工费',
    fee: '转场费',
    currency: '币种',
    destination: '接收区域',
    confirmed: '转移条件已落实',
    source: '来源与依据',
    package_id: '采购包编号',
    change_id: '设计变更编号',
    guid: '构件 GlobalId',
    collected: '采集日期',
    method: '采集方式',
    tier: '证据等级',
    system: '坐标系',
    unit: '点云单位',
    aligned: '已配准至模型',
    rms: '配准 RMS（mm）',
    name: '采集批次',
    limit: '容差 mm',
    radius: '归属半径 mm',
    max_rms: '配准上限 mm',
    density: '设计密度 点/m²',
    grid: '网格边长 m',
    coverage: '最低覆盖率 0–1',
    basis: '覆盖规则',
    reference: '条款编号及版本',
    owner: '责任单位',
    date_done: '整改完成日',
    action: '整改措施',
    variance_pp: '偏差（百分点）',
    state: '进度',
    gaps: '待补证',
    period_change: '较上期（百分点）',
    quality: '已确认问题',
    date: '日期',
    created: '记录时间',
    author: '登记人',
    hold: '原地待工',
    transfer: '转移后',
    saving: '费用差额',
    conditions: '待核条件',
    component: '楼板',
    status: '状态',
    captured: '采集日',
    p98: 'P98 mm',
    points: '有效点数',
    area: '面积 m²',
    coverage_label: '覆盖',
    risk: '需跟进',
    run_id: '实测批次',
    expected: '预计点数',
    instruction: '建议',
    dispatch: '下发状态',
    zone: '适用区域',
    evidence: '依据',
    registered: '登记日期',
  };
  const state = {
    draft: '待核对',
    confirm: '已确认',
    dismiss: '已驳回',
    rescan: '待补扫',
    repair: '待复测',
    recheck: '已复测',
    close: '已关闭',
    insufficient: '覆盖不足',
    within: '容差内',
    breach: '偏差超限',
    queued: '排队中',
    running: '计算中',
    done: '计算完成',
    failed: '失败',
    both: '两项均满足',
    density: '点数比例',
    grid: '网格覆盖',
  };
  const labels = {
    snapshot: '计划与实测',
    comparison: '进度对比',
    scenario: '班组测算',
    mapping: '构件关联',
    capture: '点云登记',
    run: '几何核算',
    report: '联合报告',
  };
  const sections = {
    plan: '进度核对',
    measure: '楼板实测',
    inspect: '整改工单',
    report: '联合报告',
    history: '版本记录',
  };
  const ui = document.createElement('dialog');
  ui.id = 'site';
  ui.setAttribute('aria-labelledby', 'sf-title');
  ui.innerHTML =
    '<div class="sf-head"><h2 id="sf-title">进度与质量</h2><button type="button" class="btn" data-industry="fabrication">制造监测</button><button class="btn" type="button" data-site="exit">关闭现场</button></div><nav></nav><div role="alert"></div><article></article>';
  document.body.append(ui);
  const find = (s) => ui.querySelector(s),
    body = find('article'),
    error = find('[role=alert]');
  let schema,
    index,
    issues,
    runs,
    view = 'plan',
    timer = 0,
    seq = 0;
  const rows = (kind) => index.records.filter((x) => x.kind === kind);
  const list = (kind) => rows(kind).map((x) => [x.id, stamp(x)]);
  const pick = (name, label, values, active, optional = false) =>
    `<label>${label}<select name="${name}" ${optional ? '' : 'required'}>${opts([['', optional ? '无' : '请选择'], ...values], active)}</select></label>`;
  const input = (name, label, value = '', type = 'text', optional = false) =>
    `<label>${label}<input type="${type}" name="${name}" value="${e(value)}" ${optional ? '' : 'required'}></label>`;
  const alert = (err) => {
    error.textContent = err.message;
    error.scrollIntoView({ block: 'nearest' });
  };
  const tag = (text) => `<p class="sf-fact">${e(text)}</p>`;
  const popup = (title, html, tab = view) => {
    clearTimeout(timer);
    view = tab;
    find('h2').textContent = title;
    find('nav').innerHTML = Object.entries(sections)
      .map(
        ([k, v]) =>
          `<button type="button" class="${k === tab ? 'active' : ''}" data-site="tab" data-id="${k}">${v}</button>`,
      )
      .join('');
    body.innerHTML = html;
    ui.scrollTop = 0;
    error.textContent = '';
  };
  function grid(data, keys) {
    if (!data.length) return '<small>暂无记录</small>';
    const cell = (k, v) => {
      if (k === 'quality')
        return (v || []).map((q) => btn('issue', q.ticket + ' · ' + q.component, q.id)).join('') || '—';
      if (k === 'status') return e(state[v] || v);
      if (typeof v === 'boolean') return v ? '是' : '否';
      if (Array.isArray(v)) return v.map(e).join('、') || '—';
      return e(v ?? '—');
    };
    return `<div class="sf-scroll"><table><thead><tr>${keys.map((k) => '<th>' + e(names[k] || k) + '</th>').join('')}</tr></thead><tbody>${data.map((r) => '<tr>' + keys.map((k) => '<td>' + cell(k, r[k]) + '</td>').join('') + '</tr>').join('')}</tbody></table></div>`;
  }
  const line = (label, detail, actions) =>
    `<div class="sf-row"><div><b>${e(label)}</b><small>${e(detail)}</small></div>${actions}</div>`;
  const form = (key, html, caption, id = '') =>
    `<form data-command="${key}" data-key="${id}" class="sf-box">${html}<div class="sf-bar"><button class="btn primary">${caption}</button></div></form>`;
  const fields = (html) => '<div class="sf-fields">' + html + '</div>';
  const box = (title, html) => '<section class="sf-box"><h3>' + e(title) + '</h3>' + html + '</section>';
  /** 在专业表单中复用服务端字段及单位枚举。 */
  function controls(model, data = {}, skip = []) {
    const def = schema[model];
    return fields(
      Object.entries(def.properties)
        .filter(([k]) => !skip.includes(k))
        .map(([k, raw]) => {
          const v = data[k] ?? raw.default ?? (raw.format === 'date' ? index.date : '');
          const shape = raw.anyOf?.[0] || raw;
          const required = def.required?.includes(k);
          const name = model === 'Repair' && k === 'reference' ? '完成依据' : names[k] || k;
          if (k === 'package_id')
            return pick(
              k,
              '采购包',
              index.packages.map((x) => [x.id, '#' + x.id + ' ' + x.name]),
              v,
              true,
            );
          if (k === 'guid')
            return pick(
              k,
              '模型楼板',
              data.slabs.map((s) => [s.guid, s.name + ' · ' + s.guid]),
              v,
            );
          if (shape.enum)
            return pick(
              k,
              name,
              shape.enum.map((x) => [x, state[x] || x]),
              v ?? '',
              !required,
            );
          if (shape.type === 'boolean')
            return `<label>${name}<input type="checkbox" name="${k}" ${v === true ? 'checked' : ''}></label>`;
          const type =
            shape.format === 'date'
              ? 'date'
              : shape.type === 'integer' ||
                  shape.type === 'number' ||
                  raw.anyOf?.some((x) => x.type === 'number')
                ? 'number'
                : 'text';
          return `<label>${name}${required ? ' *' : ''}<input name="${k}" type="${type}" step="any" value="${e(v)}" ${required ? 'required' : ''}></label>`;
        })
        .join(''),
    );
  }
  function read(node) {
    const data = {};
    node.querySelectorAll('[name]').forEach((el) => {
      if (el.type === 'checkbox') data[el.name] = el.checked;
      else if (el.value.trim()) data[el.name] = el.name === 'tier' ? Number(el.value) : el.value.trim();
    });
    return data;
  }
  const versions = (kind) =>
    rows(kind)
      .map((r) => line(stamp(r), r.author + ' · ' + r.created, btn('record', '查看', r.id)))
      .join('') || '<p>还没有保存版本。</p>';
  const reportPick = () =>
    pick('comparison_id', '对比记录', list('comparison'), rows('comparison')[0]?.id);
  const reportForm = () =>
    form(
      'report',
      fields(reportPick() + input('as_of', '报告日期', index.date, 'date')),
      '生成联合报告',
    );
  function home() {
    const newest = rows('snapshot')[0]?.id;
    popup(
      '进度与质量',
      `<div class="sf-bar">${btn('new', '新建进度版本', '', true)}<a class="kb-link" download href="/api/v1/progress/template">下载 Excel 模板</a>${btn('refresh', '刷新')}</div>
     ${form('compare', '<h3>按统计日核对</h3>' + fields(pick('plan_id', '计划版本', list('snapshot'), newest) + pick('actual_id', '实测版本', list('snapshot'), newest) + input('cutoff', '统计截止日', index.date, 'date')), '生成进度对比')}
     ${box('历史对比', versions('comparison'))}${box('计划与日志', versions('snapshot'))}${box('资源方案', versions('scenario'))}`,
      'plan',
    );
  }
  const row = (model, data) =>
    `<div class="sf-card">${controls(model, data)}${btn('remove', '移除此行')}</div>`;
  function edit(data = { plans: [{}], actuals: [{}] }, preview = '') {
    popup(
      '计划与现场填报',
      `<div class="sf-box">${fields(
        pick(
          'kind',
          'CSV 类型',
          [
            ['plans', '计划'],
            ['actuals', '实测'],
          ],
          'plans',
        ) + '<label>导入预览<input type="file" id="sf-import" accept=".csv,.xlsx"></label>',
      )}
      <small>CSV 使用模板对应页的字段名，XLSX 同时读取两页。单次登记一个计划版次。可留空完成率并在下次版本补证。</small>${preview ? tag(preview) : ''}</div>` +
        form(
          'save',
          input('name', '批次名称', data.name) +
            [
              ['plans', 'Plan', '计划'],
              ['actuals', 'Observation', '实测'],
            ]
              .map(
                ([key, model, label]) =>
                  `<details open><summary>${label}</summary><div id="sf-${key}">${data[key].map((item) => row(model, item)).join('')}</div>${btn('add', '添加' + label, model)}</details>`,
              )
              .join(''),
          '保存新版本',
        ),
      'plan',
    );
  }
  const rowKeys = [
    'activity_id',
    'zone_id',
    'data_date',
    'work_package',
    'revision',
    'planned_pct',
    'observed_pct',
    'variance_pp',
    'state',
    'gaps',
    'evidence_ref',
    'verified',
    'document_id',
    'note',
    'cost_code',
  ];
  function scenario(record) {
    const activities = [
      ...new Map(record.data.rows.map((r) => [JSON.stringify([r.activity_id, r.zone_id]), r])).entries(),
    ];
    popup(
      '班组调配测算',
      form(
        'scenario',
        '<p>按班组人数 × 受阻班次 × 每人每班待工费比较。仅计算备选方案，不改动原计划或造价。</p>' +
          fields(
            pick(
              'pair',
              '来源工序',
              activities.map(([id, v]) => [id, v.activity_id + ' · ' + v.zone_id]),
              activities[0][0],
            ),
          ) +
          controls('Scenario', {}, ['comparison_id', 'activity_id', 'zone_id']),
        '保存比选',
        record.id,
      ),
      'plan',
    );
  }
  function compareView(record) {
    const rows = record.data.rows;
    const counts = rows.reduce((v, r) => {
      v[r.state] = (v[r.state] || 0) + 1;
      return v;
    }, {});
    popup(
      '进度对比 #' + record.id,
      tag(
        '计划 #' +
          record.data.plan_id +
          ' / 实测 #' +
          record.data.actual_id +
          ' · ' +
          record.data.cutoff +
          ' · ' +
          Object.entries(counts)
            .map(([k, v]) => k + ' ' + v)
            .join(' · '),
      ) +
        box('活动偏差', grid(rows, rowKeys)) +
        '<div class="sf-bar">' +
        btn('scenario', '班组调配测算', record.id) +
        btn('reportNow', '生成当日联合报告', record.id, true) +
        '</div>',
      'plan',
    );
  }
  function reportView(record) {
    const d = record.data,
      id = record.id;
    popup(
      '联合报告 #' + id,
      tag(
        '报告日期 ' +
          d.as_of +
          ' · 进度截止 ' +
          d.cutoff +
          ' · 计划 #' +
          d.plan_id +
          ' / 实测 #' +
          d.actual_id +
          ' · ' +
          record.author,
      ) +
        '<div class="sf-bar">' +
        ['xlsx', 'json']
          .map(
            (x) =>
              `<a class="btn" download href="/api/v1/field/reports/${id}/export?format=${x}">导出 ${x.toUpperCase()}</a>`,
          )
          .join('') +
        btn('latest', '最新质量动态', id) +
        btn('weekly', '引用到协调周报', id, true) +
        '</div><div id="sf-latest"></div>' +
        box(
          '已冻结的进度与质量',
          grid(d.rows, [...rowKeys.slice(0, 8), 'period_change', 'quality', ...rowKeys.slice(8)]),
        ) +
        box(
          '报告时未关闭 · ' + d.issues.length,
          d.issues
            .map((q) =>
              line(
                q.ticket,
                q.component + ' · ' + q.note + ' · ' + state[q.status],
                btn('issue', '查看当前记录', q.id),
              ),
            )
            .join('') +
            '<p>待匹配编号 ' +
            e(d.unmatched.join('、') || '无') +
            '</p>',
          ) +
          box(
            '制造异常 · 截至报告日',
            (d.fabrication || []).map(x=>line('#'+x.id,e(x.record+' · '+x.component+' · '+x.activity_id+' · '+x.zone_id+' · '+x.status),'<button type="button" class="btn" data-industry="view" data-ref="'+Number(x.id)+'">查看处理</button>')).join('')||'<p>无未结记录</p>',
        ) +
        box(
          '班组方案',
          d.scenarios
            .map((r) =>
              line(stamp(r), r.data.result.saving + ' ' + r.data.currency, btn('record', '回看', r.id)),
            )
            .join(''),
        ),
      'report',
    );
  }
  const version = (id) => api(p + '/versions/' + id);
  async function recordView(id) {
    const data = await version(id);
    if (data.kind === 'comparison') return compareView(data);
    if (data.kind === 'report') return reportView(data);
    if (data.kind === 'run') return job(id);
    const d = data.data;
    if (data.kind === 'snapshot') {
      popup(
        stamp(data),
        box('版本记录', grid([...d.plans, ...d.actuals], rowKeys)) + btn('copy', '另存修订', id),
        'plan',
      );
      return;
    }
    if (data.kind === 'scenario') {
      const r = d.result;
      popup(
        '班组调配 #' + id,
        tag('待工 ' + r.hold + ' · 转场 ' + r.transfer + ' · 差额 ' + r.saving + ' ' + d.currency) +
          box(
            '条件与依据',
            r.conditions.map((v) => '<p class="sf-bad">' + e(v) + '待确认</p>').join('') +
              grid(
                [d],
                Object.keys(d).filter((k) => k !== 'result'),
              ),
          ) +
          btn('record', '返回进度对比', d.comparison_id),
        'plan',
      );
      return;
    }
    popup(stamp(data), box('登记依据', evidence(d)), 'measure');
  }
  const evidence = (data) =>
    '<details><summary>查看完整依据</summary><pre>' +
    e(JSON.stringify(data, null, 2)) +
    '</pre></details>';
  /** 大文件每次只送 2 MiB。仅保存上传流水，断线后核对文件指纹及服务端偏移。 */
  async function upload(file, indicator) {
    if (!file || !file.name.toLowerCase().endsWith('.ply')) throw Error('请选择 PLY 点云');
    const url = f + '/captures/uploads';
    const key = 'point:' + JSON.stringify([file.name, file.size, file.lastModified]);
    let token = sessionStorage.getItem(key),
      offset = 0;
    if (token) {
      try {
        offset = (await api(url + '/' + token)).offset;
      } catch (err) {
        token = null;
      }
    }
    if (!token) {
      token = (await post(url, { total: file.size })).token;
      sessionStorage.setItem(key, token);
    }
    while (offset < file.size) {
      const part = file.slice(offset, offset + 2097152);
      indicator.textContent = '正在登记点云 · ' + Math.floor((offset / file.size) * 100) + '%';
      const response = await fetch('/api/v1' + url + '/' + token + '?offset=' + offset, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: part,
      });
      const info = await response.json();
      if (!response.ok) throw Error(info.detail || '上传中断，请重新选择文件续传');
      offset = info.offset;
    }
    return { token, key };
  }
  function scanForm() {
    popup(
      '登记点云',
      form(
        'capture',
        '<label>已配准扫描文件<input type="file" id="sf-ply" accept=".ply" required></label><p>仅接收顶点型 PLY。扫描坐标需已转换到 IFC 世界坐标系。选择相同文件可继续上传。</p><div id="sf-transfer"></div>' +
          controls('Capture', { tier: 1, method: '地面激光扫描' }, ['token']),
        '登记现场扫描',
      ),
      'measure',
    );
  }
  async function modelForm() {
    const docs = (await api('/documents')).filter((v) => v.kind === 'ifc' && v.current && v.ready);
    popup(
      '构件与活动关联',
      form(
        'slabs',
        pick(
          'version_id',
          '资料库 IFC 版本',
          docs.map((v) => [v.id, '#' + v.id + ' · ' + v.filename + ' ' + v.revision]),
        ),
        '读取楼板',
      ) +
        box(
          '项目依据',
          '<p>先在资料检索中上传结构 IFC 并填写版本和来源。每条关联指定一项活动和施工包，同一楼板可以关联多个采购包和变更。</p>' +
            btn('docs', '打开项目资料'),
        ),
      'measure',
    );
  }
  let slabs = [];
  function linkForm(data) {
    slabs = data.slabs;
    popup(
      '关联楼板 · 版本 #' + data.version_id,
      form(
        'map',
        `<p>已识别 ${slabs.length} 块楼板，IFC 单位换算系数 ${e(data.scale)}。仅已关联楼板进入本次核算。</p>
     <div id="sf-links">${linkRow()}</div>${btn('addLink', '再关联一项')}`,
        '保存构件关联',
        data.version_id,
      ),
      'measure',
    );
  }
  const linkRow = () =>
    '<div class="sf-card">' + controls('Link', { slabs }) + btn('remove', '删除行') + '</div>';
  function launch(job = {}) {
    const repeat = Boolean(job.id);
    const d = job.data || {};
    const locked = repeat
      ? tag('复测沿用原任务 #' + job.id + ' 的全部楼板、规则和定位。须选择独立扫描。')
      : '';
    const options = fields(
      (repeat ? '' : pick('mapping_id', '楼板映射', list('mapping'), rows('mapping')[0]?.id)) +
        pick('capture_id', '扫描版本', list('capture'), rows('capture')[0]?.id) +
        pick(
          'engine',
          '几何引擎',
          [
            ['auto', '自动选择'],
            ['numpy', '基础计算'],
            ['open3d', 'Open3D 加速'],
          ],
          d.engine || 'auto',
        ),
    );
    popup(
      repeat ? '关联复测' : '实测规则与范围',
      form(
        'run',
        locked +
          options +
          '<p>密度覆盖率按有效点数折算。网格覆盖反映采样分布。选择两项时采用较小值，P98 为无方向表面距离。</p>' +
          (repeat
            ? evidence(d.rules)
            : '<fieldset><legend>项目核算依据</legend>' + controls('Limits') + '</fieldset>') +
          '<input type="hidden" id="sf-parent" value="' +
          Number(job.id || 0) +
          '">',
        '提交计算',
        job.id || '',
      ),
      'measure',
    );
  }
  function measure() {
    popup(
      '楼板实测',
      `<div class="sf-bar">${btn('mapping', '关联楼板')}${btn('scan', '登记点云')}${btn('launch', '启动核算', '', true)}${btn('refresh', '刷新')}</div>
     ${box('本机计算队列', runs.map((r) => line('#' + r.id + ' · ' + state[r.status], r.message + ' · 第 ' + r.attempt + ' 次', btn('job', '查看结果', r.id))).join('') || '<p>选择已发布的模型并登记扫描后，按项目依据核算。</p>')}
     ${box('现场关联', versions('mapping'))}${box('采集记录', versions('capture'))}`,
      'measure',
    );
  }
  /** 网格颜色表示观测点的最大偏差；构件结论采用同一批点的 P98。 */
  function heatmap(element, limit) {
    const maxX = Math.max(1, Math.ceil(element.extent[0] / element.grid_size));
    const maxY = Math.max(1, Math.ceil(element.extent[1] / element.grid_size));
    const canvas = document.createElement('canvas');
    canvas.width = 700;
    canvas.height = 300;
    canvas.className = 'sf-grid';
    const ctx = canvas.getContext('2d'),
      sx = canvas.width / maxX,
      sy = canvas.height / maxY;
    for (const [x, y, d] of element.cells) {
      ctx.fillStyle = d > limit ? '#e36231' : '#188372';
      ctx.fillRect(x * sx, (maxY - y - 1) * sy, Math.max(1, sx - 0.7), Math.max(1, sy - 0.7));
    }
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', '局部偏差 · 红色为网格最大值超限');
    return canvas;
  }
  async function job(id) {
    const ticket = ++seq;
    const [run, events] = await Promise.all([
      api(f + '/runs/' + id + '?summary=true'),
      api(f + '/runs/' + id + '/events'),
    ]);
    if (ticket !== seq || !ui.open) return;
    const origin = run.data,
      rc = origin.rules,
      out = run.result;
    const valid = run.valid ? '' : ' · 依据已换版';
    popup(
      '实测任务 #' + id,
      tag(state[run.status] + ' · ' + run.message + valid) +
        '<p>' +
        events.map((v) => e(v.detail)).join('　→　') +
        '</p>' +
        box('计算依据', evidence(origin)) +
        (out
          ? tag(
              '容差内 ' +
                out.counts.within +
                ' 块 · 超限 ' +
                out.counts.breach +
                ' 块 · 待补证 ' +
                out.counts.insufficient +
                ' 块',
            ) +
            `<small>${e(out.engine)} · 输入 ${out.points} 点 · 归属范围外 ${out.excluded} 点 · 容差 ${rc.limit} mm · 最低覆盖 ${rc.coverage}</small>
       <div class="sf-bar">${btn('inspect', '现场问题')}${btn('retest', '关联复测', id)}${btn('filter', '全部构件')}${btn('filter', '仅超限', 'breach')}${btn('filter', '仅缺证', 'insufficient')}</div>
       <div class="sf-fields">${input('zone', '区域过滤', '', 'text', true)}${input('guid', '构件编号过滤', '', 'text', true)}</div>
       <section id="sf-elements"></section>`
          : btn('retry', '重试', id)),
      'measure',
    );
    if (!out) {
      if (run.status !== 'failed') {
        body.querySelector('[data-site=retry]').remove();
        timer = setTimeout(() => job(id).catch(alert), 1000);
      }
      return;
    }
    /** 明细只展示当前过滤范围及当前页。 */
    async function render(status = '', offset = 0) {
      const query = new URLSearchParams({
        status,
        offset,
        limit: 20,
        zone: find('[name=zone]').value,
        guid: find('[name=guid]').value,
      });
      const node = find('#sf-elements');
      const page = await api(f + '/runs/' + id + '/elements?' + query);
      if (!node.isConnected) return;
      node.innerHTML =
        tag('匹配 ' + page.total + ' 块 · 第 ' + (Math.floor(offset / 20) + 1) + ' 页') +
        (offset ? btn('previous', '上一页') : '') +
        (offset + 20 < page.total ? btn('next', '下一页') : '') +
        page.items
          .map(
            (
              r,
              i,
            ) => `<details><summary>${e(r.component)} · <span class="${r.status === 'within' ? 'sf-good' : 'sf-bad'}">${state[r.status]}</span> · P98 ${e(r.p98 ?? '—')} mm</summary>
       <p>${e(r.guid)} · 有效点 ${r.points} · 密度比例 ${r.density.toFixed(3)} · 网格 ${(r.grid * 100).toFixed(1)}% · 覆盖 ${(r.coverage * 100).toFixed(1)}%</p>
       <p>范围 ${e(
         origin.mapping.links
           .filter((l) => l.guid === r.guid)
           .map((l) => l.zone_id + ' / ' + l.activity_id)
           .join('、'),
       )}</p>
       <div data-map="${i}"></div><small>橙色 · 局部最大偏差超限　绿色 · 容差内　灰色 · 无点。构件按 P98 判断。</small>
       <p>目标坐标 m · ${e(r.view.target.join(' / '))}</p></details>`,
          )
          .join('');
      node
        .querySelectorAll('[data-map]')
        .forEach((el) =>
          el.append(heatmap({ ...page.items[Number(el.dataset.map)], grid_size: rc.grid }, rc.limit)),
        );
      for (const [op, step] of [
        ['previous', -20],
        ['next', 20],
      ]) {
        const nav = node.querySelector('[data-site=' + op + ']');
        if (nav) nav.onclick = () => render(status, offset + step).catch(alert);
      }
    }
    body
      .querySelectorAll('[data-site=filter]')
      .forEach((b) => (b.onclick = () => render(b.dataset.id).catch(alert)));
    await render();
  }
  const title = (q) => (q.ticket || '问题 #' + q.id) + ' · ' + q.component;
  const facts = (q) => 'P98 ' + (q.p98 ?? '—') + ' mm · ' + state[q.measurement] + ' · ' + q.captured;
  function inspection() {
    popup(
      '现场问题与工单',
      `<div class="sf-bar">${btn('refresh', '刷新')} ${pick(
        'phase',
        '状态筛选',
        [...new Set(issues.map((q) => q.status))].map((k) => [k, state[k]]),
        '',
        true,
      )}</div>
      ${box('问题记录', issues.map((q) => `<section data-status="${q.status}">${line(title(q), facts(q) + ' · ' + state[q.status], btn('issue', '核对依据', q.id))}</section>`).join('') || '<p>尚无超限或需补扫记录。</p>')}`,
      'inspect',
    );
    find('[name=phase]').onchange = (event) =>
      body
        .querySelectorAll('[data-status]')
        .forEach(
          (el) => (el.hidden = Boolean(event.target.value) && el.dataset.status !== event.target.value),
        );
  }
  function issue(q) {
    const status = q.status,
      id = q.id;
    const review = form(
      'review',
      fields(
        pick('action', '现场结论', [
          ...(q.measurement === 'breach' && status === 'draft' ? [['confirm', '确认问题']] : []),
          ['rescan', '要求补扫'],
          ['dismiss', '驳回'],
        ]) +
          input('owner', '责任单位（确认时填写）', '', 'text', true) +
          input('note', '核对意见'),
      ),
      '登记现场结论',
      id,
    );
    const repairs = form('repair', controls('Repair', { owner: q.owner }), '登记整改', id);
    const passes = runs.filter(
      (x) => x.status === 'done' && rows('run').find((v) => v.id === x.id)?.parent === q.run_id,
    );
    const latest = q.events.at(-1)?.data;
    const recheck = form(
      'recheck',
      fields(
        pick(
          'run_id',
          '复测任务',
          passes.map((x) => [x.id, '#' + x.id + ' · ' + x.message]),
          passes[0]?.id,
        ) + input('note', '复测记录'),
      ),
      '登记复测',
      id,
    );
    const close =
      status === 'recheck' && latest.result === 'within'
        ? form(
            'close',
            input('note', '关闭依据') +
              '<input type="hidden" name="run_id" value="' +
              latest.run_id +
              '">',
            '复核关闭',
            id,
          )
        : '';
    popup(
      '问题 #' + id + ' · ' + state[status],
      tag(title(q) + ' · ' + facts(q) + ' · 限值 ' + q.limit + ' mm') +
        '<div class="sf-bar">' +
        btn('job', '原始扫描', q.run_id) +
        btn('retest', '关联复测', q.run_id) +
        `<a class="btn" download href="/api/v1/field/issues/${id}/export">导出问题 JSON</a>` +
        (q.ticket ? btn('weeklyIssue', '引用到协调周报', id) : '') +
        '</div>' +
        box(
          '构件与影响范围',
          '<p>' +
            e(q.guid) +
            ' · ' +
            e(q.dispatch || '待现场核对') +
            '</p>' +
            grid(q.links, ['activity_id', 'zone_id', 'work_package', 'package_id', 'change_id']) +
            '<p>覆盖 ' +
            (100 * q.coverage).toFixed(1) +
            '% · ' +
            q.points +
            ' 点 · ' +
            e(q.note) +
            '</p>',
        ) +
        (['draft', 'rescan'].includes(status) ? review : '') +
        (['confirm', 'recheck'].includes(status)
          ? '<details ' +
            (status === 'confirm' ? 'open' : '') +
            '><summary>登记整改措施</summary>' +
            repairs +
            '</details>'
          : '') +
        (['repair', 'recheck'].includes(status) ? recheck + close : '') +
        box(
          '处理记录',
          q.events
            .map((v) => line(state[v.kind], v.author + ' · ' + v.created, evidence(v.data)))
            .join('') || '等待本人核对',
        ),
      'inspect',
    );
  }
  /** 调用项目服务读取业务数据，避免叠加旧请求或客户端模拟结果。 */
  async function refresh(tab = view) {
    const ticket = ++seq;
    clearTimeout(timer);
    if (!ui.open) ui.showModal();
    error.textContent = '';
    const all = await Promise.all([
      schema || api(p + '/options'),
      api(p),
      api(f + '/issues'),
      api(f + '/runs'),
    ]);
    if (!ui.open || ticket !== seq) return;
    [schema, index, issues, runs] = all;
    if (tab === 'plan') home();
    if (tab === 'measure') measure();
    if (tab === 'inspect') inspection();
    if (tab === 'report')
      popup('联合报告', reportForm() + box('已保存的报告', versions('report')), 'report');
    if (tab === 'history')
      popup(
        '现场版本记录',
        box(
          '登记与计算历史',
          index.records
            .map((x) =>
              line(
                labels[x.kind] + ' · ' + stamp(x),
                x.created + ' · ' + x.author,
                btn('record', '回看', x.id),
              ),
            )
            .join(''),
        ),
        'history',
      );
  }
  window.openSitePanel = () => refresh('plan').catch(alert);
  ui.onclose = () => {
    ++seq;
    clearTimeout(timer);
    body.replaceChildren();
  };
  ui.onchange = async (event) => {
    if (event.target.id !== 'sf-import' || !event.target.files.length) return;
    const data = new FormData(),
      file = event.target.files[0];
    data.append('file', file);
    try {
      const preview = await post(p + '/import?kind=' + find('[name=kind]').value, data);
      if (event.target.isConnected)
        edit(
          preview,
          '导入预览 · 计划 ' +
            preview.plans.length +
            ' 行 · 实测 ' +
            preview.actuals.length +
            ' 行，保存新版本后生效',
        );
    } catch (err) {
      alert(err);
    } finally {
      event.target.value = '';
    }
  };
  ui.onsubmit = async (event) => {
    event.preventDefault();
    const form = event.target,
      kind = form.dataset.command,
      key = Number(form.dataset.key);
    if (form.dataset.busy) return;
    form.dataset.busy = '1';
    event.submitter.disabled = true;
    error.textContent = '';
    try {
      if (kind === 'save' || kind === 'map') {
        const items = (selector) => [...find(selector).children].map(read);
        if (kind === 'save') {
          const saved = await post(p + '/snapshots', {
            name: form.elements.namedItem('name').value,
            plans: items('#sf-plans'),
            actuals: items('#sf-actuals'),
          });
          if (form.isConnected) {
            await refresh('plan');
            error.textContent = '已保存进度版本 #' + saved.id;
          }
        } else {
          const saved = await post(f + '/mappings', { version_id: key, links: items('#sf-links') });
          if (form.isConnected) {
            await refresh('measure');
            error.textContent =
              '已保存关联 #' + saved.id + ' · 待匹配 ' + saved.unmatched.length + ' 块';
          }
        }
        return;
      }
      const values = read(form);
      if (kind === 'compare') compareView(await post(p + '/comparisons', values));
      if (kind === 'report') reportView(await post(f + '/reports', values));
      if (kind === 'scenario') {
        const [activity_id, zone_id] = JSON.parse(values.pair);
        delete values.pair;
        const saved = await post(p + '/scenarios', {
          ...values,
          activity_id,
          zone_id,
          comparison_id: key,
        });
        await recordView(saved.id);
      }
      if (kind === 'slabs') linkForm(await api(f + '/slabs/' + Number(values.version_id)));
      if (kind === 'capture') {
        const { token, key } = await upload(find('#sf-ply').files[0], find('#sf-transfer'));
        values.tier = Number(values.tier);
        const record = await post(f + '/captures', { ...values, token });
        sessionStorage.removeItem(key);
        if (form.isConnected) {
          await refresh('measure');
          error.textContent = '点云已登记 #' + record.id;
        }
      }
      if (kind === 'run') {
        const { mapping_id, capture_id, engine, ...rules } = values;
        const launch = key
          ? { ...(await version(key)).data, parent: key, capture_id, engine }
          : { mapping_id, capture_id, engine, rules };
        await submitRun(launch);
      }
      if (['review', 'repair', 'recheck', 'close'].includes(kind)) {
        const path =
          kind === 'review'
            ? f + '/issues/' + key + '/review'
            : f + '/tickets/' + key + '/' + (kind === 'repair' ? 'repairs' : kind);
        const latest = await post(path, values);
        issues = await api(f + '/issues');
        issue(latest);
      }
    } catch (err) {
      alert(err);
    } finally {
      event.submitter.disabled = false;
      delete form.dataset.busy;
    }
  };
  async function submitRun({ mapping_id, capture_id, engine, rules, parent }) {
    const created = await post(f + '/runs', { mapping_id, capture_id, engine, rules, parent });
    await job(created.id);
  }
  async function action(key, id, button) {
    if (key === 'exit') ui.close();
    if (key === 'tab') await refresh(id);
    if (key === 'refresh') await refresh();
    if (key === 'new') edit();
    if (key === 'record') await recordView(id);
    if (key === 'copy') edit((await version(id)).data);
    if (key === 'scenario') scenario(await version(id));
    if (key === 'reportNow')
      reportView(await post(f + '/reports', { comparison_id: id, as_of: index.date }));
    if (key === 'add') {
      const holder = find(id === 'Plan' ? '#sf-plans' : '#sf-actuals');
      const previous = holder.lastElementChild ? read(holder.lastElementChild) : {};
      holder.insertAdjacentHTML(
        'beforeend',
        row(id, {
          zone_id: previous.zone_id,
          revision: previous.revision,
          work_package: previous.work_package,
          data_date: previous.data_date,
        }),
      );
    }
    if (key === 'remove') button.closest('.sf-card').remove();
    if (key === 'mapping') await modelForm();
    if (key === 'scan') scanForm();
    if (key === 'docs') {
      ui.close();
      if (modal.open) modal.close();
      document.querySelector('.nav [data-page=docs]').click();
    }
    if (key === 'addLink') find('#sf-links').insertAdjacentHTML('beforeend', linkRow());
    if (key === 'launch') launch();
    if (key === 'retest') {
      const base = await version(id);
      const parent = base.parent ? await version(base.parent) : base;
      index = await api(p);
      launch(parent);
    }
    if (key === 'job') await job(id);
    if (key === 'retry') await submitRun((await version(id)).data);
    if (key === 'inspect') await refresh('inspect');
    if (key === 'issue') issue(await api(f + '/issues/' + id));
    if (key === 'latest') {
      const latest = await api(f + '/reports/' + id + '/latest');
      find('#sf-latest').innerHTML = box(
        '最新质量动态 · ' + latest.as_of,
        '<p>未关闭 ' +
          latest.open.length +
          ' 项</p>' +
          latest.later
            .map((q) => line(title(q), state[q.status], btn('issue', '查看问题', q.id)))
            .join(''),
      );
    }
    if (key === 'weekly' || key === 'weeklyIssue') {
      const ref = key === 'weekly' ? { report_refs: [Number(id)] } : { issue_refs: [Number(id)] };
      const report = await post('/coordination/reports', { ...ref, as_of: index.date });
      popup(
        '协调周报 #' + report.id,
        box('本地草稿 · 已存入协调周报', `<p>${e(report.result.finding)}</p>`),
        'report',
      );
    }
  }
  ui.onclick = async (ev) => {
    const b = ev.target.closest('[data-site]');
    if (!b || b.disabled) return;
    b.disabled = true;
    error.textContent = '';
    try {
      await action(b.dataset.site, b.dataset.id, b);
    } catch (err) {
      alert(err);
    } finally {
      b.disabled = false;
    }
  };
  /** 联合报告和已确认问题可由周报、变更审查显式引用，保存只提交编号。 */
  async function referenceInputs(form, initial = {}) {
    const box = document.createElement('div');
    box.className = 'sf-refs';
    const hidden = (key, ids = []) =>
      ids.map((id) => `<input type="hidden" name="${key}" value="${Number(id)}">`).join('');
    box.innerHTML = hidden('issue_ref', initial.issue_refs) + hidden('report_ref', initial.report_refs);
    form.append(box);
    try {
      const [summary, tickets] = await Promise.all([api(p), api(f + '/issues')]);
      const docs = summary.records.filter((r) => r.kind === 'report');
      const visible = tickets.filter((q) => q.ticket);
      if (!docs.length && !visible.length) return;
      const check = (name, label, id, ids = []) =>
        `<label><input type="checkbox" name="${name}" value="${id}" ${ids.includes(id) ? 'checked' : ''}> ${e(label)}</label>`;
      box.innerHTML =
        '<details><summary>引用现场报告与已确认问题</summary>' +
        docs.map((r) => check('report_ref', stamp(r), r.id, initial.report_refs)).join('') +
        visible
          .map((q) =>
            check(
              'issue_ref',
              title(q) + ' · ' + q.links.map((l) => l.zone_id).join('、'),
              q.id,
              initial.issue_refs,
            ),
          )
          .join('') +
        '</details>';
    } catch (err) {
      box.insertAdjacentHTML('beforeend', '<p>原现场引用已保留 · ' + e(err.message) + '</p>');
    }
  }
  window.siteChoices = (form, change) => referenceInputs(form.querySelector('#dc-site'), change);
  window.siteSelection = () => {
    const ids = (name) =>
      [...document.querySelectorAll('#co-field [name=' + name + ']:checked')].map((el) =>
        Number(el.value),
      );
    return { report_refs: ids('report_ref'), issue_refs: ids('issue_ref') };
  };
  window.siteLinks = (change) =>
    [
      ...(change.report_refs || []).map((id) => btn('record', '联合报告 #' + id, id)),
      ...(change.issue_refs || []).map((id) => btn('issue', '现场依据 #' + id, id)),
    ].join('');
  document.addEventListener('click', (ev) => {
    const b = ev.target.closest('#detail [data-site]');
    if (!b) return;
    (async () => {
      await refresh('history');
      await action(b.dataset.site, b.dataset.id, b);
    })().catch(alert);
  });
  window.siteWeekly = (el) => referenceInputs(el);
})();
