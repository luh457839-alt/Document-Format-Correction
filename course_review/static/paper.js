import {add, issueLabels, roleName, ruleValue} from './ui.js';

const statusNames = {pending:'待审批', blocked:'受限', proposed:'建议', rejected:'已拒绝'};
export const fieldNames = {...issueLabels, color:'字体颜色', shading:'底纹', highlight:'原生高亮', underline:'下划线', text:'文本', role:'层级', style:'样式', italic:'斜体', vertical:'上下标',
  height_cm:'高度', image:'图片内容', line_rule:'行距类型', max_width_cm:'图片宽度'};
export const names = {paragraph:'段落', code:'代码', image:'图片', formula:'公式', table:'表格'};

const highlights = {darkYellow:'#808000',darkGreen:'#008000',green:'#00ff00',darkCyan:'#008080',
  darkBlue:'#000080',darkGray:'#808080',lightGray:'#c0c0c0',darkMagenta:'#800080',darkRed:'#800000'};

export function format(field, value) {
  if (value == null || value === '') return '无';
  if (field==='numbering' && Array.isArray(value) && value.every(Number.isInteger)) return value.join('.');
  if (Array.isArray(value)) return value.length > 3 || value.some(Array.isArray) ? '多种格式' : value.map(v=>format(field,v)).join(' / ');
  if (field === 'role') return roleName(value) || String(value);
  if (field === 'style') return String(value).replace(/^Heading (\d)$/, '标题 $1').replace(/^Normal$/, '正文');
  if (field === 'image') return '图像 ' + value.slice(0,6);
  if (field === 'height_cm') return Number(value.toFixed(2)) + ' 厘米';
  if (field === 'text') return value.length > 40 ? value.slice(0,40) + '…' : value;
  if (field === 'vertical') return {superscript:'上标', subscript:'下标', baseline:'基线'}[value] || value;
  if (field === 'line_rule') return {exact:'固定值', auto:'自动', atLeast:'最小值'}[value] || value;
  if (typeof value === 'object') return JSON.stringify(value);
  if (typeof value === 'number') value = Number(value.toFixed(2));
  return ruleValue(field,value);
}

function runStyle(span, run) {
  span.dataset.fragment = '';
  if (run.highlight) span.style.backgroundColor = highlights[run.highlight] || run.highlight;
  else if (run.shading) span.style.backgroundColor = '#' + run.shading;
  if (run.color) span.style.color = '#' + run.color;
  if (run.underline) span.style.textDecoration = 'underline';
  if (run.font) span.style.fontFamily = '"' + run.font.replace(/["\\]/g,'') + '", "Microsoft YaHei", sans-serif';
  if (run.size) span.style.fontSize = 'calc(var(--scale) * ' + run.size * 4 / 3 + 'px)';
  span.style.fontWeight = run.bold ? 700 : 400;
  if (run.italic) span.style.fontStyle = 'italic';
  if (run.vertical === 'superscript' || run.vertical === 'subscript') {
    span.style.verticalAlign = run.vertical === 'superscript' ? 'super' : 'sub';
    span.style.fontSize = '.75em';
  }
}

function renderRuns(parent, runs, interval) {
  let start = 0;
  for (const run of runs) {
    const to = start + run.text.length;
    const span = add(parent,'span','');
    runStyle(span,run);
    if (interval && interval[0] < to && interval[1] > start) {
      const a = Math.max(start,interval[0])-start;
      const b = Math.min(to,interval[1])-start;
      span.append(run.text.slice(0,a));
      add(span,'mark',run.text.slice(a,b));
      span.append(run.text.slice(b));
    } else span.textContent = run.text;
    start = to;
  }
}

function textDelta(before, after) {
  if (!before || !after || before.text === after.text) return {};
  let start = 0;
  let end = 0;
  const a = before.text, b = after.text;
  while (start < Math.min(a.length,b.length) && a[start] === b[start]) start++;
  while (end < Math.min(a.length,b.length)-start && a.at(-1-end) === b.at(-1-end)) end++;
  return {before:[start,a.length-end],after:[start,b.length-end]};
}

function renderTable(value,block) {
  const table=add(value,'table','');
  table.style.marginInline={center:'auto',right:'auto 0',left:'0 auto'}[block.align];
  const widths=block.column_widths || [];
  const total=widths.reduce((sum,width)=>sum+width,0);
  if (total) {
    const columns=add(table,'colgroup','');
    for (const width of widths) add(columns,'col','').style.width=width/total*100+'%';
  }
  for (const [i,cells] of block.cells.entries()) {
    const tr=add(table,'tr','');
    cells.forEach((text,j)=>{
      const layout=block.cell_layout?.[i]?.[j];
      if (layout?.rows===0) return;
      const td=add(tr,'td','');
      const runs=block.cell_runs?.[i]?.[j];
      if (!layout) {
        if (runs?.length) renderRuns(td,runs);
        else td.textContent=text;
        return;
      }
      td.rowSpan=layout.rows;
      td.colSpan=layout.columns;
      if (layout.shading) td.style.backgroundColor='#'+layout.shading;
      for (const {align,start,count} of layout.paragraphs) {
        const paragraph=add(td,'div',count?'':'\u00a0');
        paragraph.style.textAlign=align==='both'?'justify':align;
        renderRuns(paragraph,runs.slice(start,start+count));
      }
      if (text.endsWith('〔嵌套表格〕')) add(td,'small','〔嵌套表格〕');
    });
  }
}

function renderFormula(value,block) {
  const divider=block.runs.findLastIndex(run=>run.text==='\t');
  if (divider<1 || divider===block.runs.length-1) return renderRuns(value,block.runs);
  value.classList.add('numberedFormula');
  const start=block.runs[0].text==='\t'?1:0;
  renderRuns(add(value,'div',''),block.runs.slice(start,divider));
  renderRuns(add(value,'div',''),block.runs.slice(divider+1));
}

export function blockContent(parent, block, interval) {
  const value = add(parent,'div','');
  value.className = 'paperText ' + block.kind;
  value.style.textAlign = block.align === 'both' ? 'justify' : block.align;
  const scale = points => 'calc(var(--scale) * ' + points + 'pt)';
  if (block.shading) value.style.backgroundColor = '#' + block.shading;
  if (block.size) value.style.fontSize = scale(block.size);
  value.style.lineHeight = block.line_rule === 'exact' ? scale(block.line * 12) : Math.max(1,block.line || 1.2);
  if (block.indent) value.style.textIndent = scale(block.indent);
  value.style.paddingBlock = scale(block.before || 0) + ' ' + scale(block.after || 0);
  if (block.automatic) value.style.paddingLeft = scale(18 * (1 + block.list_level));
  if (block.kind === 'image') {
    if (!block.src) return add(value,'span',block.alt || '图片 · 请在分页预览中查看');
    const image = document.createElement('img');
    image.alt = block.alt || '文档插图';
    image.loading = 'lazy';
    image.src = block.src;
    image.style.width = Math.min(100,(block.width_cm || 16)/16*100) + '%';
    value.append(image);
  } else if (block.kind === 'table') {
    renderTable(value,block);
  } else if (block.kind==='formula' && block.number_align==='right') {
    renderFormula(value,block);
  } else {
    if (block.number) add(value,'span',block.number+' ').className = 'autoNumber';
    if (block.runs?.length) renderRuns(value, block.runs, interval);
    else value.append(block.text || '\u00a0');
  }
}

export function hasDelta(row) {
  return row.moved || row.changes.length > 0;
}

function renderCell(pair, row, side, delta) {
  const block = row[side];
  const cell = add(pair, 'div', '');
  cell.className = 'paperCell ' + side;
  if (!block) {
    cell.classList.add('missing');
    return;
  }
  const different = hasDelta(row);
  const sign = side === 'before' ? '−' : '+';
  const gutter = add(cell,'div','');
  gutter.className = 'gutter';
  add(gutter,'span',block.index);
  if (different) add(gutter,'b',sign);
  const body = add(cell,'div','');
  body.className='cellBody';
  blockContent(body,block,delta[side]);
  if (row.moved) add(body,'small','位置 ' + row.before.index + ' → ' + row.after.index).className='move';
  if (side === 'after' && row.questions.length) {
    add(body,'span',row.questions.length+' 项待处理').className='pendingBadge';
  }
}


export function renderPair(pair,row,inline) {
  const delta = textDelta(row.before,row.after);
  if (!inline || hasDelta(row)) renderCell(pair,row,'before',delta);
  renderCell(pair,row,'after',delta);
}

export function fields(parent,row) {
  const changes = add(parent,'div','');
  changes.className='fieldDiffs';
  for (const item of row.changes) {
    const field = add(changes,'span','');
    add(field,'b',fieldNames[item.field] || item.field);
    add(field,'del',format(item.field,item.before));
    field.append(' → ');
    add(field,'ins',format(item.field,item.after));
  }
  if (row.moved) add(changes,'span','位置 ' + row.before.index + ' → ' + row.after.index);
  if (!hasDelta(row) && !row.questions.length) add(changes,'span','两个版本的这段内容一致');
  if (row.questions.length) {
    const line=add(parent,'div','');
    line.className='reviewLine';
    for (const item of row.questions) {
      const text = item.reason || (fieldNames[item.field] || item.field) + ' ' + format(item.field,item.before) + ' → ' + format(item.field,item.after);
      add(line,'span',(statusNames[item.status] || (item.severity==='yellow'?'需复核':'待确认'))+' · '+text);
    }
  }
}
