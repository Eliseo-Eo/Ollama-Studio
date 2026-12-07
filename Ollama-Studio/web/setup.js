'use strict';
const node = id => document.getElementById(id);
const token = location.hash.slice(1);
let timer;
let selection = null;
let directory = null;
let uninstall = null;
let started = null;
let lastProgress = null;
let lastProgressAt = null;

const modelSelection = () => [...document.querySelectorAll('#setupModels input:checked')].map(input=>input.value);
const folder = () => node('destination').value.trim();
const query = value => '?folder=' + encodeURIComponent(value);
const formats = new Intl.NumberFormat('es-MX', {maximumFractionDigits:2});
const gb = bytes => formats.format(bytes / 1e9) + ' GB';

async function api(path, data) {
  const options = {headers:{'X-Setup-Token':token}};
  if (data !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function render(state) {
  clearTimeout(timer);
  const running = state.status === 'running';
  node('components').disabled = running;
  node('destination').disabled = running;
  node('browse').disabled = running;
  node('profile').disabled = running;
  for(const id of ['uninstallPlan','applyProfile','cleanCache','cleanBackups','launchStudio'])
    node(id).disabled=running;
  for(const button of node('removeModels').querySelectorAll('button'))button.disabled=running;
  node('uninstallCommit').disabled = running;
  for(const input of document.querySelectorAll('#setupModels input'))input.disabled = running || input.dataset.installed==='true';
  if(running && started===null){started=state.started_at?state.started_at*1000:Date.now();lastProgressAt=Date.now();}
  const marker=state.phase+'|'+state.progress+'|'+state.packages+'|'+state.log.at(-1);
  if(marker!==lastProgress){lastProgress=marker;lastProgressAt=Date.now();}
  node('liveTime').hidden=!running;
  if(running)node('liveTime').textContent=`Tiempo transcurrido: ${Math.floor((Date.now()-started)/1000)} s · último cambio hace ${Math.floor((Date.now()-lastProgressAt)/1000)} s`;
  else if(started!==null){started=null;refreshInventory();}
  node('installedLocation').hidden=!state.target;
  node('installedLocation').textContent=state.target||'';
  node('install').disabled = running;
  node('close').disabled = running;
  node('status').textContent = state.phase || 'Listo para instalar.';
  node('progress').hidden = !running;
  if (running && state.progress !== null) node('progress').value = state.progress;
  else node('progress').removeAttribute('value');
  const detail = [];
  if (state.progress !== null) detail.push(state.downloaded_gb===null?`Capa del modelo: ${state.progress}%`:`Motor: ${state.progress}% · ${state.downloaded_gb} GB descargados`);
  if (state.total_packages !== null) detail.push(`Paquetes instalados: ${state.packages} de ${state.total_packages}`);
  if (state.speed_gb_s) detail.push(`${formats.format(state.speed_gb_s*1000)} MB/s`);
  if (state.eta_seconds) detail.push(`Restan ≈ ${Math.max(1, Math.round(state.eta_seconds))} s de descarga`);
  if (state.download_plan) detail.push(`Descarga prevista: ${state.download_plan}`);
  node('detail').hidden = !detail.length;
  node('detail').textContent = detail.join(' · ');
  node('log').textContent = state.log.join('\n') || 'Aún no hay actividad.';
  if (running) timer = setTimeout(refresh, 700);
}

async function refresh() {
  try { render(await api('/api/setup')); }
  catch (error) {
    node('status').textContent = error.message;
    timer = setTimeout(refresh, 1600);
  }
}

node('setup').addEventListener('submit', async event => {
  event.preventDefault();
  node('install').disabled = true;
  try {
    render(await api('/api/start', {engine:node('engine').checked, ocr:node('ocr').checked,
      developer_tools:node('developer').checked,folder:folder(),models:modelSelection()}));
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
  node('uninstallCommit').hidden=true;
  uninstall=null;
  try{
    selection=await api('/api/inventory'+query(folder()));
    const labels={base:'Entorno base',engine:'Motor Ollama',ocr:'OCR',developer_tools:'Desarrollo'};
    node('inventoryText').textContent=selection.target+' · '+Object.entries(selection.components)
      .map(([key,installed])=>labels[key]+': '+(installed?'instalado':'pendiente')).join(' · ');
    const usage={env:'Entorno',ollama:'Ollama',models:'Modelos',data:'Datos',cache:'Caché',environment_backups:'Respaldos de entornos'};
    node('storageSummary').textContent=Object.entries(selection.storage||{}).map(([name,size])=>usage[name]+' '+gb(size)).join(' · ');
    const remove=node('removeModels');remove.replaceChildren();
    for(const tag of selection.installed_models){
      const button=document.createElement('button');button.type='button';button.textContent='Retirar '+tag;
      button.onclick=()=>maintain('model',tag,`¿Retirar ${tag} de esta copia?`);
      remove.append(button);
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
node('folderUse').onclick=()=>{node('destination').value=directory.path;node('directoryPicker').hidden=true;refreshInventory();};
node('destination').onchange=refreshInventory;
node('profile').onchange=()=>{
  const profile=node('profile').value;
  if(profile!=='custom'){
    node('engine').checked=true;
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
node('cleanCache').onclick=()=>maintain('storage','cache','¿Limpiar las cachés de la copia elegida?');
node('cleanBackups').onclick=()=>maintain('storage','environment_backups','¿Eliminar los respaldos de entornos de esta copia?');
node('launchStudio').onclick=async()=>{
  try{await api('/api/launch',{folder:folder()});node('status').textContent='Iniciando Ollama Studio…';}
  catch(error){node('status').textContent=error.message;}
};
node('uninstallPlan').onclick=async ()=>{
  try{
    const value=await api('/api/uninstall-plan',{folder:folder(),keep:node('keepProjects').checked});
    uninstall={folder:folder(),keep:node('keepProjects').checked,target:value.target};
    node('uninstallDetails').textContent=value.plan;node('uninstallDetails').hidden=false;
    node('uninstallCommit').hidden=false;
  }catch(error){node('status').textContent=error.message;}
};
node('keepProjects').onchange=()=>{uninstall=null;node('uninstallCommit').hidden=true;node('uninstallDetails').hidden=true;};
node('uninstallCommit').onclick=async ()=>{
  if(!uninstall)return;
  const confirmation=prompt('Escribe la ruta exacta indicada en la vista previa para confirmar.');
  if(confirmation!==uninstall.target)return;
  try{render(await api('/api/uninstall',{...uninstall,confirmation}));}
  catch(error){node('status').textContent=error.message;}
};

if (token) {refresh();refreshInventory();}
else {
  node('setup').hidden = true;
  node('status').textContent = 'Abre la dirección que mostró ABRIR_INSTALADOR.sh.';
}
