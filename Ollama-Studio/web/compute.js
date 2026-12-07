'use strict';
window.ComputeStudio = (() => {
  const by = id => document.getElementById(id);
  const node = (tag, text) => {
    const result = document.createElement(tag);
    if (text !== undefined) result.textContent = text;
    return result;
  };
  const real = value => typeof value === 'number' && Number.isFinite(value);
  const amount = (value, unit = '', digits = 1) => real(value) ? `${value.toFixed(digits)}${unit}` : 'Sin lectura';
  const bytes = value => real(value) ? (value >= 1024**3 ? amount(value/1024**3, ' GiB', 2) : value >= 1024**2 ? amount(value/1024**2,' MiB') : amount(value/1024, ' KiB')) : 'Sin lectura';
  const vram = value => bytes(real(value) ? value * 1024**2 : null);
  const names = {auto:'Automático', cpu:'Solo CPU', cuda:'NVIDIA por UUID', all:'Todas las NVIDIA'};
  const stages = {queued:'Operación en cola', waiting:'Esperando al motor', applying:'Cambiando la configuración',
    switching:'Aplicando perfil temporal', warming:'Cargando el modelo', running:'Midiendo inferencia',
    restoring:'Restaurando el perfil', cancelling:'Cancelando', applied:'Configuración aplicada',
    completed:'Benchmark completado', recovered:'Se recuperó el motor', rejected:'No se pudo cambiar el motor',
    cancelled:'Operación cancelada', failed:'Motor sin servicio', error:'Revisa el resultado'};
  const cardViews = new Map();
  const sources = new Map();
  const series = [];
  let adapter, sample, status, timer, statusRequest, dirty = false, selected = new Set();
  let benchmarkId = '', lastOperation = '', profilesKey = '', lastSample = null, submitting = false;

  function small(text) { return node('small', text); }
  function visible() { return by('hardwareDialog').open && !document.hidden; }
  function applyBusy() { return submitting || Boolean(status?.operation && !status.operation.done); }
  function profileText(selection) {
    if (!selection) return 'Sin confirmar';
    const suffix = selection.devices?.length ? ` · ${selection.devices.map(device => device.slice(-8)).join(', ')}` : '';
    return (names[selection.mode] || selection.mode) + suffix;
  }
  function summaryItem(title, text) {
    const item = node('div');
    item.append(node('span', title), node('strong', text));
    return item;
  }
  function getSelection() {
    const mode = by('computeMode').value;
    return {mode, devices: mode === 'cuda' ? [...selected] : [], spread: !by('computeSpreadPanel').hidden && by('computeSpread').checked};
  }
  function validateDraft() {
    const mode = by('computeMode').value;
    const allowed = sample?.compute_policy?.selectable_nvidia || [];
    const absent = [...selected].filter(device => !allowed.includes(device));
    const count = mode === 'all' ? allowed.length : mode === 'cuda' ? selected.size : 0;
    const spread = count > 1 && ['cuda','all'].includes(mode);
    by('computeSpreadPanel').hidden = !spread;
    if (!spread) by('computeSpread').checked = false;
    const explanation = mode === 'cuda' && absent.length
      ? `GPU seleccionadas sin acceso: ${absent.map(device => device.slice(-8)).join(', ')}. Puedes desmarcarlas o elegir otro modo.`
      : ['cuda','all'].includes(mode) ? `${count} GPU en la selección. La distribución efectiva se comprueba durante la ejecución.`
        : mode === 'auto' ? 'Ollama decide el dispositivo y conserva los filtros del entorno.'
          : 'El motor se reiniciará con los backends acelerados desactivados.';
    by('computeDraft').textContent = explanation;
    by('computeRestrictions').textContent = sample?.compute_policy?.restriction || '';
    by('applyCompute').disabled = !status?.available || applyBusy() || (mode === 'cuda' && (!selected.size || absent.length > 0)) || (mode === 'all' && !allowed.length);
    by('computeMode').disabled = !status?.available || applyBusy();
    for (const [id, card] of cardViews) {
      card.input.checked = mode === 'all' ? allowed.includes(id) : mode === 'cuda' && selected.has(id);
      card.input.disabled = applyBusy() || !status?.available || mode !== 'cuda' || !allowed.includes(id) && !selected.has(id);
    }
  }
  function makeCard(id) {
    const container = node('article');
    container.className = 'compute-card';
    const input = node('input');
    input.type = 'checkbox';
    const name = node('span');
    const label = node('label');
    label.append(input, name);
    const capacity = small();
    const progress = node('progress');
    progress.max = 100;
    const activity = small();
    const details = node('details');
    const extra = node('div');
    details.append(node('summary', 'PCIe y sensores'), extra);
    container.append(label, capacity, progress, activity, details);
    input.addEventListener('change', () => {
      dirty = true;
      input.checked ? selected.add(id) : selected.delete(id);
      validateDraft();
    });
    return {container, input, name, capacity, progress, activity, extra};
  }
  function renderCards() {
    const cards = by('computeCards');
    const current = new Set();
    const allowed = sample?.compute_policy?.selectable_nvidia || [];
    const visible = sample?.engine?.profile?.permitted_gpu;
    for (const gpu of sample?.gpus || []) {
      const id = gpu.uuid || gpu.id;
      if (!id || current.has(id)) continue;
      current.add(id);
      if (!cardViews.has(id)) {
        const card = makeCard(id);
        cardViews.set(id, card);
        cards.append(card.container);
      }
      const card = cardViews.get(id);
      card.name.textContent = `${gpu.name}${gpu.uuid ? ` · ${gpu.uuid.slice(-8)}` : ''}`;
      const attribution = gpu.attribution;
      const own = attribution?.processes?.length ? `Runner identificado · ${vram(attribution.own_vram_mib)} atribuibles`
        : attribution ? 'Sin runner propio en esta muestra' : 'Atribución no disponible';
      const permission = Array.isArray(visible) ? (visible.includes(id) ? 'Permitida por el motor' : 'Excluida por el perfil') : 'Visibilidad pendiente de observación';
      const backend = allowed.includes(id) ? 'Seleccionable por CUDA' : gpu.selectable ? 'Restringida por el entorno' : 'Selección no disponible para este dispositivo';
      card.capacity.textContent = `${vram(gpu.used)} en uso · ${vram(gpu.free)} libres de ${vram(gpu.total)} · Utilización global ${amount(gpu.util, '%')}`;
      card.progress.hidden = !real(gpu.util);
      if (real(gpu.util)) card.progress.value = gpu.util;
      card.progress.setAttribute('aria-label', `Utilización global de ${card.name.textContent}`);
      card.activity.textContent = `${backend} · ${permission} · ${own}`;
      const pcie = `Bus ${gpu.pci_bus_id || 'sin lectura'} · PCIe ${amount(gpu.pcie_generation, '', 0)} ×${amount(gpu.pcie_width, '', 0)} · máximo ${amount(gpu.pcie_max_generation, '', 0)} ×${amount(gpu.pcie_max_width, '', 0)}`;
      const sensor = `${amount(gpu.temp,' °C')} · ${amount(gpu.watts,' W')} · Núcleo ${amount(gpu.core_mhz,' MHz',0)} · Memoria ${amount(gpu.memory_mhz,' MHz',0)} · Ventilador ${amount(gpu.fan_percent,'%')}`;
      card.extra.replaceChildren(small(pcie), small(sensor), small(`Controlador ${gpu.driver_version || gpu.driver || 'sin lectura'}`));
      if (gpu.pci_topology?.length) card.extra.append(small(gpu.pci_topology.join(' → ')));
      if (real(gpu.numa_node) && gpu.numa_node >= 0) card.extra.append(small(`Nodo NUMA ${gpu.numa_node}`));
      if (attribution) card.extra.append(small(`${attribution.other_compute_processes} procesos de cómputo de otros programas. Actividad de cómputo por PID sin lectura.`));
    }
    for (const [id, card] of cardViews) {
      if (!current.has(id)) { card.container.remove(); cardViews.delete(id); }
    }
    const fallback = by('computeEmpty');
    if (!current.size && !fallback) {
      const empty = small(sample?.gpu_error || 'No se identificó una GPU. Puedes usar CPU.');
      empty.id = 'computeEmpty'; cards.append(empty);
    } else if (current.size && fallback) fallback.remove();
    validateDraft();
  }
  function systems() {
    const result = document.createDocumentFragment();
    if (!sample) return result;
    const c = sample.cpu || {}, m = sample.ram || {}, swap = sample.swap || {};
    const article = (name, values) => {
      const row = node('article');
      row.append(node('h4', name), ...values.map(small));
      result.append(row);
    };
    article('Procesador', [c.name || 'Modelo sin lectura',
      [c.vendor, c.architecture, c.physical_cores ? `${c.physical_cores} núcleos físicos` : null, c.logical_cores ? `${c.logical_cores} hilos` : null].filter(Boolean).join(' · '),
      `Uso ${amount(c.percent,'%')} · ${amount(c.temperature,' °C')} · Carga 1/5/15 min ${[c.load1,c.load5,c.load15].map(value=>amount(value,'',2)).join(' / ')}`,
      `Frecuencia media ${amount(c.current_mhz,' MHz')} · máxima ${amount(c.maximum_mhz,' MHz')}`]);
    if (c.per_cpu?.length) {
      const details = node('details');
      details.append(node('summary', 'Uso por hilo lógico'), small(c.per_cpu.map(cpu=>`${cpu.cpu}: ${amount(cpu.percent,'%')}`).join(' · ')));
      result.lastChild.append(details);
    }
    article('Memoria y SWAP', [`RAM ${bytes(m.used)} en uso · ${bytes(m.total)} total`,
      `${bytes(m.available)} disponible · ${bytes(m.free)} libre · ${bytes(m.reclaimable_cache)} de caché recuperable estimada`,
      `SWAP ${bytes(swap.used)} / ${bytes(swap.total)} · presión de memoria a 10 s ${amount(m.pressure_avg10?.some,'%')}`]);
    for (const disk of sample.storage || []) {
      article(`${disk.roles.length ? disk.roles.map(role=>role==='studio'?'Studio':'Modelos').join(' y ')+' · ' : ''}${disk.name || 'Volumen'}`,
        [`${disk.filesystem}${disk.kind ? ' · '+disk.kind : ''} · ${bytes(disk.used)} en uso · ${bytes(disk.available)} disponibles de ${bytes(disk.total)}`,
         `Lectura ${bytes(disk.read_bytes_s)}/s · Escritura ${bytes(disk.write_bytes_s)}/s · Actividad ${amount(disk.busy_percent,'%')}`]);
    }
    if (sample.processes?.length) {
      article('Procesos propios · bytes observados', sample.processes.slice(0,12).map(process =>
        `${process.role} PID ${process.pid} · PSS ${bytes(process.pss)} · RSS ${bytes(process.rss)} · compartida ${bytes(process.shared_rss)} · Disco leído ${bytes(process.read_bytes)} · escrito ${bytes(process.write_bytes)}`));
    }
    return result;
  }
  function updateSystems(id) {
    const root = by(id);
    const expanded = root.querySelector('details')?.open;
    root.replaceChildren(systems());
    const details = root.querySelector('details');
    if (details && expanded) details.open = true;
  }
  function drawHistory() {
    const canvas = by('resourceHistoryChart');
    const options = adapter.monitor();
    if (!options.history || !series.length || !by('resourcesDialog').open) return;
    const ctx = canvas.getContext('2d');
    const {width, height} = canvas;
    ctx.clearRect(0, 0, width, height);
    ctx.lineWidth = 1; ctx.strokeStyle = '#7a7b8766';
    for (const line of [5, height/2, height-5]) {
      ctx.beginPath(); ctx.moveTo(0,line); ctx.lineTo(width,line); ctx.stroke();
    }
    for (const [key,color] of [['cpu','#5277e9'],['ram','#2a9c74']]) {
      ctx.strokeStyle = color; ctx.lineWidth = 2.5; ctx.beginPath();
      let drawing = false;
      series.forEach((value, index) => {
        if (!real(value[key])) { drawing = false; return; }
        const x = width * index/Math.max(1, series.length - 1), y = height-5-(height-10)*value[key]/100;
        drawing ? ctx.lineTo(x,y) : ctx.moveTo(x,y);
        drawing = true;
      });
      ctx.stroke();
    }
  }
  function paintSummary() {
    const engine = sample?.engine || status?.engine;
    by('computeHealth').textContent = engine?.connected ? `Ollama ${engine.version || ''} activo` : 'Motor sin conexión';
    const using = (sample?.gpus || []).filter(card=>card.attribution?.processes?.length).map(card=>`${card.name} · ${vram(card.attribution.own_vram_mib)}`);
    by('computeSummary').replaceChildren(summaryItem('Solicitado', profileText(status?.saved?.requested)),
      summaryItem('Aplicado', profileText(engine?.profile?.selection)), summaryItem('GPU con runner observado', using.join(' / ') || 'Sin atribución en esta muestra'));
    by('runningCards').replaceChildren(...(sample?.running || []).map(model=>node('p',
      `${model.name || model.model} · ${bytes(model.size_vram)} de VRAM informada · Contexto ${model.context_length || 'sin lectura'}`)));
  }
  function profileChoices() {
    const choices = [['cpu', 'Solo CPU', {mode:'cpu'}], ['auto','Automático',{mode:'auto'}]];
    const allowed = sample?.compute_policy?.selectable_nvidia || [];
    if (allowed.length) choices.push(['all', 'Todas las NVIDIA', {mode:'all'}]);
    for (const card of sample?.gpus || []) {
      if (allowed.includes(card.uuid)) choices.push([card.uuid, `${card.name} · ${card.uuid.slice(-8)}`, {mode:'cuda', devices:[card.uuid]}]);
    }
    const saved = status?.saved?.applied;
    if (saved?.mode === 'cuda' && saved.devices?.length > 1) choices.push(['saved','Combinación aplicada',saved]);
    const signature = JSON.stringify(choices);
    if (signature === profilesKey) return;
    profilesKey = signature;
    const root = by('benchmarkProfiles');
    const chosen = new Set([...root.querySelectorAll('input:checked')].map(input=>input.value));
    sources.clear(); root.replaceChildren();
    for (const [key,text,profile] of choices) {
      sources.set(key,profile);
      const label = node('label'); label.className = 'checkbox-label';
      const input = node('input'); input.type='checkbox'; input.value=key; input.checked=chosen.has(key);
      label.append(input,node('span',text)); root.append(label);
    }
  }
  function onSample(data) {
    sample = data;
    if (adapter.monitor().history && data.sampled_at !== lastSample) {
      series.push({cpu:data.cpu?.percent, ram:data.ram?.percent});
      if (series.length > 60) series.shift();
      lastSample = data.sampled_at;
    }
    if (visible()) { renderCards(); paintSummary(); profileChoices(); updateSystems('computeSystem'); }
    if (by('resourcesDialog').open) { updateSystems('resourceExtra'); drawHistory(); }
  }
  function showTab(panel) {
    for (const button of document.querySelectorAll('[data-compute-tab]')) {
      const active = button.dataset.computeTab===panel;
      button.setAttribute('aria-pressed',String(active));
      by(button.dataset.computeTab).hidden = !active;
    }
    if (panel==='benchmarkPanel') loadHistory();
  }
  function modelOptions() {
    const field = by('benchmarkModel');
    const names = adapter.models().filter(model=>model.local !== false).map(model=>model.name);
    const old = field.value;
    if (JSON.stringify(names) === field.dataset.names) return;
    field.dataset.names=JSON.stringify(names);
    field.replaceChildren(...names.map(name=>new Option(name,name)));
    if (names.includes(old)) field.value=old;
  }
  async function poll() {
    if (statusRequest) return statusRequest;
    clearTimeout(timer);
    statusRequest = (async () => {
      try {
        status = await adapter.api('/api/compute');
        const operation = status.operation;
        if (!dirty && status.saved?.requested) {
          by('computeMode').value=status.saved.requested.mode;
          selected=new Set(status.saved.requested.devices || []);
          by('computeSpread').checked=Boolean(status.saved.requested.spread);
        }
        const message = [stages[operation?.phase], operation?.message || status.saved?.error || status.error].filter(Boolean).join(' · ');
        if (operation?.kind === 'benchmark') by('benchmarkStatus').textContent = message || 'Benchmark listo.';
        else by('computeStatus').textContent = message || (status.available ? '' : 'Inicia desde el lanzador portable para aplicar perfiles.');
        by('cancelCompute').hidden = operation?.kind !== 'profile' || !operation.can_cancel;
        by('cancelBenchmark').hidden = operation?.kind !== 'benchmark' || !operation.can_cancel;
        by('startBenchmark').disabled = !status.available || applyBusy();
        renderCards(); paintSummary(); profileChoices(); modelOptions();
        if (operation?.done && operation.id !== lastOperation) {
          lastOperation=operation.id;
          adapter.refresh();
          if (operation.kind==='benchmark' && operation.result?.benchmark) await loadHistory(operation.result.benchmark);
        }
      } catch (error) { by('computeStatus').textContent=error.message; }
      finally {
        statusRequest=null;
        if (visible() && (applyBusy() || !status)) timer=setTimeout(poll,650);
      }
    })();
    return statusRequest;
  }
  async function loadHistory(key) {
    try {
      const result = await adapter.api('/api/benchmarks');
      const list=by('benchmarkHistory');
      const selectedKey=key||list.value;
      list.replaceChildren(...result.benchmarks.map(item=>new Option(`${item.model} · ${new Date(item.created_at*1000).toLocaleString()} · ${stages[item.status] || item.status}`,item.id)));
      by('benchmarkHistoryField').hidden=!list.options.length;
      if (result.benchmarks.some(item=>item.id===selectedKey)) list.value=selectedKey;
      if (list.value) await openResult(list.value);
    } catch(error) { by('benchmarkStatus').textContent=error.message; }
  }
  async function openResult(id) {
    const data=await adapter.api(`/api/benchmark?id=${encodeURIComponent(id)}`);
    benchmarkId=id;
    const output=by('benchmarkResults'); output.replaceChildren();
    output.append(node('h4',data.model),small(`Digest ${data.digest.slice(0,16)} · Ollama ${data.engine_version || 'sin versión'} · ${data.quantization || 'cuantización sin lectura'}`));
    const graph=node('div'); graph.className='compute-bench-bars';
    const longest=Math.max(1,...data.summary.map(row=>row.first_p50_ms||0));
    for (const item of data.summary) {
      const profile=data.parameters.profiles[item.profile_index];
      const label=node('label');
      label.append(node('span',`${profileText(profile)} · ${item.mode==='cold'?'fría':'caliente'}`));
      const bar=node('progress');bar.max=longest;
      if (real(item.first_p50_ms)) bar.value=item.first_p50_ms;else bar.hidden=true;
      bar.title=amount(item.first_p50_ms,' ms');label.append(bar);graph.append(label);
    }
    output.append(graph);
    const tableWrap=node('div'); tableWrap.className='compute-table-wrap';
    const table=node('table'); table.className='compute-table';
    const head=node('thead'); const headings=node('tr');
    for (const title of ['Perfil','Carga','Muestras','Mín.','p50 primer texto','Máx.','p95','Tokens/s']) headings.append(node('th',title));
    head.append(headings); table.append(head);
    const body=node('tbody');
    for (const item of data.summary) {
      const row=node('tr');
      const values=[profileText(data.parameters.profiles[item.profile_index]), item.mode==='cold'?'Fría':'Caliente',item.samples,
        amount(item.first_min_ms,' ms'),amount(item.first_p50_ms,' ms'),amount(item.first_max_ms,' ms'),real(item.first_p95_ms)?amount(item.first_p95_ms,' ms'):'Menos de 20',amount(item.decode_median_tps,'')];
      for (const value of values) row.append(node('td',value)); body.append(row);
    }
    table.append(body);tableWrap.append(table);output.append(tableWrap);
    const detail=node('details'); detail.className='advanced-settings';detail.append(node('summary','Muestras individuales'));
    for (const row of data.rows) {
      const used=row.resources?.gpu_observed?.filter(gpu=>gpu.runner_observed).map(gpu=>`${gpu.name} ${vram(gpu.vram_peak_mib)}`).join(' · ');
      detail.append(node('p',`${profileText(data.parameters.profiles[row.profile_index])} · ${row.mode==='cold'?'fría':'caliente'} ${row.repetition} · carga ${amount(row.load_ms,' ms')} · prefill ${amount(row.prefill_ms,' ms')} · decodificación ${amount(row.decode_ms,' ms')} · contexto ${row.effective_context || 'sin lectura'}${used?' · '+used:''}`));
    }
    output.append(detail);
    const exports=node('div'); exports.className='compute-actions';
    for (const kind of ['json','csv','xlsx']) {
      const button=node('button',`Exportar ${kind.toUpperCase()}`);button.type='button';button.className='button quiet compact';
      button.onclick=()=>adapter.download(`/api/benchmark/export?id=${encodeURIComponent(benchmarkId)}&format=${kind}`,`benchmark.${kind}`);
      exports.append(button);
    }
    output.append(exports);
  }
  async function editRequest(path, payload, notice) {
    submitting=true;validateDraft();by('startBenchmark').disabled=true;
    try { await adapter.api(path,payload); dirty=false; }
    catch(error) { notice.textContent=error.message; }
    finally { submitting=false; await poll(); }
  }
  function init(params) {
    adapter=params;
    for (const button of document.querySelectorAll('[data-compute-tab]')) button.onclick=()=>showTab(button.dataset.computeTab);
    by('computeMode').onchange=()=>{dirty=true;validateDraft();};
    by('computeSpread').onchange=()=>{dirty=true;};
    by('computeForm').onsubmit=async event=>{
      event.preventDefault();
      if (by('applyCompute').disabled || !window.confirm('¿Aplicar la configuración cuando el motor termine sus tareas activas?')) return;
      await editRequest('/api/compute',{selection:getSelection()},by('computeStatus'));
    };
    const cancel=()=>status?.operation && editRequest(`/api/compute/${status.operation.id}/cancel`,{},status.operation.kind==='profile'?by('computeStatus'):by('benchmarkStatus'));
    by('cancelCompute').onclick=cancel;
    by('cancelBenchmark').onclick=cancel;
    by('benchmarkHistory').onchange=()=>openResult(by('benchmarkHistory').value).catch(error=>by('benchmarkStatus').textContent=error.message);
    by('benchmarkForm').onsubmit=async event=>{
      event.preventDefault();
      const profiles=[...by('benchmarkProfiles').querySelectorAll('input:checked')].map(input=>sources.get(input.value));
      const payload={model:by('benchmarkModel').value,mode:by('benchmarkMode').value,prompt:by('benchmarkPrompt').value,
        expected:by('benchmarkExpected').value,profiles};
      for (const [field,id] of Object.entries({context:'benchmarkContext',output:'benchmarkOutput',repetitions:'benchmarkRepeats',temperature:'benchmarkTemperature',seed:'benchmarkSeed'})) payload[field]=Number(by(id).value);
      await editRequest('/api/benchmarks',payload,by('benchmarkStatus'));
    };
    by('catalogLookup').onsubmit=async event=>{
      event.preventDefault();
      const value=by('catalogLookupStatus');value.textContent='Consultando el registro público…';
      try {
        const result=await adapter.api('/api/model-catalog/lookup',{tag:by('catalogTag').value.trim()});
        value.textContent=`${result.tag} · ${bytes(result.layer_bytes)} en ${result.layer_count} capas · Digest ${result.digest.slice(0,16)}${result.download_available?' · Disponible en el catálogo local.':' · Consulta informativa.'}`;
      } catch(error) { value.textContent=error.message; }
    };
    by('monitorInterval').onchange=()=>adapter.setMonitor(Number(by('monitorInterval').value),by('monitorHistory').checked);
    by('monitorHistory').onchange=()=>{if (!by('monitorHistory').checked)series.length=0;adapter.setMonitor(Number(by('monitorInterval').value),by('monitorHistory').checked);drawHistory();};
    by('resourceCharts').addEventListener('toggle',drawHistory);
    document.addEventListener('visibilitychange',()=>{if (visible())poll();});
  }
  function open() { modelOptions(); if (sample)onSample(sample); poll(); }
  function openResources() {
    const options=adapter.monitor();
    by('monitorInterval').value=String(options.interval);
    by('monitorHistory').checked=options.history;
    if (sample) onSample(sample);
  }
  return {init, open, openResources, onSample, modelOptions, showTab};
})();
