import {byId, add, button, request} from './ui.js';
import {blockContent, renderPair, hasDelta, fields, fieldNames, format, names} from './paper.js';
import {initFormat} from './format.js';
import {projectBlock} from './draft.js';

const canvas = byId('canvas');
const views = [...document.querySelectorAll('[data-view]')];
const filters = [...document.querySelectorAll('[data-color]')];
const base = byId('baseVersion');
const only = byId('changesOnly');
const pending = byId('suggestions');
const message = byId('viewerStatus');
const peek = byId('peek');
const errors = byId('viewerError');
const suggestions = new Set(['pending','proposed','blocked']);
const colors = {green:'已修改',yellow:'风险项',red:'待确认'};
const stacks = {past:[],future:[]};
let state, editor, actions, group, hovered, pagesCache, saveId;
let epoch = 0;
let turning = 0;
let zoom = 1;
let view = 'current';
let active = '';
let dirty = false;
let busy = false;
let shift = false;
let savedAnchor;
let findings = [];

function fail(text) {
  errors.hidden = !text;
  errors.textContent = text || '';
}
function key(row) {
  return row.after_id || row.id;
}
function rowFor(target) {
  return state?.blocks.get(target) || state?.rows.find(row=>row.target===target);
}
function available() {
  return state && state.type !== 'example' && !actions.readOnly && !busy && !dirty;
}
function editable() {
  return available() && view==='current';
}
function hasDraft() {
  return stacks.past.length>0;
}
export function snapshot() {
  if (!state || state.type==='example') return null;
  return {digest:state.after?.sha256 || state.sha256, version:state.after?.id, file:state.file};
}
function groupBy(items, field) {
  const result = new Map();
  for (const item of items) {
    if (!result.has(item[field])) result.set(item[field],[]);
    result.get(item[field]).push(item);
  }
  return result;
}
function pendingItems(data) {
  const items=[...(data.audit?.pending || [])];
  // Older audits identify special objects by their position in the original DOCX.
  for (const reason of data.audit?.special_pending || []) {
    const table=reason.match(/^表格 (d+) /);
    const paragraph=reason.match(/^第 (d+) 段 (图片|公式)?/);
    if (table) items.push({id:'@table:'+table[1],reason});
    if (!paragraph || data.before.version!==0) continue;
    const kind={图片:'image',公式:'formula'}[paragraph[2]] || 'paragraph';
    for (const row of data.rows) {
      if (row.before?.paragraph_index===Number(paragraph[1]) && row.before.kind===kind) {
        items.push({id:key(row),reason});
      }
    }
  }
  return groupBy(items,'id');
}
function refreshRows() {
  const reports=groupBy(findings,'id');
  const edits=groupBy(stacks.past,'target');
  for (const row of state.rows) {
    const id=key(row);
    const target=state.audit?.mode==='manual'?id:row.target;
    row.operations=state.operations.get(target) || [];
    const objectNotes=id===target?[]:state.pending.get(id) || [];
    row.questions=[...(reports.get(id)||[]), ...objectNotes, ...(state.pending.get(target)||[]),
      ...row.operations.filter(op=>suggestions.has(op.status))];
    const unresolved=row.questions.some(q=>q.status==='blocked' && !q.depends_on?.length || (!q.status && q.severity!=='yellow'));
    row.color=unresolved?'red':row.questions.length?'yellow':hasDelta(row)?'green':'';
    row.edits=edits.get(id) || [];
    row.current=row.edits.length ? projectBlock(row.after,row.edits) : row.after;
  }
}
function proposal(row) {
  const ops = row.operations.filter(op=>op.status!=='applied' && state.previewIds.has(op.id));
  const changes = ops.filter(op=>['align','bold','size','font','line','after','before','indent','role',
    'header_bold','max_width_cm'].includes(op.field)).map(op=>({field:op.field,value:op.after}));
  return changes.length ? projectBlock(row.after,changes) : row.after;
}
function displayBlock(row) {
  if (view==='original') return row.before;
  if (view==='proposal' && row.after) return row.preview;
  return row.current;
}
function summarize(parent,row,controls=[]) {
  const block = row.after || row.before;
  add(parent,'h2',names[block.kind]+' '+block.index+' · '+(colors[row.color] || '格式对比'));
  if (row.color || !row.edits.length) {
    const questions=row.questions.filter(item=>!controls.includes(item));
    const changes=row.changes.filter(item=>!controls.some(op=>op.status==='applied' && op.field===item.field));
    if (changes.length || questions.length || row.moved || !controls.length) fields(parent,{...row,changes,questions});
  }
  const excerpts=new Set(row.operations.filter(op=>op.status==='applied' && op.selected_text).map(op=>op.selected_text));
  for (const text of excerpts) add(parent,'small','修改选区「'+text.slice(0,80)+'」');
  if (row.edits.length) {
    add(parent,'h2','未保存的调整');
    for (const edit of row.edits) {
      const selection=edit.selected_text ? '「'+edit.selected_text.slice(0,32)+'」' : '';
      add(parent,'p',selection+fieldNames[edit.field]+' → '+format(edit.field,edit.value));
    }
  }
  for (const item of row.questions.filter(q=>q.severity)) {
    const value = prop => format(item.field, item[prop]);
    add(parent,'small','实际 '+value('actual')+' → 预期 '+value('expected')+' · '+item.source);
  }
}
function choiceButtons(parent, items) {
  if (!items.length || !actions.canDecide() || hasDraft() || busy) return;
  const bar=add(parent,'div','');
  bar.className='opActions';
  const approved=items.filter(op=>op.status!=='blocked'||op.depends_on?.length);
  const approve=button(bar,'批准','approve',()=>actions.decide(approved,'approve'));
  approve.disabled=!approved.length;
  button(bar,items[0].status==='applied'?'撤销修改':'拒绝','reject',()=>actions.decide(items,'reject'));
}
function pin(row) {
  const panel=byId('local');
  panel.replaceChildren();
  const head=add(panel,'div','');
  head.className='line';
  add(head,'small',state.audit ? '对比基准 V'+state.before.version+' → V'+state.after.version : '局部对比');
  button(head,'返回','close',actions.back);
  const ops=actions.canDecide() && !hasDraft() ? row.operations.filter(op=>
    suggestions.has(op.status) || op.status==='applied' && row.changes.some(change=>change.field===op.field)) : [];
  summarize(panel,row,ops);
  if (row.before && (hasDelta(row) || row.edits.length)) {
    const original=add(panel,'details','');
    add(original,'summary','查看原文');
    blockContent(original,row.before);
  }
  for (const op of ops) {
    const line=add(panel,'div','');
    line.className='line localOp';
    const status={applied:'已修改',pending:'待审批',blocked:'依赖其他操作',proposed:'建议'}[op.status];
    const label=add(line,'div',fieldNames[op.field] || op.field);
    add(label,'small',status);
    const change=op.status==='applied'?row.changes.find(item=>item.field===op.field):op;
    add(label,'p',changeText(change));
    choiceButtons(line,[op]);
  }
  if (row.operations.length) button(panel,'查看操作与依据 →','audit',()=>actions.audit(row.operations[0].target,true));
  if (state.audit?.rows?.some(item=>item.id===row.target) && state.audit.mode!=='manual') {
    button(panel,'查看段落复核 →','review',()=>actions.audit(row.target,false));
  }
  if (row.questions.some(item=>item.severity)) button(panel,'专项审查结果 →','inspect',actions.inspection);
  actions.local();
}
function selectRow(row,scroll=false,details=false) {
  if (!row) return;
  state.nodes.get(active)?.classList.remove('focusRow');
  active=key(row);
  const node=state.nodes.get(active);
  if (node) {
    node.classList.add('focusRow');
    if (scroll) node.scrollIntoView({block:'center',inline:'nearest'});
  }
  if (details && !busy) pin(row);
  if (scroll && editable()) editor.select(active);
  actions.selection();
  updateCounter();
  highlightOutline();
}
function updateCounter() {
  if (view==='pages') return;
  const index=state.steps.findIndex(row=>key(row)===active);
  byId('counter').textContent=(index<0?'–':index+1)+' / '+state.steps.length;
  byId('navigation').hidden=!state.steps.length;
  for (const id of ['prevChange','nextChange']) byId(id).disabled=!state.steps.length;
}
function drawOutline() {
  const list=byId('outlineList');
  list.replaceChildren();
  const query=byId('outlineSearch').value.trim().toLowerCase();
  const headings=[];
  for (const row of state.visible) {
    const block=displayBlock(row) || row.before;
    if (block.level>0 && !block.toc) {
      while (headings.at(-1)?.level>=block.level) headings.pop();
      const item={level:block.level,count:0};
      headings.push(item);
      if (block.text.toLowerCase().includes(query)) {
        const link=button(list,'','jump',()=>{showTarget(key(row));closeMobileOutline();});
        link.dataset.id=key(row);
        link.title=block.text;
        link.style.paddingLeft=8+13*(block.level-1)+'px';
        add(link,'span',block.number+' '+block.text);
        item.badge=add(link,'small','');
      }
    }
    if (row.questions.length) for (const item of headings) {
      item.count+=row.questions.length;
      if (item.badge) item.badge.textContent=item.count;
    }
  }
  if (!list.children.length) add(list,'small',query?'未找到匹配标题':'未识别到大纲标题');
  highlightOutline();
}
function highlightOutline() {
  const links=byId('outlineList').querySelectorAll('button');
  const activeIndex=state.order.get(active) ?? 0;
  let selected;
  for (const link of links) {
    link.removeAttribute('aria-current');
    if (state.order.get(link.dataset.id)<=activeIndex) selected=link;
  }
  selected?.setAttribute('aria-current','location');
}
function changeText({field,before,after}) {
  if (field==='role' && before===after) return '显式设置'+format(field,after);
  return format(field,before)+' → '+format(field,after);
}
function collectGroups() {
  const groups=new Map();
  for (const row of state.rows) {
    const entries=row.operations.length && !state.before?.version ? row.operations : row.changes;
    for (const op of entries) {
      if (['unchanged','rejected','superseded'].includes(op.status)) continue;
      const id=JSON.stringify([op.field,op.before,op.after,op.source,op.risk,op.status]);
      if (!groups.has(id)) groups.set(id,{op,items:new Set(),rows:new Set()});
      const g=groups.get(id);
      if (op.id) g.items.add(op);
      g.rows.add(row);
    }
  }
  return [...groups.values()].sort((a,b)=>b.rows.size-a.rows.size);
}
function drawGroups() {
  const list=byId('ruleList');
  list.replaceChildren();
  byId('clearGroup').hidden=!group;
  for (const g of state.groups) {
    const {field}=g.op;
    const link=button(list,'','group',()=>{
      if (group===g) return clearGroup();
      group=g;
      if (view==='pages') view='current';
      only.checked=pending.checked=false;
      draw(true);
      const panel=byId('local');
      panel.replaceChildren();
      add(panel,'h2',link.title);
      add(panel,'small',g.rows.size+' 处 · '+(g.op.source || '版本对比'));
      choiceButtons(panel,[...g.items]);
      for (const row of g.rows) {
        const block=row.after || row.before;
        button(panel,block.index+'　'+(block.text || names[block.kind]),'jump',()=>selectRow(row,true,true));
      }
      actions.local();
      selectRow([...g.rows][0],true);
      closeMobileOutline();
    });
    const change=changeText(g.op);
    link.title=(fieldNames[field]||field)+' · '+change;
    const label=add(link,'span',fieldNames[field] || field);
    add(label,'small',change);
    add(link,'b',g.rows.size);
    link.setAttribute('aria-pressed',group===g);
  }
  if (!list.children.length) add(list,'small','审查后可按修改内容定位');
}
function clearGroup() {
  group=null;
  if (!byId('local').hidden) actions.back();
  draw(true);
}
function enabledColors() {
  return new Set(filters.filter(item=>item.getAttribute('aria-pressed')==='true').map(item=>item.dataset.color));
}
function updateMarks() {
  if (!state || view==='pages') return;
  const visible=enabledColors();
  const clean=byId('cleanView').getAttribute('aria-pressed')==='true';
  const minimap=byId('minimap');
  minimap.replaceChildren();
  const counts={green:0,yellow:0,red:0};
  state.steps=[];
  for (const [index,row] of state.visible.entries()) {
    const pair=state.nodes.get(key(row));
    if (row.color) counts[row.color]++;
    const match=!group || group.rows.has(row);
    const marked=!clean && match && visible.has(row.color);
    pair.dataset.mark=marked?row.color:'';
    const marker=pair.querySelector('.marker');
    if (marker) marker.hidden=!marked;
    if (!marked) continue;
    state.steps.push(row);
    const jump=button(minimap,'','jump',()=>selectRow(row,true,true));
    jump.style.top=(index+.5)/state.visible.length*100+'%';
    jump.dataset.mark=row.color;
    jump.title=marker.title;
    jump.tabIndex=-1;
  }
  for (const btn of filters) btn.querySelector('b').textContent=counts[btn.dataset.color];
  updateCounter();
}
function readAnchor() {
  if (!state || view==='pages') return savedAnchor;
  const top=canvas.getBoundingClientRect().top;
  const node=[...state.nodes.values()].find(item=>item.getBoundingClientRect().bottom>top);
  if (node) return {id:node.dataset.block,offset:node.getBoundingClientRect().top-top};
}
function restoreAnchor(anchor) {
  const node=anchor && state.nodes.get(anchor.id);
  if (node) canvas.scrollTop+=node.getBoundingClientRect().top-canvas.getBoundingClientRect().top-anchor.offset;
}
function draw(keep=false) {
  if (!state) return;
  const anchor=keep?readAnchor():null;
  turning++;
  hovered=null;
  peek.hidden=true;
  const split=view==='split' || view==='inline';
  const pages=view==='pages';
  byId('viewer').dataset.layout=split || pages ? view : 'single';
  document.querySelector('[data-view=original]').textContent=state.before?.version ? '基准 V'+state.before.version : '原文';
  byId('marks').hidden=pages;
  byId('columns').hidden=byId('compareTools').hidden=!split;
  byId('pendingOnly').hidden=!state.rows.some(row=>row.questions.length);
  byId('inlineView').textContent=view==='inline'?'并排对比':'行内对比';
  for (const btn of views) {
    const mode=btn.dataset.view;
    btn.hidden=(mode==='pages' && !state.capabilities?.pdf) ||
      (mode==='proposal' && !state.audit?.operations?.some(op=>['pending','proposed'].includes(op.status)));
    btn.disabled=mode!=='current' && (state.type==='upload' || hasDraft());
    btn.setAttribute('aria-pressed',mode===view || (mode==='split' && split));
  }
  base.disabled=hasDraft() || busy;
  canvas.replaceChildren();
  byId('minimap').replaceChildren();
  syncEditor();
  if (pages) return drawPages();
  if (view==='proposal') {
    state.previewIds=new Set();
    for (const op of state.audit.operations) {
      if (actions.choice(op)==='reject') continue;
      const dependencies=op.depends_on || [];
      if (['applied','pending','proposed'].includes(op.status) ||
          op.status==='blocked' && dependencies.length && dependencies.every(id=>state.previewIds.has(id))) {
        state.previewIds.add(op.id);
      }
    }
    for (const row of state.rows) row.preview=row.after && proposal(row);
  }
  state.nodes=new Map();
  const visible=state.rows.filter(row=>split ? (!only.checked || hasDelta(row)) && (!pending.checked || row.questions.length) :
    view==='original' ? row.before : row.current);
  if (view==='original') visible.sort((a,b)=>a.before.index-b.before.index);
  state.visible=visible;
  state.order=new Map(visible.map((row,index)=>[key(row),index]));
  const sheet=add(canvas,'div','');
  sheet.className='diffSheet';
  const fragment=document.createDocumentFragment();
  for (const row of visible) {
    const pair=add(fragment,'div','');
    pair.className='pair';
    pair.dataset.block=key(row);
    pair.dataset.target=row.target;
    pair.classList.toggle('focusRow',key(row)===active);
    pair.classList.toggle('draft',!!row.edits.length);
    if (split) {
      pair.classList.toggle('delta',hasDelta(row));
      renderPair(pair,row,view==='inline');
      pair.onclick=()=>{ if (getSelection().isCollapsed) selectRow(row,false,true); };
    } else {
      const block=displayBlock(row);
      blockContent(pair,block);
      if (block.shading || block.runs.some(run=>run.highlight || run.shading)) pair.classList.add('nativeFill');
    }
    if (row.color) {
      const mark=button(pair,'','details',event=>{event.stopPropagation();selectRow(row,false,true);});
      mark.className='marker';
      mark.title=colors[row.color]+' · '+(row.after || row.before).index+' · 按住 Shift 预览';
      mark.setAttribute('aria-label',mark.title);
    }
    state.nodes.set(key(row),pair);
  }
  sheet.append(fragment);
  if (!visible.length) add(sheet,'div','没有符合条件的内容').className='canvasNote';
  message.textContent=split ? state.rows.filter(hasDelta).length+' 处变化 · 按段落对齐' :
    view==='proposal'?'建议预览 · 仅模拟可展示的格式':visible.length+' 个内容块'+
      (state.type==='upload'?' · 原件预览':' · Shift 悬停对比');
  updateMarks();
  drawOutline();
  drawGroups();
  search(false);
  canvas.scrollTop=0;
  restoreAnchor(anchor);
}

function syncEditor() {
  const draft=hasDraft();
  editor.setEnabled(Boolean(editable()));
  editor.setHistory(draft,!!stacks.future.length);
  byId('draftBar').hidden=!draft;
  byId('draftCount').textContent='草稿 · '+stacks.past.length+' 项未保存';
  byId('saveDraft').disabled=byId('cancelDraft').disabled=busy;
  byId('actualNote').hidden=!dirty;
  byId('savedState').textContent=draft?'未保存':dirty?'待提交':state?.audit?'V'+state.after.version+' · 已保存':'';
  base.disabled=draft || busy;
  for (const item of views) item.disabled=!state || item.dataset.view!=='current' && (draft || state.type==='upload');
  revisionButton();
  actions.lock({draft,busy,dirty,ready:!!snapshot()});
}
function paintEdit(target) {
  saveId=null;
  fail('');
  const row=rowFor(target);
  const pair=state.nodes.get(target);
  if (!row || !pair) return;
  row.edits=stacks.past.filter(change=>change.target===target);
  row.current=row.edits.length?projectBlock(row.after,row.edits):row.after;
  pair.classList.toggle('draft',!!row.edits.length);
  const fragment=document.createDocumentFragment();
  blockContent(fragment,row.current);
  pair.querySelector('.paperText').replaceWith(fragment);
  syncEditor();
  if (!byId('local').hidden) pin(row);
  drawOutline();
}
function undo() {
  if (!editable() || !hasDraft()) return;
  const change=stacks.past.pop();
  stacks.future.push(change);
  paintEdit(change.target);
}
function redo() {
  if (!editable() || !stacks.future.length) return;
  const change=stacks.future.pop();
  stacks.past.push(change);
  paintEdit(change.target);
}
function clearEdits() {
  stacks.past.length=stacks.future.length=0;
  saveId=null;
  editor.reset();
}
byId('cancelDraft').onclick=()=>{
  if (busy || !confirm('放弃这次尚未保存的格式调整？')) return;
  clearEdits();
  fail('');
  refreshRows();
  draw(true);
};
byId('saveDraft').onclick=async()=>{
  if (!editable() || !hasDraft()) return;
  const {digest,version,file}=snapshot();
  const data=new FormData();
  if (version) data.append('parent_id',version);
  else data.append('file',file);
  data.append('digest',digest);
  saveId ||= crypto.randomUUID?.();
  if (saveId) data.append('request_id',saveId);
  data.append('changes',JSON.stringify(stacks.past));
  actions.busy(true);
  byId('saveDraft').textContent='正在校验…';
  fail('');
  try {
    const record=await request('/api/manual',{method:'POST',body:data});
    actions.saved(record);
  } catch (err) {
    fail('未保存，草稿已保留。'+err.message);
  } finally {
    byId('saveDraft').textContent='保存并验证';
    actions.busy(false);
  }
};
function move(direction) {
  if (!state) return;
  if (view==='pages') return drawPages(direction);
  const steps=state.steps;
  if (!steps.length) return;
  const i=steps.findIndex(row=>key(row)===active);
  const index=i<0 ? direction>0?0:steps.length-1 : (i+direction+steps.length)%steps.length;
  selectRow(steps[index],true,true);
}
function setScale(amount) {
  const anchor=readAnchor();
  zoom=Math.max(.75,Math.min(2,amount));
  canvas.style.setProperty('--scale',zoom);
  byId('scale').textContent=Math.round(zoom*100)+'%';
  byId('larger').disabled=zoom>=2;
  byId('smaller').disabled=zoom<=.75;
  if (state && view!=='pages') restoreAnchor(anchor);
}
async function drawPages(direction=0) {
  const id=++turning;
  const url='/api/versions/'+encodeURIComponent(state.after.id)+'/pages';
  byId('navigation').hidden=false;
  fail('');
  try {
    if (!pagesCache) {
      byId('prevChange').disabled=byId('nextChange').disabled=true;
      add(canvas,'div','正在用本机 Word 生成分页预览…').className='canvasNote';
      message.textContent='正在排版';
      const info=await request(url);
      if (turning!==id) return;
      pagesCache={...info,page:1};
    }
    const info=pagesCache;
    info.page=Math.min(info.count,Math.max(1,info.page+direction));
    byId('counter').textContent=info.page+' / '+info.count+' 页';
    byId('nextChange').disabled=info.page===info.count;
    byId('prevChange').disabled=info.page===1;
    const container=document.createElement('div');
    container.className='pdfPages';
    const img=add(container,'img','');
    img.alt='V'+state.after.version+' 第 '+info.page+' 页';
    img.onerror=()=>{ if (id===turning) fail('页面加载失败，请切换到当前稿后重试。'); };
    img.src=url+'?page='+info.page;
    canvas.replaceChildren(container);
    canvas.scrollTop=0;
    message.textContent=info.engine+' · 当前稿实际分页';
  } catch (error) {
    if (id!==turning) return;
    canvas.replaceChildren();
    add(canvas,'div','请切换到当前稿继续审阅。').className='canvasNote';
    fail(error.message);
    message.textContent='分页预览不可用';
  }
}
function revisionButton() {
  const btn=byId('revision');
  btn.hidden=dirty || hasDraft() || !state?.capabilities?.word || state.before.sha256===state.after.sha256;
}
async function downloadRevision() {
  if (!state?.audit || dirty) return;
  const current=epoch;
  const btn=byId('revision');
  const {before,after}=state;
  btn.disabled=true;
  btn.textContent='Word 正在生成修订…';
  fail('');
  try {
    const response=await fetch('/api/versions/'+encodeURIComponent(state.after.id)+'/revisions?base='+encodeURIComponent(state.before.id));
    if (current!==epoch || dirty) return;
    if (!response.ok) throw Error((await response.json()).detail);
    const file=await response.blob();
    if (current!==epoch || dirty) return;
    const link=document.createElement('a');
    link.href=URL.createObjectURL(file);
    link.download='Word修订_V'+before.version+'-V'+after.version+'.docx';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  } catch (err) {
    if (current===epoch) fail(err.message || '生成修订失败，请重试。');
  } finally {
    btn.disabled=false;
    btn.textContent='导出 Word 修订稿';
  }
}


export function showTarget(target) {
  if (!state) return;
  const row=rowFor(target);
  if (!row) return;
  if (view==='pages' || !state.nodes.has(key(row))) {
    view='current';
    draw();
  }
  selectRow(row,true);
}
export function scopeIds(type) {
  const selected=rowFor(active);
  if (!selected?.after) return [];
  if (type==='selection') return [key(selected)];
  if (type!=='chapter') return [];
  const chapter=state.rows.findLast(row=>row.after?.level>0 && !row.after.toc && row.after.index<=selected.after.index);
  return chapter?[key(chapter)]:[];
}
export function scopeText(id) {
  const block=rowFor(id)?.after;
  return block ? (block.text || names[block.kind]).slice(0,55) : '';
}
export function setFindings(items) {
  findings=items;
  if (!state) return;
  if (view!=='current') switchView('current');
  group=null;
  refreshRows();
  draw(true);
  if (items.length) showTarget(items[0].id);
}
export function setDirty(value) {
  dirty=value;
  byId('actualNote').textContent='选择待提交 · 查看并应用 →';
  if (view==='proposal' && state) draw(true);
  else syncEditor();
}
export function setViewerBusy(value) {
  busy=value;
  syncEditor();
}
export function initReader(callbacks) {
  actions=callbacks;
  editor=initFormat({undo,redo,locate:id=>selectRow(rowFor(id),false,true),select:id=>selectRow(rowFor(id)),
    getBlock:id=>rowFor(id)?.current,review:actions.ask,
    apply(change) {
      if (!editable()) return;
      if (stacks.past.length>=500) return fail('一份草稿最多包含 500 项调整，请先保存本批修改。');
      stacks.past.push(change);
      stacks.future.length=0;
      paintEdit(change.target);
    }});
  byId('actualNote').onclick=actions.results;
}
export async function showComparison({audit=null,file=null,baseId=''}={}) {
  const id=++epoch;
  const keep=state && (state.file===file || state.audit && state.audit.document_id===audit?.document_id);
  const anchor=keep?readAnchor():null;
  const priorBase=keep && state.audit?.document_id===audit?.document_id?state.before?.id:'';
  const previous=state;
  turning++;
  fail('');
  clearEdits();
  state=null;
  group=null;
  pagesCache=null;
  if (!keep) active='';
  if (!baseId) {
    view='current';
    savedAnchor=null;
    findings=[];
    dirty=false;
    byId('findings').replaceChildren();
    byId('outlineSearch').value=byId('find').value='';
    byId('findBox').hidden=true;
    only.checked=pending.checked=false;
  } else if (!byId('local').hidden) {
    actions.back();
  }
  byId('sampleTag').hidden=Boolean(file);
  byId('documentName').textContent=file?.name || '校园能源监测与异常预警系统';
  byId('leftLabel').textContent=audit?'对比基准':'修改前';
  byId('rightLabel').textContent='修改后';
  base.hidden=true;
  syncEditor();
  views.forEach(btn=>{btn.disabled=true;btn.hidden=btn.dataset.view==='pages'||btn.dataset.view==='proposal';});
  for (const name of ['outlineList','ruleList','canvas','minimap']) byId(name).replaceChildren();
  add(canvas,'div','正在读取文档…').className='canvasNote';
  message.textContent='';
  try {
    let data;
    if (audit) {
      const root='/api/versions/'+encodeURIComponent(audit.version_id);
      const index=baseId || priorBase || audit.original_version_id;
      const [diff,caps]=await Promise.all([request(root+'/compare?base='+encodeURIComponent(index)),
        request('/api/native').catch(()=>({}))]);
      if (id!==epoch) return;
      data={...diff,capabilities:caps,type:'review',audit,file};
      base.replaceChildren();
      for (const version of [...diff.versions].reverse()) {
        base.add(new Option('V'+version.version+(version.version===0?' · 原件':''),version.version_id));
      }
      base.value=diff.before.id;
      base.hidden=false;
      byId('rightLabel').textContent='当前稿 · V'+diff.after.version;
    } else if (file) {
      const payload=new FormData();
      payload.append('file',file);
      data={...await request('/api/preview',{method:'POST',body:payload}),type:'upload',file};
    } else data={...await request('/api/example'),type:'example'};
    if (id!==epoch) return;
    state=data;
    state.blocks=new Map(data.rows.map(row=>[key(row),row]));
    state.nodes=new Map();
    state.operations=groupBy(audit?.operations || [],'target');
    state.pending=pendingItems(data);
    refreshRows();
    state.groups=collectGroups();
    if (!state.rows.some(row=>row.questions.length)) pending.checked=false;
    draw();
    restoreAnchor(anchor);
    actions.selection();
    return true;
  } catch (err) {
    if (id!==epoch) return;
    if (baseId && previous) {
      state=previous;
      base.value=state.before.id;
      base.hidden=false;
      draw();
      restoreAnchor(anchor);
    } else {
      state=null;
      canvas.replaceChildren();
      add(canvas,'div','预览暂不可用，请检查文档或切换版本。').className='canvasNote';
      syncEditor();
    }
    fail(err.message);
    return false;
  }
}

function switchView(next) {
  if (!state || (hasDraft() && next!=='current')) return;
  const anchor=readAnchor();
  if (next==='pages') savedAnchor=anchor;
  view=next;
  fail('');
  draw();
  if (next!=='pages') restoreAnchor(anchor);
}
function showPeek() {
  peek.hidden=true;
  if (!shift || !hovered?.dataset.mark || !state) return;
  const row=rowFor(hovered.dataset.block);
  if (!row) return;
  peek.replaceChildren();
  summarize(peek,row);
  if (row.before && hasDelta(row)) blockContent(peek,row.before);
  peek.hidden=false;
  const rect=hovered.getBoundingClientRect();
  const height=peek.offsetHeight;
  peek.style.left=Math.min(innerWidth-peek.offsetWidth-8,Math.max(8,rect.left))+'px';
  peek.style.top=Math.max(8,rect.bottom+height+16<innerHeight?rect.bottom+8:rect.top-height-8)+'px';
}
function holding(value) {
  shift=value;
  canvas.classList.toggle('showMarks',value);
  showPeek();
}
function search(jump=true) {
  if (!state || view==='pages') return;
  const query=byId('find').value.trim().toLowerCase();
  state.found=[];
  state.match=-1;
  for (const [id,pair] of state.nodes) {
    const match=query && pair.textContent.toLowerCase().includes(query);
    pair.classList.toggle('match',!!match);
    if (match) state.found.push(id);
  }
  byId('matchesText').textContent=query?state.found.length+' 处':'';
  byId('findPrev').disabled=byId('findNext').disabled=!state.found.length;
  if (jump && state.found.length) nextMatch(1);
}
function nextMatch(direction) {
  if (!state?.found?.length) return;
  const size=state.found.length;
  state.match=(state.match+direction+size)%size;
  showTarget(state.found[state.match]);
  byId('matchesText').textContent=(state.match+1)+' / '+size;
}
function toggleOutline(open) {
  byId('navigationPanel').hidden=!open;
  byId('toggleOutline').setAttribute('aria-pressed',open);
}
function closeMobileOutline() {
  if (innerWidth<1100) toggleOutline(false);
}
closeMobileOutline();
byId('closeOutline').onclick=()=>toggleOutline(false);
byId('toggleOutline').onclick=()=>toggleOutline(byId('navigationPanel').hidden);
byId('outlineSearch').oninput=()=>{if(state) drawOutline();};
byId('clearGroup').onclick=clearGroup;
byId('revision').onclick=downloadRevision;
base.onchange=()=>{if (state && !busy && !hasDraft()) showComparison({audit:state.audit,file:state.file,baseId:base.value});};
only.onchange=()=>{if (only.checked) pending.checked=false;draw();};
pending.onchange=()=>{if (pending.checked) only.checked=false;draw();};
views.forEach(btn=>btn.onclick=()=>switchView(btn.dataset.view));
byId('inlineView').onclick=()=>switchView(view==='inline'?'split':'inline');
for (const btn of [...filters,byId('cleanView')]) btn.onclick=()=>{
  btn.setAttribute('aria-pressed',btn.getAttribute('aria-pressed')!=='true');
  if (btn.id!=='cleanView') byId('cleanView').setAttribute('aria-pressed','false');
  updateMarks();
};
byId('openSearch').onclick=()=>{
  if (view==='pages') switchView('current');
  byId('findBox').hidden=false;
  byId('find').focus();
};
byId('find').oninput=()=>search();
byId('find').onkeydown=e=>{if (e.key==='Enter') nextMatch(e.shiftKey?-1:1);};
byId('findPrev').onclick=()=>nextMatch(-1);
byId('findNext').onclick=()=>nextMatch(1);
byId('findClose').onclick=()=>{
  byId('findBox').hidden=true;
  byId('find').value='';
  search();
};
byId('nextChange').onclick=()=>move(1);
byId('prevChange').onclick=()=>move(-1);
byId('larger').onclick=()=>setScale(zoom+.125);
byId('smaller').onclick=()=>setScale(zoom-.125);
byId('scale').onclick=()=>setScale(1);
canvas.addEventListener('pointerover',event=>{
  hovered=event.target.closest('.pair');
  showPeek();
});
canvas.addEventListener('pointerleave',()=>{hovered=null;peek.hidden=true;});
canvas.addEventListener('scroll',()=>{hovered=null;peek.hidden=true;});
canvas.addEventListener('click',event=>{
  if (editable() || !state || event.target.closest('button') || !getSelection().isCollapsed) return;
  const pair=event.target.closest('.pair');
  if (pair) selectRow(rowFor(pair.dataset.block));
});
document.addEventListener('keydown',event=>{
  if (event.key==='Escape') byId('findClose').click();
  if (event.key==='Shift' && !event.repeat) holding(true);
  if (!(event.ctrlKey || event.metaKey) || byId('versions').open) return;
  const key=event.key.toLowerCase();
  if (key==='f') {event.preventDefault();byId('openSearch').click();return;}
  if (key==='s' && hasDraft()) {event.preventDefault();byId('saveDraft').click();return;}
  if (!editable() || event.target.closest('input,select,textarea') || !['z','y'].includes(key)) return;
  event.preventDefault();
  if (key==='y' || event.shiftKey) redo();
  else undo();
});
document.addEventListener('keyup',event=>{if(event.key==='Shift') holding(false);});
window.addEventListener('blur',()=>holding(false));
window.addEventListener('beforeunload',event=>{
  if (dirty || hasDraft()) {event.preventDefault();event.returnValue='';}
});
