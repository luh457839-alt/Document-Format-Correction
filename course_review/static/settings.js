import {byId, policies, request} from './ui.js';

const dialog = byId('modelSettings');
const fields = byId('modelFields');
const chooser = byId('siteId');
const name = byId('siteName');
const address = byId('baseUrl');
const preset = byId('sitePreset');
const secret = byId('apiKey');
const file = byId('keyFile');
const clearKey = byId('clearKey');
const modelId = byId('modelId');
const options = byId('modelOptions');
const enabled = byId('defaultModel');
const mode = byId('defaultMode');
const result = byId('modelResult');
const modelPattern = /^(?!sk-)[a-z0-9][a-z0-9_.:/+-]{0,127}$/i;

function showResult(text, error = false) {
  result.textContent = text;
  result.dataset.error = error;
  result.hidden = false;
  result.scrollIntoView({block:'nearest'});
}

function clearCredentials() {
  secret.value = '';
  file.value = '';
  clearKey.checked = false;
  secret.hidden = false;
  byId('clearKeyRow').hidden = true;
  byId('fileReady').hidden = true;
}

function preferences(key, sites, fallback) {
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (!saved || typeof saved.enabled !== 'boolean' || !Object.hasOwn(policies, saved.mode) || saved.mode === 'manual') return fallback;
    const id = saved.site_id ?? fallback.site_id;
    if (!id && !saved.enabled) return {...fallback, mode:saved.mode, enabled:false};
    if (!sites.has(id)) return {...fallback, mode:saved.mode, enabled:false};
    if (typeof saved.model === 'string' && modelPattern.test(saved.model)) {
      return {site_id:id, mode:saved.mode, model:saved.model, enabled:saved.enabled};
    }
  } catch {
    // Private browsing may disallow preference storage.
  }
  return fallback;
}

function isLocal(url) {
  try {
    return ['localhost', '127.0.0.1', '[::1]'].includes(new URL(url).hostname);
  } catch {
    return false;
  }
}

export async function initModelSettings(config, onApply) {
  const key = 'course-review.preferences.' + (config.provider || 'OpenAI 兼容接口') + '/' + config.model;
  const {sites: records, presets, persistent_keys: persistent, offline} = await request('/api/sites');
  const sites = new Map(offline ? [] : records.map(site => [site.id, site]));
  const startup = sites.get('default');
  const defaults = {site_id:startup?.id || '', model:startup?.model || '',
    enabled:Boolean(startup && config.prefer_online), mode:'hybrid'};
  const current = {...preferences(key, sites, defaults)};
  let beforeEdit;
  let controller;
  let saving = false;

  function activeSite() {
    return sites.get(chooser.value);
  }

  function needsKey(site) {
    return site && site.id !== 'default' && !site.has_key && !isLocal(site.base_url);
  }

  function refresh() {
    const site = sites.get(current.site_id);
    current.configured = Boolean(site) && !needsKey(site);
    current.provider = site?.name || '';
    if (!current.configured) current.enabled = false;
    byId('provider').textContent = site ? site.name + ' · ' + current.model : '本机规则';
  }

  function commit(values) {
    const changed = values.site_id !== current.site_id || values.model !== current.model || values.enabled !== current.enabled;
    Object.assign(current, values);
    refresh();
    try {
      const {site_id, model, enabled, mode} = current;
      localStorage.setItem(key, JSON.stringify({site_id, model, enabled, mode}));
    } catch {
      byId('provider').textContent += ' · 偏好仅在本页有效';
    }
    onApply(current, changed);
  }

  function updateKeyHint() {
    const site = activeSite();
    const same = site?.base_url === address.value.trim();
    const keep = same && site.has_key;
    const local = isLocal(address.value);
    byId('clearKeyRow').hidden = !local || !keep || Boolean(file.files.length || secret.value);
    if (byId('clearKeyRow').hidden) clearKey.checked = false;
    secret.placeholder = keep ? '留空沿用已保存的密钥' : local ? '本机接口可留空' : '填写密钥或导入 TXT';
    const hint = site?.has_key && !same && !local ? '地址已改变，请为新地址提供对应密钥。' : '';
    byId('keyHint').textContent = hint + (persistent ? '密钥由本机服务加密保存。' : '密钥仅保存在当前服务进程，重启后需重新填写。');
  }

  function resetModels() {
    options.hidden = true;
    options.replaceChildren();
    result.hidden = true;
  }

  function showSite(site, edit = false) {
    beforeEdit = edit ? {site_id:chooser.value, model:modelId.value, enabled:enabled.checked, mode:mode.value} : null;
    const creating = edit && !site;
    const custom = site && site.id !== 'default';
    clearCredentials();
    resetModels();
    chooser.replaceChildren();
    for (const entry of sites.values()) {
      const label = entry.id === 'default' ? '启动配置 · ' + entry.name : entry.name;
      chooser.add(new Option(label, entry.id));
    }
    if (!site) chooser.add(new Option(creating ? '新建站点' : '本机规则', ''));
    chooser.value = site?.id || '';
    byId('siteControls').hidden = offline;
    byId('newSite').hidden = chooser.hidden = edit;
    byId('editSite').hidden = byId('deleteSite').hidden = edit || !custom;
    byId('cancelSite').hidden = !edit;
    byId('siteEditor').hidden = byId('advancedSettings').hidden = !edit;
    byId('advancedSettings').open = false;
    byId('modelConnection').hidden = byId('defaultModelRow').hidden = !site && !creating;
    byId('applySettings').textContent = edit ? '保存站点并应用' : '保存设置';
    if (offline) byId('modelSource').textContent = '服务已启用离线模式，仅使用本机规则。';
    else if (creating) byId('modelSource').textContent = '配置 OpenAI 兼容接口，可选择预设或手动填写。';
    else if (edit) byId('modelSource').textContent = '编辑站点 · ' + site.name;
    else if (!site) byId('modelSource').textContent = '当前使用本机规则。新建站点后可启用模型辅助。';
    else byId('modelSource').textContent = site.base_url + (site.id === 'default' ? ' · 启动配置只可调整模型' : '');
    name.value = site?.name || '';
    address.value = site?.base_url || '';
    preset.value = '';
    byId('temperature').value = site?.temperature ?? 0;
    byId('timeout').value = site?.timeout ?? 120;
    byId('method').value = site?.method || 'function_calling';
    const existing = edit && site ? beforeEdit : current;
    modelId.value = site?.id === existing.site_id ? existing.model : site?.model || '';
    enabled.checked = site?.id === existing.site_id ? existing.enabled : Boolean(site || creating);
    if (edit && needsKey(site)) enabled.checked = true;
    updateKeyHint();
    if (!edit && needsKey(site)) {
      enabled.checked = false;
      showResult('请编辑此站点，补充 API Key 后再启用模型。', true);
    }
  }

  function display(values) {
    showSite(sites.get(values.site_id));
    modelId.value = values.model;
    enabled.checked = values.enabled;
    mode.value = values.mode;
  }

  function validate(list = false) {
    const site = activeSite();
    if (!site && !beforeEdit) return true;
    if (!list && !modelPattern.test(modelId.value.trim())) {
      showResult('请输入有效的模型 ID。', true);
      modelId.focus();
      return false;
    }
    if (!beforeEdit) {
      if (enabled.checked && needsKey(site)) {
        showResult('请先编辑站点并填写 API Key。', true);
        return false;
      }
      return true;
    }
    if (!name.value.trim()) {
      showResult('请填写站点名称。', true);
      name.focus();
      return false;
    }
    if (!address.value || !address.checkValidity()) {
      showResult('请填写完整的兼容接口地址。', true);
      address.focus();
      return false;
    }
    if (!isLocal(address.value) && !secret.value.trim() && !file.files.length &&
        !(site?.has_key && site.base_url === address.value.trim())) {
      showResult('请填写该地址的 API Key 或选择 TXT 文件。', true);
      secret.focus();
      return false;
    }
    const invalid = byId('advancedSettings').querySelector(':invalid');
    if (invalid) {
      byId('advancedSettings').open = true;
      invalid.reportValidity();
      return false;
    }
    return true;
  }

  function payload() {
    const site = activeSite();
    const data = new FormData();
    data.set('site_id', site?.id || 'new');
    data.set('model_id', modelId.value.trim());
    if (!beforeEdit) {
      data.set('provider', site.name);
      return data;
    }
    data.set('name', name.value.trim());
    data.set('base_url', address.value.trim());
    for (const id of ['temperature','timeout','method']) data.set(id, byId(id).value);
    if (file.files.length) data.set('key_file', file.files[0]);
    else if (secret.value.trim()) data.set('api_key', secret.value.trim());
    else if (clearKey.checked) data.set('clear_key', 'true');
    return data;
  }

  function changedSite(site) {
    return !site || secret.value.trim() || file.files.length || clearKey.checked ||
      name.value.trim() !== site.name || address.value.trim() !== site.base_url ||
      Number(byId('temperature').value) !== site.temperature || Number(byId('timeout').value) !== site.timeout ||
      byId('method').value !== site.method || modelId.value.trim() !== (site.id === current.site_id ? current.model : site.model);
  }

  function pending(value) {
    fields.disabled = value;
    byId('resetSettings').disabled = byId('applySettings').disabled = value;
    byId('closeSettings').disabled = saving;
  }

  async function run(message, operation, write = false) {
    if (fields.disabled) return;
    controller = new AbortController();
    const {signal} = controller;
    saving = write;
    pending(true);
    showResult(message);
    try {
      await operation(signal);
    } catch (error) {
      if (!signal.aborted) showResult(error.message, true);
    } finally {
      if (!signal.aborted) {
        saving = false;
        pending(false);
      }
    }
  }

  function check(list) {
    if (!validate(list)) return;
    const body = payload();
    if (list && !modelPattern.test(modelId.value.trim())) body.delete('model_id');
    return run(list ? '正在读取可用模型…' : '正在验证模型返回的字体和字号…', async signal => {
      const report = await request(list ? '/api/models' : '/api/model-test', {method:'POST', body, signal});
      if (signal.aborted) return;
      if (!list) {
        const usage = report.tokens == null || !report.calls ? '' : ' · ' + report.tokens + ' tokens';
        showResult(report.message + usage, !report.ok);
        return;
      }
      const models = report.models.filter(id => modelPattern.test(id));
      options.replaceChildren(...models.map(id => new Option(id, id)));
      options.hidden = models.length <= 1;
      options.value = modelId.value;
      if (!models.length) showResult('站点未列出可选模型，可手动填写模型 ID。');
      else if (models.length === 1) {
        modelId.value = models[0];
        showResult('已填入站点列出的唯一模型。可继续测试推理。');
      } else showResult('已获取 ' + models.length + ' 个模型，可从列表选择或手动填写。');
    });
  }

  function save() {
    if (!validate()) return;
    const site = activeSite();
    const next = {site_id:site?.id || '', model:modelId.value.trim(), mode:mode.value, enabled:enabled.checked};
    if (!beforeEdit || !changedSite(site)) {
      commit(next);
      dialog.close();
      return;
    }
    const body = payload();
    run('正在保存站点…', async signal => {
      const {site: saved} = await request('/api/sites', {method:'POST', body, signal});
      clearCredentials();
      sites.delete(site?.id);
      sites.set(saved.id, saved);
      commit({...next, site_id:saved.id, model:saved.model});
      dialog.close();
    }, true);
  }

  function remove() {
    const site = activeSite();
    if (!site || site.id === 'default' || !confirm('删除站点“' + site.name + '”及其保存的密钥？')) return;
    run('正在删除站点…', async signal => {
      await request('/api/sites/' + encodeURIComponent(site.id), {method:'DELETE', signal});
      sites.delete(site.id);
      if (site.id === current.site_id) commit({...defaults, enabled:false, mode:current.mode});
      display(current);
      showResult('站点已删除。');
    }, true);
  }

  for (const radio of document.querySelectorAll('input[name=mode]')) mode.add(new Option(policies[radio.value], radio.value));
  preset.add(new Option('手动填写', ''));
  for (const site of presets) preset.add(new Option(site.name, site.name));
  preset.onchange = () => {
    const choice = presets.find(site => site.name === preset.value);
    clearCredentials();
    resetModels();
    name.value = choice?.name || '';
    address.value = choice?.base_url || '';
    modelId.value = choice?.model || '';
    updateKeyHint();
  };
  chooser.onchange = () => showSite(activeSite());
  address.oninput = () => {
    clearCredentials();
    resetModels();
    preset.value = '';
    updateKeyHint();
  };
  secret.oninput = () => {
    file.value = '';
    updateKeyHint();
    resetModels();
  };
  file.onchange = () => {
    if (!file.files.length) return;
    secret.value = '';
    secret.hidden = true;
    byId('fileReady').hidden = false;
    updateKeyHint();
    resetModels();
  };
  byId('removeKeyFile').onclick = () => {
    clearCredentials();
    updateKeyHint();
    resetModels();
  };
  clearKey.onchange = resetModels;
  byId('advancedSettings').oninput = () => { result.hidden = true; };
  options.onchange = () => {
    modelId.value = options.value;
    result.hidden = true;
  };
  modelId.oninput = () => {
    options.value = modelId.value.trim();
    result.hidden = true;
  };
  byId('openSettings').onclick = () => {
    display(current);
    dialog.showModal();
    dialog.scrollTop = 0;
  };
  function cleanup() {
    controller?.abort();
    clearCredentials();
    pending(false);
  }
  byId('closeSettings').onclick = () => {
    cleanup();
    dialog.close();
  };
  dialog.oncancel = event => {
    if (saving) event.preventDefault();
    else cleanup();
  };
  dialog.onclose = () => {
    if (!dialog.open) cleanup();
  };
  byId('newSite').onclick = () => showSite(null, true);
  byId('editSite').onclick = () => showSite(activeSite(), true);
  byId('cancelSite').onclick = () => display(beforeEdit);
  byId('deleteSite').onclick = remove;
  byId('listModels').onclick = () => check(true);
  byId('testModel').onclick = () => check(false);
  byId('resetSettings').onclick = () => display(defaults);
  byId('applySettings').onclick = save;
  refresh();
  return {
    defaults: current,
    append(data) {
      if (!current.configured) return;
      data.append('site_id', current.site_id);
      data.append('model_id', current.model);
      data.append('provider', current.provider);
    }
  };
}
