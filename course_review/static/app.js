const byId = id => document.getElementById(id);
const form = document.querySelector('form');
const controls = form.querySelector('fieldset');
const rules = byId('rules');
const model = byId('model');
const issueLabels = {
  font: '字体', size: '字号', bold: '加粗', align: '对齐方式',
  line: '行距', indent: '首行缩进', before: '段前间距', after: '段后间距'
};
let selected;
let repaired;
let lastRows = [];
const choices = new Map();
const roleLabels = ['正文', '一级标题', '二级标题', '三级标题'];

function roleName(role) {
  return role < 0 ? '保留原段' : roleLabels[role];
}

function updateSelection() {
  byId('selection').hidden = !choices.size;
  byId('selectedCount').textContent = '已指定 ' + choices.size + ' 段。修改规范后仍沿用人工选择。';
  byId('run').textContent = choices.size ? '按人工选择审查并修复' : '审查并修复';
}

byId('clearChoices').onclick = () => {
  choices.clear();
  clearResult();
};

function clearResult() {
  repaired = null;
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
  byId('run').disabled = !selected || !rules.value.trim();
}

function showError(message) {
  clearResult();
  byId('error').textContent = message;
  byId('error').hidden = false;
}

function selectReport(file) {
  choices.clear();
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

function outline(rows, ready, removed = {}) {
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
    const text = prefix && row.text.startsWith(prefix) ? row.text.slice(prefix.length) : row.text;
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
  if (field === 'align') return {left: '左对齐', right: '右对齐', center: '居中', both: '两端对齐'}[value];
  if (field === 'bold') return value ? '是' : '否';
  if (field === 'font') return value;
  return value + (field === 'line' ? ' 倍' : ' 磅');
}

function showRules({rules, proposed_rules: proposed}) {
  const table = byId('parsed');
  const compare = proposed && Object.keys(proposed).length > 0;
  const available = Object.keys(rules).length > 0;
  byId('spec').hidden = !available && !compare;
  table.replaceChildren();
  const header = add(table, 'tr', '');
  add(header, 'th', '格式项');
  if (compare) add(header, 'th', '模型建议');
  if (available) add(header, 'th', '采用值');
  let differences = 0;
  for (const [index, role] of roleLabels.entries()) {
    for (const [field, label] of Object.entries(issueLabels)) {
      const suggestion = proposed?.[index]?.[field];
      const value = rules[index]?.[field];
      if (suggestion == null && value == null) continue;
      const row = add(table, 'tr', '');
      add(row, 'td', role + ' · ' + label);
      if (compare) add(row, 'td', ruleValue(field, suggestion));
      if (available) add(row, 'td', ruleValue(field, value));
      if (compare && available && suggestion !== value) {
        row.className = 'difference';
        differences++;
      }
    }
  }
  let title = available ? '采用的格式规范' : '模型建议';
  if (differences) title = '规范有 ' + differences + ' 处差异，已按本地规则解析结果处理';
  byId('specTitle').textContent = title;
  byId('spec').open = differences > 0;
}

function offer(id, blob, suffix) {
  const link = byId(id);
  link.href = URL.createObjectURL(blob);
  link.download = selected.name.slice(0, -5) + suffix;
  link.hidden = false;
}

function showParagraphs(rows, failedIds, previous) {
  const originalStatus = byId('status').textContent;
  const pending = byId('pending');
  const others = byId('issues');
  pending.replaceChildren();
  others.replaceChildren();
  const failed = new Set(failedIds);
  const applied = new Map(choices);
  for (const [index, row] of rows.entries()) {
    const flagged = row.manual_review || failed.has(row.id) || (row.role < 0 && row.issues.length)
      || (previous && choices.has(row.id));
    const item = add(flagged ? pending : others, 'article', row.text);
    const labels = row.issues.map(issue => issueLabels[issue] || issue);
    if (failed.has(row.id)) labels.unshift('格式读回未通过');
    const position = '第 ' + (index + 1) + ' 段';
    add(item, 'small', [position, row.id, roleName(row.role), row.reason, ...labels].join(' · '));
    const select = add(item, 'select', '');
    select.setAttribute('aria-label', position + '复核角色');
    select.add(new Option('自动判定', ''));
    for (const role of [0, 1, 2, 3, -1]) select.add(new Option(roleName(role), role));
    select.disabled = row.reason === '目录或代码保护';
    select.value = choices.get(row.id) ?? '';
    select.onchange = () => {
      if (select.value === '') choices.delete(row.id);
      else choices.set(row.id, Number(select.value));
      updateSelection();
      const dirty = applied.size !== choices.size || [...applied].some(([id, role]) => choices.get(id) !== role);
      byId('changes').hidden = !dirty;
      byId('download').hidden = byId('recheck').hidden = dirty || !repaired;
      byId('audit').hidden = dirty;
      byId('status').textContent = dirty ? '人工选择待应用' : originalStatus;
    };
  }
  byId('manualCount').textContent = '待人工复核 · ' + pending.children.length + ' 段';
  byId('manual').open = pending.children.length > 0;
  byId('manual').hidden = !rows.length;
  if (!pending.children.length) add(pending, 'small', '本次审查没有标记需复核的段落。');
  byId('count').textContent = '查看与调整其他段落 · ' + others.children.length + ' 段';
  byId('allRows').hidden = !others.children.length;
  byId('allRows').open = false;
}

function render({audit, docx}) {
  const {rows, gates, tokens, attempts, elapsed_ms} = audit;
  const ready = audit.ok && Boolean(docx);
  byId('status').textContent = ready ? '通过校验' : '审查未通过';
  byId('stats').textContent = [rows.length + ' 个段落', attempts + ' 次尝试',
    Math.round(elapsed_ms) + ' ms', audit.mode, tokens == null ? '' : tokens + ' tokens'].filter(Boolean).join(' · ');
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
  document.querySelector('.outline').hidden = !rows.length;
  outline(rows, ready, ready ? audit.removed_prefixes : {});
  showRules(audit);
  if (rows.length) lastRows = rows;
  const previous = !rows.length && choices.size > 0 && lastRows.length > 0;
  byId('previous').hidden = !previous;
  showParagraphs(previous ? lastRows : rows, audit.evidence?.failed_ids, previous);
  offer('audit', new Blob([JSON.stringify(audit, null, 2)], {type: 'application/json'}), '_审计.json');
  if (ready) {
    const bytes = Uint8Array.from(atob(docx), char => char.charCodeAt(0));
    repaired = new File([bytes], selected.name.slice(0, -5) + '_合规.docx');
    offer('download', repaired, '_合规.docx');
    byId('recheck').hidden = false;
  }
  byId('result').hidden = false;
  if (window.innerWidth < 800) byId('status').scrollIntoView();
}

byId('editRules').onclick = () => rules.focus();
byId('retry').onclick = byId('rerun').onclick = () => form.requestSubmit();
byId('recheck').onclick = () => {
  selectReport(repaired);
  if (selected) form.requestSubmit();
};

form.onsubmit = async event => {
  event.preventDefault();
  if (controls.disabled || !selected) return;
  clearResult();
  controls.disabled = true;
  byId('empty').hidden = true;
  byId('status').textContent = '正在审查并校验报告…';
  const data = new FormData();
  data.append('file', selected);
  data.append('instruction', rules.value);
  data.append('use_model', model.checked);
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
  rules.value = instruction;
  rules.oninput = clearResult;
  byId('reset').onclick = () => {
    rules.value = instruction;
    clearResult();
  };
  model.disabled = !configured;
  model.checked = configured && prefer_online;
  model.dataset.provider = provider;
  byId('provider').textContent = configured ? [provider, modelName].filter(Boolean).join(' · ') : '尚未配置模型';
  function describeMode() {
    byId('hint').textContent = model.checked
      ? '每次审查或复查会将格式规范发送至模型服务。遇到难判段落时，还会发送段落原文片段、相邻段落片段和格式特征。'
      : '当前离线运行，文档和规范在本机处理。';
  }
  describeMode();
  model.onchange = () => {
    describeMode();
    clearResult();
  };
  controls.disabled = false;
}
initialize().catch(() => showError('无法读取默认规范，请刷新页面。'));
