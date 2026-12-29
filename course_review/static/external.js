// File System Access gives this tab a handle, while the reviewer keeps immutable File snapshots.
const docx = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
const options = {types: [{description: 'Word 文档', accept: {[docx]: ['.docx']}}], excludeAcceptAllOption: true};
const maxSize = 20 * 1024 * 1024;
const pollMs = 1800;

function validate(file) {
  if (!/\.docx$/i.test(file.name) || file.name.startsWith('~$')) throw new Error('请选择 Word 正文文件（.docx）。');
  if (!file.size || file.size > maxSize) throw new Error('文件为空或超过 20 MiB。');
}

function stamp(file) {
  return file.lastModified + '/' + file.size;
}

async function freeze(file) {
  validate(file);
  const bytes = await file.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  const digest = Array.from(hash, x => x.toString(16).padStart(2, '0')).join('');
  return {file: new File([bytes], file.name, {type: docx, lastModified: file.lastModified}),
    digest, stamp: stamp(file)};
}

export function initExternal({load, canLoad, currentFile}) {
  const open = document.getElementById('externalOpen');
  const edit = document.getElementById('externalEdit');
  const notice = document.getElementById('externalNotice');
  if (!notice || !open || !window.isSecureContext || !window.showOpenFilePicker || !crypto.subtle) {
    return {reset() {}};
  }
  let active = null;
  let timer;
  let generation = 0;
  let busy = false;

  function reset() {
    generation++;
    clearTimeout(timer);
    active = null;
    notice.replaceChildren();
    notice.hidden = true;
  }

  function message(text) {
    notice.replaceChildren(document.createTextNode(text));
    notice.hidden = false;
    if (!active) return;
    if (active.pending) {
      const update = document.createElement('button');
      update.type = 'button';
      update.textContent = '载入更新';
      update.onclick = () => run(reload);
      notice.append(update);
    }
    const stop = document.createElement('button');
    stop.type = 'button';
    stop.textContent = '停止跟踪';
    stop.onclick = reset;
    notice.append(stop);
  }

  function describe() {
    message(active.pending ? active.handle.name + ' 已在外部更新。' :
      '正在跟踪 ' + active.handle.name + '，请在 Word 中编辑并保存。');
  }

  async function poll(session) {
    if (active !== session) return;
    try {
      if (busy || document.hidden) return;
      const file = await session.handle.getFile();
      if (active !== session || busy) return;
      const observed = stamp(file);
      if (observed === session.stamp && !session.interrupted) {
        if (session.candidate != null) describe();
        session.candidate = null;
        return;
      }
      // Word can replace a file in several steps. Wait for two consecutive equal readings.
      if (session.candidate !== observed) {
        session.candidate = observed;
        return;
      }
      const snapshot = await freeze(file);
      if (active !== session || busy) return;
      session.stamp = observed;
      session.candidate = null;
      session.interrupted = false;
      session.pending = snapshot.digest === session.digest ? null : snapshot;
      describe();
    } catch {
      if (active !== session || busy) return;
      session.candidate = null;
      session.pending = null;
      if (!session.interrupted) message('暂时无法读取文件，将自动重试。文件已移动或授权失效时请重新选择。');
      session.interrupted = true;
    } finally {
      if (active === session) timer = setTimeout(() => poll(session), pollMs);
    }
  }

  async function reload(id) {
    const session = active;
    if (!session?.pending) return;
    // Recheck the handle on click in case Word saved another revision after the notification.
    const fresh = await session.handle.getFile();
    if (id !== generation) return;
    if (stamp(fresh) !== session.pending.stamp) {
      session.candidate = stamp(fresh);
      message('文件仍在变化，正在等待保存完成。');
      return;
    }
    if (!canLoad()) return;
    const snapshot = session.pending;
    if (await load(snapshot.file) === false || id !== generation) return;
    session.digest = snapshot.digest;
    session.pending = null;
    describe();
  }

  async function choose(id, saveCopy) {
    let handle;
    if (saveCopy) {
      const file = await currentFile();
      if (!file || id !== generation) return;
      validate(file);
      const suggestedName = file.name.replace(/\.docx$/i, '-副本.docx');
      handle = await window.showSaveFilePicker({...options, suggestedName});
      if (id !== generation || !canLoad()) return;
      if (!/\.docx$/i.test(handle.name) || handle.name.startsWith('~$')) {
        throw new Error('请选择 .docx 副本文件名。');
      }
      if (active && await handle.isSameEntry(active.handle)) {
        throw new Error('请选择新的副本位置，保留正在跟踪的文件。');
      }
      const stream = await handle.createWritable();
      try {
        if (id !== generation) {
          await stream.abort();
          return;
        }
        await stream.write(file);
        await stream.close();
      } catch (error) {
        await stream.abort().catch(() => {});
        throw error;
      }
    } else {
      [handle] = await window.showOpenFilePicker({...options, multiple: false});
    }
    if (id !== generation) return;
    const snapshot = await freeze(await handle.getFile());
    if (id !== generation || !canLoad()) return;
    if (await load(snapshot.file) === false || id !== generation) return;
    reset();
    active = {handle, stamp: snapshot.stamp, digest: snapshot.digest, pending: null};
    describe();
    const session = active;
    timer = setTimeout(() => poll(session), pollMs);
  }

  async function run(action) {
    if (busy) return;
    if (!canLoad()) {
      message('请先保存或放弃草稿，并等待当前操作完成。');
      return;
    }
    const id = generation;
    busy = true;
    try {
      await action(id);
    } catch (error) {
      if (id === generation && error.name !== 'AbortError') {
        message(error.name === 'Error' ? error.message : '无法访问此文件，请检查权限或重新选择文件。');
      }
    } finally {
      busy = false;
    }
  }

  open.hidden = false;
  open.onclick = () => run(id => choose(id, false));
  if (edit && window.showSaveFilePicker) {
    edit.hidden = false;
    edit.onclick = () => run(id => choose(id, true));
  }
  return {reset};
}
