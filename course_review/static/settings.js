import {byId, policies, request} from './ui.js';

const dialog = byId('modelSettings');
const modelId = byId('modelId');
const options = byId('modelOptions');
const enabled = byId('defaultModel');
const mode = byId('defaultMode');
const result = byId('modelResult');
const fields = byId('modelFields');
const modelPattern = /^(?!sk-)[a-z0-9][a-z0-9_.:/+-]{0,127}$/i;

function showResult(message, error = false) {
  result.textContent = message;
  result.dataset.error = error;
  result.hidden = false;
}

function loadPreferences(key, defaults) {
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (saved && [...mode.options].some(option => option.value === saved.mode)
        && typeof saved.enabled === 'boolean' && typeof saved.model === 'string'
        && (defaults.model ? modelPattern.test(saved.model) : !saved.enabled && !saved.model)) {
      return {model: saved.model, mode: saved.mode, enabled: saved.enabled};
    }
  } catch {
    // Browser storage may be unavailable in a private window.
  }
  return {...defaults};
}

export function initModelSettings(config, onApply) {
  const provider = config.provider || 'OpenAI 兼容接口';
  const key = 'course-review.preferences.' + provider + '/' + config.model;
  const defaults = {model:config.model, enabled:config.configured && config.prefer_online, mode:'hybrid'};
  for (const radio of document.querySelectorAll('input[name=mode]')) {
    mode.add(new Option(policies[radio.value], radio.value));
  }
  const current = loadPreferences(key, defaults);
  byId('modelSource').textContent = config.configured ? '服务站点 · ' + provider :
    '当前使用本机规则。启用线上模型时，启动服务需指定 --deepseek-key-file 或 --apizn-key-file。';
  fields.hidden = !config.configured;
  function refresh() {
    byId('provider').textContent = config.configured ? provider + ' · ' + current.model : '本机规则';
  }
  function display(values) {
    modelId.value = values.model;
    options.hidden = true;
    enabled.checked = values.enabled;
    mode.value = values.mode;
    result.hidden = true;
  }
  function valid() {
    if (!config.configured || modelPattern.test(modelId.value.trim())) return true;
    showResult('请填写模型 ID。密钥通过服务端文件配置。', true);
    modelId.focus();
    return false;
  }
  let controller;
  function pending(value) {
    fields.disabled = value;
    byId('resetSettings').disabled = byId('applySettings').disabled = value;
  }
  async function check(list) {
    if (!list && !valid()) return;
    controller = new AbortController();
    const {signal} = controller;
    pending(true);
    showResult(list ? '正在读取可用模型…' : '正在验证模型返回的字体和字号…');
    try {
      if (list) {
        const {models} = await request('/api/models', {signal});
        if (signal.aborted) return;
        options.replaceChildren(...models.map(id => new Option(id, id)));
        options.hidden = models.length <= 1;
        options.value = modelId.value;
        if (!models.length) showResult('站点未列出可选模型，可手动填写模型 ID。');
        else if (models.length === 1) {
          modelId.value = models[0];
          showResult('已填入站点列出的唯一模型。可继续测试推理。');
        } else showResult('已获取 ' + models.length + ' 个模型，可从列表选择或手动填写。');
      } else {
        const body = new URLSearchParams({model_id:modelId.value.trim(), provider});
        const report = await request('/api/model-test', {method:'POST', body, signal});
        if (signal.aborted) return;
        const usage = report.tokens == null || !report.calls ? '' : ' · ' + report.tokens + ' tokens';
        showResult(report.message + usage, !report.ok);
      }
    } catch (error) {
      if (!signal.aborted) showResult(error.message, true);
    } finally {
      if (!signal.aborted) pending(false);
    }
  }
  byId('openSettings').onclick = () => {
    display(current);
    dialog.showModal();
  };
  byId('closeSettings').onclick = () => dialog.close();
  dialog.onclose = () => {
    controller?.abort();
    pending(false);
  };
  byId('listModels').onclick = () => check(true);
  byId('testModel').onclick = () => check(false);
  byId('resetSettings').onclick = () => display(defaults);
  options.onchange = () => {
    modelId.value = options.value;
    result.hidden = true;
  };
  modelId.oninput = () => {
    options.value = modelId.value.trim();
    result.hidden = true;
  };
  byId('applySettings').onclick = () => {
    if (!valid()) return;
    const next = {model:modelId.value.trim(), enabled:enabled.checked, mode:mode.value};
    try {
      localStorage.setItem(key, JSON.stringify(next));
    } catch {
      byId('modelSource').textContent = '浏览器未允许保存偏好，本次设置仅在当前页面有效。';
    }
    const changed = next.model !== current.model || next.enabled !== current.enabled;
    Object.assign(current, next);
    refresh();
    dialog.close();
    onApply(current, changed);
  };
  refresh();
  return {
    defaults: current,
    append(data) {
      if (!config.configured) return;
      data.append('model_id', current.model);
      data.append('provider', provider);
    }
  };
}
