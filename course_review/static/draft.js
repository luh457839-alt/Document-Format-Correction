export const characterFields = ['font', 'size', 'bold', 'italic', 'underline'];

export function canChange(block, field, range) {
  if (!block || range?.invalid || block.toc || block.protected) return false;
  if (block.kind === 'image') return ['align', 'max_width_cm'].includes(field);
  if (block.kind === 'table') return ['align', 'header_bold', 'font', 'size'].includes(field);
  if (block.kind !== 'paragraph' || block.editable === false) return false;
  if (block.automatic && (field === 'role' || field === 'indent')) return false;
  if (field === 'role' && block.runs?.some(run => run.link || run.math ||
      (run.plain && run.vertical === 'baseline' && !run.selectable))) return false;
  if (!characterFields.includes(field)) return ['align', 'role', 'indent', 'before', 'after', 'line'].includes(field);
  if (block.selectable === false) return false;
  if (!range) return true;
  if (block.spans) return block.spans.some(span => span.start <= range.start && range.end <= span.end);
  return !block.runs?.some(run => run.selectable === false && run.start < range.end && run.end > range.start);
}

function paint(run, {field, value}) {
  run[field] = value;
  if (field === 'font') run.fonts = [value];
}

// Split at both edit and protection boundaries. Offsets match Python's Unicode code points.
function projectRuns(block, changes) {
  const chars = Array.from(block.text);
  const cuts = new Set();
  for (const span of block.spans || []) {
    cuts.add(span.start);
    cuts.add(span.end);
  }
  for (const change of changes) {
    if (change.start == null) continue;
    cuts.add(change.start);
    cuts.add(change.end);
  }
  const edges = [...cuts].sort((a, b) => a - b);
  const result = [];
  let start = 0;
  let edge = 0;
  let spanIndex = 0;
  for (const run of block.runs) {
    const stop = start + Array.from(run.text).length;
    if (!run.text) result.push(run);
    while (start < stop) {
      while (edges[edge] <= start) edge++;
      const end = Math.min(stop, edges[edge] ?? stop);
      let selectable = run.selectable !== false;
      if (block.spans) {
        while (block.spans[spanIndex]?.end <= start) spanIndex++;
        const span = block.spans[spanIndex];
        selectable = Boolean(span && span.start <= start && span.end >= end);
      }
      const piece = {...run, text: chars.slice(start, end).join(''), start, end, selectable};
      if (selectable) {
        for (const change of changes) {
          if (change.start == null || (change.start <= start && end <= change.end)) paint(piece, change);
        }
      }
      result.push(piece);
      start = end;
    }
  }
  return result;
}

function projectTable(block, changes) {
  for (const change of changes) {
    const {field, value} = change;
    block[field] = value;
    if (field === 'align') continue;
    for (const [index, cells] of (block.cell_runs || []).entries()) {
      if (field === 'header_bold' && index && !block.header_rows?.includes(index)) continue;
      for (const cell of cells) {
        for (const run of cell) {
          if (run.link || run.math || !run.text.trim()) continue;
          if (field === 'header_bold') run.bold = value;
          else paint(run, change);
        }
      }
    }
  }
  if (block.cell_runs) block.runs = block.cell_runs.flat(2);
}

export function projectBlock(block, changes = []) {
  const next = structuredClone(block);
  const allowed = changes.filter(change => canChange(block, change.field, change.start == null ? null : change));
  if (!allowed.length) return next;
  if (block.kind === 'table') {
    projectTable(next, allowed);
    return next;
  }
  if (block.kind === 'image') {
    const properties = Object.fromEntries(allowed.map(change => [change.field, change.value]));
    Object.assign(next, properties);
    if (block.width_cm > next.max_width_cm) {
      next.width_cm = next.max_width_cm;
      if (block.height_cm) next.height_cm = block.height_cm * next.width_cm / block.width_cm;
    }
    return next;
  }
  const inline = [];
  for (const change of allowed) {
    const {field, value} = change;
    if (characterFields.includes(field)) {
      inline.push(change);
      if (change.start == null) next[field] = value;
    } else if (field === 'role') {
      next.level = value;
      next.style = value ? 'Heading ' + value : 'Normal';
      next.outline = value > 0;
    } else {
      next[field] = value;
      if (field === 'line') next.line_rule = 'auto';
    }
  }
  if (inline.length && next.runs?.length) next.runs = projectRuns(next, inline);
  return next;
}
