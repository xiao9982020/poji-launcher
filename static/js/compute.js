(() => {
  'use strict';
  const el = key => document.getElementById(key);
  const status = el('computeStatus');
  const form = el('computeForm');
  const roleForm = el('computeRoleForm');
  const api = body => window.PojiGenesis.request('compute', body);
  let pending = false;
  let preferences = {};

  function p(tag, message) {
    const node = document.createElement(tag);
    if (message !== undefined) node.textContent = message;
    return node;
  }

  async function run(operation) {
    if (pending) return;
    pending = true;
    try { render(await operation()); } catch (error) { status.textContent = error.message; }
    finally { pending = false; }
  }

  function action(label, operation) {
    const control = p('button', label);
    control.type = 'button';
    control.className = 'soft-button';
    control.onclick = () => run(operation);
    return control;
  }

  function render(data) {
    form.elements.mode.value = data.policy.mode;
    form.elements.budget.value = data.policy.budget;
    form.elements.fallback.checked = data.policy.fallback;
    const role = roleForm.elements.role.value;
    preferences = data.policy.roles || {};
    roleForm.elements.role.replaceChildren(...data.roles.map(item => new Option(item.name, item.id)));
    if (data.roles.some(item => item.id === role)) roleForm.elements.role.value = role;
    roleForm.elements.route.value = preferences[roleForm.elements.role.value] || 'default';
    status.textContent = data.configuration_error || (data.cloud_configured ? '云模型已配置' : '云模型未配置，可在设置中填入 API 凭据');
    const nodes = p('article');
    nodes.className = 'glass-card genesis-card';
    nodes.append(p('h2', '已登记节点'));
    if (!data.nodes.length) nodes.append(p('p', '暂无节点。可通过本机配置登记兼容服务。'));
    for (const node of data.nodes) {
      const scope = node.scope === 'loopback' ? '本机' : '可信局域网';
      const health = node.last_result ? (node.last_result.ok ? '上次请求成功' : '上次请求失败') : '待测试';
      nodes.append(p('p', [node.id, node.model, scope, health].join(' · ')),
        action('测试', () => api({ op: 'test', id: node.id })),
        action('撤销', () => confirm('撤销 ' + node.id + ' 的算力授权？') ? api({ op: 'revoke', id: node.id, confirmed: true }) : api()));
    }
    const log = p('article');
    log.className = 'glass-card genesis-card';
    log.append(p('h2', '推理记录'));
    for (const task of data.active) {
      log.append(p('p', (task.resolved_model || task.requested_model || '推理') + ' · 进行中'),
                 action('取消', () => api({ op: 'cancel', id: task.task_id })));
    }
    for (const task of data.recent.slice(0, 12)) {
      log.append(p('p', [task.resolved_model || task.requested_model || '推理', task.node || task.resolved_provider,
        task.status === 'success' ? '完成' : task.status === 'cancelled' ? '取消' : '失败',
        task.reason, task.duration_ms + ' ms', task.usage_tokens == null ? '' : task.usage_tokens + ' Token'].filter(Boolean).join(' · ')));
    }
    el('computeView').replaceChildren(nodes, log);
  }

  form.onsubmit = event => {
    event.preventDefault();
    run(() => api({ op: 'configure', mode: form.elements.mode.value, budget: Number(form.elements.budget.value),
      fallback: form.elements.fallback.checked, confirmed: true }));
  };
  el('computeRefresh').onclick = () => run(() => api());
  roleForm.elements.role.onchange = () => { roleForm.elements.route.value = preferences[roleForm.elements.role.value] || 'default'; };
  roleForm.onsubmit = event => {
    event.preventDefault();
    run(() => api({ op: 'role-route', role: roleForm.elements.role.value, route: roleForm.elements.route.value, confirmed: true }));
  };
  window.PojiCompute = { open: () => run(() => api()) };
})();
