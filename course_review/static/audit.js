import {byId, add, button, issueLabels, roleName, ruleValue, targetName} from './ui.js';

const statuses = {
  pending: '待审批', applied: '已应用', rejected: '已拒绝', blocked: '受限', unchanged: '无改动', proposed: '建议', failed: '未通过', superseded:'已被后续调整替代'
};
const risks = {low: '低风险', medium: '中风险', high: '高风险'};
const labels = {approve: '批准', reject: '拒绝', auto: '依模式处理'};
const perPage = 12;

function valueText(field, value) {
  if (value == null) return '—';
  if (value === '') return '空';
  if (field === 'role' && typeof value === 'number') return roleName(value);
  if (Array.isArray(value)) return value.map(item => valueText(field, item)).join('、') || '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return ruleValue(field, value);
}

function operationCard(group, op, decisions, decide, lookup, templateRules) {
  const card = add(group, 'div', '');
  card.className = 'operation';
  card.dataset.op = op.id;
  const head = add(card, 'div', '');
  head.className = 'opHead';
  add(head, 'b', issueLabels[op.field] || op.field);
  add(head, 'span', risks[op.risk] || op.risk).className = op.risk;
  add(head, 'span', statuses[op.status] || op.status).className = op.status;
  const values = add(card, 'div', '');
  values.className = 'values';
  const styles = op.field === 'role' ? [op.before_style, op.after_style, op.actual_style] : [];
  for (const [index, title] of ['修改前', '建议值', '实际值'].entries()) {
    const value = [op.before, op.after, op.actual][index];
    const cell = add(values, 'div', '');
    add(cell, 'small', title);
    add(cell, 'span', valueText(op.field, value));
    if (styles[index]) add(cell, 'small', styles[index]);
  }
  if (op.source === '人工指定' && templateRules?.[op.field] != null && templateRules[op.field] !== op.after) {
    add(card, 'p', '人工指定值与模板不同，模板值为 ' + valueText(op.field, templateRules[op.field])).className = 'notice';
  }
  const evidence = [op.source, op.evidence].filter(Boolean);
  if (op.depends_on?.length && op.status === 'blocked') evidence.unshift('请先批准依赖项，再应用此修改');
  if (op.verified) evidence.push('读回已核验');
  if (op.depends_on?.length) {
    const deps = op.depends_on.map(id => {
      const other = lookup.get(id);
      if (!other) return id;
      return other.target + ' ' + (issueLabels[other.field] || other.field) + '（' + statuses[other.status] + '）';
    });
    evidence.push('依赖 ' + deps.join('、'));
  }
  if (evidence.length) add(card, 'small', evidence.join(' · '));
  const actions = add(card, 'div', '');
  actions.className = 'opActions';
  const choice = decisions.get(op.id);
  const saved = op.decision && op.decision !== 'auto' ? op.decision : undefined;
  if (saved !== choice) add(actions, 'b', '待提交 · ' + labels[choice || 'auto']);
  else if (saved) add(actions, 'small', '人工' + labels[saved]);
  if (!decide || op.status === 'unchanged') return;
  if (op.status !== 'blocked' || op.depends_on?.length) {
    button(actions, '批准', 'approve', () => decide([op], 'approve')).disabled = choice === 'approve';
  }
  const reject = op.status === 'applied' ? '撤销此项' : '拒绝';
  button(actions, reject, 'reject', () => decide([op], 'reject')).disabled = choice === 'reject';
  if (choice) button(actions, '按模式处理', 'auto', () => decide([op], 'auto'));
}

function filterOptions(id, items, title, labels) {
  const select = byId(id);
  select.replaceChildren(new Option(title, ''));
  for (const key of items) select.add(new Option(labels[key] || key, key));
}

export function showOperations(audit, decisions, changed, editRow, locate) {
  const ops = audit.operations || [];
  byId('auditPanel').hidden = !ops.length;
  byId('operations').replaceChildren();
  if (!ops.length) return;
  const lookup = new Map(ops.map(op => [op.id, op]));
  const templates = new Map();
  for (const row of audit.rows || []) {
    const target = row.role > 0 || row.kind === 'body' ? row.role : row.kind;
    templates.set(row.id, audit.template_rules?.[target]);
  }
  const groups = new Map();
  for (const op of ops) {
    if (!groups.has(op.target)) groups.set(op.target, []);
    groups.get(op.target).push(op);
  }
  const risk = byId('risk');
  const state = byId('state');
  const field = byId('field');
  const search = byId('search');
  const editable = Boolean(changed);
  risk.value = search.value = '';
  filterOptions('state', new Set(ops.map(op => op.status)), '全部状态', statuses);
  filterOptions('field', new Set(ops.map(op => op.field)), '全部属性', issueLabels);
  const pending = ops.filter(op => op.status === 'pending').length;
  const applied = ops.filter(op => op.status === 'applied').length;
  byId('operationStats').textContent = '共 ' + ops.length + ' 项 · 已应用 ' + applied + ' · 待审批 ' + pending;
  let page = 0;
  let filtered = [];
  function decide(items, choice) {
    for (const op of items) {
      if (choice === 'auto') decisions.delete(op.id);
      else decisions.set(op.id, choice);
    }
    changed();
    draw();
  }
  function draw() {
    const list = byId('operations');
    list.replaceChildren();
    const start = page * perPage;
    const visible = new Map();
    for (const op of filtered.slice(start, start + perPage)) {
      if (!visible.has(op.target)) visible.set(op.target, []);
      visible.get(op.target).push(op);
    }
    if (!visible.size) add(list, 'p', '当前筛选条件下没有修改项。');
    for (const [target, items] of visible) {
      const group = add(list, 'article', '');
      group.dataset.target = target;
      const header = add(group, 'div', '');
      header.className = 'groupHead';
      const object = target.startsWith('@');
      const link = button(header, object ? targetName(target.slice(1)) : '定位段落 ' + target, 'locate', () => locate(target));
      link.title = '在文档中查看';
      if (editable) {
        if (!object) button(header, '调整段落', 'edit', () => editRow(target));
        const all = groups.get(target).filter(op => op.status !== 'unchanged');
        if (all.length) {
          const text = object ? '撤销整组' : '撤销整段';
          button(header, text + '（' + all.length + '）', 'undo', () => decide(all, 'reject'));
        }
      }
      if (items[0].text) add(group, 'p', items[0].text).className = 'excerpt';
      for (const op of items) operationCard(group, op, decisions, editable ? decide : null, lookup, templates.get(target));
    }
    const pages = Math.ceil(filtered.length / perPage);
    byId('pages').hidden = pages <= 1;
    byId('page').textContent = (page + 1) + ' / ' + pages;
    byId('prev').disabled = page === 0;
    byId('next').disabled = page + 1 >= pages;
    byId('matches').textContent = '筛选出 ' + filtered.length + ' 项';
    const actionable = filtered.filter(op => op.status !== 'unchanged');
    const approved = actionable.filter(op => op.status !== 'blocked' || op.depends_on?.length);
    for (const [id, action, items] of [['approveGroup', 'approve', approved], ['rejectGroup', 'reject', actionable]]) {
      const control = byId(id);
      control.hidden = !editable;
      control.textContent = labels[action] + '筛选项（' + items.length + '）';
      control.disabled = !items.length;
      control.onclick = () => decide(items, action);
    }
  }
  function filter() {
    const query = search.value.trim().toLowerCase();
    filtered = ops.filter(op => (!risk.value || op.risk === risk.value) && (!state.value || op.status === state.value)
      && (!field.value || op.field === field.value) && [op.text, op.target, op.id].join(' ').toLowerCase().includes(query));
    page = 0;
    draw();
  }
  for (const control of [risk, state, field, search]) control.oninput = filter;
  function move(offset) {
    page += offset;
    draw();
    byId('auditPanel').scrollIntoView();
  }
  byId('prev').onclick = () => move(-1);
  byId('next').onclick = () => move(1);
  filter();
}

const attributes = {
  font: {type: 'text', maxLength: 64, placeholder: '如宋体'},
  size: {min: 5, max: 96, step: 0.5},
  bold: {options: {true: '加粗', false: '常规'}},
  align: {options: {left: '左对齐', center: '居中', right: '右对齐', both: '两端对齐'}},
  line: {min: 0.5, max: 5, step: 'any'},
  indent: {min: 0, max: 240, step: 'any'}, before: {min: 0, max: 240, step: 'any'}, after: {min: 0, max: 240, step: 'any'}
};

export function editAttributes(container, row, edits, changed, hasTemplate) {
  const panel = add(container, 'details', '');
  const summary = add(panel, 'summary', '');
  panel.className = 'attributes';
  function title() {
    const count = Object.keys(edits.get(row.id) || {}).length;
    summary.textContent = '手动调整格式' + (count ? ' · ' + count + ' 项' : '');
  }
  title();
  panel.ontoggle = () => {
    if (!panel.open || panel.childElementCount > 1) return;
    add(panel, 'small', hasTemplate ? '填写的属性优先于模板与格式要求。留空沿用规则。' : '填写的属性优先于格式要求。留空沿用规则。');
    const grid = add(panel, 'div', '');
    for (const [key, config] of Object.entries(attributes)) {
      if (key === 'indent' && ['list', 'reference'].includes(row.kind)) continue;
      const unit = config.min == null ? '' : key === 'line' ? '（倍）' : '（磅）';
      const label = add(grid, 'label', issueLabels[key] + unit);
      const input = add(label, config.options ? 'select' : 'input', '');
      input.name = key;
      if (config.options) {
        input.add(new Option('沿用规则', ''));
        for (const [value, name] of Object.entries(config.options)) input.add(new Option(name, value));
      } else {
        Object.assign(input, {type: 'number', placeholder: '沿用规则', ...config});
      }
      input.value = edits.get(row.id)?.[key] ?? '';
      input.oninput = () => {
        const values = {...edits.get(row.id)};
        const value = input.value.trim();
        if (!value) delete values[key];
        else if (key === 'bold') values[key] = value === 'true';
        else values[key] = input.type === 'number' ? Number(value) : value;
        if (Object.keys(values).length) edits.set(row.id, values);
        else edits.delete(row.id);
        title();
        changed();
      };
    }
  };
  return panel;
}
