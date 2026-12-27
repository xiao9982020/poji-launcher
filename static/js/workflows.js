(() => {
  'use strict';
  const el = name => document.getElementById(name);
  const { request, run } = window.PojiGenesis;
  const api = body => request('workflows', body);
  const panel = el('workflowPanel');
  const status = el('workflowStatus');
  const draft = el('workflowDraft');
  const toggle = el('workflowToggle');
  let key = '', record;
  const consent = () => ({ request: el('workflowRequest').value, authorize_model: el('workflowConsent').checked });
  const print = schema => { draft.value = JSON.stringify(schema, null, 2); };
  async function refresh(loadDraft = false) {
    if (!key) return;
    const requested = key;
    const { workflow, facts, milestones } = await api({ op: 'status', id: key });
    if (requested !== key) return;
    record = workflow;
    if (loadDraft) draft.value = workflow ? JSON.stringify(JSON.parse(workflow.schema), null, 2) : '';
    toggle.disabled = !workflow;
    toggle.textContent = workflow?.enabled ? '停用工作流' : '启用工作流';
    status.textContent = workflow?.enabled ? '工作流运行中' : '工作流已停用';
    status.textContent += ' · 剧情里程碑 ' + milestones;
    const list = el('workflowFacts');
    list.replaceChildren(...facts.map(fact => {
      const li = document.createElement('li');
      li.textContent = fact.content + ' · ' + fact.source + ' ';
      for (const action of ['修正', '删除']) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'soft-button';
        button.textContent = action;
        button.addEventListener('click', () => run(async () => {
          const text = action === '修正' ? prompt('修正项目记忆', fact.content) : null;
          if (action === '修正' ? !text : !confirm('删除此条项目记忆？')) return;
          await api({ op: 'memory', id: key, fact: fact.id, text, delete: action === '删除', confirmed: true });
          await refresh();
        }));
        li.append(button);
      }
      return li;
    }));
  }
  document.addEventListener('poji-workspace', event => {
    if (key === event.detail) return;
    key = event.detail;
    record = null;
    panel.hidden = !key;
    if (key) refresh(true).catch(error => { status.textContent = error.message; });
  });
  el('workflowTemplate').onclick = () => run(async () => print((await api({ op: 'template' })).schema));
  el('workflowPropose').onclick = () => run(async () => print((await api({ op: 'propose', ...consent() })).schema));
  el('workflowSave').onclick = () => run(async () => {
    const schema = (await api({ op: 'preview', schema: JSON.parse(draft.value) })).schema;
    if (!confirm('安装此工作流？安装完成后可单独启用。')) return;
    await api({ op: 'save', id: key, schema, revision: record?.revision || 0, confirmed: true });
    await refresh(true);
  });
  toggle.onclick = () => run(async () => {
    await api({ op: 'toggle', id: key, revision: record.revision, enabled: !record.enabled, confirmed: true });
    await refresh();
  });
  el('workflowRefresh').onclick = () => run(() => refresh());
  el('workflowReview').onclick = () => run(async () => {
    const { roles } = await request('workspaces', { op: 'data', id: key });
    const choices = roles.slice(0, 2);
    if (!consent().authorize_model || !choices.length || !confirm('请确认由 ' + choices.map(role => role.name).join('、') + ' 分工评审本次需求。')) return;
    const result = await api({ op: 'collaborate', id: key, roles: choices.map(role => role.id), ...consent() });
    status.textContent = result.suggestions.map(s => choices.find(r => r.id === s.role)?.name + ' · ' + s.duty + ' ' + s.text).join(' / ');
  });
})();
