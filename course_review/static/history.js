import {add, button, byId, documentFile, policies, request, statusLabels} from './ui.js';

const pathFor = id => '/api/versions/' + encodeURIComponent(id);
const dialog = byId('versions');
const message = byId('historyMessage');

function timestamp(value) {
  return new Date(value).toLocaleString('zh-CN', {hour12: false});
}

function drawHistory(records, current, open, restore) {
  const list = byId('versionList');
  list.replaceChildren();
  if (!records.length) {
    message.textContent = '还没有保存的版本。';
    return;
  }
  message.textContent = '打开版本可继续审查。恢复会从当前版本创建一个新版本。';
  const names = new Map(records.map(v => [v.version_id, 'V' + v.version]));
  const documents = new Map();
  for (const entry of records) {
    if (!documents.has(entry.document_id)) documents.set(entry.document_id, []);
    documents.get(entry.document_id).push(entry);
  }
  const currentId = current?.document_id;
  const sorted = [...documents.entries()].sort(([a], [b]) => Number(b === currentId) - Number(a === currentId));
  for (const [docId, versions] of sorted) {
    const active = docId === currentId;
    const group = add(list, 'details', '');
    group.open = active || (!currentId && list.childElementCount === 1);
    add(group, 'summary', versions[0].filename + ' · ' + versions.length + ' 个版本');
    add(group, 'small', '首次上传 ' + timestamp(versions.at(-1).created_at));
    for (const item of versions) {
      const row = add(group, 'article', '');
      row.dataset.version = item.version_id;
      const info = add(row, 'div', '');
      const isCurrent = current?.version_id === item.version_id;
      const title = [names.get(item.version_id), statusLabels[item.status] || item.status, policies[item.mode]];
      if (isCurrent) title.push('当前');
      add(info, 'b', title.filter(Boolean).join(' · '));
      const trail = [timestamp(item.created_at)];
      if (item.parent_id) trail.push('基于 ' + names.get(item.parent_id));
      if (item.restored_from) trail.push('恢复自 ' + names.get(item.restored_from));
      add(info, 'small', trail.join(' · '));
      if (item.sha256) add(info, 'small', 'SHA-256 ' + item.sha256.slice(0, 12) + '…').title = item.sha256;
      const actions = add(row, 'div', '');
      const auditLink = add(actions, 'a', '只读审计');
      auditLink.href = '?audit=' + encodeURIComponent(item.version_id);
      auditLink.target = '_blank';
      auditLink.rel = 'noopener';
      button(actions, '打开', 'open', () => open(item.version_id));
      if (active && !isCurrent) button(actions, '恢复此版', 'restore', () => restore(item.version_id));
    }
  }
}

export function setupHistory({currentVersion, loadRecord, busy, reportError}) {
  const history = byId('history');
  history.disabled = false;
  byId('closeHistory').onclick = () => dialog.close();
  let loading = false;
  async function handle(operation) {
    if (loading) return;
    loading = true;
    busy(true);
    dialog.inert = true;
    message.textContent = '正在加载版本…';
    try {
      await operation();
    } catch (error) {
      if (dialog.open) message.textContent = error.message;
      else reportError(error.message);
    } finally {
      dialog.inert = false;
      busy(false);
      loading = false;
    }
  }
  function open(id) {
    return handle(async () => {
      const path = pathFor(id);
      const results = await Promise.allSettled([request(path), request(path + '/source')]);
      for (const result of results) if (result.status === 'rejected') throw result.reason;
      const [record, source] = results.map(result => result.value);
      const original = documentFile(source.file, record.filename);
      const template = source.template ? documentFile(source.template, '已保存的模板.docx') : null;
      loadRecord(record, original, template);
      dialog.close();
    });
  }
  function restore(id) {
    return handle(async () => {
      const record = await request(pathFor(id) + '/restore', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({parent_id: currentVersion().version_id})
      });
      loadRecord(record);
      dialog.close();
    });
  }
  history.onclick = () => {
    byId('versionList').replaceChildren();
    dialog.showModal();
    handle(async () => {
      const {versions} = await request('/api/versions');
      drawHistory(versions, currentVersion(), open, restore);
    });
  };
  byId('restoreOriginal').onclick = () => restore(currentVersion().original_version_id);
}

export function showFailures(failures = []) {
  const list = byId('failureList');
  byId('failures').hidden = !failures.length;
  list.replaceChildren();
  for (const failure of failures) {
    const card = add(list, 'article', (failure.errors || []).join('，') || '校验未通过');
    const info = [timestamp(failure.created_at), policies[failure.mode], '尝试 ' + failure.attempts + ' 次'];
    if (failure.tokens != null) info.push(failure.tokens + ' tokens');
    add(card, 'small', info.filter(Boolean).join(' · '));
  }
}
