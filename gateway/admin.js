'use strict';
const adminText = {
  roles: {read:'只读', append:'只追加', write:'读写', full:'完全访问'},
  useDefault:'默认', remove:'移除', revoke:'撤销', revoked:'已撤销', expired:'已过期', never:'永久有效',
  confirm:'撤销后客户端将无法再使用这个令牌。确认撤销？', empty:'暂无令牌。请为每个客户端分别创建。',
  invalid:'请使用不重复的分组名称，并选择默认分组。', badDate:'到期时间必须晚于现在。',
  failed:'操作失败，请检查输入和登录状态。', saved:'请立即复制新令牌并妥善保管。',
  download:'无法导出，请确认分组和服务状态。', pending:'正在准备…',
};
const byId = id => document.getElementById(id);
const validName = /^[a-z0-9][a-z0-9._-]{0,63}$/;
function forgetToken() {
  byId('mcpKeyInput').value = '';
  byId('once').hidden = true;
  if (mcpKeyVisible) toggleKeyVisibility();
  byId('issue').disabled = false;
}
byId('dismissKey').onclick = forgetToken;
window.addEventListener('pagehide', forgetToken);
function addGrant(ns = '') {
  const rows = byId('grantRows');
  const row = document.createElement('div');
  row.className = 'admin-row';
  const radio = document.createElement('input');
  radio.type = 'radio'; radio.name = 'defaultNs'; radio.required = true;
  radio.checked = !rows.children.length;
  const label = document.createElement('label');
  label.append(radio, adminText.useDefault);
  const name = document.createElement('input');
  name.type = 'text'; name.placeholder = 'Namespace'; name.required = true; name.value = ns;
  name.setAttribute('aria-label', 'Namespace');
  const role = document.createElement('select'); role.setAttribute('aria-label', 'Role');
  for (const [key, title] of Object.entries(adminText.roles)) role.add(new Option(title, key));
  const remove = document.createElement('button');
  remove.type = 'button'; remove.textContent = adminText.remove;
  remove.onclick = () => {
    if (rows.children.length === 1) return;
    row.remove();
    if (!rows.querySelector(':checked[type=radio]')) rows.querySelector('[type=radio]').checked = true;
  };
  row.append(label, name, role, remove);
  rows.append(row);
}
byId('addScope').onclick = () => addGrant();
addGrant(currentNs);
async function refreshTokens() {
  const {tokens} = await apiFetch('/api/tokens');
  const list = byId('tokenList');
  list.replaceChildren();
  if (!tokens.length) list.textContent = adminText.empty;
  for (const token of tokens) {
    const row = document.createElement('div'); row.className = 'admin-row';
    const info = document.createElement('div');
    const expires = token.expires_at && new Date(token.expires_at * 1000);
    const status = token.revoked_at ? adminText.revoked : expires && expires <= new Date() ? adminText.expired : '';
    info.textContent = `${token.name} · ${token.prefix}… · ${status || (expires ? expires.toLocaleString() : adminText.never)}`;
    const detail = document.createElement('small');
    detail.textContent = Object.entries(token.scopes).map(([ns, role]) =>
      `${ns}${ns === token.default_ns ? ` (${adminText.useDefault})` : ''}: ${adminText.roles[role]}`).join(' · ') + (token.note ? ` — ${token.note}` : '');
    info.append(detail); row.append(info);
    if (!status) {
      const revoke = document.createElement('button'); revoke.className = 'sm danger'; revoke.textContent = adminText.revoke;
      revoke.onclick = async () => {
        if (!confirm(adminText.confirm)) return;
        try {
          await apiFetch(`/api/tokens/${encodeURIComponent(token.id)}`, {method:'DELETE'});
          forgetToken(); await refreshTokens();
        } catch (error) { showToast(adminText.failed, true); }
      };
      row.append(revoke);
    }
    list.append(row);
  }
}
byId('tokenForm').onsubmit = async event => {
  event.preventDefault();
  const scopes = Object.create(null);
  let primary;
  for (const row of byId('grantRows').children) {
    const name = row.querySelector('[type=text]').value.trim();
    if (!validName.test(name) || Object.hasOwn(scopes, name)) return showToast(adminText.invalid, true);
    scopes[name] = row.querySelector('select').value;
    if (row.querySelector('[type=radio]').checked) primary = name;
  }
  const date = byId('expiry').value;
  const expires = date ? Math.floor(new Date(date).getTime() / 1000) : null;
  if (date && !(expires > Date.now()/1000)) return showToast(adminText.badDate, true);
  byId('issue').disabled = true;
  try {
    const {secret} = await apiFetch('/api/tokens', {method:'POST',body:JSON.stringify({
      name:byId('tokenName').value.trim(),note:byId('tokenNote').value.trim(),scopes,default:primary,expires_at:expires,
    })});
    if (!secret) throw new Error(adminText.failed);
    byId('mcpKeyInput').value = secret;
    byId('once').hidden = false;
    byId('tokenForm').querySelector('details').open = false;
    byId('tokenForm').reset(); byId('grantRows').replaceChildren(); addGrant(currentNs);
    showToast(adminText.saved);
    await refreshTokens();
  } catch (error) {
    byId('issue').disabled = !byId('once').hidden;
    showToast(adminText.failed, true);
  }
};
byId('exportToggle').onclick = () => {
  const form = byId('exportForm');
  form.hidden = !form.hidden;
  byId('exportNames').value = currentNs;
  byId('exportRange').value = 'selected'; byId('exportNames').disabled = false;
};
byId('exportRange').onchange = event => { byId('exportNames').disabled = event.target.value === 'all'; };
byId('exportForm').onsubmit = async event => {
  event.preventDefault();
  const format = byId('exportFormat').value;
  const query = new URLSearchParams({format});
  if (byId('exportRange').value === 'all') query.set('all', '1');
  else for (const name of new Set(byId('exportNames').value.split(/[,，]/).map(s => s.trim()))) {
    if (!validName.test(name)) return showToast(adminText.invalid, true);
    query.append('namespace', name);
  }
  const button = byId('exportForm').querySelector('button');
  const original = button.textContent;
  button.disabled = true; button.textContent = adminText.pending;
  try {
    const response = await fetch(`/api/export?${query}`);
    if (!response.ok || !response.headers.get('Content-Disposition')?.startsWith('attachment')) throw new Error(adminText.download);
    const link = document.createElement('a');
    link.href = URL.createObjectURL(await response.blob()); link.download = `muserecall.${format}`; link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  } catch (error) { showToast(adminText.download, true); }
  finally { button.disabled = false; button.textContent = original; }
};

const modelLabels = {
  chat: '对话模型 · 记忆提炼', embedding: '向量模型 · 语义检索', provider: 'AI 服务商', base: 'API Base',
  key: 'API Key', model: '模型 ID', fetch: '拉取模型列表', manual: '输入模型 ID 或从列表选择', choose: '选择模型',
  loading: '正在获取模型…', verifying: '正在验证模型…', success: '模型设置已生效',
  saved: '已保存，留空沿用原密钥', newKey: '填写服务商密钥', optional: '本地服务可留空',
  blocked_base: '请使用 HTTPS。内网服务需先在 MUSERECALL_LOCAL_BASES 中允许该地址。',
  invalid_base: '请输入完整的 API Base，例如 https://example.com/v1。',
  embedding_locked: '已有向量库与所选模型不兼容。请保留原向量模型，迁移数据后再切换。',
  missing_key: '请填写 API Key。更换服务地址后需重新输入。', unauthorized: '服务商拒绝访问，请检查密钥。',
  no_models: '未返回模型列表，请手动输入模型 ID。',
  failed: '请求失败，请检查地址、密钥和模型兼容性。若不支持列表接口，可手动输入模型 ID。',
};
const presets = {
  compatible: ['自定义 · OpenAI 兼容', ''], openai: ['OpenAI', 'https://api.openai.com/v1'],
  ollama: ['Ollama', 'http://host.docker.internal:11434/v1'],
  deepseek: ['DeepSeek', 'https://api.deepseek.com/v1'], openrouter: ['OpenRouter', 'https://openrouter.ai/api/v1'],
};
const modelsForm = byId('modelsForm');
const modelResult = byId('modelResult');
let modelSession = 0;
let modelFields = {};
function hint(node, text, error = false) {
  node.textContent = text;
  node.dataset.error = String(error);
}
async function providerRequest(data) {
  return apiFetch('/api/providers', data ? {method: 'POST', body: JSON.stringify(data)} : {});
}
function providerCard(slot, saved) {
  const panel = document.createElement('section');
  const heading = document.createElement('strong'); heading.textContent = modelLabels[slot]; panel.append(heading);
  function field(name, type) {
    const label = document.createElement('label'); label.textContent = modelLabels[name];
    const node = document.createElement(type === 'select' ? 'select' : 'input');
    if (type !== 'select') node.type = type;
    node.id = `${slot}-${name}`; node.required = name !== 'key';
    label.append(node); panel.append(label); return node;
  }
  const provider = field('provider', 'select');
  for (const [name, [title]] of Object.entries(presets)) {
    if (slot === 'embedding' && name === 'deepseek') continue;
    provider.add(new Option(title, name));
  }
  provider.value = saved.provider || 'compatible';
  const base = field('base', 'url'); base.value = saved.base || ''; base.placeholder = 'https://example.com/v1';
  const key = field('key', 'password'); key.autocomplete = 'new-password';
  const model = field('model', 'text'); model.value = saved.model || ''; model.placeholder = modelLabels.manual;
  const row = document.createElement('div'); row.className = 'admin-row';
  const select = document.createElement('select'); select.id = `${slot}-choices`; select.setAttribute('aria-label', modelLabels.choose);
  const fetchButton = document.createElement('button'); fetchButton.id = `${slot}-fetch`;
  fetchButton.type = 'button'; fetchButton.textContent = modelLabels.fetch;
  const message = document.createElement('small'); message.setAttribute('role','status');
  row.append(select, fetchButton); panel.append(row, message); byId('providerFields').append(panel);
  const values = () => ({provider:provider.value, base:base.value.trim().replace(/\/+$/, ''), key:key.value.trim(), model:model.value.trim()});
  let request = 0;
  function reset() {
    request++;
    select.replaceChildren(new Option(modelLabels.choose, '')); select.disabled = true;
    const same = values().base === saved.base && provider.value === saved.provider;
    key.placeholder = same && saved.has_key ? modelLabels.saved : provider.value === 'ollama' ? modelLabels.optional : modelLabels.newKey;
    fetchButton.disabled = !base.value; hint(message, '');
  }
  reset();
  provider.onchange = () => { base.value = presets[provider.value][1]; key.value = model.value = ''; reset(); };
  base.oninput = () => { key.value = ''; model.value = ''; reset(); };
  key.oninput = reset;
  select.onchange = () => { if (select.value) model.value = select.value; };
  fetchButton.onclick = async () => {
    if (!base.reportValidity()) return;
    const seq = ++request;
    fetchButton.disabled = true; hint(message, modelLabels.loading);
    try {
      const {models} = await providerRequest({action:'list', slot, ...values()});
      if (request !== seq) return;
      select.replaceChildren(new Option(modelLabels.choose, ''));
      for (const id of models) select.add(new Option(id, id));
      select.disabled = false;
      if (models.includes(model.value)) select.value = model.value;
      hint(message, `已获取 ${models.length} 个模型，请选择支持${slot === 'chat' ? '对话' : '向量'}的模型。`);
      select.focus();
    } catch (error) {
      if (request === seq) hint(message, modelLabels[error.message] || modelLabels.failed, true);
    } finally { if (request === seq) fetchButton.disabled = false; }
  };
  return values;
}
function closeModels() {
  modelSession++; modelsForm.hidden = true; modelFields = {}; byId('providerFields').replaceChildren();
  byId('modelsToggle').setAttribute('aria-expanded', 'false');
}
byId('modelsToggle').onclick = async () => {
  if (!modelsForm.hidden) return closeModels();
  const seq = ++modelSession;
  modelsForm.hidden = false; byId('modelsToggle').setAttribute('aria-expanded', 'true');
  byId('saveModels').disabled = true; hint(modelResult, modelLabels.loading);
  try {
    const saved = await providerRequest();
    if (seq !== modelSession) return;
    for (const slot of ['chat', 'embedding']) modelFields[slot] = providerCard(slot, saved[slot]);
    byId('saveModels').disabled = false; hint(modelResult, '');
  } catch (error) { if (seq === modelSession) hint(modelResult, modelLabels.failed, true); }
};
byId('cancelModels').onclick = closeModels;
window.addEventListener('pagehide', closeModels);
modelsForm.onsubmit = async event => {
  event.preventDefault();
  const controls = [byId('saveModels'), byId('modelsToggle'), byId('cancelModels')];
  controls.forEach(button => button.disabled = true);
  byId('providerFields').inert = true;
  hint(modelResult, modelLabels.verifying);
  try {
    await providerRequest({action:'save',chat:modelFields.chat(),embedding:modelFields.embedding()});
    closeModels(); showToast(modelLabels.success); loadStatus(); loadMemories();
  } catch (error) { hint(modelResult, modelLabels[error.message] || modelLabels.failed, true); }
  finally { controls.forEach(button => button.disabled = false); byId('providerFields').inert = false; }
};
