import {canChange, characterFields} from './draft.js';

const alignments = {left: '左对齐', center: '居中', right: '右对齐', both: '两端对齐'};
const fontNames = ['宋体', '黑体', '仿宋', '楷体', '微软雅黑', '等线', '华文中宋', '方正小标宋简体',
  'Times New Roman', 'Calibri', 'Arial', 'Cambria', 'Consolas'];
const sizes = [5, 7.5, 9, 10, 10.5, 11, 12, 14, 15, 16, 18, 20, 22, 24, 26, 28, 32, 36, 42, 48, 72];
const sizesCN = {9: '小五', 10.5: '五号', 12: '小四', 14: '四号', 15: '小三', 16: '三号',
  18: '小二', 22: '二号', 24: '小一', 26: '一号', 36: '小初', 42: '初号'};
const kinds = {paragraph: '段落', table: '表格', image: '图片', formula: '公式', code: '代码'};
const numeric = {
  size: ['字号（磅）', 5, 96, 0.5], line: ['行距（倍）', 0.5, 5, 0.025],
  indent: ['首行缩进（磅）', 0, 240, 0.05], before: ['段前（磅）', 0, 240, 0.05],
  after: ['段后（磅）', 0, 240, 0.05], max_width_cm: ['图片最大宽度（厘米）', 0.01, 100, 'any']
};

function add(parent, tag, text = '') {
  const item = document.createElement(tag);
  item.textContent = text;
  parent.append(item);
  return item;
}

// Only document text counts. Word's generated list numbers and UI badges have no offsets.
function fragments(root) {
  return [...root.querySelectorAll('[data-fragment]')];
}

function offsetAt(root, node, offset) {
  const range = document.createRange();
  range.selectNodeContents(root);
  range.setEnd(node, offset);
  const text = fragments(range.cloneContents()).map(part => part.textContent).join('');
  return Array.from(text).length;
}

function domPoint(root, offset) {
  for (const part of fragments(root)) {
    const walker = document.createTreeWalker(part, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const chars = Array.from(walker.currentNode.data);
      if (offset <= chars.length) return [walker.currentNode, chars.slice(0, offset).join('').length];
      offset -= chars.length;
    }
  }
  return null;
}

function currentValue(block, field, range) {
  if (!block) return null;
  if (field === 'role') return block.level;
  if (field === 'max_width_cm') return block.max_width_cm ?? block.width_cm;
  if (characterFields.includes(field) && block.kind === 'paragraph' && block.runs?.length) {
    const values = new Set();
    for (const run of block.runs) {
      if (range && (run.end <= range.start || run.start >= range.end)) continue;
      if (run.selectable === false && !range) continue;
      values.add(run[field] ?? block[field]);
    }
    if (values.size > 1) return null;
    if (values.size) return values.values().next().value;
  }
  return block[field];
}

export function initFormat(callbacks) {
  const bar = document.getElementById('formatBar');
  const canvas = document.getElementById('canvas');
  const menu = add(document.body, 'div');
  menu.id = 'formatMenu';
  menu.hidden = true;
  menu.setAttribute('role', 'group');
  menu.setAttribute('aria-label', '文档操作');
  const caret = document.createElement('span');
  caret.id = 'formatCaret';
  caret.setAttribute('aria-hidden', 'true');
  let enabled = false;
  let target = '';
  let root = null;
  let selection = null;
  let cursor = null;
  let canUndo = false;
  let canRedo = false;
  const activeBlock = () => target && callbacks.getBlock(target);
  const value = field => currentValue(activeBlock(), field, selection);
  const allowed = field => enabled && canChange(activeBlock(), field, selection);
  const findRoot = id => canvas.querySelector('.pair[data-block="' + CSS.escape(id) + '"] .paperText');
  const inside = node => bar.contains(node) || menu.contains(node);

  function button(parent, text, label, action) {
    const control = add(parent, 'button', text);
    control.type = 'button';
    control.title = label;
    control.setAttribute('aria-label', label);
    control.onclick = () => {
      menu.hidden = true;
      action();
    };
    return control;
  }

  function change(field, next) {
    if (!allowed(field)) return;
    const item = {target, field, value: next};
    if (selection && characterFields.includes(field) && activeBlock().kind === 'paragraph') {
      item.start = selection.start;
      item.end = selection.end;
      item.selected_text = selection.text;
    }
    callbacks.apply(item);
    update();
  }

  function toggle(parent, field, text, label) {
    const control = button(parent, text, label, () => change(field, value(field) !== true));
    control.dataset.field = field;
    return control;
  }

  function align(parent, alignment) {
    const control = button(parent, '', alignments[alignment], () => change('align', alignment));
    control.dataset.field = 'align';
    control.dataset.align = alignment;
    for (let i = 0; i < 4; i++) add(control, 'i');
  }

  function selectField(field, label, options) {
    const control = add(bar, 'select');
    control.title = label;
    control.setAttribute('aria-label', label);
    control.dataset.field = field;
    control.add(new Option(label, ''));
    control.options[0].disabled = true;
    options.forEach((option, index) => control.add(new Option(option, field === 'role' ? index : option)));
    control.onchange = () => change(field, field === 'role' ? Number(control.value) : control.value);
    return control;
  }

  function numberField(parent, field) {
    const [label, min, max, step] = numeric[field];
    const input = add(parent, 'input');
    input.dataset.field = field;
    Object.assign(input, {type: 'number', title: label, min, max, step, placeholder: field === 'size' ? '字号' : ''});
    input.setAttribute('aria-label', label);
    let editingTarget;
    input.onfocus = () => { editingTarget = target; };
    input.onkeydown = event => {
      if (event.key === 'Escape') {
        input.value = value(field) ?? '';
        input.blur();
      }
      if (event.key === 'Enter') {
        event.preventDefault();
        if (input.reportValidity()) input.blur();
      }
    };
    input.onchange = () => {
      if (editingTarget === target && input.value && input.reportValidity()) {
        menu.hidden = true;
        change(field, input.valueAsNumber);
      } else input.value = value(field) ?? '';
    };
    return input;
  }

  bar.replaceChildren();
  const undo = button(bar, '↶', '撤销 Ctrl+Z', () => callbacks.undo());
  const redo = button(bar, '↷', '重做 Ctrl+Y', () => callbacks.redo());
  undo.dataset.command = 'undo';
  redo.dataset.command = 'redo';
  selectField('role', '样式', ['正文', '标题 1', '标题 2', '标题 3']);
  const fonts = selectField('font', '字体', fontNames);
  const size = numberField(bar, 'size');
  const presets = add(bar, 'datalist');
  presets.id = 'formatSizes';
  for (const pt of sizes) presets.append(new Option(sizesCN[pt] || '', pt));
  size.setAttribute('list', presets.id);
  const emphasis = add(bar, 'div');
  emphasis.className = 'fmtGroup';
  toggle(emphasis, 'bold', 'B', '加粗 Ctrl+B');
  toggle(emphasis, 'italic', 'I', '斜体 Ctrl+I');
  toggle(emphasis, 'underline', 'U', '下划线 Ctrl+U');
  const alignment = add(bar, 'div');
  alignment.className = 'fmtGroup';
  for (const key of Object.keys(alignments)) align(alignment, key);
  const more = button(bar, '•••', '更多格式与审查', () => {
    const rect = more.getBoundingClientRect();
    showMenu(rect.right - 240, rect.bottom + 4);
  });
  more.dataset.command = 'more';
  const status = add(bar, 'span');
  status.className = 'fmtStatus';
  status.setAttribute('role', 'status');

  function update() {
    const block = activeBlock();
    undo.disabled = !enabled || !canUndo;
    redo.disabled = !enabled || !canRedo;
    more.disabled = !enabled || !block;
    const font = value('font');
    if (font && ![...fonts.options].some(option => option.value === font)) fonts.add(new Option(font, font));
    for (const control of bar.querySelectorAll('[data-field]')) {
      const {field, align} = control.dataset;
      const current = value(field);
      control.disabled = !allowed(field) || (align === 'both' && block?.kind !== 'paragraph');
      if (control.tagName === 'BUTTON') {
        control.setAttribute('aria-pressed', String(align ? current === align : current === true));
      } else if (control !== document.activeElement) control.value = current ?? '';
    }
    let text = enabled ? '点击段落或选中文字' : '只读预览';
    if (block) {
      text = (kinds[block.kind] || '内容块') + ' ' + (block.index || '');
      if (selection?.invalid) text = '请在同一段内选择';
      else if (!allowed('align') || (selection && !allowed('font'))) text = '受保护内容';
      else if (selection) text = '已选 ' + (selection.end - selection.start) + ' 字';
    }
    status.textContent = status.title = text;
  }

  function placeCaret() {
    caret.remove();
    if (!root || cursor == null || selection || !enabled) return;
    const point = domPoint(root, cursor);
    if (!point) return;
    const range = document.createRange();
    range.setStart(...point);
    range.collapse(true);
    const rect = range.getBoundingClientRect();
    if (!rect.height) return;
    const cell = root.closest('.pair');
    const bounds = cell.getBoundingClientRect();
    caret.style.left = rect.left - bounds.left + 'px';
    caret.style.top = rect.top - bounds.top + 'px';
    caret.style.height = rect.height + 'px';
    cell.append(caret);
  }

  function restore() {
    if (!enabled || !target) return;
    root = findRoot(target);
    if (!root) return;
    if (selection && !selection.invalid) {
      const {start, end, text} = selection;
      const a = domPoint(root, start);
      const b = domPoint(root, end);
      if (a && b && Array.from(activeBlock()?.text || '').slice(start, end).join('') === text) {
        window.getSelection().setBaseAndExtent(...a, ...b);
      } else selection = null;
    }
    placeCaret();
    update();
  }

  function activate(id, notify) {
    if (target !== id) {
      caret.remove();
      cursor = selection = null;
      target = id;
    }
    root = target ? findRoot(target) : null;
    update();
    if (notify && id) callbacks.select?.(id);
  }

  function selectionChanged() {
    if (!enabled || !root) return;
    const native = window.getSelection();
    if (!native.rangeCount || native.isCollapsed) return;
    const range = native.getRangeAt(0);
    if (!root.contains(range.startContainer) && !root.contains(range.endContainer)) return;
    cursor = null;
    caret.remove();
    selection = {invalid: true};
    if (root.contains(range.startContainer) && root.contains(range.endContainer)) {
      if (activeBlock()?.kind === 'table') {
        selection = null;
      } else {
        const start = offsetAt(root, range.startContainer, range.startOffset);
        const end = offsetAt(root, range.endContainer, range.endOffset);
        const text = Array.from(activeBlock()?.text || '').slice(start, end).join('');
        if (text && text === range.toString()) selection = {start, end, text};
      }
    }
    update();
  }

  function onPointer(event) {
    if (!enabled || event.target.closest('button,input,select,a')) return;
    const pair = event.target.closest('.pair[data-block]');
    if (!pair) return;
    if (event.shiftKey && root) return;
    const keep = event.button === 2 && target === pair.dataset.block && selection;
    if (!keep) {
      if (event.button === 2) window.getSelection().removeAllRanges();
      selection = cursor = null;
      caret.remove();
    }
    activate(pair.dataset.block, true);
  }

  function onClick(event) {
    if (!enabled || !root || !root.contains(event.target)) return;
    if (!window.getSelection().isCollapsed) {
      selectionChanged();
      return;
    }
    selection = null;
    if (activeBlock()?.kind === 'paragraph') {
      const {clientX: x, clientY: y} = event;
      const position = document.caretPositionFromPoint?.(x, y);
      const range = position ? null : document.caretRangeFromPoint?.(x, y);
      const node = position?.offsetNode || range?.startContainer;
      const offset = position?.offset ?? range?.startOffset;
      if (node && root.contains(node)) {
        cursor = offsetAt(root, node, offset);
        window.getSelection().collapse(node, offset);
      }
    }
    placeCaret();
    update();
  }

  function showMenu(x, y) {
    const block = activeBlock();
    if (!enabled || !block) return;
    menu.replaceChildren();
    add(menu, 'strong', status.textContent);
    function command(name, label, handler) {
      const item = button(menu, label, label, handler);
      item.dataset.command = name;
      return item;
    }
    const copy = selection?.text || (selection?.invalid ? window.getSelection().toString() : block.text);
    if (copy) command('copy', selection ? '复制选中文字' : '复制内容', async () => {
      try {
        await navigator.clipboard.writeText(copy);
        status.textContent = '已复制';
      } catch {
        status.textContent = '请选中文字后按 Ctrl+C';
      }
    });
    if (allowed('bold')) {
      const tools = add(menu, 'div');
      tools.className = 'fmtGroup';
      for (const [key, label] of [['bold', '加粗'], ['italic', '斜体'], ['underline', '下划线']]) {
        const control = toggle(tools, key, label, label);
        control.setAttribute('aria-pressed', String(value(key) === true));
      }
    }
    if (allowed('align')) {
      const tools = add(menu, 'div');
      tools.className = 'fmtGroup';
      for (const key of Object.keys(alignments)) {
        if (key === 'both' && block.kind !== 'paragraph') continue;
        align(tools, key);
        tools.lastElementChild.setAttribute('aria-pressed', String(value('align') === key));
      }
    }
    if (block.kind === 'table') {
      const text = block.header_bold ? '取消表头加粗' : '表头加粗';
      toggle(menu, 'header_bold', text, text);
    }
    const measures = block.kind === 'image' ? ['max_width_cm'] : ['size', 'line', 'indent', 'before', 'after'];
    for (const field of measures) {
      if (!allowed(field)) continue;
      const label = add(menu, 'label', numeric[field][0]);
      const input = numberField(label, field);
      input.value = value(field) ?? '';
    }
    command('review', block.kind === 'paragraph' ? '审查此段' : '审查此对象', () => callbacks.review([target]));
    command('locate', '查看修改', () => callbacks.locate(target));
    menu.hidden = false;
    menu.style.left = Math.max(6, Math.min(x, window.innerWidth - menu.offsetWidth - 8)) + 'px';
    menu.style.top = Math.max(6, Math.min(y, window.innerHeight - menu.offsetHeight - 8)) + 'px';
  }

  function context(event) {
    if (!enabled || event.target.closest('a,button,input,select')) return;
    const pair = event.target.closest('.pair[data-block]');
    if (!pair) return;
    event.preventDefault();
    if (target !== pair.dataset.block) activate(pair.dataset.block, true);
    selectionChanged();
    showMenu(event.clientX, event.clientY);
  }

  function shortcut(event) {
    if (!enabled || !target || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
    const activeSelection = event.target === document.body && canvas.contains(window.getSelection()?.anchorNode);
    if (!canvas.contains(event.target) && !activeSelection) return;
    const key = event.key.toLowerCase();
    const weight = {b: 'bold', i: 'italic', u: 'underline'}[key];
    const align = {l: 'left', e: 'center', r: 'right', j: 'both'}[key];
    const line = {'1': 1, '2': 2, '5': 1.5}[key];
    if (!weight && !align && !line) return;
    event.preventDefault();
    if (weight) change(weight, value(weight) !== true);
    if (line) change('line', line);
    if (align && (align !== 'both' || activeBlock()?.kind === 'paragraph')) change('align', align);
  }

  function reset() {
    menu.hidden = true;
    target = '';
    selection = root = cursor = null;
    caret.remove();
    update();
  }

  // The viewer redraws fragments after edits. Restore only inside the same block.
  new MutationObserver(records => {
    if (target && (!root?.isConnected || records.some(record => root.contains(record.target)))) restore();
  }).observe(canvas, {childList: true, subtree: true, characterData: true});
  canvas.addEventListener('pointerdown', onPointer);
  canvas.addEventListener('click', onClick);
  canvas.addEventListener('contextmenu', context);
  document.addEventListener('keydown', shortcut);
  canvas.addEventListener('scroll', () => { menu.hidden = true; });
  document.addEventListener('selectionchange', selectionChanged);
  document.addEventListener('pointerdown', event => {
    // An input's change event must use the prior target and range, even on a direct click elsewhere.
    const focused = document.activeElement;
    if (focused !== event.target && inside(focused) && focused.matches('input')) focused.blur();
    if (!menu.contains(event.target)) menu.hidden = true;
    if (!inside(event.target) && !canvas.contains(event.target)) {
      caret.remove();
      cursor = selection = null;
      update();
    }
  }, true);
  document.addEventListener('mousedown', event => {
    if (inside(event.target) && event.target.closest('button')) event.preventDefault();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') menu.hidden = true;
  });
  window.addEventListener('resize', () => {
    menu.hidden = true;
    placeCaret();
  });
  reset();
  return {
    reset,
    setEnabled(value) {
      enabled = value;
      if (enabled) restore();
      else reset();
    },
    setHistory(undoable, redoable) {
      canUndo = undoable;
      canRedo = redoable;
      update();
    },
    select(id) {
      activate(id || '', false);
    }
  };
}
