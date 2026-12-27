(() => {
  'use strict';

  const statuses = {
    scheduled: '等待提醒', waiting: '等角色回复', ready: '待处理',
    paused: '已暂停', completed: '已完成', cancelled: '已取消',
  };
  const el = (id) => document.getElementById(id);
  const headers = { 'X-Poji-Core': '1' };
  let roles;
  let currentRole;
  let lastSnapshot = '';
  let pendingId = null;
  let refreshing = false;
  let changing = false;

  async function request(body) {
    const options = body ? {
      method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    } : { headers };
    const response = await fetch('/api/core/tasks', { ...options, signal: AbortSignal.timeout(6000) });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || '提醒服务请求失败');
    return data;
  }

  function describe(task) {
    const role = roles().find((item) => item.id === task.character_id);
    const parts = [role?.name || task.character_id, statuses[task.status]];
    if (task.due_at && ['scheduled', 'paused'].includes(task.status)) {
      parts.push(new Date(task.due_at * 1000).toLocaleString());
    }
    if (task.period && task.status === 'scheduled') parts.push(`每 ${task.period / 60} 分钟`);
    return parts.join(' · ');
  }

  function button(label, action, task) {
    const control = document.createElement('button');
    control.type = 'button';
    control.className = action === 'complete' ? 'primary-button' : 'soft-button';
    control.textContent = label;
    control.dataset.action = action;
    control.dataset.task = task.id;
    control.addEventListener('click', () => change(task, action));
    return control;
  }

  function row(task) {
    const item = document.createElement('li');
    item.className = 'glass-card reminder-row';
    item.dataset.status = task.status;
    const copy = document.createElement('div');
    copy.className = 'reminder-row__copy';
    const title = document.createElement('h2');
    title.textContent = task.title;
    const info = document.createElement('p');
    info.textContent = describe(task);
    copy.append(title, info);
    if (task.feedback_text || task.feedback_state === 'pending') {
      const feedback = document.createElement('p');
      feedback.textContent = task.feedback_text || '角色正在准备完成反馈…';
      copy.append(feedback);
    }
    item.append(copy);
    if (!['completed', 'cancelled'].includes(task.status)) {
      const controls = document.createElement('div');
      controls.className = 'reminder-row__actions';
      if (task.status !== 'paused') controls.append(button('完成', 'complete', task));
      controls.append(task.status === 'paused' ? button('继续', 'resume', task) : button('暂停', 'pause', task));
      controls.append(button('取消', 'cancel', task));
      item.append(controls);
    }
    return item;
  }

  function render(tasks) {
    const count = tasks.filter((task) => task.status === 'ready').length;
    const badge = el('reminderCount');
    badge.hidden = !count;
    badge.textContent = String(count);
    badge.setAttribute('aria-label', `${count} 项待处理`);
    const list = el('reminderList');
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset : {};
    list.replaceChildren(...tasks.map(row));
    if (!tasks.length) {
      const empty = document.createElement('li');
      empty.textContent = '还没有提醒';
      list.append(empty);
    }
    if (focused.task) {
      Array.from(list.querySelectorAll('button')).find((control) =>
        control.dataset.task === focused.task && control.dataset.action === focused.action)?.focus();
    }
  }

  async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
      const data = await request();
      const snapshot = JSON.stringify(data.tasks);
      if (snapshot !== lastSnapshot) {
        lastSnapshot = snapshot;
        render(data.tasks);
      }
      if (el('reminderStatus').dataset.pollError) {
        el('reminderStatus').textContent = '';
        delete el('reminderStatus').dataset.pollError;
      }
    } catch (error) {
      el('reminderStatus').dataset.pollError = '1';
      el('reminderStatus').textContent = error.message;
    } finally {
      refreshing = false;
    }
  }

  async function mutate(body, success) {
    if (changing) return;
    changing = true;
    try {
      await request(body);
      delete el('reminderStatus').dataset.pollError;
      el('reminderStatus').textContent = success;
      await refresh();
      return true;
    } catch (error) {
      delete el('reminderStatus').dataset.pollError;
      el('reminderStatus').textContent = error.message;
      return false;
    } finally {
      changing = false;
    }
  }

  function change(task, action) {
    return mutate({ id: task.id, occurrence: task.occurrence, action }, {
      complete: '待办已完成', pause: '提醒已暂停', resume: '提醒已继续', cancel: '待办已取消',
    }[action]);
  }

  function adjustForm() {
    const mode = el('reminderMode').value;
    el('reminderDueField').hidden = mode === 'event';
    el('reminderDue').disabled = mode === 'event';
    el('reminderPeriodField').hidden = mode !== 'interval';
    el('reminderPeriod').disabled = mode !== 'interval';
  }

  async function add(event) {
    event.preventDefault();
    if (changing) return;
    const mode = el('reminderMode').value;
    if (!pendingId) pendingId = crypto.randomUUID();
    const body = { id: pendingId, character_id: el('reminderRole').value,
      title: el('reminderTitle').value, mode };
    if (mode !== 'event') body.due_at = Math.floor(new Date(el('reminderDue').value).getTime() / 1000);
    if (mode === 'interval') body.period = Number(el('reminderPeriod').value) * 60;
    if (await mutate(body, '待办已添加')) {
      el('reminderTitle').value = '';
      pendingId = null;
    }
  }

  window.PojiReminders = {
    init(options) {
      roles = options.characters;
      currentRole = options.currentRole;
      const form = el('reminderForm');
      form.addEventListener('submit', add);
      form.addEventListener('input', () => { pendingId = null; });
      el('reminderMode').addEventListener('change', adjustForm);
      adjustForm();
      refresh();
      setInterval(() => { if (!document.hidden) refresh(); }, 4000);
    },
    open() {
      if (!roles) return;
      const select = el('reminderRole');
      const wanted = select.value || currentRole();
      select.replaceChildren(...roles().map((role) => new Option(role.name, role.id)));
      if (roles().some((role) => role.id === wanted)) select.value = wanted;
      refresh();
    },
  };
})();
