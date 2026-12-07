'use strict';
const node = id => document.getElementById(id);
let timer;
let selection = null;
let directory = null;
let uninstall = null;
let started = null;
let lastProgress = null;
let lastProgressAt = null;
let inventoryRequest = 0;
let updateReview = 0;
let updatePlan = null;
let lastResult = null;

const modelSelection = () => [...document.querySelectorAll('#setupModels input:checked')].map(input=>input.value);
const folder = () => node('destination').value.trim();
const query = value => '?folder=' + encodeURIComponent(value);
const formats = new Intl.NumberFormat('es-MX', {maximumFractionDigits:2});
const gb = bytes => formats.format(bytes / 1e9) + ' GB';

async function api(path, data) {
  const options = {headers:{}};
  if (data !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(data);
  }
  const response = await StudioSession.fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || 'La operación no respondió como se esperaba.');
    error.status = response.status;
    throw error;
  }
  return result;
}

function render(state) {
  clearTimeout(timer);
  const running = state.status === 'running';
  node('components').disabled = running;
  node('destination').disabled = running;
  node('browse').disabled = running;
  node('profile').disabled = running;
  for (const id of ['applyProfile','cleanupApply','verify','repair','scan','diagnostic','previewUpdate',
                         'uninstallPlan','packagePath','legacy','changeProfile','cleanupCategory','recoverUpdate',
                         'backupCategories','backupPath','backupDigest','exportBackup','restoreBackup',
                         'restoreCategory','trustedUpdateHash'])
    node(id).disabled=running;
  syncUpdateButton(running);
  node('launchStudio').disabled = running || !selection?.components?.engine;
  node('rollback').disabled = running || !selection?.rollback_available;
  node('cancelOperation').hidden = !running || !state.cancellable;
  for(const button of node('removeModels').querySelectorAll('button'))button.disabled=running;
  node('uninstallCommit').disabled = running || node('confirmRoot').value !== uninstall?.root;
  for(const input of document.querySelectorAll('#setupModels input'))input.disabled = running || input.dataset.installed==='true';
  if(running && started===null){started=state.started_at?state.started_at*1000:Date.now();lastProgressAt=Date.now();}
  const marker=state.phase+'|'+state.progress+'|'+state.packages+'|'+state.log.at(-1);
  if(marker!==lastProgress){lastProgress=marker;lastProgressAt=Date.now();}
  node('liveTime').hidden=!running;
  if(running)node('liveTime').textContent=`Tiempo transcurrido: ${Math.floor((Date.now()-started)/1000)} s · último cambio hace ${Math.floor((Date.now()-lastProgressAt)/1000)} s`;
  else if (started !== null) { started=null; if (!state.server_closing) refreshInventory(); }
  node('installedLocation').hidden=!state.target;
  node('installedLocation').textContent=state.target||'';
  node('install').disabled = running;
  node('close').disabled = running;
  node('status').textContent = state.phase || 'Listo para instalar.';
  node('progress').hidden = !running;
  if (running && state.progress !== null) node('progress').value = state.progress;
  else node('progress').removeAttribute('value');
  const detail = [];
  if (state.downloaded_bytes != null && state.total_bytes != null)
    detail.push(`Motor: ${formats.format(state.progress)} % · ${gb(state.downloaded_bytes)} de ${gb(state.total_bytes)}`);
  else if (state.progress !== null) detail.push(state.downloaded_gb===null?`Capa del modelo: ${state.progress}%`:`Motor: ${state.progress}% · ${state.downloaded_gb} GB descargados`);
  if (state.total_packages !== null) detail.push(`Paquetes instalados: ${state.packages} de ${state.total_packages}`);
  if (state.speed_gb_s) detail.push(`${formats.format(state.speed_gb_s*1000)} MB/s`);
  if (state.eta_seconds) detail.push(`Restan ≈ ${Math.max(1, Math.round(state.eta_seconds))} s de descarga`);
  if (state.download_plan) detail.push(`Descarga prevista: ${state.download_plan}`);
  node('detail').hidden = !detail.length;
  node('detail').textContent = detail.join(' · ');
  node('log').textContent = state.log.join('\n') || 'Aún no hay actividad.';
  if (state.result && lastResult !== state.started_at) {
    lastResult = state.started_at;
    if (state.result.storage) renderStorage(state.result.storage);
    if (state.result.diagnostic) saveDiagnostic(state.result.diagnostic);
    if (state.result.backup) {
      node('backupDigest').value=state.result.sha256;
      node('backupResult').textContent=`Respaldo verificado en ${state.result.backup}. SHA-256 ${state.result.sha256}`;
    } else if (state.result.restored) {
      node('backupResult').textContent='Se comprobó la restauración de la categoría elegida.';
    }
    if (state.result.volume_change_bytes != null)
      node('storageSummary').textContent = `Variación libre observada: ${gb(state.result.volume_change_bytes)}. El volumen puede tener otras escrituras.`;
  }
  if (state.server_closing) {
    node('setup').hidden = true;
    node('status').textContent = state.phase + ' Puedes cerrar esta pestaña.';
  } else if (running) timer = setTimeout(refresh, 500);
}

async function refresh() {
  try { render(await api('/api/setup')); }
  catch (error) {
    node('status').textContent = error.message;
    if (error.status === 401) node('setup').hidden = true;
    else timer = setTimeout(refresh, 1600);
  }
}

node('setup').addEventListener('submit', async event => {
  event.preventDefault();
  node('install').disabled = true;
  try {
    render(await api('/api/start', {engine:node('engine').checked, ocr:node('ocr').checked,
      developer_tools:node('developer').checked,folder:folder(),models:modelSelection(),import_from:node('legacy').value.trim()}));
  } catch (error) {
    node('status').textContent = error.message;
    node('install').disabled = false;
  }
});

node('close').addEventListener('click', async () => {
  try {
    await api('/api/close', {});
    clearTimeout(timer);
    node('setup').hidden = true;
    node('status').textContent = 'Instalador cerrado. Puedes cerrar esta pestaña.';
  } catch (error) { node('status').textContent = error.message; }
});

function updateDiskPlan(){
  if(!selection)return;
  const models=modelSelection().map(tag=>selection.models.find(model=>model.tag===tag)).filter(Boolean);
  const bytes=models.reduce((sum,model)=>sum+model.size_gb*1e9,0);
  const motor=node('engine').checked&&!selection.components.engine?(selection.engine_bytes||0):0;
  const pending=[];
  if(motor)pending.push(`Ollama requiere ≥ ${formats.format(selection.engine_free_bytes/1073741824)} GiB libres durante la preparación`);
  if(!selection.components.base)pending.push('base: ≈ 136 MB de referencia sin caché; el gestor confirma la descarga');
  if(node('ocr').checked&&!selection.components.ocr)pending.push('OCR: por resolver');
  if(node('developer').checked&&!selection.components.developer_tools)pending.push('desarrollo: por resolver');
  node('diskPlan').textContent=[`Libre: ${gb(selection.free_bytes)}`,`Motor y modelos por descargar: ≈ ${gb(bytes+motor)}`,...pending].join(' · ');
}

async function refreshInventory(){
  node('uninstallDetails').hidden=true;
  node('confirmScope').hidden=true;
  uninstall=null;
  const request = ++inventoryRequest;
  try{
    const info=await api('/api/inventory'+query(folder()));
    if(request !== inventoryRequest) return;
    selection=info;
    const labels={base:'Entorno base',engine:'Motor Ollama',ocr:'OCR',developer_tools:'Desarrollo'};
    node('inventoryText').textContent=[
      selection.target,
      selection.release ? `Versión instalada ${selection.release}` : '',
      ...Object.entries(selection.components).map(([key,installed])=>labels[key]+': '+(installed?'instalado':'pendiente'))
    ].filter(Boolean).join(' · ');
    node('version').textContent = selection.release_version || '';
    const maintained = ['dedicated','adopted'].includes(selection.identity_kind);
    node('maintenance').hidden = !maintained;
    node('rollback').disabled = !selection.rollback_available;
    node('launchStudio').disabled = !maintained || !selection.components.engine;
    node('storageSummary').textContent = `Volumen: ${gb(selection.free_bytes)} libres de ${gb(selection.volume_bytes)}.`;
    const remove=node('removeModels');remove.replaceChildren();
    for (const item of selection.model_details || []) {
      const block=document.createElement('div');
      const description=document.createElement('p');
      description.textContent = `${item.tag} · ${gb(item.size)} en el manifiesto · ${gb(item.exclusive_layer_bytes)} de capas sin otras referencias visibles. ${item.running?'En memoria.':'Sin carga observada.'} ${item.unavailable_layers?'Faltan capas.':''}`;
      const digest=document.createElement('small');
      digest.textContent='SHA-256 '+item.digest;
      const button=document.createElement('button');
      button.type='button';
      button.textContent='Retirar del disco';
      button.onclick=()=>maintain('model',item.tag,`¿Retirar ${item.tag} del disco de esta copia? Los blobs compartidos los administra Ollama.`);
      block.append(description,digest,button);
      if (item.running) {
        const unload=document.createElement('button');
        unload.type='button';
        unload.textContent='Descargar de memoria';
        unload.onclick=()=>maintain('model-unload',item.tag,`¿Liberar de memoria ${item.tag}? El modelo seguirá en disco.`);
        block.append(unload);
      }
      remove.append(block);
    }
    node('systemTools').textContent=Object.entries(selection.system)
      .map(([key,installed])=>`${key}: ${installed?'detectado':'sin detectar'}`).join(' · ');
    const cpu=selection.cpu?.name;
    const ram=selection.ram?.total?formats.format(selection.ram.total/1073741824)+' GiB de RAM':null;
    const cards=selection.gpus.map(gpu=>gpu.name+(gpu.total?` · ${formats.format(gpu.total/1024)} GiB de VRAM`:'')).join(' · ')||'GPU o VRAM por medir.';
    node('setupGpu').textContent=[cpu,ram,cards].filter(Boolean).join(' · ');
    const root=node('setupModels');root.replaceChildren();
    for(const model of selection.models){
      const label=document.createElement('label');
      const input=document.createElement('input');input.type='checkbox';input.value=model.tag;
      input.disabled=model.installed;input.dataset.installed=String(model.installed);
      input.onchange=updateDiskPlan;
      const details=document.createElement('small');
      details.textContent=`${model.purpose} · VRAM estimada: ${model.vram_gb_estimate} GiB · ${model.recommendation.label} · Rendimiento por medir`;
      label.append(input,document.createTextNode(`${model.name} · ${model.size_label}${model.installed?' · instalado':''}`),details);
      root.append(label);
    }
    updateDiskPlan();
  }catch(error){
    selection=null;node('inventoryText').textContent=error.message;
    node('diskPlan').textContent='';
  }
}

async function browse(path=''){
  try{
    directory=await api('/api/folders?path='+encodeURIComponent(path));
    node('directoryPath').textContent=directory.path;
    node('directoryPicker').hidden=false;
    node('folderUp').disabled=directory.parent===directory.path;
    const entries=node('directoryEntries');entries.replaceChildren();
    for(const item of directory.folders){
      const button=document.createElement('button');button.type='button';button.textContent=item.name;
      button.onclick=()=>browse(item.path);entries.append(button);
    }
  }catch(error){node('inventoryText').textContent=error.message;}
}

node('browse').onclick=()=>browse(folder());
node('folderUp').onclick=()=>browse(directory.parent);
node('folderUse').onclick=()=>{
  node('destination').value=directory.path;
  node('directoryPicker').hidden=true;
  clearUpdateReview();
  refreshInventory();
};
node('destination').oninput=clearUpdateReview;
node('destination').onchange=refreshInventory;
node('profile').onchange=()=>{
  const profile=node('profile').value;
  if(profile!=='custom'){
    node('engine').checked=profile!=='base';
    node('ocr').checked=profile==='complete';
    node('developer').checked=profile==='complete';
  }
  updateDiskPlan();
};
for(const key of ['engine','ocr','developer'])node(key).onchange=()=>{
  node('profile').value='custom';updateDiskPlan();
};
async function maintain(operation,value,message){
  if(!confirm(message))return;
  try{render(await api('/api/maintenance',{folder:folder(),operation,value}));}
  catch(error){node('status').textContent=error.message;}
}
node('applyProfile').onclick=()=>maintain('profile',node('changeProfile').value,
  '¿Aplicar este perfil? El entorno anterior quedará como respaldo y se conservarán modelos y proyectos.');
node('cleanupApply').onclick = () => {
  const item = node('cleanupCategory').selectedOptions[0];
  maintain('storage', item.value, `¿Eliminar ${item.textContent.toLowerCase()} de la instalación mostrada?`);
};
const action = async (operation, extra={}) => {
  try { render(await api('/api/maintenance', {folder:folder(), operation, ...extra})); }
  catch(error) { node('status').textContent=error.message; }
};
node('exportBackup').onclick = () => {
  const categories = [...node('backupCategories').querySelectorAll(':checked')].map(input=>input.value);
  if (!categories.length || !node('backupPath').value.trim()) {
    node('backupResult').textContent='Escribe una ruta y selecciona los datos que quieres conservar.';
    return;
  }
  action('backup-export', {backup:node('backupPath').value.trim(), categories});
};
node('restoreBackup').onclick = () => action('backup-restore', {
  backup:node('backupPath').value.trim(), value:node('restoreCategory').value,
  sha256:node('backupDigest').value.trim().toLowerCase()
});
node('recoverUpdate').onclick = () => action('recover');
node('verify').onclick = () => action('verify');
node('repair').onclick = () => action('repair');
node('scan').onclick = () => action('scan');
node('diagnostic').onclick = () => action('diagnostic');
node('rollback').onclick = () => {
  if (confirm('¿Verificar y activar la generación anterior?')) action('rollback');
};
function syncUpdateButton(running=false) {
  const digest=node('trustedUpdateHash').value.trim().toLowerCase();
  node('applyUpdate').disabled=running || !updatePlan || folder() !== updatePlan.targetFolder || digest !== updatePlan.sha256;
}
function clearUpdateReview() {
  updateReview += 1;
  updatePlan = null;
  node('updateDetails').textContent = '';
  node('applyUpdate').hidden = true;
  syncUpdateButton();
}
node('trustedUpdateHash').oninput=()=>syncUpdateButton();
node('packagePath').oninput=clearUpdateReview;
node('previewUpdate').onclick = async () => {
  const packagePath = node('packagePath').value.trim();
  const targetFolder = folder();
  clearUpdateReview();
  const request = updateReview;
  try {
    const info = await api('/api/update-plan', {package:packagePath, folder:targetFolder});
    if (request !== updateReview || node('packagePath').value.trim() !== packagePath || folder() !== targetFolder) return;
    updatePlan = {...info, package:packagePath, targetFolder};
    node('updateDetails').textContent = `Versión ${info.version} · ${gb(info.bytes_instalados)} de archivos · SHA-256 ${info.sha256}. Comprueba la huella de la publicación antes de continuar.`;
    node('applyUpdate').hidden = false;
    syncUpdateButton();
  } catch(error) {
    if (request === updateReview) node('updateDetails').textContent=error.message;
  }
};
node('applyUpdate').onclick = () => {
  if (!updatePlan || folder() !== updatePlan.targetFolder || node('applyUpdate').disabled) return;
  const {package:packagePath, sha256} = updatePlan;
  node('applyUpdate').hidden = true;
  updatePlan = null;
  action('update', {package:packagePath, sha256});
};
node('cancelOperation').onclick = async () => {
  node('cancelOperation').hidden = true;
  try { render(await api('/api/cancel', {})); }
  catch(error) { node('status').textContent=error.message; }
};
node('launchStudio').onclick=async()=>{
  try{render(await api('/api/launch',{folder:folder()}));}
  catch(error){node('status').textContent=error.message;}
};
const dismissPlan = () => {
  uninstall = null;
  node('confirmScope').hidden = true;
  node('uninstallDetails').hidden = true;
  node('confirmRoot').value = '';
};
node('uninstallPlan').onclick=async ()=>{
  const requestedFolder = folder();
  const keep = node('keepProjects').checked;
  dismissPlan();
  try {
    const plan = await api('/api/uninstall-plan',{folder:requestedFolder,keep});
    if (requestedFolder !== folder() || keep !== node('keepProjects').checked) return;
    uninstall = {folder:requestedFolder, keep, operation_id:plan.operation_id, root:plan.root};
    const rows = [plan.root, `Instalación ${plan.installation_id} · versión ${plan.version} · generación ${plan.generation}`,
      `Se eliminará: ${plan.remove.join(', ')}`,
      plan.keep.length ? `Se conservará: ${plan.keep.join(', ')}` : 'Se perderán los componentes y datos internos.',
      `Protegidos: ${plan.never_remove.join(', ')}`,
      `Bloques potencialmente recuperables: ${gb(plan.recoverable_upper_bytes)}`,
      `Procesos propios detectados: ${plan.processes.length}`];
    node('uninstallDetails').textContent = rows.join('\n');
    node('uninstallDetails').hidden=false;
    node('confirmScope').hidden=false;
    node('confirmRoot').focus();
  } catch(error){node('status').textContent=error.message;}
};
node('keepProjects').onchange=()=>{
  dismissPlan();
  node('uninstallPlan').textContent = node('keepProjects').checked ? 'Revisar eliminación parcial' : 'Revisar eliminación completa';
};
node('confirmRoot').oninput=()=>{ node('uninstallCommit').disabled = node('confirmRoot').value !== uninstall?.root; };
node('uninstallCancel').onclick=dismissPlan;
node('uninstallCommit').onclick=async ()=>{
  if(!uninstall || node('confirmRoot').value !== uninstall.root) return;
  const {root, ...operation} = uninstall;
  dismissPlan();
  try{render(await api('/api/uninstall',{...operation,confirmation:root}));}
  catch(error){node('status').textContent=error.message;}
};

function renderStorage(storage) {
  node('storageSummary').textContent = `${gb(storage.logical_bytes)} lógicos · ${gb(storage.allocated_bytes)} asignados · hasta ${gb(storage.recoverable_upper_bytes)} recuperables. ${storage.note}`;
  const labels = {application:'Aplicación',env:'Entorno y dependencias',engine:'Motor',models:'Modelos',
    conversations:'Conversaciones',attachments:'Adjuntos',projects:'Proyectos',data:'Datos',
    cache:'Cachés',downloads:'Descargas',logs:'Registros',tmp:'Temporales',trash:'Papelera',
    generations:'Generaciones',benchmarks:'Benchmarks',environment_backups:'Respaldos de entornos',backups:'Respaldos'};
  const list = node('storageDetails');
  list.replaceChildren();
  for (const [key, size] of Object.entries(storage.categories)) {
    const name=document.createElement('dt');
    const value=document.createElement('dd');
    name.textContent=labels[key] || key;
    value.textContent=`${gb(size.logical_bytes)} lógicos · ${gb(size.allocated_bytes)} asignados`;
    list.append(name,value);
  }
}

function saveDiagnostic(report) {
  const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)+'\n'], {type:'application/json'}));
  const link=document.createElement('a');
  link.href=url;
  link.download='ollama-studio-diagnostico.json';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

refresh();
refreshInventory();
