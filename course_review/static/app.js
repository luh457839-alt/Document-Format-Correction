import {byId, add, issueLabels, kindLabels, roleName, ruleValue, targetName,
  statusLabels, policies, documentFile, request} from './ui.js';
import {showOperations, editAttributes} from './audit.js';
import {setupHistory, showFailures} from './history.js';
import {initExternal} from './external.js';
import {initModelSettings} from './settings.js';
import {format} from './paper.js';
import {initReader, showComparison, showTarget, setDirty, setViewerBusy, setFindings, snapshot, scopeIds, scopeText} from './compare.js';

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
let freshReview=false;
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

let busy=false;
let editing=false;
let deciding=false;
let section='setup';
let external;
let settings;
const sidebar=byId('sidebar');
const sessions=[...document.querySelectorAll('[data-session]')];
function session(name) {
  if (readOnly && name!=='local') name='result';
  if (name!=='local') section=name;
  sidebar.hidden=false;
  sidebar.scrollTop=0;
  form.hidden=name!=='setup';
  byId('workspace').hidden=name!=='result';
  byId('ask').hidden=name!=='ask';
  byId('local').hidden=name!=='local';
  for (const item of sessions) {
    item.hidden=item.dataset.session==='result'?!rendered:readOnly;
    item.setAttribute('aria-pressed',item.dataset.session===name);
  }
  byId('newReview').hidden=readOnly || !selected;
  byId('setupTitle').textContent=rendered?'审查设置':'报告设置';
  byId('showSetup').textContent=readOnly?'审查结果':'审查设置';
  if (name==='ask') updateScope();
}
function workspace(open) {
  session(open?'result':'setup');
}
for (const btn of sessions) btn.onclick=()=>session(btn.dataset.session);
byId('closeSidebar').onclick=()=>{sidebar.hidden=true;};
byId('exportMenu').onclick=()=>{byId('downloads').hidden=!byId('downloads').hidden;};
for (const btn of document.querySelectorAll('[data-download]')) btn.onclick=()=>byId(btn.dataset.download).click();
document.addEventListener('click',event=>{
  if (!event.target.closest('#exportMenu')) byId('downloads').hidden=true;
});
function lock(flags) {
  editing=flags.draft;
  deciding=flags.dirty;
  const locked=busy || editing;
  controls.disabled=locked;
  byId('result').inert=locked;
  byId('local').inert=busy;
  byId('local').querySelectorAll('.opActions').forEach(item=>item.inert=locked);
  for (const id of ['history','newReview','demo','file','externalOpen']) byId(id).disabled=locked || deciding;
  for (const id of ['template','removeTemplate','onlyTemplate','reset','rules','openSettings']) byId(id).disabled=deciding;
  model.disabled=deciding || !configured && !model.checked;
  byId('exportMenu').hidden=!rendered || editing || deciding || busy;
  byId('externalEdit').disabled=!repaired;
  byId('downloads').hidden=true;
  for (const btn of document.querySelectorAll('[data-download]')) btn.hidden=byId(btn.dataset.download).hidden;
  byId('inspect').disabled=!flags.ready || locked || deciding;
  byId('inspect').textContent=editing?'请先保存或放弃草稿':deciding?'请先提交或放弃审批选择':flags.ready?'开始专项审查':'请先在审查设置中载入文档';
  byId('run').disabled=!selected || (!template && !rules.value.trim()) || editing;
}
function setBusy(value) {
  busy=value;
  setViewerBusy(value);
}
function canDecide() {
  return !!rendered?.ok && !freshReview && !readOnly && rendered.mode!=='manual' && mode.value!=='inspect';
}
function decide(ops, choice) {
  if (!canDecide() || busy || editing) return;
  for (const op of ops) decisions.set(op.id,choice);
  showReview(rendered);
  changed();
  workspace(true);
  tab('audit');
  if (ops.length===1) selectTarget(ops[0].target,true);
  else if (ops.length) byId('field').value=ops[0].field;
  byId('field').dispatchEvent(new Event('input'));
}
function updateScope() {
  const type=byId('scope').value;
  const [id]=scopeIds(type);
  const needSelection=['selection','chapter'].includes(type);
  byId('scopeHint').textContent=id?scopeText(id):needSelection?'请在当前稿中点击'+(type==='chapter'?'章节标题。':'段落或对象。'):'';
  byId('askProvider').textContent=model.checked?byId('provider').textContent+' · 仅发送指令与必要的格式及结构证据':'本机规则审查';
}
function drawFindings(result,useModel) {
  const list=byId('findings');
  list.replaceChildren();
  if (!useModel && model.checked) add(list,'small','本次使用本机规则');
  add(list,'h2',result.summary || '审查完成');
  if (result.checked?.length) add(list,'small',result.checked.join(' · '));
  if (result.calls) add(list,'small',[result.provider,result.model,result.tokens==null?'':result.tokens+' tokens'].filter(Boolean).join(' · '));
  if (!result.ok && result.calls && useModel) {
    const retry=add(list,'button','本次改用本机规则审查');
    retry.id='inspectOffline';
    retry.onclick=()=>inspect(false);
  }
  for (const line of new Set([...(result.unsupported||[]),...(result.warnings||[]),...(result.errors||[])])) {
    if (line!==result.summary) add(list,'p',line).className='notice';
  }
  for (const item of result.findings || []) {
    const link=add(list,'button',item.reason);
    link.dataset.mark=item.severity;
    const value=field=>format(item.field,item[field]);
    add(link,'small','实际 '+value('actual')+' → 预期 '+value('expected'));
    add(link,'small',item.evidence || item.source);
    link.onclick=()=>{showTarget(item.id);if (innerWidth<=820) sidebar.hidden=true;};
  }
  if (result.findings?.length) {
    const clear=add(list,'button','清除专项标记');
    clear.onclick=()=>{setFindings([]);list.replaceChildren();};
  }
}
byId('scope').onchange=updateScope;
const prompts=['检查各级标题的层级和编号是否连续','检查图表是否都有题注，编号和引用是否对应','检查正文是否为小四宋体，行距是否为 1.5 倍'];
document.querySelectorAll('.examples button').forEach((btn,i)=>btn.onclick=()=>{byId('question').value=prompts[i];});
byId('inspect').onclick=()=>inspect(model.checked);
async function inspect(useModel) {
  const input=snapshot();
  if (!input || busy || editing || deciding) return;
  const type=byId('scope').value;
  const ids=scopeIds(type);
  const instruction=byId('question').value.trim();
  if (!instruction || (['selection','chapter'].includes(type) && !ids.length)) {
    byId('findings').textContent=instruction?'请先在当前稿选择审查范围。':'请填写格式或结构要求。';
    return;
  }
  const data=new FormData();
  data.append('instruction',instruction);
  data.append('scope',JSON.stringify({type,ids}));
  data.append('use_model',useModel);
  if (useModel) settings.append(data);
  data.append('digest',input.digest);
  if (template) data.append('template',template);
  if (input.version) data.append('version_id',input.version);
  else data.append('file',input.file);
  setBusy(true);
  byId('ask').inert=true;
  byId('findings').textContent='正在核对已保存文档的格式和结构…';
  try {
    const result=await request('/api/inspect',{method:'POST',body:data});
    setFindings(result.findings||[]);
    drawFindings(result,useModel);
  } catch(error) {
    setFindings([]);
    byId('findings').textContent=error.message;
  } finally {
    byId('ask').inert=false;
    setBusy(false);
  }
}
function saveManual(record) {
  resetDocument();
  clearResult();
  render(record);
}
initReader({readOnly,busy:setBusy,lock,canDecide,decide,choice:op=>decisions.get(op.id),
  ask:()=>{byId('scope').value='selection';session('ask');},
  inspection:()=>session('ask'),results:()=>session('result'),selection:updateScope,
  saved:saveManual,local:()=>session('local'),back:()=>session(section),audit:selectTarget});
if (!readOnly) external=initExternal({load:file=>selectReport(file,true),
  canLoad:()=>!busy && !editing && !deciding,currentFile:()=>repaired || selected});

function tab(name) {
  for (const item of document.querySelectorAll('[data-tab]')) {
    const active = item.dataset.tab === name;
    item.setAttribute('aria-pressed',active);
    byId(item.dataset.tab+'Pane').hidden=!active;
  }
  byId('sidebar').scrollTop=0;
}

function selectTarget(target, hasItem) {
  if (!rendered || !rendered.ok) return;
  workspace(true);
  if (hasItem) {
    tab('audit');
    for (const id of ['risk','state','field']) byId(id).value='';
    byId('search').value=target;
    byId('search').dispatchEvent(new Event('input'));
  } else editRow(target);
}

byId('showSetup').onclick=()=>workspace(false);
byId('newReview').onclick=()=>{
  external?.reset();
  resetDocument();
  selected=null;
  mode.value=settings.defaults.mode;
  model.checked=settings.defaults.enabled;
  describeMode();
  clearResult();
  byId('name').textContent='点击上传或拖入报告';
  rules.value=defaults;
  selectTemplate(null);
  showComparison();
  workspace(false);
};
for (const button of document.querySelectorAll('[data-tab]')) button.onclick=()=>tab(button.dataset.tab);
byId('reviewNotice').onclick=()=>tab('info');
byId('clearFilter').onclick=()=>{
  for (const id of ['risk','state','field','search']) byId(id).value='';
  byId('search').dispatchEvent(new Event('input'));
};
function resetDocument() {
  retryId = null;
  freshReview=false;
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
  if (freshReview) byId('run').textContent='按新要求审查当前稿';
  else if (mode.value === 'inspect') byId('run').textContent = '生成审计记录';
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
  if (!readOnly) workspace(false);
}

function showError(message) {
  if (!rendered) clearResult();
  displayError(message);
}

function displayError(message) {
  sidebar.hidden=false;
  byId('error').textContent = message;
  byId('error').hidden = false;
  byId('error').scrollIntoView({block: 'nearest'});
}

function selectReport(file,tracked=false) {
  if (!file || !file.name.toLowerCase().endsWith('.docx') || !file.size || file.size > 20 * 1024 ** 2) {
    displayError('请提供一份非空的 .docx 报告，最大 20 MiB。');
    return false;
  }
  if (!tracked) external?.reset();
  resetDocument();
  selected = file;
  byId('name').textContent = file.name;
  clearResult();
  return showComparison({file});
}

function resetAnalysis() {
  retryId = null;
  if (rendered?.ok && repaired) {
    if (!freshReview) {
      freshReview=true;
      showReview(rendered);
    }
    updateSelection();
    byId('run').disabled=!template && !rules.value.trim();
  } else {
    resetDocument();
    clearResult();
  }
  byId('ruleHint').hidden = !template;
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

// A File from the system picker can become unreadable when Word replaces it on save.
async function importFile(file,asTemplate=false) {
  if (busy || editing || deciding || !file) return;
  if (!file.name.toLowerCase().endsWith('.docx') || !file.size || file.size > 20 * 1024 ** 2) {
    displayError('请选择一份非空的 .docx 文件，最大 20 MiB。');
    return;
  }
  setBusy(true);
  try {
    const frozen=new File([await file.arrayBuffer()],file.name,{type:file.type,lastModified:file.lastModified});
    byId('error').hidden=true;
    if (asTemplate) selectTemplate(frozen);
    else await selectReport(frozen);
  } catch {
    displayError('读取文件失败，请在 Word 中保存完毕后重新选择。');
  } finally {
    setBusy(false);
  }
}
byId('template').onchange = event => {
  const file = event.target.files[0];
  event.target.value = '';
  importFile(file,true);
};
byId('removeTemplate').onclick = () => selectTemplate(null);
byId('onlyTemplate').onclick = () => {
  rules.value = '';
  resetAnalysis();
};

byId('file').onchange = event => {
  importFile(event.target.files[0]);
  event.target.value = '';
};
const drop = byId('drop');
drop.ondragover = event => event.preventDefault();
drop.ondrop = event => {
  event.preventDefault();
  if (controls.disabled || deciding) return;
  if (event.dataTransfer.files.length!==1) return displayError('请每次拖入一份报告。');
  importFile(event.dataTransfer.files[0]);
};
byId('demo').onclick = async () => {
  setBusy(true);
  try {
    const response = await fetch('/api/example/source');
    if (!response.ok) throw Error();
    await selectReport(new File([await response.blob()], '校园能源监测.docx'));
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
  byId('recheck').hidden ||= readOnly;
  byId('audit').hidden = dirty;
  byId('status').textContent = dirty ? '选择待提交' : baseline.title;
  setDirty(dirty);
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
  const inspect = readOnly || freshReview || mode.value === 'inspect' || audit.mode==='manual';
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
  tab('manual');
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
  const editable = canDecide();
  byId('approvalHint').hidden = !editable;
  showOperations(audit, decisions, editable ? changed : null, editRow, showTarget);
  byId('noOperations').hidden = Boolean(audit.operations?.length);
  const pending = audit.pending?.length || 0;
  byId('manualTab').textContent = pending ? '人工复核 · ' + pending : '人工复核';
  const conflictCount = audit.conflicts?.length || 0;
  const issues = audit.warnings?.length || 0;
  byId('reviewNotice').hidden = !conflictCount && !issues;
  byId('reviewNotice').textContent = conflictCount ? conflictCount+' 项要求与模板冲突 · 查看依据 →' : issues+' 条审查提示 · 查看依据 →';
  if (audit.rows?.length && !pending) byId('allRows').open = true;
}

function render(record) {
  const {audit, docx} = record;
  byId('empty').hidden = true;
  const {rows = [], gates = {}, tokens, attempts, elapsed_ms, errors = []} = audit;
  const ready = audit.ok && Boolean(docx);
  if (ready) {
    resumeId = audit.resume_id || '';
    current = audit;
    if (audit.mode!=='manual') loadChoices(audit);
  }
  rendered = audit;
  workspace(true);
  const labels = {completed: '修复稿', partial: '部分修复稿', restored: '恢复稿'};
  const label = audit.mode==='manual' && audit.status==='completed'?'手动稿':labels[audit.status] || '原件';
  const title = audit.mode==='manual' && audit.status==='completed'?'手动修改已保存':statusLabels[audit.status] || (ready ? '通过校验' : '审查未通过');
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
  byId('stats').textContent = [rows.length + ' 个段落', attempts ? attempts+' 次尝试' : '',
    Math.round(elapsed_ms || 0) + ' ms', policies[audit.mode], audit.provider, audit.model || audit.model_mode,
    tokens == null ? '' : tokens + ' tokens',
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
  byId('localRetry').hidden = ready || readOnly || !model.checked || !audit.calls;
  byId('restart').hidden = ready || !resumeId || readOnly;
  document.querySelector('.outline').hidden = !rows.length;
  outline(rows, ready, ready ? audit.removed_prefixes : {}, ready ? audit.number_additions : {});
  showRules(audit);
  showReview(audit);
  tab(!ready ? 'info' : audit.operations?.length ? 'audit' : audit.pending?.length ? 'manual' : 'info');

  offer('audit', new Blob([JSON.stringify(audit, null, 2)], {type: 'application/json'}), '_审计.json');
  if (ready) {
    const suffix = '_' + label + '.docx';
    repaired = documentFile(docx, selected.name.slice(0, -5) + suffix);
    byId('download').textContent = '下载' + label + ' .docx';
    offer('download', repaired, suffix);
    byId('recheck').hidden = readOnly;
  }
  byId('result').hidden = false;
  if (ready && audit.version_id) showComparison({audit,file:selected});
  else setDirty(false);
}

function loadRecord(record, original = selected, savedTemplate = template) {
  external?.reset();
  resetDocument();
  clearResult();
  selected = original;
  byId('name').textContent = original.name;
  selectTemplate(savedTemplate);
  rules.value = record.instruction ?? defaults;
  mode.value = record.audit.mode!=='manual' && policies[record.audit.mode] ? record.audit.mode : 'hybrid';
  model.checked = record.audit.mode==='manual' ? configured && model.checked : Boolean(record.use_model);
  model.disabled = !configured && !model.checked;
  byId('onlyTemplate').hidden = !template || !rules.value.trim();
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
    if (freshReview || current?.mode==='manual') updateSelection();
    else changed();
  };
}
byId('editRules').onclick = () => {workspace(false); rules.focus();};
byId('retry').onclick = byId('rerun').onclick = () => form.requestSubmit();
byId('localRetry').onclick = () => {
  model.checked=false;
  describeMode();
  resetAnalysis();
  form.requestSubmit();
};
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
  if (controls.disabled || !selected || readOnly || busy || editing) return;
  const reanalyze = repaired && (freshReview || current?.mode==='manual');
  const input = reanalyze ? new File([repaired],selected.name) : selected;
  const invalid = invalidField();
  if (invalid) {
    invalid.closest('article').closest('details').open = true;
    invalid.closest('details').open = true;
    invalid.reportValidity();
    return;
  }
  setBusy(true);
  byId('sidebar').scrollTop=0;
  byId('progress').hidden=false;
  byId('error').hidden = true;
  byId('empty').hidden = true;
  byId('status').textContent = '正在审查并校验报告…';
  byId('result').hidden = byId('audit').hidden = true;
  const data = new FormData();
  retryId ||= crypto.randomUUID?.();
  if (retryId) data.append('request_id', retryId);
  data.append('file', input);
  data.append('instruction', rules.value);
  data.append('mode', mode.value);
  data.append('use_model', model.checked);
  if (model.checked && (!current || reanalyze)) settings.append(data);
  if (template) data.append('template', template);
  if (reanalyze) {
    if (current.mode==='manual') data.append('parent_id',current.version_id);
  } else {
    if (resumeId) data.append('resume_id', resumeId);
    if (current?.version_id) data.append('parent_id', current.version_id);
    for (const [key, entries] of Object.entries({numbers, overrides: choices, decisions, edits})) {
      data.append(key, JSON.stringify(Object.fromEntries(entries)));
    }
  }
  try {
    const record = await request('/api/review', {method: 'POST', body: data});
    retryId = null;
    if (!record.audit.ok && reanalyze) {
      byId('result').hidden=byId('audit').hidden=false;
      byId('status').textContent=baseline.title;
      displayError(record.audit.errors.join('，') || '审查未通过，仍可继续使用当前稿。');
      if (record.audit.calls && model.checked) {
        const offline=add(byId('error'),'button','切换本机规则并重试');
        offline.onclick=byId('localRetry').onclick;
      }
      return;
    }
    if (reanalyze) {
      resetDocument();
      selected=input;
    }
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
    byId('progress').hidden=true;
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
    mode.value = record.audit.mode==='manual'?'hybrid':record.audit.mode;
    render(record);
    return;
  }
  const config = await request('/api/config');
  showComparison();
  defaults = config.instruction;
  rules.value = defaults;
  rules.oninput = resetAnalysis;
  byId('reset').onclick = () => {
    rules.value = defaults;
    resetAnalysis();
  };
  settings = await initModelSettings(config, (values, modelChanged) => {
    configured = values.configured;
    model.dataset.provider = values.provider;
    model.disabled = !configured;
    if (!rendered) mode.value = values.mode;
    if (modelChanged || !rendered) {
      model.checked = values.enabled;
      resetAnalysis();
    }
    describeMode();
    updateSelection();
    updateScope();
  });
  configured = settings.defaults.configured;
  mode.value = settings.defaults.mode;
  model.disabled = !configured;
  model.checked = settings.defaults.enabled;
  model.dataset.provider = settings.defaults.provider;
  updateSelection();
  describeMode();
  model.onchange = () => {
    describeMode();
    resetAnalysis();
  };
  setupHistory({currentVersion: () => current, loadRecord, busy: setBusy, reportError: displayError});
  if (innerWidth<=820) sidebar.hidden=true;
  setBusy(false);
}
initialize().catch(error => {
  workspace(true);
  byId('empty').hidden = true;
  byId('status').textContent = error.message || '加载失败，请检查本地服务。';
});
