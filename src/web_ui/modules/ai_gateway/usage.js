/* Local usage dashboard. All remote labels are rendered as text nodes. */
(() => {
  'use strict';
  const el = id => document.getElementById(id);
  const numeric = value => typeof value === 'number' && Number.isFinite(value) ? value : 0;
  const number = value => numeric(value).toLocaleString('zh-CN');
  const compact = value => {
    const n = numeric(value);
    for (const [limit, suffix] of [[1e9, 'B'], [1e6, 'M'], [1e3, 'K']]) {
      if (n >= limit) return (n / limit).toFixed(n >= limit * 100 ? 0 : 1).replace(/\.0$/, '') + suffix;
    }
    return number(n);
  };
  const cost = value => typeof value === 'number' && Number.isFinite(value) ? '$' + value.toFixed(6) : '—';
  const duration = value => (numeric(value) / 1000).toFixed(2) + 's';
  const text = (tag, value, className) => {
    const node = document.createElement(tag);
    node.textContent = String(value ?? '');
    if (className) node.className = className;
    return node;
  };
  const statusName = value => ({success: '成功', failed: '失败', cancelled: '已取消'}[value] || '未知');
  const sourceName = value => ({upstream: '上游用量', estimated: '本地粗估', unknown: '未返回用量'}[value] || '未知');
  let generation = 0, timer = null, prices = [], data = null, saving = false, priceDirty = false, priceVersion = 0;

  async function api(path, method = 'GET', body) {
    const response = await fetch('/ai-gateway/api/' + path, {
      method, cache: 'no-store', headers: {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body)
    });
    if (!response.ok) throw new Error('用量服务暂时不可用');
    return response.json();
  }
  function providerName(id) {
    return typeof state !== 'undefined' ? state.providers.find(row => row.id === id)?.name || id : id;
  }
  function metric(label, value, note, accent = false) {
    const box = text('div', '', 'usage-metric' + (accent ? ' usage-metric-accent' : ''));
    box.append(text('div', label, 'usage-metric-label'), text('div', value, 'usage-metric-value'), text('div', note, 'usage-metric-note'));
    return box;
  }
  function emptyTable(id, columns, message) {
    const row = document.createElement('tr'), cell = text('td', message, 'hint');
    cell.colSpan = columns;
    row.append(cell);
    el(id).replaceChildren(row);
  }
  function coverage(m) {
    return '上游 ' + number(m.measured_requests) + ' · 粗估 ' + number(m.estimated_requests) + ' · 未知 ' + number(m.unknown_requests);
  }
  function paintMetrics(value) {
    const today = value.today, lifetime = value.lifetime, period = value.period;
    el('usageMetrics').replaceChildren(
      metric('今日 Token', compact(today.total_tokens), '输入 ' + compact(today.input_tokens) + ' / 输出 ' + compact(today.output_tokens), true),
      metric('累计 Token', compact(lifetime.total_tokens), '输入 ' + compact(lifetime.input_tokens) + ' / 输出 ' + compact(lifetime.output_tokens)),
      metric('今日请求', number(today.requests), '累计 ' + number(lifetime.requests) + ' · 今日失败 ' + number(today.failed_requests)),
      metric('今日参考费用', cost(today.cost_usd), '已定价 ' + number(today.priced_requests) + ' / ' + number(today.requests) + ' 次；累计 ' + cost(lifetime.cost_usd), true),
      metric('今日缓存读取', compact(today.cache_read_tokens), '创建 ' + compact(today.cache_creation_tokens) + ' · 命中率 ' + (numeric(today.cache_hit_rate) * 100).toFixed(1) + '%'),
      metric('近一分钟', number(value.rpm) + ' RPM', number(value.tpm) + ' TPM · 近 60 秒开始且已结束的请求'),
      metric('平均耗时 · 所选范围', duration(period.avg_duration_ms), '成功 ' + number(period.successful_requests) + ' / 取消 ' + number(period.cancelled_requests)),
      metric('所选范围 Token', compact(period.total_tokens), coverage(period))
    );
    el('usageCoverage').textContent = '所选范围：' + coverage(period) + '。推理 ' + compact(period.reasoning_tokens) + ' Token（已包含在输出中）。参考费用已覆盖 ' + number(period.priced_requests) + ' 次，未定价 ' + number(period.unpriced_requests) + ' 次；有未定价记录时不显示费用合计。';
  }
  const series = [
    ['输入（未缓存）', '#4386f5', row => Math.max(0, numeric(row.input_tokens) - numeric(row.cache_read_tokens) - numeric(row.cache_creation_tokens))],
    ['输出', '#16b985', row => numeric(row.output_tokens)],
    ['缓存创建', '#e8a126', row => numeric(row.cache_creation_tokens)],
    ['缓存读取', '#10b2cf', row => numeric(row.cache_read_tokens)],
    ['缓存命中率', '#9870ef', row => numeric(row.cache_hit_rate)]
  ];
  function svgNode(tag, attributes, value) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, item] of Object.entries(attributes)) node.setAttribute(key, String(item));
    if (value !== undefined) node.textContent = value;
    return node;
  }
  function paintChart(rows) {
    el('usageLegend').replaceChildren(...series.map(([name, color]) => {
      const node = text('span', ''), dot = document.createElement('i');
      dot.style.background = color;
      node.append(dot, text('span', name));
      return node;
    }));
    if (!rows.length || !rows.some(row => numeric(row.requests))) {
      el('usageChart').replaceChildren(text('div', '暂无调用记录，使用统一网关后将在这里显示趋势。', 'usage-chart-empty'));
      return;
    }
    const width = 1000, height = 270, left = 65, right = 60, top = 20, bottom = 42;
    const chartW = width - left - right, chartH = height - top - bottom;
    const max = Math.max(1, ...rows.flatMap(row => series.slice(0, 4).map(([, , get]) => get(row))));
    const x = i => left + i / Math.max(1, rows.length - 1) * chartW;
    const y = (value, percent = false) => top + chartH * (1 - value / (percent ? 1 : max));
    const svg = svgNode('svg', {viewBox: '0 0 ' + width + ' ' + height, role: 'img', 'aria-label': '输入、输出、缓存 Token 及缓存命中率随时间变化趋势'});
    for (let i = 0; i <= 4; i++) {
      const level = top + chartH * i / 4;
      svg.append(svgNode('line', {x1: left, x2: width - right, y1: level, y2: level, stroke: 'var(--mp-border)'}));
      svg.append(svgNode('text', {x: left - 8, y: level + 4, 'text-anchor': 'end', fill: 'var(--mp-muted)', 'font-size': 11}, compact(max * (1 - i / 4))));
      svg.append(svgNode('text', {x: width - right + 8, y: level + 4, fill: '#9870ef', 'font-size': 11}, String(100 - i * 25) + '%'));
    }
    const stride = Math.max(1, Math.ceil(rows.length / 6));
    rows.forEach((row, i) => {
      if (i % stride && i !== rows.length - 1) return;
      const bucket = String(row.bucket || '');
      const label = bucket.length > 10 ? bucket.slice(5, 10) + ' ' + bucket.slice(11, 16) : bucket.slice(5, 10);
      svg.append(svgNode('text', {x: x(i), y: height - 12, 'text-anchor': 'middle', fill: 'var(--mp-muted)', 'font-size': 11}, label));
    });
    series.forEach(([name, color, get], index) => {
      svg.append(svgNode('polyline', {points: rows.map((row, i) => x(i) + ',' + y(get(row), index === 4)).join(' '), fill: 'none', stroke: color, 'stroke-width': 2.5, 'stroke-dasharray': index === 4 ? '6 4' : 'none'}));
      rows.forEach((row, i) => {
        const point = svgNode('circle', {cx: x(i), cy: y(get(row), index === 4), r: rows.length > 100 ? 1.5 : 3, fill: color});
        point.append(svgNode('title', {}, row.bucket + ' · ' + name + '：' + (index === 4 ? (get(row) * 100).toFixed(1) + '%' : number(get(row)))));
        svg.append(point);
      });
    });
    el('usageChart').replaceChildren(svg);
  }
  function paintTables(value) {
    const providers = value.by_provider.map(row => {
      const card = text('div', '', 'usage-provider');
      card.append(text('strong', providerName(row.provider)));
      for (const [name, amount] of [['请求', number(row.requests)], ['Token', compact(row.total_tokens)], ['缓存读取', compact(row.cache_read_tokens)], ['参考费用', cost(row.cost_usd)]]) {
        const line = text('p', '');
        line.append(text('span', name), text('b', amount));
        card.append(line);
      }
      return card;
    });
    el('usageProviders').replaceChildren(...(providers.length ? providers : [text('p', '所选时间范围暂无调用。', 'hint')]));
    if (!value.by_model.length) emptyTable('usageModels', 6, '暂无模型用量');
    else el('usageModels').replaceChildren(...value.by_model.map(row => {
      const tr = document.createElement('tr'), model = text('td', row.model);
      const token = text('td', compact(row.total_tokens)), track = text('div', '', 'usage-share'), bar = document.createElement('i');
      const share = value.period.total_tokens ? row.total_tokens / value.period.total_tokens : 0;
      bar.style.width = Math.min(100, Math.max(0, share * 100)).toFixed(2) + '%';
      track.append(bar); token.append(track); token.title = (share * 100).toFixed(1) + '%';
      tr.append(model, text('td', number(row.requests)), token, text('td', compact(row.cache_read_tokens)), text('td', duration(row.avg_duration_ms)), text('td', cost(row.cost_usd)));
      return tr;
    }));
    if (!value.recent.length) emptyTable('usageRecent', 9, '暂无调用记录');
    else el('usageRecent').replaceChildren(...value.recent.map(row => {
      const tr = document.createElement('tr'), model = text('td', row.model);
      model.append(document.createElement('br'), text('span', statusName(row.status), 'usage-badge' + (row.status === 'success' ? '' : ' usage-badge-warn')));
      const started = new Date(row.started_at);
      const time = Number.isFinite(started.valueOf()) ? started.toLocaleString('zh-CN', {timeZone: 'Asia/Shanghai', hour12: false}) : '—';
      tr.append(text('td', time), model, text('td', sourceName(row.usage_source)), text('td', row.usage_source === 'unknown' ? '—' : number(row.input_tokens)), text('td', row.usage_source === 'unknown' ? '—' : number(row.output_tokens)), text('td', row.usage_source === 'unknown' ? '—' : compact(row.cache_read_tokens) + ' / ' + compact(row.cache_creation_tokens)), text('td', row.usage_source === 'unknown' ? '—' : number(row.total_tokens)), text('td', duration(row.duration_ms)), text('td', cost(row.cost_usd)));
      return tr;
    }));
  }
  const rateFields = [['input', 'usagePriceInput'], ['output', 'usagePriceOutput'], ['cache_read', 'usagePriceCacheRead'], ['cache_creation', 'usagePriceCacheCreation']];
  function paintPrice() {
    if (priceDirty) return;
    const selected = prices.find(row => row.model === el('usagePriceModel').value);
    for (const [field, id] of rateFields) el(id).value = String(selected?.[field] ?? '');
  }
  function paintPriceOptions() {
    const modelIds = [...new Set([...prices.map(row => row.model), ...(data?.by_model || []).map(row => row.model)])].sort();
    el('usagePriceModels').replaceChildren(...modelIds.map(model => {
      const option = document.createElement('option'); option.value = model; return option;
    }));
    paintPrice();
  }
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(() => { if (document.hidden) schedule(); else refresh(); }, 30000);
  }
  async function refresh() {
    const gen = ++generation, version = priceVersion;
    clearTimeout(timer);
    el('usageStatus').textContent = '正在刷新用量统计…';
    el('usageMetrics').setAttribute('aria-busy', 'true');
    try {
      const days = Number(el('usageDays').value) || 7, grain = el('usageGranularity').value || 'day';
      const [summaryResult, pricingResult] = await Promise.allSettled([api('usage?days=' + days + '&granularity=' + grain), api('usage/pricing')]);
      if (gen !== generation) return;
      if (pricingResult.status === 'fulfilled' && version === priceVersion) prices = pricingResult.value.models;
      if (summaryResult.status !== 'fulfilled') throw summaryResult.reason;
      data = summaryResult.value;
      paintMetrics(data); paintChart(data.trend); paintTables(data); paintPriceOptions();
      el('usageStatus').textContent = (data.lifetime.requests ? '已更新 · 每 30 秒自动刷新 · 北京时间' : '暂无调用记录，首次通过统一网关调用后开始累计。') + (pricingResult.status === 'rejected' ? ' · 参考单价暂时无法读取。' : '');
    } catch (_) {
      if (gen === generation) el('usageStatus').textContent = '统计读取失败，请重试。' + (data ? ' 当前保留上次结果。' : '');
    } finally {
      if (gen === generation) { el('usageMetrics').setAttribute('aria-busy', 'false'); schedule(); }
    }
  }
  async function savePrice(event) {
    event.preventDefault();
    if (saving) return;
    const model = el('usagePriceModel').value.trim(), body = {model};
    if (!model.includes('/') || !model.split('/', 2).every(Boolean)) {
      el('usagePriceStatus').textContent = '请填写完整模型 ID（平台/模型）。'; return;
    }
    for (const [field, id] of rateFields) {
      const value = el(id).value.trim();
      body[field] = value === '' ? null : Number(value);
      if (body[field] !== null && (!Number.isFinite(body[field]) || body[field] < 0)) {
        el('usagePriceStatus').textContent = '参考单价必须是非负数字，或留空。'; return;
      }
    }
    saving = true; el('usagePriceSave').disabled = true;
    const draft = JSON.stringify(body);
    try {
      const result = await api('usage/pricing', 'PUT', body);
      prices = result.models; priceVersion++;
      const current = {model: el('usagePriceModel').value.trim()};
      for (const [field, id] of rateFields) current[field] = el(id).value.trim() === '' ? null : Number(el(id).value);
      if (JSON.stringify(current) === draft) priceDirty = false;
      paintPriceOptions();
      el('usagePriceStatus').textContent = '已保存 ' + model + ' 的参考单价，仅对后续请求生效。';
    } catch (_) {
      el('usagePriceStatus').textContent = '参考单价保存失败，请检查模型 ID 和单价后重试。';
    } finally { saving = false; el('usagePriceSave').disabled = false; }
  }
  el('usageRefresh').onclick = refresh;
  el('usageDays').onchange = refresh;
  el('usageGranularity').onchange = refresh;
  el('usagePriceModel').onchange = () => { priceDirty = false; paintPrice(); };
  for (const [, id] of rateFields) el(id).oninput = () => { priceDirty = true; };
  el('usagePriceForm').onsubmit = savePrice;
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  refresh();
})();
