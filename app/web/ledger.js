/** @fileoverview 工作台专业台账，共用项目会话；表单字段按服务契约生成。 */
(() => {
  'use strict';
  const api = window.workbenchApi;
  const books = '/estimates',
    packs = '/procurement/packages';
  const disciplines = { cost: '造价台账', carbon: '隐含碳核算', evaluation: '采购评估' };
  const panels = { cost: 'cost', sustainability: 'carbon', procurement: 'evaluation' };
  const titles = {
    lines: '工程量清单',
    rates: '单价库',
    required: '必需构件',
    factors: '碳因子',
    allowances: '暂列金额',
    bids: '供应商报价',
  };
  const esc = (value) => safe(String(value ?? ''));
  const action = (key, label, id = '', primary = false, batchId = '') =>
    `<button type="button" class="btn ${primary ? 'primary' : ''}" data-led="${key}" data-batch="${esc(batchId)}" data-id="${esc(id)}">${esc(label)}</button>`;
  const option = (id, label, active) =>
    `<option value="${esc(id)}" ${String(id) === String(active) ? 'selected' : ''}>${esc(label)}</option>`;
  const version = (row) =>
    '#' +
    row.id +
    ' · ' +
    row.name +
    (row.change_id ? ' · 变更 #' + row.change_id + ' v' + row.revision : '');
  const caption = (row) =>
    disciplines[row.kind] +
    ' ' +
    version(row) +
    (row.estimate_id ? ' · 清单 #' + row.estimate_id : '') +
    (row.baseline_id ? ' 对比 #' + row.baseline_id : '');
  let schema,
    library = [],
    packages = [],
    history = [],
    mode = 'cost',
    current = null,
    batch = null;
  let serial = 0;
  /** 设计变更只存服务器生成的编号。加载失败时仍保留已绑定值。 */
  window.ledgerChoices = async (form, ids, id) => {
    const box = form.querySelector('#dc-analyses');
    const hidden = ids
      .map((k) => `<input type="hidden" name="analysis" value="${Number(k)}">`)
      .join('');
    box.innerHTML = hidden;
    try {
      const all = (await api('/analyses')).filter((r) => !r.change_id || r.change_id === id);
      if (!all.length && !ids.length) return;
      const allowed = Array.from(form.querySelectorAll('[name="specialist"]'));
      box.innerHTML = `<details class="dc-block" ${ids.length ? 'open' : ''}><summary>引用详细测算 · ${ids.length} 项</summary>
        <p class="kb-hint">引用后优先采用该版本，缺项会写入审查报告。请选择相同清单和基准。</p>
        <div class="dc-grid">${Object.entries(disciplines)
          .map(
            ([k, label]) => `<label>${label}<select name="analysis" data-kind="${k}" class="field">
        <option value="">使用快速参数</option>${all
          .filter((r) => r.kind === k)
          .map((r) => option(r.id, caption(r), ids.includes(r.id) ? r.id : null))
          .join('')}</select></label>`,
          )
          .join('')}</div></details>`;
      // 选择引用时同步勾选专业，取消参与时恢复快速参数。
      Object.keys(panels).forEach((key) => {
        const select = box.querySelector('[data-kind=' + panels[key] + ']');
        const specialist = allowed.find((input) => input.value === key);
        if (!specialist || !select) return;
        function refreshCount() {
          const count = Array.from(box.querySelectorAll('select')).filter(item => item.value).length;
          box.querySelector('summary').textContent = '引用详细测算 · ' + count + ' 项';
        }
        select.onchange = () => {
          if (select.value) specialist.checked = true;
          refreshCount();
        };
        specialist.addEventListener('change', () => {
          if (!specialist.checked) {
            select.value = '';
            refreshCount();
          }
        });
      });
    } catch (err) {
      box.innerHTML =
        hidden + '<p class="error">读取测算失败，保留原引用。' + esc(err.message) + '</p>';
    }
  };
  /** 独立弹窗保留底层审查记录、未提交资料和专业筛选。 */
  const dialog = document.createElement('dialog');
  dialog.id = 'ledger';
  dialog.setAttribute('aria-labelledby', 'lg-heading');
  dialog.innerHTML = `<header><h2 id="lg-heading">工程测算</h2><button class="btn" data-led="close">关闭测算</button></header>
    <nav></nav><div role="alert" class="error"></div><article></article>`;
  document.body.append(dialog);
  const body = dialog.querySelector('article'),
    warning = dialog.querySelector('.error');
  const pick = (sel) => dialog.querySelector(sel);
  /** 保留校验失败的字段与行号，用户可在当前草稿中修正。 */
  async function post(path, inputs) {
    const file = inputs instanceof FormData;
    const response = await fetch('/api/v1' + path, {
      method: 'POST',
      mode: 'same-origin',
      headers: file ? {} : { 'Content-Type': 'application/json' },
      body: file ? inputs : JSON.stringify(inputs),
    });
    const data = await response.json().catch(() => ({ detail: '服务暂时不可用，请重试' }));
    if (!response.ok)
      throw new Error(
        Array.isArray(data.detail)
          ? data.detail
              .map((e) =>
                [
                  ...e.loc
                    .slice(1)
                    .map((k) =>
                      typeof k === 'number'
                        ? '第 ' + (k + 1) + ' 行'
                        : titles[k] || schema.labels[k] || k,
                    ),
                  e.msg,
                ].join(' · '),
              )
              .join('；')
          : data.detail,
      );
    return data;
  }
  /** 保证旧请求不会在关闭或切换页面后改写当前视图。 */
  async function load(view) {
    const ticket = ++serial;
    if (!dialog.open) dialog.showModal();
    body.textContent = '正在读取项目版本…';
    warning.textContent = '';
    try {
      const result = await Promise.all([
        schema || api(books + '/options'),
        api(books),
        api(packs),
        api('/analyses'),
        view(),
      ]);
      if (ticket !== serial || !dialog.open) return;
      [schema, library, packages, history] = result;
      result[4]();
    } catch (e) {
      if (ticket === serial) warning.textContent = e.message;
    }
  }
  /** 切换测算页面，保留导航与错误提示。 */
  function paint(title, html) {
    dialog.querySelector('h2').textContent = title;
    dialog.querySelector('nav').innerHTML = Object.entries({ ...disciplines, history: '测算记录' })
      .map(([k, label]) => action('tab', label, k, k === mode))
      .join('');
    body.innerHTML = html;
    warning.textContent = '';
    dialog.scrollTop = 0;
  }
  const tabs = (kind) =>
    load(async () => () => {
      mode = kind;
      if (kind === 'history') {
        paint(
          '测算记录',
          history
            .map(
              (r) =>
                `<div class="lg-line"><div><b>${esc(caption(r))}</b><small>${esc(r.author)} · ${esc(r.created)}</small></div>${action('report', '查看明细', r.id)}</div>`,
            )
            .join('') || '<p>还没有测算记录。</p>',
        );
      } else {
        const buying = kind === 'evaluation',
          rows = buying ? packages : library;
        paint(
          disciplines[kind],
          `<div class="lg-line">${action(buying ? 'package' : 'edit', buying ? '新建采购包' : '新建清单', '', true)}
        <small>${buying ? '支持独立建包或从清单取量' : '造价与隐含碳共用清单 · 修改后另存新版本'}</small></div>
        ${rows
          .map(
            (
              r,
            ) => `<div class="lg-line"><div><b>${esc(version(r))}</b><small>${esc(r.created)} · ${esc(r.author)}</small></div>
          ${buying ? action('package', '修订采购包', r.id) + action('bids', '报价与评估', r.id, true) : action('edit', '查看与修订', r.id) + action('compare', '选择基准并测算', r.id, true)}</div>`,
          )
          .join('')}`,
        );
      }
    });

  /** 解析可空、枚举、数值和日期字段。小数以字符串传递到 Decimal。 */
  function fields(def, data = {}, skip = []) {
    return (
      '<div class="lg-fields">' +
      Object.entries(def.properties)
        .filter(([k]) => !skip.includes(k))
        .map(([k, raw]) => {
          const shape = raw.anyOf?.[0] || raw,
            value = data[k] ?? raw.default ?? '';
          const required = def.required?.includes(k) ? 'required' : '';
          let name =
            def === schema.package && k === 'scope'
              ? '采购范围'
              : def === schema.package.$defs.Criteria &&
                  ['cost', 'time', 'carbon', 'reliability', 'supply'].includes(k)
                ? {
                    cost: '成本',
                    time: '交期',
                    carbon: '碳排',
                    reliability: '可靠性',
                    supply: '供应风险',
                  }[k] + '权重 %'
                : schema.labels[k] || k;
          const type =
            shape.format === 'date'
              ? 'date'
              : shape.type === 'integer' || raw.anyOf?.some((x) => x.type === 'number')
                ? 'number'
                : 'text';
          if (def === schema.bid && k === 'price') name = '报价单价';
          if (def === schema.package && k === 'quantity') name = '采购量';
          let control;
          if (shape.enum && !shape.enum.includes(value) && value !== '')
            control = `<select name="${k}">${option(value, '输入异常 · ' + value, value)}${shape.enum.map((x) => option(x, x, value)).join('')}</select>`;
          else if (shape.enum)
            control = `<select name="${k}">${shape.enum.map((x) => option(x, x, value)).join('')}</select>`;
          else if (shape.type === 'boolean')
            control = `<input type="checkbox" name="${k}" ${value === true ? 'checked' : ''}>`;
          else
            control = `<input name="${k}" type="${type}" step="any" ${required} value="${esc(value)}">`;
          return `<label>${name}${required ? ' *' : ''}${control}</label>`;
        })
        .join('') +
      '</div>'
    );
  }
  /** 每个字段组只读取自己的控件，相同列名可以在多行重复出现。 */
  function read(group) {
    const data = {};
    for (const field of group.querySelectorAll('[name]')) {
      if (field.type === 'checkbox') data[field.name] = field.checked;
      else if (field.value.trim()) data[field.name] = field.value.trim();
    }
    return data;
  }
  /** 每条清单依据独立渲染，以便单独修正同一编号的不同报价。 */
  function row(key, data = {}) {
    const def =
      key === 'bids'
        ? schema.bid
        : schema.estimate.$defs[schema.estimate.properties[key].items.$ref?.split('/').pop()];
    const item =
      key === 'required'
        ? fields(
            { properties: { component: { type: 'string' } }, required: ['component'] },
            { component: data },
          )
        : fields(def, data);
    return `<section class="lg-item">${item}${action('remove', '删除行')}</section>`;
  }
  /** 小清单可以在页面上逐行录入，Excel 与手填共用同一个修订表。 */
  function group(k, rows) {
    return `<details open data-list="${k}"><summary>${titles[k]} · <span>${rows.length}</span> 行</summary>
      <div class="lg-items">${rows.map((r) => row(k, r)).join('')}</div>${action('add', '添加' + titles[k], k)}</details>`;
  }
  /** 一个模板对应一种输入，报价和工程量分别校验。 */
  function upload(kind) {
    return `<div class="lg-line"><a class="kb-link" href="/api/v1/estimates/template?kind=${kind}" download>下载 Excel 模板</a>
      <label>导入预览 <input type="file" data-upload="${kind}" accept=".xlsx"></label></div><p id="lg-note"></p>`;
  }
  /** 从旧版打开时保留全部输入，提交后分配新编号。 */
  function edit(book = {}) {
    const lists = Object.keys(titles).filter((k) => k !== 'bids');
    paint(
      '清单与依据',
      upload('estimate') +
        `<form id="lg-estimate">
      <div id="lg-head">${fields(schema.estimate, book, lists)}</div>
      <p>标 * 为必填。Excel 表头附中文批注，编号列按文本填写。清单、单价、碳因子和报价的来源请注明资料版本及页码或行号。</p>
      <p>清单编号跨版本保持一致。单价按规格、单位及计量口径匹配。隐含碳按必需构件核对 A1-A3，面积折算质量需填写换算依据。</p>
      ${lists.map((k) => group(k, book[k] ?? (k === 'lines' ? [{}] : []))).join('')}
      <button class="btn primary">保存清单新版本</button></form>`,
    );
  }
  /** 只允许同一方案单版核算，或选择另一个版本比较。 */
  function comparison(id) {
    current = library.find((v) => v.id === id);
    paint(
      disciplines[mode],
      `<h3>${esc(version(current))}</h3><label>基准版本
      <select class="field" id="lg-base">${option('', '单版核算')}${library
        .filter((r) => r.id !== id)
        .map((r) => option(r.id, version(r)))
        .join('')}</select></label>
      <div class="lg-line">${action('compute', '计算造价', id, mode === 'cost')}${action('emissions', '核算隐含碳', id, mode === 'carbon')}${action('edit', '补录依据', id)}</div>`,
    );
  }

  /** 包的权重、评分区间和交付时间在收集报价前固定。 */
  function packageForm(data = {}) {
    paint(
      '采购包与评分设置',
      `<form id="lg-package">
      <div class="lg-line"><label>从清单取量<select class="field" id="lg-link">${option('', '独立采购')}${library.map((r) => option(r.id, version(r), data.estimate_id)).join('')}</select></label>
      <label>清单行<select class="field" id="lg-line"></select></label></div>
      <p id="lg-reference"></p>
      <div id="lg-head">${fields(schema.package, data, ['criteria', 'line_code', 'estimate_id'])}</div>
      <p>预算和交期为入围上限，也是对应零分值。按采购单位填写碳排，统一采购范围与核算边界。</p>
      <details open><summary>权重合计 100% · 评分上下限</summary>
        <div id="lg-criteria">${fields(schema.package.$defs.Criteria, data.criteria)}</div></details>
      <button class="btn primary">保存采购包</button></form>`,
    );
    const link = pick('#lg-link'),
      select = pick('#lg-line'),
      budget = pick('#lg-head [name=budget]');
    // 切换清单行只更新自动带入的参考预算，保留用户另填的控制价。
    let autoBudget = '';
    budget.oninput = () => {
      autoBudget = '';
    };
    async function lines() {
      const key = link.value;
      select.innerHTML = option('', '请选清单行');
      select.required = Boolean(key);
      if (autoBudget) budget.value = autoBudget = '';
      pick('#lg-reference').textContent = '';
      const book = key ? (await api(books + '/' + key)).data : null;
      if (!select.isConnected || key !== link.value) return;
      select.innerHTML =
        option('', '请选清单行') +
        (book?.lines || [])
          .map((l) =>
            option(
              l.code,
              l.code + ' · ' + l.component,
              data.estimate_id === Number(key) ? data.line_code : '',
            ),
          )
          .join('');
      const hint = pick('#lg-reference');
      hint.textContent = '';
      select.onchange = async () => {
        if (autoBudget) budget.value = autoBudget = '';
        const line = book?.lines.find((v) => v.code === select.value);
        hint.textContent = '';
        if (line)
          for (const [k, v] of Object.entries({
            quantity: line.quantity,
            unit: line.unit,
            currency: book.currency,
            change_id: book.change_id || '',
          }))
            pick('#lg-head [name=' + k + ']').value = v;
        if (!line) return;
        try {
          const ref = await api(books + '/' + key + '/reference?code=' + encodeURIComponent(line.code));
          if (!hint.isConnected || link.value !== key || select.value !== line.code) return;
          hint.textContent =
            '清单行预算 ' +
            (ref.budget ?? '待询价') +
            ' ' +
            book.currency +
            ' · 单位碳排 ' +
            (ref.carbon_per_unit ?? '待补证') +
            ' kgCO₂e/' +
            line.unit +
            ' · ' +
            [ref.rate_source, ref.factor_source, ...ref.issues].filter(Boolean).join(' / ');
          if (!budget.value && ref.budget > 0) budget.value = autoBudget = ref.budget;
        } catch (e) {
          alertError(e);
        }
      };
      if (select.value) await select.onchange();
    }
    link.onchange = () => lines().catch(alertError);
    lines().catch(alertError);
  }
  /** 保存报价批次和执行评估分开，允许回看旧批次后按原规则再算。 */
  function bidForm(pack, record = null) {
    current = pack;
    batch = record?.id;
    const p = pack.data;
    paint(
      '报价与评估',
      `<h3>${esc(version(pack))}</h3><p>${esc(p.scope)} · ${esc(p.quantity)} ${esc(p.unit)} · 预算 ${esc(p.budget)} ${p.currency} · ${p.weeks} 周内</p>
      <label>报价版本<select class="field" id="lg-batch">${option('', '新报价')}${pack.versions.map((v) => option(v.id, version(v) + ' · ' + v.created, batch)).join('')}</select></label>
      ${upload('bids')}<p>本包编号 #${pack.id} · 可靠性 5 为最佳，供应风险 1 为最低。请核对每单位碳排与报价范围。</p>
      <form id="lg-bids">${group('bids', record?.data.bids || [{ package_id: pack.id }])}
        <div class="lg-line"><button class="btn primary">另存报价版本</button>${batch ? action('score', '评估已保存报价 #' + batch) : ''}</div></form>`,
    );
    pick('#lg-batch').onchange = (e) => bids(pack.id, e.target.value);
    // 修改输入后强制另存，避免用户误以为旧记录包含刚才的改动。
    pick('#lg-bids').oninput = () => pick('[data-led="score"]')?.remove();
  }
  const bids = (id, batchId) =>
    load(async () => {
      const path = packs + '/' + id,
        pkg = await api(path);
      const record = batchId ? await api(path + '/bids/' + batchId) : null;
      return () => bidForm(pkg, record);
    });
  const columns = {
    ...titles,
    source: '来源',
    code: '编号',
    quantity: '数量',
    price: '单价',
    amount: '本行合计',
    cost_delta: '对清单差价',
    carbon_delta: '单位碳排差',
    carbon_per_unit: '清单单位碳排',
    scope: '范围',
    issues: '缺项 / 排除原因',
    rate_source: '单价依据',
    factor: '因子',
    factor_source: '因子依据',
    unit: '单位',
    status: '变化类型',
    delta: '差额',
    quantity_effect: '量差',
    price_effect: '价差',
    rank: '排名',
    vendor: '供应商',
    total: '报价合计',
    weeks: '交期（周）',
    carbon: '单位碳排',
    score: '总分',
    quote: '报价依据',
    scores: '分项得分',
    criteria: '评分规则',
    estimate: '清单',
    baseline: '基准',
    package: '采购包',
    rule_version: '规则版本',
    bids: '原始报价',
    current: '拟用版本',
  };
  /** 按实际字段生成表头，展开每个分项和来源，导出保留完整精度。 */
  function grid(rows) {
    if (!rows?.length) return '';
    const keys = [...new Set(rows.flatMap((r) => Object.keys(r)))];
    const title = (k) => columns[k] || schema.labels[k] || k;
    const cell = (v) =>
      Array.isArray(v)
        ? v.join('、')
        : typeof v === 'boolean'
          ? v
            ? '是'
            : '否'
          : v && typeof v === 'object'
            ? Object.entries(v)
                .map(([k, n]) => title(k) + ' ' + n)
                .join(' / ')
            : (v ?? '—');
    return `<div class="lg-scroll"><table><thead><tr>${keys.map((k) => '<th>' + esc(title(k)) + '</th>').join('')}</tr></thead>
      <tbody>${rows.map((r) => '<tr>' + keys.map((k) => '<td>' + esc(cell(r[k])) + '</td>').join('') + '</tr>').join('')}</tbody></table></div>`;
  }
  /** 只从快照渲染历史输入和证据，禁止查询新版单价及评分权重。 */
  function evidence(item, label) {
    if (!item) return '';
    const data = item.data;
    return `<details><summary>${label} · ${esc(version(item))}</summary>
      <small>${esc(item.author)} · ${esc(item.created)}</small>
      ${Object.entries(data)
        .map(([k, v]) => {
          if (Array.isArray(v))
            return v.length
              ? '<h4>' +
                  esc(titles[k]) +
                  '</h4>' +
                  grid(k === 'required' ? v.map((component) => ({ component })) : v)
              : '';
          if (k === 'criteria') return '<h4>评分规则</h4>' + grid([v]);
          return v !== null && v !== '' ? `<p>${esc(schema.labels[k])} · ${esc(v)}</p>` : '';
        })
        .join('')}</details>`;
  }
  /** 按单位显示报价、差额、补证项与不可变的原始数据。 */
  function showReport(record) {
    const d = record.data,
      r = d.result;
    const linked = r.reference;
    const totals = (
      v,
    ) => `<p>已核算小计 ${esc(v.subtotal)} ${esc(r.unit)} ${v.allowance != null ? ' · 暂列 ' + esc(v.allowance) : ''} · 合计 ${esc(v.total ?? '待补证')}
      ${v.allowance_delta != null ? ' · 暂列差额 ' + esc(v.allowance_delta) : ''}
      ${v.intensity != null ? ' · ' + esc(v.intensity) + ' kgCO₂e/m²' : ''}</p>${grid(v.lines)}`;
    paint(
      '测算明细 #' + record.id,
      `<small>${esc(caption(record))} · ${esc(record.author)} · ${esc(record.created)} · 规则 ${esc(d.rule_version)}</small>
      <div class="lg-summary">${esc(r.summary)}</div>
      ${[...r.missing, ...r.risks].map((note) => '<p class="lg-gap">' + esc(note) + '</p>').join('')}
      ${
        r.rows
          ? '<h3>报价矩阵 · ' +
            esc(d.package.data.currency) +
            '</h3>' +
            grid(r.rows) +
            '<h3>评分规则</h3>' +
            grid([d.package.data.criteria])
          : '<h3>拟用清单 #' +
            d.estimate_id +
            '</h3>' +
            totals(r.current) +
            (r.movement.length ? '<h3>量价差异</h3>' + grid(r.movement) : '') +
            (r.baseline ? '<h3>基准 #' + d.baseline_id + '</h3>' + totals(r.baseline) : '')
      }
      ${linked ? '<h3>清单参照 · ' + esc(d.package.data.line_code) + '</h3>' + grid([linked]) : ''}
      <h3>原始依据</h3>${evidence(d.estimate, '清单') + evidence(d.baseline, '基准') + evidence(d.package, '采购包') + evidence(d.bids, '报价')}
      <div class="lg-line"><button type="button" data-sample="${record.kind==='evaluation'?'procurement':record.kind}" data-source="${Number(record.id)}">加入评测</button><a class="btn primary" download href="/api/v1/analyses/${record.id}/export">导出 JSON</a>
      ${d.package ? action('revise', '修订报价', d.package.id, false, d.bids.id) : action('edit', '修订清单', d.estimate_id) + action('compare', '重新测算', d.estimate_id)}</div>`,
    );
  }
  function alertError(error) {
    warning.textContent = error.message;
    warning.scrollIntoView({ block: 'nearest' });
  }
  /** 在预览表中直接更正缺失字段。服务器保存时再次校验全部行。 */
  dialog.onchange = async (event) => {
    const input = event.target;
    if (!input.dataset.upload || !input.files.length) return;
    const file = new FormData();
    file.append('file', input.files[0]);
    try {
      const preview = await post(books + '/import?kind=' + input.dataset.upload, file);
      if (!input.isConnected) return;
      if (input.dataset.upload === 'bids') bidForm(current, { data: preview.data });
      else edit(preview.data);
      pick('#lg-note').textContent =
        '预览 · ' +
        Object.entries(preview.counts)
          .map(([k, v]) => k + ' ' + v + ' 行')
          .join('，') +
        ' · 保存后生效';
      warning.textContent = preview.errors.join('；');
    } catch (e) {
      alertError(e);
    } finally {
      input.value = '';
    }
  };
  function values(k) {
    return [...pick('[data-list="' + k + '"] .lg-items').children].map((el) =>
      k === 'required' ? read(el).component : read(el),
    );
  }
  dialog.addEventListener(
    'invalid',
    (e) => {
      const part = e.target.closest('details');
      if (part) part.open = true;
    },
    true,
  );
  dialog.onsubmit = async (event) => {
    event.preventDefault();
    const form = event.target;
    if (form.dataset.busy) return;
    form.dataset.busy = '1';
    event.submitter.disabled = true;
    try {
      if (form.id === 'lg-estimate') {
        const data = read(pick('#lg-head'));
        for (const section of form.querySelectorAll('[data-list]'))
          data[section.dataset.list] = values(section.dataset.list);
        const saved = await post(books, data);
        if (form.isConnected) await load(async () => () => comparison(saved.id));
      } else if (form.id === 'lg-package') {
        const data = read(pick('#lg-head'));
        data.criteria = read(pick('#lg-criteria'));
        if (pick('#lg-link').value)
          Object.assign(data, {
            estimate_id: pick('#lg-link').value,
            line_code: pick('#lg-line').value,
          });
        const saved = await post(packs, data);
        if (form.isConnected) await bids(saved.id);
      } else {
        const saved = await post(packs + '/' + current.id + '/bids', { bids: values('bids') });
        if (form.isConnected) await bids(current.id, saved.id);
      }
    } catch (e) {
      alertError(e);
    } finally {
      delete form.dataset.busy;
      event.submitter.disabled = false;
    }
  };
  /** 所有动态增删只操作当前明细组。 */
  dialog.onclick = async (event) => {
    const btn = event.target.closest('[data-led]');
    if (!btn) return;
    const key = btn.dataset.led,
      id = Number(btn.dataset.id);
    btn.disabled = true;
    warning.textContent = '';
    try {
      if (key === 'close') dialog.close();
      if (key === 'tab') await tabs(btn.dataset.id);
      if (key === 'edit' || key === 'package') {
        const data = id ? (await api((key === 'edit' ? books : packs) + '/' + id)).data : {};
        if (btn.isConnected) (key === 'edit' ? edit : packageForm)(data);
      }
      if (key === 'bids') await bids(id);
      if (key === 'revise') await bids(id, btn.dataset.batch);
      if (key === 'compare') comparison(id);
      if (key === 'report') {
        const result = await api('/analyses/' + id);
        if (btn.isConnected) {
          mode = result.kind;
          showReport(result);
        }
      }
      if (key === 'add' || key === 'remove') {
        const section = btn.closest('details'),
          list = section.querySelector('.lg-items');
        if (key === 'add')
          list.insertAdjacentHTML(
            'beforeend',
            row(btn.dataset.id, btn.dataset.id === 'bids' ? { package_id: current.id } : undefined),
          );
        else btn.closest('.lg-item').remove();
        section.querySelector('span').textContent = list.children.length;
        pick('[data-led="score"]')?.remove();
      }
      if (key === 'compute' || key === 'emissions') {
        mode = key === 'compute' ? 'cost' : 'carbon';
        const base = pick('#lg-base').value;
        const report = await post(books + '/' + id + '/' + mode, {
          baseline_id: base ? Number(base) : null,
        });
        if (btn.isConnected) showReport(report);
      }
      if (key === 'score') {
        const report = await post(packs + '/' + current.id + '/evaluate', { bids_id: batch });
        if (btn.isConnected) showReport(report);
      }
    } catch (e) {
      alertError(e);
    } finally {
      btn.disabled = false;
    }
  };
  dialog.onclose = () => {
    ++serial;
    body.replaceChildren();
  };
  document.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-measure],[data-analysis]');
    if (!btn) return;
    if (btn.dataset.analysis)
      load(async () => {
        const record = await api('/analyses/' + Number(btn.dataset.analysis));
        return () => {
          mode = record.kind;
          showReport(record);
        };
      });
    else if (panels[btn.dataset.measure]) tabs(panels[btn.dataset.measure]);
  });
})();
