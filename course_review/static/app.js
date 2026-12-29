const byId = id => document.getElementById(id);
const form = document.querySelector('form');
const controls = form.querySelector('fieldset');
const rules = byId('rules');
const model = byId('model');
const issueLabels = {
  font: '字体', size: '字号', bold: '加粗', align: '对齐方式',
  line: '行距', indent: '首行缩进', before: '段前间距', after: '段后间距',
  numbering: '编号', header_bold: '表头加粗', fit_page: '适应页面', max_width_cm: '最大宽度',
  position: '题注位置', number_align: '编号对齐'
};
let selected;
let repaired;
let lastRows = [];
let template;
let defaults;
let resumeId = '';
const choices = new Map();
const numbers = new Map();
const fixedNumbers = new Set();
const roleLabels = ['正文', '一级标题', '二级标题', '三级标题'];
const kindLabels = {
  body: '正文', heading: '标题', list: '列表', emphasis: '局部强调', skip: '保留原段',
  code: '代码', caption: '图题', table_caption: '表题', formula: '公式', title: '报告题目',
  student: '学生信息', teacher: '指导教师', keywords: '关键词', abstract: '摘要',
  reference: '参考文献', toc: '目录', table: '表格', image: '图片'
};

function roleName(role) {
  return role < 0 ? '保留原段' : roleLabels[role];
}

function updateSelection() {
  const count = choices.size + numbers.size;
  byId('selection').hidden = !count;
  byId('selectedCount').textContent = '已指定 ' + choices.size + ' 个段落角色、' + numbers.size + ' 个编号处理方式。';
  byId('run').textContent = count ? '按人工选择审查并修复' : '审查并修复';
}

byId('clearChoices').onclick = () => {
  choices.clear();
  numbers.clear();
  clearResult();
};

function clearResult() {
  repaired = null;
  for (const id of ['pending', 'issues', 'specialRows']) byId(id).replaceChildren();
  updateSelection();
  byId('changes').hidden = true;
  byId('recheck').hidden = true;
  for (const link of [byId('audit'), byId('download')]) {
    if (link.hasAttribute('href')) URL.revokeObjectURL(link.href);
    link.removeAttribute('href');
    link.hidden = true;
  }
  byId('error').hidden = true;
  byId('result').hidden = true;
  byId('empty').hidden = false;
  byId('status').textContent = '审查结果';
  byId('run').disabled = !selected || (!template && !rules.value.trim());
}

function showError(message) {
  clearResult();
  byId('error').textContent = message;
  byId('error').hidden = false;
}

function selectReport(file) {
  choices.clear();
  numbers.clear();
  fixedNumbers.clear();
  resumeId = '';
  lastRows = [];
  selected = file;
  if (!file || !file.name.toLowerCase().endsWith('.docx') || !file.size || file.size > 20 * 1024 ** 2) {
    selected = null;
    byId('name').textContent = '点击选择或拖入报告';
    showError('请提供一份非空的 .docx 报告，最大 20 MiB。');
    return;
  }
  byId('name').textContent = file.name;
  clearResult();
}

function resetAnalysis() {
  resumeId = '';
  numbers.clear();
  fixedNumbers.clear();
  clearResult();
  byId('onlyTemplate').hidden = !template || !rules.value.trim();
  byId('ruleHint').textContent = template
    ? '留空时仅用模板。填写的要求优先，冲突项将在审查结果中列出。'
    : '可上传模板替代默认要求。';
}

function selectTemplate(file) {
  template = file;
  byId('templateName').textContent = file ? file.name : '选择 .docx 模板（可选）';
  byId('removeTemplate').hidden = !file;
  if (file && rules.value === defaults) rules.value = '';
  if (!file && !rules.value.trim()) rules.value = defaults;
  resetAnalysis();
}

byId('template').onchange = event => {
  const file = event.target.files[0];
  event.target.value = '';
  if (!file) return;
  if (!file.name.toLowerCase().endsWith('.docx') || !file.size || file.size > 20 * 1024 ** 2) {
    selectTemplate(null);
    showError('请提供非空的 .docx 模板，最大 20 MiB。');
    return;
  }
  selectTemplate(file);
};
byId('removeTemplate').onclick = () => selectTemplate(null);
byId('onlyTemplate').onclick = () => {
  rules.value = '';
  resetAnalysis();
};

byId('file').onchange = event => {
  selectReport(event.target.files[0]);
  event.target.value = '';
};
const drop = byId('drop');
drop.ondragover = event => event.preventDefault();
drop.ondrop = event => {
  event.preventDefault();
  if (!controls.disabled) selectReport(event.dataTransfer.files.length === 1 ? event.dataTransfer.files[0] : null);
};
byId('demo').onclick = async () => {
  controls.disabled = true;
  byId('result').inert = true;
  try {
    const response = await fetch('/api/demo');
    if (!response.ok) throw Error();
    selectReport(new File([await response.blob()], '课程设计示例.docx'));
  } catch {
    showError('无法加载示例报告，请检查服务并重试。');
  } finally {
    controls.disabled = false;
    byId('result').inert = false;
  }
};

function add(parent, tag, text) {
  const item = document.createElement(tag);
  item.textContent = text;
  parent.append(item);
  return item;
}

function outlineCell(pair, side, level, text) {
  const cell = add(pair, 'td', '');
  cell.className = side + (level ? ' heading' : '');
  add(cell, 'b', level ? 'H' + level : '正文');
  add(cell, 'span', text);
  if (level > 1) cell.style.paddingLeft = 'calc(8px + ' + (level - 1) + 'em)';
}

function outline(rows, ready, removed = {}, added = {}) {
  const comparison = byId('comparison');
  comparison.replaceChildren();
  let before = 0;
  let after = 0;
  for (const row of rows) {
    const level = row.role < 0 ? row.level : row.role;
    if (!row.level && !level) continue;
    if (row.level) before++;
    if (level) after++;
    const prefix = removed[row.id];
    const original = prefix && row.text.startsWith(prefix) ? row.text.slice(prefix.length) : row.text;
    const text = (added[row.id] || '') + original;
    const pair = add(comparison, 'tr', '');
    if (row.level !== level || text !== row.text) pair.className = 'changed';
    outlineCell(pair, 'before', row.level, row.text);
    outlineCell(pair, 'after', level, text);
  }
  byId('beforeTitle').textContent = '原始大纲 · ' + before + ' 项';
  byId('afterTitle').textContent = (ready ? '修复后大纲' : '拟修复大纲') + ' · ' + after + ' 项';
  if (!before && !after) add(add(comparison, 'tr', ''), 'td', '未识别到标题').colSpan = 2;
}

function ruleValue(field, value) {
  if (value == null) return '未指定';
  if (field === 'align' || field === 'number_align') {
    return {left: '左对齐', right: '右对齐', center: '居中', both: '两端对齐'}[value] || value;
  }
  if (field === 'numbering') {
    return {decimal: '多级数字', arabic: '阿拉伯数字', chinese: '中文序号', chapter: '章节号', none: '无编号'}[value] || value;
  }
  if (field === 'position') return {above: '上方', below: '下方'}[value] || value;
  if (field === 'max_width_cm') return value + ' 厘米';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value !== 'number') return value;
  return value + (field === 'line' ? ' 倍' : ' 磅');
}

function targetName(key) {
  return roleLabels[key] || kindLabels[key] || key;
}

function describeList(id, label, items = []) {
  const container = byId(id);
  container.replaceChildren();
  container.hidden = !items.length;
  if (!items.length) return;
  add(container, 'b', label);
  for (const text of items) add(container, 'p', text);
}

function includeNumbering(styles, numbering = {}) {
  const values = {...styles};
  for (const [key, value] of Object.entries(numbering)) {
    values[key] = {...values[key], numbering: value};
  }
  return values;
}

function showRules(audit) {
  const {sources = {}, conflicts = [], proposed_rules: proposals} = audit;
  const rules = includeNumbering(audit.rules, audit.numbering);
  const extracted = includeNumbering(audit.template_rules, audit.template_numbering);
  const proposed = proposals?.user || proposals;
  const targetLabel = target => audit.custom?.[target] || targetName(target);
  const discrepancies = conflicts.map(({target, field, template, user}) =>
    targetLabel(target) + ' · ' + (issueLabels[field] || field) + '　模板 ' + ruleValue(field, template)
      + ' → 采用 ' + ruleValue(field, user));
  describeList('conflicts', '模板冲突 · 已优先采用填写的要求', discrepancies);
  const warnings = (audit.warnings || []).filter(message => !conflicts.some(({target, field}) =>
    message.startsWith(target + '.' + field + ' 用户指令')));
  const formatted = warnings.map(message => {
    const match = message.match(/^(\w+)\.(\w+) (.+)$/);
    if (!match) return message;
    const [, target, field, explanation] = match;
    const text = explanation.replace(/\b(left|center|right|both|above|below|decimal|arabic|chinese|chapter|none)\b/g,
      word => ruleValue(field, word));
    return targetLabel(target) + ' · ' + (issueLabels[field] || field) + '　' + text;
  });
  describeList('warnings', '审查提示', formatted);
  const table = byId('parsed');
  const compare = proposed && Object.keys(proposed).length > 0;
  const hasTemplate = Object.keys(extracted).length > 0;
  const available = Object.keys(rules).length > 0;
  byId('spec').hidden = !available && !compare && !hasTemplate;
  table.replaceChildren();
  const header = add(table, 'tr', '');
  add(header, 'th', '格式项');
  if (hasTemplate) add(header, 'th', '模板');
  if (compare) add(header, 'th', proposals.user ? '用户要求解析建议' : '模型建议');
  if (available) add(header, 'th', '采用值');
  let differences = 0;
  const targets = new Set([...Object.keys(rules), ...Object.keys(extracted), ...Object.keys(proposed || {})]);
  for (const index of targets) {
    const fields = {...rules[index], ...extracted[index], ...proposed?.[index]};
    for (const field of Object.keys(fields)) {
      const suggestion = proposed?.[index]?.[field];
      const value = rules[index]?.[field];
      const example = extracted[index]?.[field];
      const row = add(table, 'tr', '');
      add(row, 'td', targetLabel(index) + ' · ' + (issueLabels[field] || field));
      if (hasTemplate) add(row, 'td', ruleValue(field, example));
      if (compare) add(row, 'td', ruleValue(field, suggestion));
      if (available) {
        const adopted = add(row, 'td', ruleValue(field, value));
        const source = sources[index]?.[field];
        if (source) add(adopted, 'small', {user: '用户', template: '模板', default: '默认'}[source] || source);
      }
      if (compare && available && suggestion !== value && (!hasTemplate || suggestion != null)) {
        row.className = 'difference';
        differences++;
      }
    }
  }
  let title = available ? '采用的格式规范' : '模型建议';
  if (differences) title = '模型建议与采用值有 ' + differences + ' 处差异';
  byId('specTitle').textContent = title;
  byId('spec').open = differences > 0;
}

function offer(id, blob, suffix) {
  const link = byId(id);
  link.href = URL.createObjectURL(blob);
  link.download = selected.name.slice(0, -5) + suffix;
  link.hidden = false;
}

function sameSelections(before, current) {
  return before.size === current.size && [...before].every(([key, value]) => current.get(key) === value);
}

function numberingControl(item, row, added, request, changed) {
  const label = add(item, 'label', '标题编号');
  const mode = add(label, 'select', '');
  mode.add(new Option(added ? '自动补充 ' + added : '暂不确认', 'auto'));
  if (request?.reason.startsWith('已有编号')) fixedNumbers.add(row.id);
  if (row.prefix_safe !== false && !fixedNumbers.has(row.id)) {
    mode.add(new Option('填写编号', 'edit'));
  }
  mode.add(new Option('保留原样', 'keep'));
  const field = add(item, 'input', '');
  field.className = 'number';
  field.placeholder = '例如 1.1.2';
  field.setAttribute('aria-label', row.id + ' 的标题编号');
  field.pattern = '[1-9][0-9]{0,2}([.][1-9][0-9]{0,2}){0,2}';
  field.title = '请填写一至三级编号，每级 1 至 999，例如 1.1.2';
  field.value = numbers.get(row.id) || '';
  if (numbers.has(row.id)) mode.value = field.value ? 'edit' : 'keep';
  field.hidden = mode.value !== 'edit';
  field.required = !field.hidden;
  function updateNumber() {
    field.hidden = mode.value !== 'edit';
    field.required = !field.hidden;
    field.disabled = field.hidden;
    if (mode.value === 'auto' || !field.validity.valid) numbers.delete(row.id);
    else numbers.set(row.id, field.hidden ? '' : field.value);
    changed();
  }
  field.oninput = updateNumber;
  mode.onchange = () => {
    updateNumber();
    if (!field.hidden) field.focus();
  };
  return () => {
    const disabled = choices.has(row.id) && choices.get(row.id) <= 0;
    mode.disabled = disabled;
    if (disabled) {
      mode.value = 'auto';
      field.hidden = field.disabled = true;
      numbers.delete(row.id);
    }
  };
}

function showParagraphs(rows, audit, previous) {
  const originalStatus = byId('status').textContent;
  const pending = byId('pending');
  const others = byId('issues');
  const specials = byId('specialRows');
  for (const list of [pending, others, specials]) list.replaceChildren();
  const failed = new Set(audit.evidence?.failed_ids);
  const applied = new Map(choices);
  const appliedNumbers = new Map(numbers);
  function changed() {
    updateSelection();
    const dirty = !sameSelections(applied, choices) || !sameSelections(appliedNumbers, numbers)
      || Boolean(document.querySelector('#result .number:invalid'));
    byId('changes').hidden = !dirty;
    byId('download').hidden = byId('recheck').hidden = dirty || !repaired;
    byId('audit').hidden = dirty;
    byId('status').textContent = dirty ? '人工选择待应用' : originalStatus;
  }
  const questions = new Map();
  for (const question of audit.pending || []) {
    if (!questions.has(question.id)) questions.set(question.id, []);
    questions.get(question.id).push(question);
  }
  for (const [index, row] of rows.entries()) {
    const requests = questions.get(row.id) || [];
    const legacyFlag = !audit.pending && (row.manual_review || (row.role < 0 && row.issues.length));
    const flagged = requests.length || legacyFlag || failed.has(row.id)
      || (previous && (choices.has(row.id) || numbers.has(row.id)));
    const special = row.semantic === '特殊结构';
    const group = special ? specials : others;
    const item = add(flagged ? pending : group, 'article', row.text);
    const labels = row.issues.map(issue => issueLabels[issue] || issue);
    if (failed.has(row.id)) labels.unshift('格式读回未通过');
    const position = '第 ' + (index + 1) + ' 段';
    const kind = kindLabels[row.kind];
    const role = row.role < 0 ? null : roleName(row.role);
    const facts = new Set([position, row.id, row.semantic, kind, role, row.reason, ...labels]);
    add(item, 'small', [...facts].filter(Boolean).join(' · '));
    for (const request of requests) {
      if (!labels.includes(request.reason)) add(item, 'p', request.reason);
    }
    let syncNumber;
    if (!['toc', 'code', 'formula'].includes(row.kind) && row.reason !== '目录或代码保护') {
      const label = add(item, 'label', '段落处理');
      const select = add(label, 'select', '');
      select.setAttribute('aria-label', position + '复核角色');
      select.add(new Option('自动判定', ''));
      for (const role of [0, 1, 2, 3, -1]) select.add(new Option(roleName(role), role));
      select.value = choices.get(row.id) ?? '';
      select.onchange = () => {
        if (select.value === '') choices.delete(row.id);
        else choices.set(row.id, Number(select.value));
        syncNumber?.();
        changed();
      };
    }
    const added = audit.number_additions?.[row.id];
    const numbering = requests.find(request => request.field === 'numbering');
    if (added || numbers.has(row.id) || numbering) {
      syncNumber = numberingControl(item, row, added, numbering, changed);
      syncNumber();
    }
  }
  byId('manualCount').textContent = '待人工复核 · ' + pending.children.length + ' 段';
  byId('manual').open = pending.children.length > 0;
  byId('manual').hidden = !rows.length;
  if (!pending.children.length) add(pending, 'small', '本次审查没有标记需复核的段落。');
  byId('count').textContent = '正文与标题 · ' + others.children.length + ' 段';
  byId('allRows').hidden = !others.children.length;
  byId('allRows').open = false;
  const outstanding = audit.special_pending || [];
  const changes = audit.special_changes || [];
  describeList('specialPending', '待复核', outstanding);
  describeList('specialChanges', '已处理', changes);
  byId('structures').hidden = !specials.children.length && !outstanding.length && !changes.length;
  byId('structures').open = outstanding.length > 0;
  byId('structureCount').textContent = '特殊结构 · 已处理 ' + changes.length + ' 项，待复核 ' + outstanding.length + ' 项';
}

function render({audit, docx}) {
  const {rows, gates, tokens, attempts, elapsed_ms} = audit;
  const ready = audit.ok && Boolean(docx);
  if (ready) resumeId = audit.resume_id || '';
  const statuses = {
    completed: ['审查完成', '修复稿'], partial: ['已完成部分修复', '部分修复稿'],
    waiting: ['等待确认', '原件'], unchanged: ['审查完成，文档无改动', '原件'],
    failed: ['审查未通过', '']
  };
  const [title, label] = statuses[audit.status] || (ready ? ['通过校验', '修复稿'] : statuses.failed);
  byId('status').textContent = title;
  byId('execution').textContent = audit.execution_compliance || (ready ? '通过' : '未通过');
  byId('compliance').textContent = audit.template_compliance || (template ? '未完成校验' : '未提供模板');
  byId('stats').textContent = [rows.length + ' 个段落', attempts + ' 次尝试',
    Math.round(elapsed_ms) + ' ms', audit.mode, tokens == null ? '' : tokens + ' tokens',
    audit.reused ? '已复用上次分析' : ''].filter(Boolean).join(' · ');
  const checks = byId('gates');
  checks.replaceChildren();
  for (const [key, label] of Object.entries({schema: '结构', fingerprint: '内容指纹', effective: '格式读回'})) {
    const passed = gates[key];
    const state = passed ? '通过' : passed === false ? '未通过' : '未执行';
    add(checks, 'span', label + ' ' + state).className = passed ? 'pass' : 'fail';
  }
  byId('errors').hidden = !audit.errors.length;
  byId('errors').textContent = audit.errors.join('\n');
  byId('billing').hidden = !model.checked || model.dataset.provider !== 'DeepSeek'
    || !audit.errors.some(message => /HTTP\s*402/.test(message));
  byId('editRules').hidden = byId('retry').hidden = ready;
  byId('restart').hidden = ready || !resumeId;
  document.querySelector('.outline').hidden = !rows.length;
  outline(rows, ready, ready ? audit.removed_prefixes : {}, ready ? audit.number_additions : {});
  showRules(audit);
  if (rows.length) lastRows = rows;
  const previous = !rows.length && (choices.size + numbers.size) > 0 && lastRows.length > 0;
  byId('previous').hidden = !previous;
  showParagraphs(previous ? lastRows : rows, audit, previous);
  offer('audit', new Blob([JSON.stringify(audit, null, 2)], {type: 'application/json'}), '_审计.json');
  if (ready) {
    const bytes = Uint8Array.from(atob(docx), char => char.charCodeAt(0));
    const suffix = '_' + label + '.docx';
    repaired = new File([bytes], selected.name.slice(0, -5) + suffix);
    byId('download').textContent = '下载' + label + ' .docx';
    offer('download', repaired, suffix);
    byId('recheck').hidden = false;
  }
  byId('result').hidden = false;
  if (window.innerWidth < 800) byId('status').scrollIntoView();
}

byId('editRules').onclick = () => rules.focus();
byId('retry').onclick = byId('rerun').onclick = () => form.requestSubmit();
byId('restart').onclick = () => {
  resumeId = '';
  form.requestSubmit();
};
byId('recheck').onclick = () => {
  selectReport(repaired);
  if (selected) form.requestSubmit();
};

form.onsubmit = async event => {
  event.preventDefault();
  if (controls.disabled || !selected) return;
  const invalid = document.querySelector('#result .number:invalid');
  if (invalid) {
    invalid.closest('details').open = true;
    invalid.reportValidity();
    return;
  }
  clearResult();
  controls.disabled = true;
  byId('empty').hidden = true;
  byId('status').textContent = '正在审查并校验报告…';
  const data = new FormData();
  data.append('file', selected);
  data.append('instruction', rules.value);
  data.append('use_model', model.checked);
  if (template) data.append('template', template);
  if (resumeId) data.append('resume_id', resumeId);
  if (numbers.size) data.append('numbers', JSON.stringify(Object.fromEntries(numbers)));
  if (choices.size) data.append('overrides', JSON.stringify(Object.fromEntries(choices)));
  try {
    const response = await fetch('/api/review', {method: 'POST', body: data});
    const result = await response.json();
    if (response.ok) render(result);
    else showError(typeof result.detail === 'string' ? result.detail : '请检查报告和规范。');
  } catch {
    showError('审查中断，请检查文档及本地服务后重试。');
  } finally {
    controls.disabled = false;
  }
};

async function initialize() {
  const response = await fetch('/api/config');
  if (!response.ok) throw Error();
  const {configured, instruction, provider, model: modelName, prefer_online} = await response.json();
  defaults = instruction;
  rules.value = instruction;
  rules.oninput = resetAnalysis;
  byId('reset').onclick = () => {
    rules.value = instruction;
    resetAnalysis();
  };
  model.disabled = !configured;
  model.checked = configured && prefer_online;
  model.dataset.provider = provider;
  byId('provider').textContent = configured ? [provider, modelName].filter(Boolean).join(' · ') : '尚未配置模型';
  function describeMode() {
    byId('hint').textContent = model.checked
      ? '首次分析会向模型发送格式要求及提取的模板规则。遇到难判段落时，还会发送段落原文片段、邻文和格式特征。重新分析和复查也会调用模型。'
      : '当前离线运行，文档和规范在本机处理。';
  }
  describeMode();
  model.onchange = () => {
    describeMode();
    resetAnalysis();
  };
  controls.disabled = false;
}
initialize().catch(() => showError('无法读取默认规范，请刷新页面。'));
