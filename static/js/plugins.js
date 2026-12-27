(() => {
  'use strict';

  const stateNames = {
    stopped: '待命', starting: '启动中', running: '运行中', degraded: '降级',
    crashed: '已退出', circuit_open: '已熔断', stopping: '停止中',
  };
  const labels = { install: '安装', enable: '启用', disable: '禁用', stop: '停止', uninstall: '卸载', restart: '重启' };
  const names = { timeout: '进程响应超时', PluginUnavailable: '进程退出或通信中断',
    OSError: '进程启动或通信失败', ValueError: '进程消息格式无效' };
  const list = document.getElementById('pluginList');
  const status = document.getElementById('pluginStatus');
  let busy = false;

  async function api(body) {
    const headers = { 'X-Poji-Core': '1' };
    const options = body ? {
      method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    } : { headers };
    const response = await fetch('/api/core/plugins', { ...options, signal: AbortSignal.timeout(8000) });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || '插件服务暂不可用');
    return data;
  }

  function summarize(plugin) {
    if (!plugin.installed) return '未安装';
    if (!plugin.enabled) return '已禁用';
    if (!plugin.available) return '已停止或依赖不可用';
    return stateNames[plugin.state] || plugin.state;
  }

  function buttons(plugin) {
    if (!plugin.installed) return ['install'];
    if (!plugin.enabled) return ['enable', 'uninstall'];
    return plugin.available && plugin.state !== 'circuit_open'
      ? ['stop', 'restart', 'disable', 'uninstall'] : ['restart', 'disable', 'uninstall'];
  }

  function row(plugin) {
    const item = document.createElement('li');
    item.className = 'glass-card reminder-row';
    const copy = document.createElement('div');
    copy.className = 'reminder-row__copy';
    const title = document.createElement('h2');
    title.textContent = plugin.name;
    const detail = document.createElement('p');
    const items = [summarize(plugin), 'v' + plugin.version];
    if (plugin.mode === 'core-adapter') items.push('核心适配器');
    else items.push(`失败 ${plugin.failures} 次`, `排队 ${plugin.pending} 项`);
    detail.textContent = items.join(' · ');
    copy.append(title, detail);
    if (plugin.reason) {
      const reason = document.createElement('p');
      reason.textContent = names[plugin.reason] || plugin.reason;
      copy.append(reason);
    }
    const group = document.createElement('div');
    group.className = 'reminder-row__actions';
    for (const action of buttons(plugin)) {
      const control = document.createElement('button');
      control.type = 'button';
      control.className = 'soft-button';
      control.textContent = labels[action];
      control.setAttribute('aria-label', labels[action] + plugin.name);
      control.addEventListener('click', () => refresh({ id: plugin.id, action }));
      group.append(control);
    }
    item.append(copy, group);
    return item;
  }

  async function refresh(change) {
    if (busy) return;
    busy = true;
    try {
      if (change) await api(change);
      const { plugins } = await api();
      list.replaceChildren(...plugins.map(row));
      status.textContent = change ? labels[change.action] + '操作已完成' : '';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
    }
  }

  document.getElementById('refreshPlugins').addEventListener('click', () => refresh());
  window.PojiPlugins = { open: () => refresh() };
})();
