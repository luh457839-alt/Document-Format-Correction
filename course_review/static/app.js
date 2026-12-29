import {byId, add, issueLabels, kindLabels, roleName, ruleValue, targetName,
  statusLabels, policies, documentFile, request} from './ui.js';
import {showOperations, editAttributes} from './audit.js';
import {setupHistory, showFailures} from './history.js';

const form = document.querySelector('form');
const controls = form.querySelector('fieldset');
const rules = byId('rules');
const model = byId('model');
const mode = form.elements.namedItem('mode');
const auditId = new URLSearchParams(location.search).get('audit');
const readOnly = Boolean(auditId);
const decisions = new Map();
const edits = new Map();
let current;
let rendered;
let baseline;
let retryId;

let selected;
let repaired;
let lastRows = [];
let template;
let defaults;
let resumeId = '';
const choices = new Map();
const numbers = new Map();
const fixedNumbers = new Set();

function setBusy(busy) {
  controls.disabled = busy;
  byId('history').disabled = busy;
  byId('result').inert = busy;
}

function resetDocument() {
  retryId = null;
  choices.clear();
  numbers.clear();
  edits.clear();
  fixedNumbers.clear();
  decisions.clear();
  current = null;
  resumeId = '';
  lastRows = [];
}

function describeMode() {
  const descriptions = {
    hybrid: '自动应用低风险修改，中、高风险修改等你审批。',
    preapprove: '先列出修改建议，批准后再写入报告。',
    auto: '自动应用低、中风险修改。高风险修改需审批，已应用项可撤销。',
    inspect: '只生成审计记录，保留原件。切换模式后可继续审批。'
  };
  byId('modeHint').textContent = descriptions[mode.value];
  byId('hint').textContent = model.checked
    ? '首次分析会向模型发送格式要求及提取的模板规则。遇到难判段落时，还会发送段落原文片段、邻文和格式特征。重新分析和复查也会调用模型。'
    : '当前离线运行，文档和规范在本机处理。';
}

function updateSelection() {
  const count = choices.size + numbers.size + decisions.size + edits.size;
  byId('selection').hidden = !count;
  byId('selectedCount').textContent = '人工选择 · 审批 ' + decisions.size + ' 项，段落 ' + choices.size
    + ' 段，编号 ' + numbers.size + ' 项，格式 ' + edits.size + ' 段';
  if (mode.value === 'inspect') byId('run').textContent = '生成审计记录';
  else if (resumeId) byId('run').textContent = '继续审查';
  else byId('run').textContent = mode.value === 'preapprove' ? '生成待审批清单' : '审查并修复';
}

byId('clearChoices').onclick = () => {
  choices.clear();
  numbers.clear();
  decisions.clear();
  edits.clear();
  if (rendered) {
    showReview(rendered);
    changed();
  } else clearResult();
};

function clearResult() {
  rendered = null;
  baseline = null;
  repaired = null;
  byId('versionBar').hidden = true;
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
  displayError(message);
}

function displayError(message) {
  byId('error').textContent = message;
  byId('error').hidden = false;
  byId('error').scrollIntoView({block: 'nearest'});
}

function selectReport(file) {
  resetDocument();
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
  retryId = null;
  current = null;
  decisions.clear();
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
  setBusy(true);
  try {
    const response = await fetch('/api/demo');
    if (!response.ok) throw Error();
    selectReport(new File([await response.blob()], '课程设计示例.docx'));
  } catch {
    showError('无法加载示例报告，请检查服务并重试。');
  } finally {
    setBusy(false);
  }
};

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
    const resultRole = ready ? row.applied_role ?? row.role : row.role;
    const level = resultRole < 0 ? row.level : resultRole;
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
  if (audit.invalidated?.length) warnings.push('规则或角色发生变化，' + audit.invalidated.length + ' 项旧审批已失效。');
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

function loadChoices(audit) {
  for (const [key, map] of Object.entries({choices, numbers, decisions, edits})) {
    map.clear();
    const values = key === 'choices' ? audit.overrides : audit[key];
    for (const [id, value] of Object.entries(values || {})) map.set(id, value);
  }
}

function countChanges(before, current) {
  const keys = new Set([...before.keys(), ...current.keys()]);
  let count = 0;
  for (const key of keys) {
    if (JSON.stringify(before.get(key)) !== JSON.stringify(current.get(key))) count++;
  }
  return count;
}

function invalidField() {
  return document.querySelector('#result input:invalid');
}

function changed() {
  retryId = null;
  updateSelection();
  if (!baseline) return;
  updateDirtyState();
}

function updateDirtyState() {
  const count = countChanges(baseline.choices, choices) + countChanges(baseline.numbers, numbers)
    + countChanges(baseline.edits, edits) + countChanges(baseline.decisions, decisions);
  const invalid = invalidField();
  const dirty = count > 0 || mode.value !== baseline.mode || Boolean(invalid);
  byId('changes').hidden = !dirty;
  byId('summaryChanges').textContent = invalid ? '有输入需要更正。提交时会定位到相应段落。'
    : '待提交 · ' + policies[mode.value] + (count ? ' · ' + count + ' 项调整' : '');
  byId('download').hidden = byId('recheck').hidden = dirty || !repaired;
  byId('audit').hidden = dirty;
  byId('status').textContent = dirty ? '选择待提交' : baseline.title;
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
  const pending = byId('pending');
  const others = byId('issues');
  const specials = byId('specialRows');
  for (const list of [pending, others, specials]) list.replaceChildren();
  const failed = new Set(audit.evidence?.failed_ids);
  const inspect = readOnly || mode.value === 'inspect';
  const questions = new Map();
  for (const question of audit.pending || []) {
    if (!questions.has(question.id)) questions.set(question.id, []);
    questions.get(question.id).push(question);
  }
  for (const [index, row] of rows.entries()) {
    const requests = questions.get(row.id) || [];
    const legacyFlag = !audit.pending && (row.manual_review || (row.role < 0 && row.issues.length));
    const flagged = requests.length || legacyFlag || failed.has(row.id)
      || (previous && (choices.has(row.id) || numbers.has(row.id) || edits.has(row.id)));
    const special = row.semantic === '特殊结构';
    const group = special ? specials : others;
    const item = add(flagged ? pending : group, 'article', row.text);
    item.dataset.paragraph = row.id;
    const labels = row.issues.map(issue => issueLabels[issue] || issue);
    if (failed.has(row.id)) labels.unshift('格式读回未通过');
    const position = '第 ' + (index + 1) + ' 段';
    const kind = audit.custom?.[row.kind] || kindLabels[row.kind];
    const role = row.role < 0 ? null : '判定为' + roleName(row.role);
    const facts = new Set([position, row.id, row.semantic, kind, role, row.reason, ...labels]);
    add(item, 'small', [...facts].filter(Boolean).join(' · '));
    for (const request of requests) {
      if (!labels.includes(request.reason)) add(item, 'p', request.reason);
    }
    if (inspect) continue;
    let syncNumber;
    let editor;
    function refreshEditor() {
      const disabled = choices.get(row.id) === -1 || (row.kind === 'skip' && !choices.has(row.id));
      if (disabled) {
        edits.delete(row.id);
        editor?.remove();
        editor = null;
      } else if (!editor) editor = editAttributes(item, row, edits, changed, template);
    }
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
        refreshEditor();
        changed();
      };
    }
    const added = audit.number_additions?.[row.id];
    const numbering = requests.find(request => request.field === 'numbering');
    if (added || numbers.has(row.id) || numbering) {
      syncNumber = numberingControl(item, row, added, numbering, changed);
      syncNumber();
    }
    if (!['toc', 'code', 'formula'].includes(row.kind)) refreshEditor();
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

function editRow(target) {
  const item = document.querySelector('[data-paragraph="' + CSS.escape(target) + '"]');
  if (!item) return;
  item.closest('details').open = true;
  item.scrollIntoView({block: 'center'});
  item.querySelector('select')?.focus({preventScroll: true});
}

function showReview(audit) {
  const rows = audit.rows || [];
  if (rows.length) lastRows = rows;
  const previous = !rows.length && (choices.size + numbers.size + edits.size) > 0 && lastRows.length > 0;
  byId('previous').hidden = !previous;
  showParagraphs(previous ? lastRows : rows, audit, previous);
  const editable = !readOnly && mode.value !== 'inspect';
  byId('approvalHint').hidden = !editable;
  showOperations(audit, decisions, editable ? changed : null, editRow);
  byId('jump').hidden = !rows.length;
  byId('manualJump').textContent = '人工复核（' + (audit.pending?.length || 0) + '）';
  for (const button of byId('jump').children) {
    const panel = byId(button.dataset.panel);
    button.hidden = panel.hidden || (!editable && panel.id === 'allRows');
    button.onclick = () => {
      if (panel.tagName === 'DETAILS') panel.open = true;
      panel.scrollIntoView();
    };
  }
}

function render(record) {
  const {audit, docx} = record;
  byId('empty').hidden = true;
  const {rows = [], gates = {}, tokens, attempts, elapsed_ms, errors = []} = audit;
  const ready = audit.ok && Boolean(docx);
  if (ready) {
    resumeId = audit.resume_id || '';
    current = audit;
    loadChoices(audit);
  }
  rendered = audit;
  const labels = {completed: '修复稿', partial: '部分修复稿', restored: '恢复稿'};
  const label = labels[audit.status] || '原件';
  const title = statusLabels[audit.status] || (ready ? '通过校验' : '审查未通过');
  baseline = {mode: mode.value, choices: new Map(choices), numbers: new Map(numbers), decisions: new Map(decisions),
    edits: new Map(edits), title};
  updateSelection();
  byId('versionBar').hidden = !audit.version_id;
  byId('version').textContent = 'V' + audit.version;
  byId('versionName').textContent = selected.name + (audit.restored_version != null ? ' · 恢复自 V' + audit.restored_version : '');
  byId('readOnlyLink').href = '?audit=' + encodeURIComponent(audit.version_id);
  byId('readOnlyLink').hidden = readOnly;
  byId('restoreOriginal').hidden = readOnly || !audit.original_version_id || !audit.version;
  byId('restoreNote').hidden = byId('restoreOriginal').hidden;
  showFailures(record.failures);
  byId('status').textContent = title;
  byId('execution').textContent = audit.execution_compliance || (ready ? '通过' : '未通过');
  byId('compliance').textContent = audit.template_compliance || (template ? '未完成校验' : '未提供模板');
  byId('stats').textContent = [rows.length + ' 个段落', attempts + ' 次尝试',
    Math.round(elapsed_ms || 0) + ' ms', policies[audit.mode], audit.model || audit.model_mode, tokens == null ? '' : tokens + ' tokens',
    audit.reused ? '已复用上次分析' : ''].filter(Boolean).join(' · ');
  const checks = byId('gates');
  checks.replaceChildren();
  for (const [key, label] of Object.entries({schema: '结构', fingerprint: '内容指纹', effective: '格式读回'})) {
    const passed = gates[key];
    const state = passed ? '通过' : passed === false ? '未通过' : '未执行';
    add(checks, 'span', label + ' ' + state).className = passed ? 'pass' : 'fail';
  }
  byId('gates').hidden = !Object.keys(gates).length;
  byId('errors').hidden = !errors.length;
  byId('errors').textContent = errors.join('\n');
  byId('billing').hidden = !model.checked || model.dataset.provider !== 'DeepSeek'
    || !errors.some(message => /HTTP\s*402/.test(message));
  byId('editRules').hidden = byId('retry').hidden = ready || readOnly;
  byId('restart').hidden = ready || !resumeId || readOnly;
  document.querySelector('.outline').hidden = !rows.length;
  outline(rows, ready, ready ? audit.removed_prefixes : {}, ready ? audit.number_additions : {});
  showRules(audit);
  showReview(audit);
  offer('audit', new Blob([JSON.stringify(audit, null, 2)], {type: 'application/json'}), '_审计.json');
  if (ready) {
    const suffix = '_' + label + '.docx';
    repaired = documentFile(docx, selected.name.slice(0, -5) + suffix);
    byId('download').textContent = '下载' + label + ' .docx';
    offer('download', repaired, suffix);
    byId('recheck').hidden = readOnly;
  }
  byId('result').hidden = false;
  if (window.innerWidth < 800 || byId('status').getBoundingClientRect().top < 0) {
    byId('status').closest('section').scrollIntoView();
  }
}

function loadRecord(record, original = selected, savedTemplate = template) {
  resetDocument();
  selected = original;
  byId('name').textContent = original.name;
  selectTemplate(savedTemplate);
  rules.value = record.instruction ?? defaults;
  mode.value = policies[record.audit.mode] ? record.audit.mode : 'hybrid';
  model.checked = Boolean(record.use_model);
  model.disabled = !configured && !model.checked;
  resetAnalysis();
  describeMode();
  render(record);
}

byId('discard').onclick = () => {
  loadChoices({overrides: Object.fromEntries(baseline.choices), numbers: Object.fromEntries(baseline.numbers),
    decisions: Object.fromEntries(baseline.decisions), edits: Object.fromEntries(baseline.edits)});
  mode.value = baseline.mode;
  describeMode();
  showReview(rendered);
  changed();
};
for (const option of mode) {
  option.onchange = () => {
    describeMode();
    if (rendered) showReview(rendered);
    changed();
  };
}
byId('editRules').onclick = () => rules.focus();
byId('retry').onclick = byId('rerun').onclick = () => form.requestSubmit();
byId('restart').onclick = () => {
  retryId = null;
  resumeId = '';
  current = null;
  decisions.clear();
  form.requestSubmit();
};
byId('recheck').onclick = () => {
  selectReport(repaired);
  if (selected) form.requestSubmit();
};

form.onsubmit = async event => {
  event.preventDefault();
  if (controls.disabled || !selected || readOnly) return;
  const invalid = invalidField();
  if (invalid) {
    invalid.closest('article').closest('details').open = true;
    invalid.closest('details').open = true;
    invalid.reportValidity();
    return;
  }
  setBusy(true);
  byId('error').hidden = true;
  byId('empty').hidden = true;
  byId('status').textContent = '正在审查并校验报告…';
  byId('result').hidden = byId('audit').hidden = true;
  const data = new FormData();
  retryId ||= crypto.randomUUID?.();
  if (retryId) data.append('request_id', retryId);
  data.append('file', selected);
  data.append('instruction', rules.value);
  data.append('mode', mode.value);
  data.append('use_model', model.checked);
  if (template) data.append('template', template);
  if (resumeId) data.append('resume_id', resumeId);
  if (current?.version_id) data.append('parent_id', current.version_id);
  for (const [key, entries] of Object.entries({numbers, overrides: choices, decisions, edits})) {
    data.append(key, JSON.stringify(Object.fromEntries(entries)));
  }
  try {
    const record = await request('/api/review', {method: 'POST', body: data});
    retryId = null;
    clearResult();
    render(record);
  } catch (error) {
    if (rendered) {
      byId('result').hidden = false;
      updateDirtyState();
      byId('restart').hidden = !current;
    } else clearResult();
    displayError(error.message || '审查中断，请检查文档及本地服务后重试。');
  } finally {
    setBusy(false);
  }
};

let configured = false;
async function initialize() {
  if (readOnly) {
    document.body.classList.add('readonly');
    form.hidden = byId('history').hidden = true;
    byId('home').hidden = false;
    const record = await request('/api/versions/' + encodeURIComponent(auditId));
    selected = {name: record.filename};
    mode.value = record.audit.mode;
    render(record);
    return;
  }
  const config = await request('/api/config');
  mode.value = 'hybrid';
  configured = config.configured;
  defaults = config.instruction;
  rules.value = defaults;
  rules.oninput = resetAnalysis;
  byId('reset').onclick = () => {
    rules.value = defaults;
    resetAnalysis();
  };
  model.disabled = !configured;
  model.checked = configured && config.prefer_online;
  model.dataset.provider = config.provider;
  byId('provider').textContent = configured ? [config.provider, config.model].filter(Boolean).join(' · ') : '尚未配置模型';
  describeMode();
  model.onchange = () => {
    describeMode();
    resetAnalysis();
  };
  setupHistory({currentVersion: () => current, loadRecord, busy: setBusy, reportError: displayError});
  controls.disabled = false;
}
initialize().catch(error => {
  byId('empty').hidden = true;
  byId('status').textContent = error.message || '加载失败，请检查本地服务。';
});
