(() => {
  'use strict';
  const el = key => document.getElementById(key);
  const status = el('deviceStatus');
  const toggle = el('deviceStop');
  const api = body => window.PojiGenesis.request('devices', body);
  let stopped = false, pending = false;

  async function run(action) {
    if (pending) return;
    pending = true;
    try { await action(); } catch (error) { status.textContent = error.message; }
    finally { pending = false; }
  }
  function control(text, click) {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'soft-button';
    item.textContent = text;
    item.addEventListener('click', () => run(click));
    return item;
  }
  function row(device) {
    const panel = document.createElement('article');
    panel.className = 'glass-card genesis-card';
    const name = document.createElement('h2');
    name.textContent = device.name;
    const info = document.createElement('p');
    info.textContent = [device.room, device.provider === 'ha' ? 'Home Assistant' : 'MQTT', '尚未读取'].filter(Boolean).join(' · ');
    function update(result) {
      const names = { observed: '已读取', unavailable: '不可用', failed: '未执行', confirmed: '已核验', unknown: '结果未知，请先读取设备核验' };
      const observed = result.observed_at ? ' · ' + new Date(result.observed_at * 1000).toLocaleTimeString() : '';
      info.textContent = (names[result.status] || '未执行') + (result.value ? ' · ' + result.value : '') + observed;
    }
    panel.append(name, info, control('读取状态', async () => update((await api({ op: 'observe', id: device.id })).result)));
    if (device.can_set && !stopped) {
      for (const on of [true, false]) {
        const label = on ? '开灯' : '关灯';
        panel.append(' ', control(label, async () => {
          if (!confirm('确认' + label + '：' + device.name + '？')) return;
          update((await api({ op: 'set', id: device.id, on, command: crypto.randomUUID(), confirmed: true })).result);
        }));
      }
    }
    return panel;
  }
  async function refresh() {
    const data = await api();
    stopped = data.stopped;
    toggle.textContent = stopped ? '恢复控制' : '暂停控制';
    status.textContent = data.devices.length ? '' : '尚未登记设备。配置方式见发行包中的 Genesis 验收文档。';
    el('deviceView').replaceChildren(...data.devices.map(row));
  }
  toggle.onclick = () => run(async () => {
    if (!confirm(stopped ? '恢复设备控制？' : '暂停新的设备控制？')) return;
    await api({ op: stopped ? 'resume' : 'stop', confirmed: true });
    await refresh();
  });
  el('deviceRefresh').onclick = () => run(refresh);
  const simulator = el('edgeSimulator');
  async function simulate(body) {
    const { state } = await window.PojiGenesis.request('edge-simulator', body);
    el('edgeStatus').textContent = '模拟指示灯：' + (state.output ? '亮' : '灭') +
      (state.paused ? ' · 已暂停' : '') + (state.rule ? ' · 阈值 ' + state.rule.threshold + ' °C' : '');
  }
  simulator.onsubmit = event => {
    event.preventDefault();
    run(() => simulate({ op: 'sample', value: Number(simulator.elements.sample.value), sample: crypto.randomUUID() }));
  };
  el('edgeDeploy').onclick = () => run(() => simulate({ op: 'deploy', confirmed: true, rule: {
    schema_version: 1, threshold: Number(simulator.elements.threshold.value), expires: Math.floor(Date.now() / 1000) + 3600,
  } }));
  el('edgePause').onclick = () => run(() => simulate({ op: 'pause', confirmed: true }));
  el('edgeRollback').onclick = () => run(() => simulate({ op: 'rollback', confirmed: true }));
  window.PojiDevices = { open: () => run(refresh) };
})();
