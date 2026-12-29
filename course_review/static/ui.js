export const byId = id => document.getElementById(id);

export const issueLabels = {
  role: '样式与大纲', dedupe: '重复编号', font: '字体', size: '字号', bold: '加粗', align: '对齐方式', italic:'斜体', underline:'下划线',
  line: '行距', indent: '首行缩进', before: '段前间距', after: '段后间距',
  numbering: '编号', header_bold: '表头加粗', fit_page: '适应页面', max_width_cm: '最大宽度',
  position: '题注位置', number_align: '编号对齐'
};

export const roleLabels = ['正文', '一级标题', '二级标题', '三级标题'];
export const kindLabels = {
  body: '正文', heading: '标题', list: '列表', emphasis: '局部强调', skip: '保留原段',
  code: '代码', caption: '图题', table_caption: '表题', formula: '公式', title: '报告题目',
  student: '学生信息', teacher: '指导教师', keywords: '关键词', abstract: '摘要',
  reference: '参考文献', toc: '目录', table: '表格', image: '图片'
};

export function roleName(role) {
  return role < 0 ? '保留原段' : roleLabels[role];
}

export function add(parent, tag, text) {
  const item = document.createElement(tag);
  item.textContent = text;
  parent.append(item);
  return item;
}

export function ruleValue(field, value) {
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

export function targetName(key) {
  return roleLabels[key] || kindLabels[key] || key;
}

export const policies = {hybrid: '风险分级', preapprove: '事前审批', auto: '事后审计', inspect: '仅审查', manual:'手动格式'};
export const statusLabels = {
  completed: '审查完成', partial: '已完成部分修复', waiting: '等待确认', unchanged: '文档无改动',
  failed: '审查未通过', original: '原始文档', restored: '已恢复版本', inspected: '审查完成，未写入修改'
};

export function button(container, text, action, handler) {
  const element = add(container, 'button', text);
  element.type = 'button';
  element.dataset.action = action;
  element.onclick = handler;
  return element;
}

export function documentFile(encoded, filename) {
  const binary = atob(encoded);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < bytes.length; index++) bytes[index] = binary.charCodeAt(index);
  return new File([bytes], filename, {type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'});
}

export async function request(url, options) {
  const response = await fetch(url, {cache: 'no-store', ...options});
  const result = await response.json();
  if (!response.ok) throw Error(typeof result.detail === 'string' ? result.detail : '无法读取记录，请检查本地服务。');
  return result;
}
