(() => {
  'use strict';
  const id = (name) => document.getElementById(name);
  const select = id('workspaceSelect');
  const status = id('workspaceStatus');
  const editor = id('workspaceDraft');
  const save = id('workspaceSave');
  const history = id('workspaceHistory');
  const view = id('workspaceView');
  const preview = id('workspacePreviewView');
  let current, verified, versions = [], editRevision = 0, sequence = 0, busy = false;
  let entries = [];
  const element = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };

  async function request(area, body) {
    const headers = { 'X-Poji-Core': '1' };
    const init = body === undefined ? { headers } : {
      method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    };
    const response = await fetch('/api/genesis/' + area, init);
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || '请求失败');
    return data;
  }
  const api = (body) => request('workspaces', body);
  async function run(action) {
    if (busy) return;
    busy = true;
    status.textContent = '';
    try { await action(); } catch (error) { status.textContent = error.message; }
    finally { busy = false; }
  }
  function button(label, handler) {
    const control = element('button', label);
    control.type = 'button';
    control.className = 'soft-button';
    control.addEventListener('click', handler);
    return control;
  }
  function inputForm(label, submitLabel, onSubmit) {
    const form = element('form');
    form.className = 'genesis-form';
    const wrapper = element('label');
    wrapper.className = 'field';
    const input = element('input');
    input.required = true;
    input.maxLength = 600;
    wrapper.append(element('span', label), input);
    form.append(wrapper, element('button', submitLabel));
    form.lastChild.className = 'primary-button';
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(async () => {
        await onSubmit(input.value.trim(), form);
        input.value = '';
        await refreshData();
      });
    });
    return form;
  }
  async function act(schema, action, payload) {
    return api({ op: 'action', id: schema.workspace_id, action, payload });
  }
  function showTaskForm(body, schema, data) {
    if (body.querySelector('form')) return;
    const form = inputForm('任务标题', '添加', (title, form) => act(schema, 'task.create', {
      id: crypto.randomUUID(), character_id: form.elements.role.value, title,
      mode: 'once', due_at: Math.floor(new Date(form.elements.due.value).getTime() / 1000),
    }));
    const role = element('select');
    role.name = 'role';
    role.required = true;
    role.replaceChildren(...data.roles.map(item => new Option(item.name, item.id)));
    const timing = element('input');
    timing.type = 'datetime-local';
    timing.required = true;
    timing.name = 'due';
    for (const [label, field] of [['角色', role], ['提醒时间', timing]]) {
      const wrapper = element('label');
      wrapper.className = 'field';
      wrapper.append(element('span', label), field);
      form.insertBefore(wrapper, form.lastChild);
    }
    body.append(form);
  }
  function paragraphList(items, formatter) {
    const ul = element('ul');
    ul.replaceChildren(...items.map(item => element('li', formatter(item))));
    return ul;
  }
  const renderers = {
    text: (body, item) => body.append(element('p', item.text || '')),
    stage: (body, _item, data) => {
      body.append(paragraphList(data.roles, role => role.name));
      if (data.story) body.append(element('p', data.story));
    },
    tasks: (body, item, data, schema, draft) => {
      const ul = element('ul');
      for (const task of data.tasks) {
        const li = element('li', task.title + (task.status === 'completed' ? ' · 已完成' : task.status === 'ready' ? ' · 待处理' : ''));
        if (!draft && item.action === 'task.change' && !['completed', 'cancelled', 'paused'].includes(task.status)) {
          li.append(' ', button('完成', () => run(async () => {
            await act(schema, item.action, { id: task.id, occurrence: task.occurrence, action: 'complete' });
            await refreshData();
          })));
        }
        ul.append(li);
      }
      body.append(data.tasks.length ? ul : element('p', '暂无任务'));
    },
    calendar: (body, _item, data) => body.append(paragraphList(data.tasks.filter(t => t.due_at),
      t => new Date(t.due_at * 1000).toLocaleString() + ' · ' + t.title)),
    progress: (body, _item, data) => {
      const finished = data.tasks.filter(t => t.status === 'completed').length;
      const bar = element('progress');
      bar.max = data.tasks.length || 1;
      bar.value = finished;
      bar.setAttribute('aria-label', '任务完成进度');
      body.append(bar, element('p', finished + ' / ' + data.tasks.length + ' 已完成'));
    },
    timer: body => {
      const time = element('time', new Date().toLocaleTimeString());
      time.className = 'genesis-clock';
      body.append(time);
    },
    table: (body, _item, data) => {
      const table = element('table');
      const header = table.createTHead().insertRow();
      header.append(element('th', '任务'), element('th', '状态'));
      const rows = table.createTBody();
      for (const task of data.tasks) {
        const line = rows.insertRow();
        line.insertCell().textContent = task.title;
        line.insertCell().textContent = task.status === 'completed' ? '已完成' : task.status === 'cancelled' ? '已取消' : '进行中';
      }
      body.append(table);
    },
    knowledge: (body, _item, data) => body.append(paragraphList(data.notes, note => note.text)),
    files: (body, _item, data) => body.append(paragraphList(data.references, note => note.text)),
    devices: (body, _item, data) => {
      const devices = data.devices || [];
      body.append(devices.length ? paragraphList(devices, device =>
        [device.name, device.room, device.value || '尚未观测', device.fresh ? '状态新鲜' : '需在设备页重新读取']
          .filter(Boolean).join(' · ')) : element('p', '暂无已登记设备'));
    },
    input: (body, item, _data, schema, draft) => {
      if (!draft) body.append(inputForm(item.title, '保存', (text) => act(schema, item.action, { id: crypto.randomUUID(), text })));
    },
    button: (body, item, data, schema, draft) => {
      if (!draft) body.append(button(item.title, () => showTaskForm(body, schema, data)));
    },
  };
  function render(target, schema, data, draft = false) {
    target.dataset.theme = schema.theme;
    target.dataset.layout = schema.layout;
    target.replaceChildren(...schema.components.map(item => {
      const body = element('article');
      body.className = 'glass-card genesis-card';
      body.append(element('h2', item.title || schema.title));
      renderers[item.type]?.(body, item, data, schema, draft);
      return body;
    }));
  }
  async function refreshData() {
    const ticket = ++sequence;
    document.dispatchEvent(new CustomEvent('poji-workspace', { detail: current?.schema.workspace_id || '' }));
    if (!current) { view.replaceChildren(); return; }
    const data = await api({ op: 'data', id: current.schema.workspace_id });
    if (ticket === sequence && current) render(view, current.schema, data);
  }
  async function load(wanted) {
    entries = (await api()).workspaces;
    select.replaceChildren(new Option('选择工作台', ''), ...entries.map(item => new Option(item.schema.title, item.schema.workspace_id)));
    current = entries.find(item => item.schema.workspace_id === wanted) || entries[0];
    select.value = current?.schema.workspace_id || '';
    for (const control of ['workspaceEdit', 'workspaceCopy', 'workspaceDelete']) id(control).disabled = !current;
    await refreshData();
  }
  function invalidate() { verified = null; save.disabled = true; preview.replaceChildren(); }
  function draft(schema, revision, prior = []) {
    versions = prior;
    editRevision = revision;
    history.replaceChildren(new Option('选择版本', ''), ...prior.map(item => new Option('版本 ' + item.revision, item.revision)));
    editor.value = JSON.stringify(schema, null, 2);
    const panel = id('workspaceDraftPanel');
    panel.hidden = false;
    panel.open = true;
    invalidate();
    editor.focus();
  }
  async function validateAndPreview(schema) {
    verified = (await api({ op: 'preview', schema })).schema;
    const blank = { tasks: [], notes: [], references: [], roles: [] };
    render(preview, verified, current && current.schema.workspace_id === verified.workspace_id
      ? await api({ op: 'data', id: verified.workspace_id }) : blank, true);
    save.disabled = false;
  }
  select.addEventListener('change', () => run(async () => {
    current = entries.find(item => item.schema.workspace_id === select.value);
    await refreshData();
  }));
  editor.addEventListener('input', invalidate);
  id('workspaceNew').addEventListener('click', () => run(async () => draft((await api({ op: 'template' })).schema, 0)));
  id('workspaceEdit').addEventListener('click', () => run(async () => {
    const selected = current;
    const prior = (await api({ op: 'history', id: selected.schema.workspace_id })).versions;
    draft(selected.schema, selected.revision, prior);
  }));
  history.addEventListener('change', () => {
    const entry = versions.find(item => String(item.revision) === history.value);
    if (entry) { editor.value = JSON.stringify(entry.schema, null, 2); invalidate(); }
  });
  id('workspacePreview').addEventListener('click', () => run(async () => { invalidate(); await validateAndPreview(JSON.parse(editor.value)); }));
  save.addEventListener('click', () => run(async () => {
    if (!verified) return;
    const result = await api({ op: 'save', schema: verified, revision: editRevision, confirmed: true });
    id('workspaceDraftPanel').hidden = true;
    await load(result.schema.workspace_id);
    status.textContent = '工作台已保存';
  }));
  id('workspaceCopy').addEventListener('click', () => run(async () => {
    const result = await api({ op: 'copy', id: current.schema.workspace_id, confirmed: true });
    await load(result.schema.workspace_id);
  }));
  id('workspaceDelete').addEventListener('click', () => run(async () => {
    if (!confirm('删除此工作台布局？提醒仍保存在提醒页。')) return;
    await api({ op: 'delete', id: current.schema.workspace_id, revision: current.revision, confirmed: true });
    await load();
  }));
  id('workspacePropose').addEventListener('submit', (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    run(async () => {
      status.textContent = '正在生成提案…';
      const generated = (await api({ op: 'propose', request: form.elements.request.value, authorize_model: form.elements.authorize.checked })).schema;
      draft(generated, 0);
      await validateAndPreview(generated);
      status.textContent = '请核对提案后确认保存';
    });
  });
  setInterval(() => {
    for (const time of view.querySelectorAll('.genesis-clock')) time.textContent = new Date().toLocaleTimeString();
  }, 1000);
  window.PojiGenesis = { open: () => run(() => load(select.value)), request, run, selected: () => current, refreshData };
})();
