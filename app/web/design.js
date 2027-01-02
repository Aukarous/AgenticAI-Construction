/** @fileoverview 复用工作台身份和字段契约，历史记录只读。 */
(() => {
  'use strict';
  const api = window.workbenchApi,
    post = (u, d) => api(u, 'POST', d);
  const e = (v) =>
    safe(String(v ?? ''))
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#39;');
  const modal = document.createElement('dialog');
  modal.id = 'design';
  modal.innerHTML =
    '<header><div><small>规划风险 / 前期研究</small><h2>可行性与方案比选</h2></div><button class="btn" data-design="close">关闭</button></header><nav></nav><p role="alert"></p><article></article>';
  document.body.append(modal);
  const find = (s) => modal.querySelector(s),
    body = find('article'),
    notice = find('[role=alert]');
  const kinds = {
    brief: '任务书',
    constraints: '条款集',
    site: '场地',
    feasibility: '可行性',
    batch: '方案批次',
    comparison: '比选',
    selection: '取舍',
    direction: '变更依据',
    benchmark: '本地评测',
    estimate: '清单',
    cost: '造价',
    carbon: '隐含碳',
  };
  const tabs = {
    home: '项目依据',
    site: '场地与市场',
    study: '风险清单',
    options: '体量推演',
    history: '版本记录',
  };
  const labels = {
    name: '名称',
    zone: '区域',
    area: '地块面积 m²',
    as_of: '统计日',
    basis: '面积 / 案例口径',
    targets: '业态目标 m²',
    storey: '标准层高 m',
    podium_height: '裙房层高 m',
    freshness_months: '时效（月）',
    priorities: '优先级（逗号分隔）',
    count_podium: '裙房计容',
    daylight_factor: '采光筛查系数',
    daylight_basis: '系数项目依据',
    metric: '核对指标',
    op: '约束方向',
    limit: '阈值',
    mode: '性质',
    source: '依据',
    subject: '适用区域或方案',
    above: '超过总层数时生效',
    exception: '例外条款',
    version: '资料版本号',
    chunk: '片段号',
    excerpt: '原文',
    unit: '单位',
    topic: '风险主题',
    region: '影响区域',
    status: '结论',
    advice: '建议措施',
    discipline: '责任专业',
    date: '案例日期',
    distance_km: '距离 km',
    use: '用途',
    currency: '币种',
    price: '单价',
    risk: '交付风险',
    floors: '总层数（含裙房）',
    width: '塔楼宽 m',
    depth: '塔楼深 m',
    podium: '裙房层数',
    base_width: '裙房宽 m',
    base_depth: '裙房深 m',
    core: '塔楼核心筒 m²/层',
    base_core: '裙房核心筒 m²/层',
    x: '塔楼相对 X（m）',
    y: '塔楼相对 Y（m）',
    public: '地面公共空间 m²',
    setback: '手填退界 m',
    internal_ratio: '内部面积系数（0–1）',
    uses: '业态分配 m²',
    cores: '核心筒数',
    transfer: '转换',
    split: '分体',
    irregular: '异形',
    aligned: '上下层对齐',
    daylight: '采光专项距离 m',
    daylight_source: '采光专项依据',
    estimate_id: '清单',
    cost_id: '造价报告',
    carbon_id: '碳报告',
    crs: '坐标系（米制）',
  };
  const metrics = {
    floors: '总层数',
    height: '高度 m',
    public: '公共空间 m²',
    daylight: '采光 m',
    coverage: '覆盖率 %',
    far: '容积率',
    area: '目标面积 m²',
    setback: '退界 m',
    cost: '造价',
    carbon: '隐含碳',
    min: '下限',
    max: '上限',
  };
  const num = (v) => (typeof v === 'number' ? Number(v.toFixed(3)) : (v ?? '—'));
  const btn = (action, text, key = '', primary = false) =>
    '<button type="button" class="btn ' +
    (primary ? 'primary' : '') +
    '" data-design="' +
    action +
    '" data-key="' +
    e(key) +
    '">' +
    e(text) +
    '</button>';
  const opts = (entries, current) =>
    entries
      .map(
        ([v, t]) =>
          '<option value="' +
          e(v) +
          '" ' +
          (String(v) === String(current) ? 'selected' : '') +
          '>' +
          e(t) +
          '</option>',
      )
      .join('');
  let records = [],
    schema = {},
    tab = 'home',
    seq = 0;
  const list = (k) =>
    records.filter((r) => r.kind === k).map((r) => [r.id, '#' + r.id + ' · ' + r.name]);
  const pick = (title, name, entries) =>
    '<label>' + title + '<select name="' + name + '">' + opts(entries) + '</select></label>';
  const file = (k, label, ext) =>
    '<label class="ds-file">' +
    label +
    '<input type="file" data-upload="' +
    k +
    '" accept="' +
    ext +
    '"></label>';
  const excel =
    '<a href="/api/v1/design/template" download>下载 Excel 模板</a>' +
    file('excel', '导入工作簿（业态列填 JSON）', '.xlsx');
  function editor(model, obj = {}) {
    // 字段类型和枚举由服务器契约决定，旧版本未填项仍可留空。
    return (
      '<div class="ds-fields" data-model="' +
      model +
      '">' +
      Object.entries(schema[model])
        .map(([k, def]) => {
          const f = def.anyOf?.[0] || def,
            type = f.type,
            val = obj[k] ?? def.default ?? '';
          let control;
          if (['estimate_id', 'cost_id', 'carbon_id'].includes(k))
            control =
              '<select name="' +
              k +
              '" data-type="integer">' +
              opts([['', '未绑定'], ...list(k.slice(0, -3))], val) +
              '</select>';
          else if (f.enum || type === 'boolean') {
            const values = f.enum
              ? f.enum.map((v) => [v, metrics[v] || v])
              : [
                  ['true', '是'],
                  ['false', '否'],
                ];
            control =
              '<select name="' +
              k +
              '" data-type="' +
              type +
              '">' +
              opts([['', '请选择'], ...values], val) +
              '</select>';
          } else if (type === 'object')
            control =
              '<textarea rows="2" name="' +
              k +
              '" data-type="object" placeholder=\'{"办公":1200}\'>' +
              e(val ? JSON.stringify(val) : '') +
              '</textarea>';
          else {
            const input =
              f.format === 'date' ? 'date' : ['number', 'integer'].includes(type) ? 'number' : 'text';
            control =
              '<input type="' +
              input +
              '" step="any" data-type="' +
              type +
              '" name="' +
              k +
              '" value="' +
              e(val) +
              '">';
          }
          return '<label>' + e(labels[k] || k) + control + '</label>';
        })
        .join('') +
      '</div>'
    );
  }
  function values(section) {
    const obj = {};
    section.querySelectorAll('[name]').forEach((el) => {
      const val = el.value.trim(),
        kind = el.dataset.type;
      if (!val) return;
      if (kind === 'object') obj[el.name] = JSON.parse(val);
      else if (kind === 'array') obj[el.name] = val.split(/[,，]/);
      else if (kind === 'boolean') obj[el.name] = val === 'true';
      else obj[el.name] = ['number', 'integer'].includes(kind) ? Number(val) : val;
    });
    return obj;
  }
  const row = (model, v = {}) =>
    '<details open data-row="' +
    model +
    '"><summary>' +
    e(v.name || v.topic || v.source || '新增记录') +
    '</summary>' +
    editor(model, v) +
    btn('copy', '复制') +
    btn('remove', '删除') +
    '</details>';
  const rows = (model) => [...body.querySelectorAll('[data-row="' + model + '"]')].map(values);
  const block = (model, arr = []) =>
    '<div data-list="' + model + '">' + arr.map((x) => row(model, x)).join('') + '</div>';
  const append = (m, obj) =>
    find('[data-list="' + m + '"]').insertAdjacentHTML('beforeend', row(m, obj));
  const table = (head, rows) =>
    '<div class="ds-table"><table><thead><tr>' +
    head.map((k) => '<th>' + k + '</th>').join('') +
    '</tr></thead><tbody>' +
    rows.map((r) => '<tr>' + r.map((x) => '<td>' + e(num(x)) + '</td>').join('') + '</tr>').join('') +
    '</tbody></table></div>';
  const raw = (obj) =>
    '<details><summary>原始参数与依据</summary><pre>' +
    e(JSON.stringify(obj, null, 2)) +
    '</pre></details>';
  function home(brief = {}, rules = {}) {
    body.innerHTML =
      '<h3>项目任务书</h3><p>同名保存生成新版。业态按名称填写面积，例如 {"办公":2000}。</p>' +
      editor('Brief', brief) +
      btn('brief', '保存任务书', '', true) +
      '<h3>规划条款</h3><div class="ds-fields"><label>规则集名称<input id="ds-rule" value="' +
      e(rules.name) +
      '"></label><label>在用资料版本号<input id="ds-doc" type="number"></label><label>页码（可选）<input id="ds-page" type="number"></label></div>' +
      btn('extract', '本地提取') +
      btn('model', '模型定位原句') +
      '<div id="ds-candidates"></div><p>请核对原句、单位、触发层数与例外。手录条款请填来源，单位可按指标自动确定。</p>' +
      block('Rule', rules.rules || [{}]) +
      btn('add', '新增条款', 'Rule') +
      btn('rules', '保存条款集', '', true);
  }
  function site(s = {}) {
    body.innerHTML =
      excel +
      '<h3>场地与调查</h3><div id="ds-site" class="ds-fields">' +
      ['name', 'source', 'crs']
        .map((k) => '<label>' + labels[k] + '<input name="' + k + '" value="' + e(s[k]) + '"></label>')
        .join('') +
      '</div><p>GeoJSON 面属性含 name 和 kind。parcel 地块、flood 洪水、sensitive 受体、access 后勤。采用同一米制坐标系。</p>' +
      file('geo', '导入 GeoJSON', '.json,.geojson') +
      '<textarea id="ds-geo" rows="3" aria-label="地块边界">' +
      e(s.geojson ? JSON.stringify(s.geojson) : '') +
      '</textarea><h3>调查结论</h3><p>按洪水、采光、后勤、高度与体量登记，可扩展其他主题。</p>' +
      block('Survey', s.surveys) +
      btn('add', '新增调查', 'Survey') +
      '<h3>市场案例</h3>' +
      block('Market', s.market) +
      btn('add', '新增案例', 'Market') +
      btn('saveSite', '保存场地', '', true);
  }
  function options(seed = {}) {
    body.innerHTML =
      excel +
      pick('可行性记录', 'run_id', list('feasibility')) +
      '<p>手填多个方向或设置组合。参数用逗号分隔，留空采用原值。含专项测算请逐案登记。</p>' +
      block('Option', seed.options || [{}]) +
      btn('add', '新增方案', 'Option') +
      '<h3>组合参数</h3><div class="ds-fields" id="ds-grid">' +
      ['floors', 'width', 'depth', 'podium', 'x', 'y', 'public']
        .map(
          (k) =>
            '<label>' + labels[k] + '<input name="' + k + '" value="' + e(seed.grid?.[k]) + '"></label>',
        )
        .join('') +
      '</div>' +
      btn('preview', '预览组合数量') +
      btn('batch', '计算方案', '', true) +
      '<div id="ds-preview"></div>';
  }

  // 轮廓、洪水叠加与剖面均按同一画布中的真实比例绘制。
  function diagram(features, rows = []) {
    const shapes = features
      .map((f) => [f.geometry, f.properties.kind])
      .concat(rows.map((r, i) => [r.plan, i ? 'b' : 'a']))
      .filter((x) => x[0]);
    const all = shapes.flatMap(([g]) => g.coordinates.flat());
    if (rows.length && !rows.every((r) => r.plan)) {
      const rectangles = rows.map((r) => {
        const { width: w, depth: d, x, y } = r.input;
        return {
          ...r,
          plan: {
            coordinates: [
              [
                [x, y],
                [x + w, y],
                [x + w, y + d],
                [x, y + d],
                [x, y],
              ],
            ],
          },
        };
      });
      return diagram(features, rectangles) + '<p>未提供地块边界，仅对照塔楼平面。</p>';
    }
    if (!all.length) return '';
    const xs = all.map((v) => v[0]),
      ys = all.map((v) => v[1]);
    const minX = xs.reduce((a, b) => Math.min(a, b)),
      maxY = ys.reduce((a, b) => Math.max(a, b)),
      scale = Math.min(
        290 / (xs.reduce((a, b) => Math.max(a, b)) - minX || 1),
        165 / (maxY - ys.reduce((a, b) => Math.min(a, b)) || 1),
      );
    const colors = {
      parcel: '#91a8bf',
      flood: '#328ddf',
      access: '#f4b45a',
      sensitive: '#b673dc',
      a: '#16796c',
      b: '#d45b33',
    };
    const paths = shapes
      .map(
        ([g, k]) =>
          '<path fill-rule="evenodd" fill-opacity=".24" stroke="' +
          colors[k] +
          '" fill="' +
          colors[k] +
          '" d="' +
          g.coordinates
            .map(
              (r) =>
                'M' +
                r
                  .map(([x, y]) => [(x - minX) * scale + 10, (maxY - y) * scale + 10].join(','))
                  .join('L') +
                'Z',
            )
            .join('') +
          '"/>',
      )
      .join('');
    return (
      '<svg role="img" aria-label="地块叠图" viewBox="0 0 310 185">' +
      paths +
      '</svg><p>灰 · 地块　蓝 · 洪水　紫 · 受体　黄 · 后勤</p>'
    );
  }
  function section(rows) {
    const h = Math.max(...rows.map((r) => r.metrics.height));
    return (
      '<svg role="img" aria-label="层高剖面" viewBox="0 0 310 190">' +
      rows
        .map((r, i) => {
          const v = r.input,
            x = 80 + i * 145,
            scale = 150 / h;
          let y = 165,
            out = '';
          for (let j = 0; j < v.floors; j++) {
            const base = j < v.podium,
              w = (86 * (base ? v.base_width : v.width)) / Math.max(v.base_width || 0, v.width);
            const height =
              scale *
              (base ? r.section[0] / v.podium : (r.section[1] - r.section[0]) / (v.floors - v.podium));
            y -= height;
            out +=
              '<rect x="' +
              (x - w / 2) +
              '" y="' +
              y +
              '" width="' +
              w +
              '" height="' +
              height +
              '" fill="' +
              (i ? '#d45b33' : '#16796c') +
              '" stroke="white" stroke-width=".5"/>';
          }
          return (
            out +
            '<text text-anchor="middle" x="' +
            x +
            '" y="182">' +
            num(r.metrics.height) +
            ' m</text>'
          );
        })
        .join('') +
      '</svg>'
    );
  }
  function results(r) {
    body.scrollTop = 0;
    const d = r.data,
      id = r.id;
    let html =
      '<h3>' +
      e(kinds[r.kind]) +
      ' #' +
      id +
      ' · ' +
      e(r.name) +
      '</h3><a href="/api/v1/design/records/' +
      id +
      '/export">导出 JSON 与完整依据</a>';
    if (r.stale && Object.keys(r.stale).length)
      html +=
        '<p class="error">需要复算</p>' +
        table(
          ['方向', '原因'],
          Object.entries(r.stale).map(([n, v]) => [n, v.join('、')]),
        );
    if (['brief', 'constraints', 'site', 'batch'].includes(r.kind))
      html += btn('revise', '载入为新版', id);
    if (d.risks) {
      html +=
        diagram(d.site.geojson.features || []) +
        '<h3>风险与依据</h3>' +
        table(
          ['主题', '区域', '结论', '依据', '专业', '建议', '交叠 m²'],
          d.risks.map((v) => [v.topic, v.region, v.status, v.source, v.discipline, v.advice, v.area]),
        ) +
        '<h3>市场案例 · ' +
        e(d.brief.as_of) +
        '</h3>' +
        table(
          ['案例', '时效', '日期', '距离 km', '用途', '口径', '单价', '风险', '来源'],
          d.market.map((v) => [
            v.name,
            v.status,
            v.date,
            v.distance_km,
            v.use,
            v.basis,
            v.price + ' ' + v.currency,
            v.risk,
            v.source,
          ]),
        ) +
        btn('options', '推演体量', id, true);
    }
    if (d.rows) {
      const rows = d.rows;
      html +=
        '<h3>方案对照 · ' +
        rows.length +
        ' 个方向</h3>' +
        table(
          [
            '名称',
            '筛查',
            '总分',
            '层数',
            '高度 m',
            '建筑 m²',
            '内部 m²',
            '净 m²',
            '面积差',
            '容积率',
            '覆盖 %',
            '造价',
            '隐含碳',
          ],
          rows.map((v) => [
            v.name,
            [v.group,v.needs_evidence?'缺证 '+(v.gaps.length||'待核'):'',v.needs_review?'需论证':''].filter(Boolean).join(' · '),
            v.score,
            v.metrics.floors,
            v.metrics.height,
            v.gross,
            v.gia,
            v.net,
            v.delta,
            v.metrics.far,
            v.metrics.coverage,
            ...[v.cost, v.carbon].map((q) => (q ? (q.total ?? '待补证') + ' ' + q.unit : '未绑定')),
          ]),
        );
      html +=
        '<div class="ds-fields">' +
        pick(
          '方向 A',
          'before',
          rows.map((v) => [v.name, v.name]),
        ) +
        pick(
          '方向 B',
          'after',
          rows.map((v) => [v.name, v.name]),
        ) +
        '</div>' +
        btn('overlay', '查看平面与剖面', id) +
        '<div id="ds-map"></div>';
      if (r.kind === 'batch')
        html +=
          btn('quantity', '为方向 A 建立待补量清单', id) +
          '<p>只带入地上建筑面积。请在造价与隐含碳台账补充依据后，载入为新版绑定报告。</p>';
      if (r.kind === 'batch')
        html +=
          '<h3>偏好权重</h3><p>总面积与分业态绝对偏差各占面积项一半。面积偏差、造价、隐含碳和高度取小，采光和公共空间取大。先核对硬约束，再按入围方案的极差归一化。</p><div class="ds-fields" id="ds-weights">' +
          ['area', 'cost', 'carbon', 'public', 'height', 'daylight']
            .map(
              (k) =>
                '<label>' +
                metrics[k] +
                '<input name="' +
                k +
                '" type="number" min="0" value="' +
                (k === 'area' ? 1 : 0) +
                '"></label>',
            )
            .join('') +
          '</div>' +
          btn('compare', '生成比选', id, true);
      else
        html +=
          '<p>' +
          e(d.blocked.join('；') || d.ranking.join(' → ') || '暂无满足条件的方向') +
          '</p><label>取舍理由<textarea id="ds-why"></textarea></label>' +
          btn('keep', '保存勾选方向', id, true);
      html += rows
        .map(
          (v) =>
            '<details><summary>' +
            e(v.name) +
            ' · ' +
            e(v.group) +
            '</summary><p>' +
            e([...v.gaps, ...v.warnings, v.carbon_hint].join(' · ')) +
            '</p>' +
            table(
              ['指标', '方向', '阈值', '实际', '结论', '依据', '原句'],
              v.checks.map((c) => [
                metrics[c.metric],
                metrics[c.op],
                c.limit + c.unit,
                c.actual,
                c.status,
                c.source,
                c.excerpt,
              ]),
            ) +
            table(['业态', '差额 m²'], Object.entries(v.use_delta)) +
            table(
              ['报告', '总量', '基准差', '缺项', '专业提示'],
              [v.cost, v.carbon]
                .filter(Boolean)
                .map((q) => [
                  '#' + q.id,
                  (q.total ?? '待补证') + ' ' + q.unit,
                  q.delta,
                  q.missing.join('、'),
                  q.risks.join('、'),
                ]),
            ) +
            raw(v) +
            '</details>',
        )
        .join('');
    }
    if (r.kind === 'batch')
      html +=
        '<details><summary>本地评测</summary><p>填写独立核对的预期分组，限入围、冲突、待论证、待补证。按名称逐案比对。</p><label>预期分组<textarea id="ds-gold" placeholder="{&quot;甲&quot;:&quot;入围&quot;,&quot;乙&quot;:&quot;冲突&quot;}"></textarea></label><label>人工修订次数<input id="ds-edits" type="number" min="0" value="0"></label><label>人工用时（分钟，可选）<input id="ds-minutes" type="number" min="0"></label>' +
        d.rows.map(r=>'<button data-sample="design" data-source="'+Number(id)+'" data-subject="'+e(r.name)+'">加入评测 · '+e(r.name)+'</button>').join('')+
        btn('benchmark', '评测本批次', id) +
        '</details>';
    if (r.kind === 'benchmark')
      html +=
        '<p>核对 ' +
        d.count +
        ' 个方向 · 原判冲突 ' +
        d.conflicts +
        ' · 原判待补证 ' +
        d.unknown +
        ' · 有效条款 ' +
        d.checks +
        '</p>' +
        table(
          ['硬约束漏判率', '缺证误入围率', '依据标注率', '修订次数', '人工分钟'],
          [[d.miss_rate, d.unsafe_rate, d.source_rate, d.edited, d.minutes]],
        ) +
        table(
          ['方案', '预期', '实际'],
          d.differences.map((v) => [v.name, v.expected, v.actual]),
        );
    if (r.kind === 'selection') {
      const choices = d.names.map((n) => [n, n]);
      html +=
        '<p>' +
        e(d.reason) +
        '</p>' +
        pick('原方向', 'before', choices) +
        pick('拟变更', 'after', choices) +
        btn('draft', '创建变更草稿', id, true);
    }
    if (r.kind === 'direction')
      html += '<p>' + e(d.summary) + '</p><p>' + e(d.sources.join(' · ')) + '</p>';
    if (d.rows) {
      const keys = ['area', 'height', 'public', 'daylight', 'cost', 'carbon'];
      if (d.weights)
        html +=
          '<h3>得分分解</h3>' +
          table(
            ['方案', ...keys.map((k) => metrics[k])],
            d.rows.map((v) => [v.name, ...keys.map((k) => v.points?.[k])]),
          );
      html +=
        '<h3>造价与碳差额</h3>' +
        table(
          ['方案', '专业', '总量', '基准差额', '缺项'],
          d.rows.flatMap((v) =>
            ['cost', 'carbon'].map((k) => {
              const q = v[k];
              return [
                v.name,
                metrics[k],
                q?.total == null ? '待补证' : q.total + ' ' + q.unit,
                q?.delta,
                q ? q.missing.join('、') : '缺专项测算',
              ];
            }),
          ),
        );
    }
    body.innerHTML = html + raw(d);

    if(d.rows){
      const filters=document.createElement('label');
      filters.innerHTML='<select aria-label="按风险筛选"><option value="">全部方案</option><option value="needs_evidence">缺证</option><option value="needs_review">需论证</option></select>';
      const grid=body.querySelector('h3:nth-of-type(2) + .ds-table');
      grid.before(filters);
      filters.onchange=()=>grid.querySelectorAll('tbody tr').forEach((tr,i)=>{
        const flag=filters.firstChild.value;
        tr.hidden=Boolean(flag&&!d.rows[i][flag]);
      });
      grid.id='ds-results';
    }
    if (r.kind === 'comparison')
      body.insertAdjacentHTML('beforeend',d.rows.map(row=>'<button data-sample="design" data-source="'+Number(id)+'" data-subject="'+e(row.name)+'">加入评测 · '+e(row.name)+'</button>').join(''));
    if (r.kind === 'comparison')
      body
        .querySelector('#ds-results')
        .querySelectorAll('tbody tr')
        .forEach((tr, i) => {
          const input = document.createElement('input');
          input.type = 'checkbox';
          input.name = 'keep';
          input.value = d.rows[i].name;
          input.setAttribute('aria-label', '保留 ' + input.value);
          tr.cells[0].prepend(input);
        });
    const after = find('[name=after]');
    if (after?.options.length > 1) after.selectedIndex = 1;
  }
  const load = (id) => api('/design/records/' + Number(id));
  async function navigate(action, key, target) {
    notice.textContent = '';
    const ticket = ++seq;

    if (action === 'close') {
      modal.close();
      return;
    }
    if (!modal.open) modal.showModal();
    if (!schema.Brief) schema = await api('/design/fields');
    if (tabs[action] || action === 'record') {
      records = await api('/design/history');
      if (ticket !== seq) return;
      tab = tabs[action] ? action : 'history';
      find('nav').innerHTML = Object.entries(tabs)
        .map(([k, title]) => btn(k, title, '', k === tab))
        .join('');
      body.scrollTop = 0;
      if (action === 'home') home();
      if (action === 'site') site();
      if (action === 'study')
        body.innerHTML =
          '<h3>选择计算依据</h3>' +
          pick('任务书', 'brief_id', list('brief')) +
          pick('条款集', 'rules_id', list('constraints')) +
          pick('场地', 'site_id', list('site')) +
          btn('run', '生成风险清单', '', true);
      if (action === 'options') {
        options();
        if (key) find('[name=run_id]').value = key;
      }
      if (action === 'history')
        body.innerHTML =
          records
            .filter((r) => !['estimate', 'cost', 'carbon'].includes(r.kind))
            .map((r) =>
              btn(
                'record',
                '#' + r.id + ' · ' + kinds[r.kind] + ' · ' + r.name + ' · ' + r.created,
                r.id,
              ),
            )
            .join('') || '<p>暂无记录</p>';
      if (action === 'record') {
        const record = await load(key);
        if (ticket === seq) results(record);
      }
      return;
    }
    if (action === 'revise') {
      const { kind, data } = await load(key);
      if (kind === 'brief') home(data);
      if (kind === 'constraints') home({}, data);
      if (kind === 'site') site(data);
      // 从旧版回填后，用户显式选择新版记录，避免自动切换依据。
      if (kind === 'batch' && data.request.grid && Object.keys(data.request.grid).length) {
        options({ options: data.rows.map((r) => r.input) });
        find('[name=run_id]').value = data.request.run_id;
        notice.textContent = '已展开各组合，可逐个关联专项报告';
        return;
      }
      if (kind === 'batch') {
        options(data.request);
        find('[name=run_id]').value = data.request.run_id;
      }
    }
    if (action === 'add') append(key);
    if (action === 'remove') target.closest('details').remove();
    if (action === 'copy') {
      const item = target.closest('details');
      append(item.dataset.row, values(item));
    }
    let id;
    if (action === 'brief') id = await post('/feasibility/briefs', values(find('[data-model=Brief]')));
    if (action === 'rules')
      id = await post('/feasibility/constraint-sets', {
        name: find('#ds-rule').value,
        rules: rows('Rule'),
      });
    if (['extract', 'model'].includes(action)) {
      const lines = await post('/feasibility/constraints/extract', {
        version: +find('#ds-doc').value,
        page: +find('#ds-page').value || null,
        model: action === 'model',
      });
      find('#ds-candidates').innerHTML =
        lines.map((v,i)=>'<div><button data-sample="planning" data-source="'+Number(v.chunk)+'" data-subject="'+e(v.excerpt)+'">加入评测</button>'+ (v.pending ? '<p>待核 · '+e(v.value)+' · '+e(v.excerpt)+'</p>' : btn('candidate', v.excerpt + ' · ' + v.limit + v.unit, i))+'</div>').join('') ||
        '未找到候选条款';
      find('#ds-candidates').lines = lines;
    }
    if (action === 'candidate') {
      const { page, ...rule } = find('#ds-candidates').lines[key];
      const first = find('[data-row=Rule]');
      if (first && !values(first).source && !values(first).limit) first.remove();
      append('Rule', rule);
    }
    if (action === 'saveSite')
      id = await post('/feasibility/sites/import', {
        ...values(find('#ds-site')),
        geojson: JSON.parse(find('#ds-geo').value || '{}'),
        surveys: rows('Survey'),
        market: rows('Market'),
      });
    if (id) {
      records = await api('/design/history');
      notice.textContent = '已保存版本 #' + id;
      return;
    }
    if (action === 'run') {
      const versions = values(body);
      if (!versions.brief_id || !versions.rules_id || !versions.site_id)
        throw new Error('请先保存任务书、条款集和场地');
      results(await post('/feasibility/runs', versions));
    }
    if (action === 'preview' || action === 'batch') {
      const grid = Object.fromEntries(
        Object.entries(values(find('#ds-grid'))).map(([k, v]) => [k, v.split(/[,，]/).map(Number)]),
      );
      const batch = { run_id: +find('[name=run_id]').value, options: rows('Option'), grid };
      if (action === 'preview') {
        const data = await post('/design/options/preview', batch);
        find('#ds-preview').innerHTML = '共 ' + data.count + ' 个组合' + raw(data.examples);
      } else results(await post('/design/batches', batch));
    }
    if (action === 'benchmark')
      results(
        await post('/design/batches/' + key + '/benchmark', {
          expected: JSON.parse(find('#ds-gold').value),
          edited: +find('#ds-edits').value,
          minutes: +find('#ds-minutes').value || null,
        }),
      );
    if (action === 'quantity') {
      const response = await post(
        '/design/batches/' + key + '/estimate?name=' + encodeURIComponent(find('[name=before]').value),
        {},
      );
      notice.textContent = '清单 #' + response.id + ' · 请前往造价台账完善';
      records = await api('/design/history');
    }
    if (action === 'overlay') {
      const record = await load(key),
        run = await load(record.history.feasibility);
      const names = [find('[name=before]').value, find('[name=after]').value];
      const pair = names.map((n) => record.data.rows.find((r) => r.name === n));
      find('#ds-map').innerHTML =
        '<p>绿 · ' +
        e(names[0]) +
        '　橙 · ' +
        e(names[1]) +
        '</p>' +
        diagram(run.data.site.geojson.features || [], pair) +
        section(pair) +
        table(
          ['指标', '原值', '新值', '变化'],
          Object.keys(pair[0].metrics).map((k) => {
            const [a, b] = pair.map((r) => r.metrics[k]);
            return [metrics[k], a, b, a == null || b == null ? null : b - a];
          }),
        );
    }
    if (action === 'compare')
      results(
        await post('/design/comparisons', { batch_id: +key, weights: values(find('#ds-weights')) }),
      );
    if (action === 'keep')
      results(
        await post('/design/selections', {
          comparison_id: +key,
          names: [...body.querySelectorAll('[name=keep]:checked')].map((el) => el.value),
          reason: find('#ds-why').value,
        }),
      );
    if (action === 'draft') {
      const { id } = await post('/design/selections/' + key + '/change-draft', values(body));
      modal.close();
      await window.openDesignChange(id);
    }
  }
  document.addEventListener('click', (event) => {
    const b = event.target.closest('[data-design]');
    if (!b) return;
    b.disabled = true;
    navigate(b.dataset.design, b.dataset.key, b)
      .catch((err) => (notice.textContent = err.message))
      .finally(() => (b.disabled = false));
  });
  modal.addEventListener('change', async (ev) => {
    const input = ev.target,
      f = input.files?.[0];
    if (!f) return;
    try {
      if (input.dataset.upload === 'geo') {
        find('#ds-geo').value = JSON.stringify(JSON.parse(await f.text()));
        return;
      }
      const data = new FormData();
      data.append('file', f);
      const sheets = await post('/design/import', data);
      let imported = 0;
      for (const [name, model] of Object.entries({ 调查: 'Survey', 市场: 'Market', 方案: 'Option' })) {
        if (sheets[name]?.length && find('[data-list="' + model + '"]')) {
          const container = find('[data-list="' + model + '"]');
          container.innerHTML = sheets[name].map((v) => row(model, v)).join('');
          imported += sheets[name].length;
        }
      }
      notice.textContent = imported
        ? '已导入 ' + imported + ' 条，请核对后保存'
        : '未找到当前表单适用的数据';
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      input.value = '';
    }
  });
})();
