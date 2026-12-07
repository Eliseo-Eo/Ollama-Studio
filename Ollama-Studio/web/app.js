'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const icon = (name, cls = '') => `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const escapeHTML = (value) => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const number = (value) => Number.isFinite(Number(value)) ? Number(value) : 0;
  const measured = (value) => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value)) ? Number(value) : null;
  const count = (n) => new Intl.NumberFormat('es-MX').format(Math.round(number(n)));
  const bytes = (n) => number(n) >= 1073741824 ? `${(number(n) / 1073741824).toFixed(2)} GiB` : number(n) >= 1048576 ? `${(number(n) / 1048576).toFixed(1)} MiB` : number(n) >= 1024 ? `${(number(n) / 1024).toFixed(1)} KiB` : `${count(n)} B`;
  const shortCount = (n) => number(n) >= 1000 ? `${(number(n) / 1000).toFixed(1)}k` : count(n);
  const uuid = () => crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
  const HISTORY_PAGE_SIZE = 40;
  const mobileMenu = window.matchMedia('(max-width:800px)');
  const dialogInvokers = new WeakMap();
  const initialOptions = {temperature:0.2,num_ctx:4096,num_predict:2048,think:'off',protocol:'auto',max_steps:24,allow_tests:false};
  const optionalGeneration={optionTopP:'top_p',optionTopK:'top_k',optionRepeat:'repeat_penalty',optionSeed:'seed',optionThreads:'num_thread',optionKeepAlive:'keep_alive_seconds'};
  const monitorPrefs=()=>({interval:[0,1,3,5].includes(localPrefs.monitor_interval)?localPrefs.monitor_interval:3,history:localPrefs.monitor_history!==false});
  const initialResearch = {kind:'news',count:5,period:'today',timezone:'America/Mexico_City',export_formats:[]};
  const researchPeriods = {today:'Hoy',week:'Últimos 7 días',month:'Últimos 30 días',any:'Sin restricción de fecha'};
  const state = {
    boot:null, project:null, models:[], model:'', modelInfo:{}, conversations:[], conversationId:null,
    historyCursor:null, historyTotal:0, historyRequest:null, historyTimer:null, historyError:'',
    mode:'agent', webEnabled:false, integrations:null, integrationLoading:false, options:{...initialOptions}, attachments:[], selectedFiles:[], runtime:null, probe:null, probeResults:{}, exportView:null, uploads:0, busy:false, stopping:false, connected:false,
    job:null, current:null, metrics:null, folder:null, filesPath:'.', file:null, browseSeq:0, modelSeq:0,
    requestId:null, started:0, elapsedTimer:null, toastTimer:null, runtimeTimer:null, runtimeRequest:null, runtimeReadAt:null, machineSignature:'', polling:false,
    importingProject:false, importingConversation:false, changesLoading:false, checkpointLoading:false, changesProject:null,
    research:{...initialResearch,export_formats:[]}, webDiagnosing:false,
    catalog:null,catalogLoading:false,modelDownload:null,downloadPolling:false,
    preferencesPending:null,preferencesSaving:false,
  };
  let localPrefs = {};
  function loadPreferences(){
    if(!state.boot?.portable){try { localPrefs = JSON.parse(localStorage.getItem('ollama-studio-v3-preferences') || '{}'); } catch (_) { /* Optional browser preferences. */ }}
    else localPrefs=state.boot.preferences||{};
    if(!localPrefs||typeof localPrefs!=='object'||Array.isArray(localPrefs))localPrefs={};
    document.documentElement.dataset.theme=localPrefs.theme==='light'?'light':'dark';
    document.documentElement.dataset.font=['normal','large','larger'].includes(localPrefs.fontSize)?localPrefs.fontSize:'normal';
    if(!localPrefs||typeof localPrefs!=='object'||Array.isArray(localPrefs))localPrefs={};
    state.probeResults=localPrefs.probeResults||{};state.research=normalizeResearch(localPrefs.research);
  }

  function normalizeResearch(value={}){
    const input=value&&typeof value==='object'?value:{};let timezone=typeof input.timezone==='string'?input.timezone:initialResearch.timezone;
    try{new Intl.DateTimeFormat('es-MX',{timeZone:timezone});}catch(_){timezone=initialResearch.timezone;}
    return {kind:input.kind==='general'?'general':'news',count:Number.isInteger(Number(input.count))&&Number(input.count)>=1&&Number(input.count)<=10?Number(input.count):5,period:Object.hasOwn(researchPeriods,input.period)?input.period:'today',timezone,export_formats:Array.isArray(input.export_formats)?['pdf','xlsx'].filter(format=>input.export_formats.includes(format)):[]};
  }

  async function api(path, data, signal) {
    const headers = {};
    const options = {headers,cache:'no-store',signal};
    if (data !== undefined) { options.method = 'POST'; headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(data); }
    let response;
    try { response = await window.StudioSession.fetch(path, options); }
    catch (error) {
      if (error.name === 'AbortError' || error.status === 401) throw error;
      throw new Error('No se pudo conectar con Ollama Studio. Comprueba que siga abierto y vuelve a intentarlo.');
    }
    const text = await response.text();
    let body;
    try { body = JSON.parse(text); }
    catch (_) { throw new Error(`El servidor devolvió una respuesta que no se pudo leer (${response.status}). Recarga la página después de reiniciar Ollama Studio.`); }
    if (!response.ok || body?.ok === false && body?.error) {
      const detail = body?.error?.message || body?.error || body?.message || `Error ${response.status}`;
      const error = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail)); error.status = response.status; throw error;
    }
    return body;
  }
  function toast(text) {
    $('toast').textContent = text; $('toast').hidden = false;
    clearTimeout(state.toastTimer); state.toastTimer = setTimeout(() => $('toast').hidden = true, 4200);
  }
  function notice(text = '') { $('taskNoticeText').textContent = text; $('taskNotice').hidden = !text; }
  function announce(text) { $('liveStatus').textContent = text; }
  function savePreferences() {
    localPrefs = {...localPrefs,model:state.model,options:state.options,research:state.research,theme:document.documentElement.dataset.theme,fontSize:document.documentElement.dataset.font,probeResults:state.probeResults};
    if(!state.boot)return;
    if(!state.boot.portable){try { localStorage.setItem('ollama-studio-v3-preferences', JSON.stringify(localPrefs)); } catch (_) { /* Server storage remains available. */ }}
    const {probeResults,...persisted}=localPrefs;
    state.preferencesPending=JSON.parse(JSON.stringify(persisted));
    flushPreferences();
  }
  async function flushPreferences(){
    if(state.preferencesSaving||!state.preferencesPending||!state.boot)return;
    state.preferencesSaving=true;
    const label=$('preferencesStatus'),retry=$('retryPreferences');
    if(label)label.textContent='Guardando preferencias…';if(retry)retry.hidden=true;
    try{
      while(state.preferencesPending){
        const snapshot=state.preferencesPending;state.preferencesPending=null;
        try{await api('/api/preferences',snapshot);}
        catch(e){if(!state.preferencesPending)state.preferencesPending=snapshot;throw e;}
      }
      if(label)label.textContent='Preferencias guardadas en la carpeta de Studio.';
    }catch(e){if(label)label.textContent='No se pudieron guardar: '+e.message;if(retry)retry.hidden=false;}
    finally{state.preferencesSaving=false;}
  }
  function saveJob() {
    if(!state.boot||state.boot.portable)return;
    try {
      if (state.job) localStorage.setItem('ollama-studio-v3-active-job', JSON.stringify({id:state.job.id,conversationId:state.conversationId,projectId:state.project?.id,started:state.started,model:state.model,mode:state.job.mode||state.mode,webEnabled:!!state.job.webEnabled}));
      else if(!state.boot?.portable)localStorage.removeItem('ollama-studio-v3-active-job');
    } catch (_) { /* A running server job remains active. */ }
  }
  function updateConnection(connected, message = '') {
    state.connected = !!connected;
    $('connectionDot').className = `connection-dot ${connected ? 'online' : 'offline'}`;
    $('connectionText').textContent = connected ? 'Ollama conectado · local' : 'Ollama sin conexión';
    $('connectionBanner').hidden = !!connected;
    $('connectionBannerText').textContent = message || 'Ollama no está disponible. Inícialo en tu PC y pulsa Reintentar.';
  }
  function openDialog(id) {
    const dialog = $(id);
    if (dialog.open) return;
    const sidebarOpen = $('sidebar').classList.contains('open');
    dialogInvokers.set(dialog, sidebarOpen ? $('menuButton') : document.activeElement);
    if (sidebarOpen) closeSidebar(false);
    dialog.showModal();
  }
  function closeDialog(id) {
    if (id === 'filesDialog' && !canLeaveFile()) return;
    if (id === 'researchDialog') readResearchSettings();
    $(id).close();
  }
  function updateSidebar(open) {
    const sidebar = $('sidebar');
    const visible = mobileMenu.matches && open;
    sidebar.classList.toggle('open', visible);
    sidebar.inert = mobileMenu.matches && !visible;
    $('mainView').inert = visible;
    $('menuButton').setAttribute('aria-expanded', String(visible));
    $('sidebarBackdrop').hidden = !visible;
    if (visible) {
      sidebar.setAttribute('role', 'dialog');
      sidebar.setAttribute('aria-modal', 'true');
    } else {
      sidebar.removeAttribute('role');
      sidebar.removeAttribute('aria-modal');
    }
  }
  function openSidebar() {
    if (!mobileMenu.matches) return;
    updateSidebar(true);
    $('closeMenu').focus();
  }
  function closeSidebar(restoreFocus = true) {
    const wasOpen = $('sidebar').classList.contains('open');
    updateSidebar(false);
    if (wasOpen && mobileMenu.matches && restoreFocus) $('menuButton').focus();
  }
  function sidebarKeys(event) {
    const sidebar = $('sidebar');
    if (!sidebar.classList.contains('open') || document.querySelector('dialog[open]')) return false;
    if (event.key === 'Escape') {
      event.preventDefault();
      closeSidebar();
      return true;
    }
    if (event.key === 'Tab') {
      const controls = [...sidebar.querySelectorAll('a[href], button:not(:disabled), input:not(:disabled)')]
        .filter(element => element.getClientRects().length);
      const target = event.shiftKey ? controls[0] : controls.at(-1);
      if (document.activeElement === target) {
        event.preventDefault();
        (event.shiftKey ? controls.at(-1) : controls[0]).focus();
        return true;
      }
    }
    return false;
  }
  function updateScope() {
    const p = state.project;
    $('projectName').textContent = p?.name || 'Elegir carpeta';
    $('projectPath').textContent = p?.path || 'Aquí se guardará tu trabajo';
    $('projectButton').title = p?.path || 'Elegir la carpeta de trabajo';
    $('scopeText').textContent = state.mode === 'chat' ? 'Chat · tus archivos no se modifican' : p ? `${state.mode === 'research' ? 'Investigación web' : state.mode === 'plan' ? 'Solo lectura' : 'Trabajando en'} · ${p.path}` : 'Elige una carpeta para empezar';
    $('scopeText').title = p?.path || '';
    $('scopeChange').hidden = state.mode === 'chat';
  }
  function setMode(mode) {
    if (state.busy) return;
    const prior=state.mode;
    state.mode = ['agent','plan','chat','research'].includes(mode) ? mode : 'agent';
    for (const button of document.querySelectorAll('.mode-button')) {
      const selected = button.dataset.mode === state.mode;
      button.classList.toggle('selected', selected); button.setAttribute('aria-pressed', String(selected));
    }
    const texts = {agent:'Agente · edición activada',plan:'Analizar · solo lectura',chat:'Chat · conversación local',research:'Investigar · fuentes de Internet'};
    $('modeDescription').innerHTML = `<span class="mode-dot"></span>${texts[state.mode]}`;
    $('submitButton').innerHTML = icon('play') + `<span>${submitLabel()}</span>`;
    $('prompt').placeholder = state.mode === 'agent' ? '¿Qué quieres hacer? Por ejemplo: crea una carpeta y una página para mi proyecto…' : state.mode === 'plan' ? '¿Qué quieres revisar? Puedo leer tu proyecto y explicarte cómo mejorarlo…' : state.mode === 'research' ? '¿Qué tema quieres investigar? Por ejemplo: avances de inteligencia artificial en México…' : 'Pregunta, comparte información o piensa en voz alta…';
    if(state.mode==='research')setWebEnabled(true);else if(prior==='research')setWebEnabled(false);
    $('webToggle').disabled=state.mode==='research'||state.integrationLoading;renderResearchSettings();updateScope();
    const researching=state.mode==='research';$('introDescription').textContent=researching?'Busca información, consulta fuentes y reúne un informe con tu modelo local.':'Crea archivos, mejora tu código y trabaja con tu información. Tu agente local se encarga de los pasos.';
    $('suggestions').hidden=researching;setBusy(state.busy);renderAttachments();renderResearchFileHint();
  }
  function submitLabel(){return {agent:'Hacer cambios',plan:'Analizar',chat:'Enviar',research:'Investigar'}[state.mode]||'Enviar';}
  function setWebEnabled(enabled, invalidate=true) {
    state.webEnabled=state.mode==='research'||!!enabled;
    const button=$('webToggle');button.classList.toggle('enabled',state.webEnabled);button.setAttribute('aria-checked',String(state.webEnabled));
    button.setAttribute('aria-label',state.mode==='research'?'Web activada y requerida en Investigar':state.webEnabled?'Acceso web activado para la próxima tarea':'Acceso web desactivado');
    button.title=state.mode==='research'?'Investigar requiere Web. Al elegir otro modo se desactiva.':state.webEnabled?'Web activa para la próxima tarea. Se apaga al enviarla.':'Web apagada. Actívala si esta tarea necesita consultar Internet.';
    $('webTaskHint').textContent=state.mode==='research'?(state.integrations?.web?.search_available===false?'Investigar necesita un buscador disponible. Revísalo en Preferencias → Internet y herramientas. No se incluyen tus archivos.':'Investigar usa Internet con tu consulta. No incluye adjuntos ni archivos del proyecto.'):state.integrations?.web?.search_available===false?'Web activa: puedes leer enlaces. Habilita el buscador en Preferencias → Internet y herramientas. Tus archivos no se envían automáticamente.':'Web activa: tus consultas se envían al buscador. Tus archivos no se envían automáticamente.';
    $('webTaskHint').hidden=!state.webEnabled;
    if(invalidate)state.requestId=null;
  }
  async function toggleWeb(){
    if(state.busy||state.integrationLoading||state.mode==='research')return;
    if(state.webEnabled){setWebEnabled(false);return;}
    const integrations=state.integrations||await refreshIntegrations();
    if(!integrations)return;
    if(integrations.web?.enabled_available===false){
      openDialog('settingsDialog');$('integrationsSection').open=true;
      $('integrationStatus').textContent=integrations.web.message||'La Web no está disponible. Revisa las herramientas de este equipo.';
      $('integrationsSection').scrollIntoView({block:'start'});return;
    }
    setWebEnabled(true);announce('Web activada para la próxima tarea. Tus consultas se enviarán al buscador.');
  }
  function renderResearchSettings(){
    const r=state.research;$('researchContext').hidden=state.mode!=='research';
    $('researchKind').value=r.kind;$('researchCount').value=r.count;$('researchPeriod').value=r.period;
    const select=$('researchTimezone');let detected='';try{detected=Intl.DateTimeFormat().resolvedOptions().timeZone||'';}catch(_){}
    for(const zone of [detected,r.timezone].filter(Boolean)){if(!Array.from(select.options).some(option=>option.value===zone))select.add(new Option(zone===detected?`Mi PC · ${zone}`:zone,zone));}
    select.value=r.timezone;$('researchTimezoneHelp').textContent=`La fecha de «Hoy» sigue esta zona.${detected?` Tu PC informa ${detected}.`:''}`;
    $('researchPdf').checked=r.export_formats.includes('pdf');$('researchXlsx').checked=r.export_formats.includes('xlsx');
    const formats=r.export_formats.map(format=>format==='xlsx'?'Excel':'PDF');
    $('researchContextSummary').textContent=`${r.count} ${r.kind==='news'?(r.count===1?'noticia':'noticias'):(r.count===1?'fuente':'fuentes')} · ${researchPeriods[r.period]}${formats.length?' · '+formats.join(' + '):''}`;
    $('researchContextSummary').title=`Zona horaria: ${r.timezone}`;
  }
  function readResearchSettings(){
    if(state.busy)return;
    const raw=Number($('researchCount').value);const quantity=Number.isFinite(raw)?Math.min(10,Math.max(1,Math.round(raw))):state.research.count;
    state.research=normalizeResearch({kind:$('researchKind').value,count:quantity,period:$('researchPeriod').value,timezone:$('researchTimezone').value,export_formats:[$('researchPdf').checked?'pdf':null,$('researchXlsx').checked?'xlsx':null].filter(Boolean)});
    state.requestId=null;renderResearchSettings();savePreferences();
  }
  async function diagnoseInternet(){
    if(state.webDiagnosing)return;state.webDiagnosing=true;const button=$('diagnoseWeb');button.disabled=true;button.innerHTML='<span class="spinner"></span>Comprobando Internet…';
    $('webDiagnosis').hidden=false;$('webDiagnosis').classList.remove('failed');$('webDiagnosisStatus').textContent='Consultando servicios públicos de prueba. No se usan tu conversación ni tus archivos.';$('webDiagnosisTests').replaceChildren();$('webDiagnosisNotes').textContent='';
    try{const data=await api('/api/web/diagnose',{});$('webDiagnosis').classList.toggle('failed',data.ok!==true);$('webDiagnosisStatus').textContent=`${data.ok===true?'Comprobación completada':'Hay pruebas que necesitan atención'}${data.tested_at?' · '+formatTimestamp(data.tested_at):''}`;
      for(const test of Array.isArray(data.tests)?data.tests:[]){const card=document.createElement('div');card.className=`web-test${test.ok===true?' passed':test.ok===false?' failed':''}`;const head=document.createElement('div');head.className='web-test-head';head.innerHTML=icon(test.ok===true?'check':test.ok===false?'alert':'globe','small');const label=document.createElement('strong');label.textContent=test.label||test.id||'Comprobación';const status=document.createElement('span');status.textContent=test.ok===true?'Correcto':test.ok===false?'Revisar':'Sin comprobar';head.append(label,status);card.append(head);if(test.summary){const summary=document.createElement('p');summary.textContent=test.summary;card.append(summary);}if(test.details){const details=document.createElement('details');const title=document.createElement('summary');title.textContent='Ver detalle';const content=document.createElement('pre');content.textContent=typeof test.details==='string'?test.details:JSON.stringify(test.details,null,2);details.append(title,content);card.append(details);}$('webDiagnosisTests').append(card);}
      $('webDiagnosisNotes').textContent=(Array.isArray(data.notes)?data.notes:data.notes?[data.notes]:[]).map(note=>typeof note==='string'?note:JSON.stringify(note)).join(' ');
    }catch(e){$('webDiagnosis').classList.add('failed');$('webDiagnosisStatus').textContent='No se pudo completar la comprobación.';$('webDiagnosisNotes').textContent=e.message;}
    finally{state.webDiagnosing=false;button.disabled=false;button.innerHTML=icon('globe','small')+'Comprobar Internet';}
  }
  function integrationError(text=''){$('integrationError').textContent=text;$('integrationError').hidden=!text;}
  function renderIntegrations(data, updateFields=true){
    const installation=data.installation||{};
    $('installationSummary').textContent=[installation.status==='ready'?'Instalación comprobada':installation.status==='failed'?'Instalación incompleta':'Estado de instalación',installation.timestamp?formatTimestamp(installation.timestamp):null,installation.message].filter(Boolean).join(' · ');
    $('installationActions').replaceChildren();
    for(const action of (Array.isArray(installation.actions)?installation.actions:[]).filter(a=>typeof a==='string').slice(-25)){const item=document.createElement('li');item.textContent=action;$('installationActions').append(item);}
    state.integrations=data;const web=data.web||{};
    if(updateFields){$('webProvider').value=web.provider==='searxng'?'searxng':'ddgs';$('searxngUrl').value=web.searxng_url||'';}
    $('searxngField').hidden=false;
    const search=web.search_available===true?'Búsqueda disponible':web.search_available===false?'Búsqueda no disponible':'Búsqueda por comprobar';
    const read=web.read_available===true?'lectura de páginas disponible':web.read_available===false?'lectura de páginas no disponible':'lectura por comprobar';
    $('integrationStatus').textContent=`${search} · ${read}.${web.message?' '+web.message:''}`;
    $('integrationStatus').classList.toggle('unavailable',web.enabled_available===false);
    const ocr=data.tools?.find(tool=>tool.id==='ocr');if(ocr){$('ocrUploads').disabled=state.busy||state.mode==='research'||state.uploads>0||ocr.available===false;if(ocr.available===false)$('ocrUploads').checked=false;$('ocrLabel').title=ocr.available===false?`OCR no disponible. ${ocr.detail||'Necesita Tesseract.'} Revisa Preferencias → Internet y herramientas.`:'Para escaneos o fotos de texto; necesita Tesseract.';}
    const root=$('toolStatusList');root.replaceChildren();
    for(const tool of Array.isArray(data.tools)?data.tools:[]){
      const card=document.createElement('article');card.className='tool-status-card';
      const head=document.createElement('div');head.className='tool-status-head';const title=document.createElement('strong');title.textContent=tool.name||tool.id||'Herramienta';
      const badge=document.createElement('span');badge.className=`tool-availability${tool.available===true?' available':''}`;badge.textContent=tool.available===true?'Disponible':tool.available===false?'No disponible':'Sin comprobar';head.append(title,badge);card.append(head);
      if(tool.detail){const description=document.createElement('p');description.textContent=tool.detail;card.append(description);}
      if(tool.install_hint){const details=document.createElement('details');details.className='tool-install';const summary=document.createElement('summary');summary.textContent='Cómo habilitarla';const hint=document.createElement('pre');hint.textContent=String(tool.install_hint);const copy=document.createElement('button');copy.className='copy-button';copy.innerHTML=icon('copy')+'Copiar instrucciones';copy.onclick=()=>copyText(String(tool.install_hint));details.append(summary,hint,copy);card.append(details);}
      root.append(card);
    }
    if(!root.children.length){const text=document.createElement('p');text.className='helper-text';text.textContent='El servidor no ha informado herramientas adicionales.';root.append(text);}
    if(state.webEnabled)setWebEnabled(web.enabled_available!==false,false);
  }
  async function refreshIntegrations(){
    if(state.integrationLoading)return state.integrations;
    state.integrationLoading=true;$('refreshIntegrations').disabled=true;$('saveIntegrations').disabled=true;$('webToggle').disabled=true;integrationError();
    try{const data=await api('/api/integrations');renderIntegrations(data);return data;}
    catch(e){integrationError(e.message);$('integrationStatus').textContent='No se pudo comprobar la disponibilidad.';return null;}
    finally{state.integrationLoading=false;$('refreshIntegrations').disabled=false;$('saveIntegrations').disabled=state.busy||!!state.probe;$('webToggle').disabled=state.busy||state.importingProject||state.importingConversation||state.mode==='research';}
  }
  async function saveIntegrations(){
    if(state.busy||state.probe||state.integrationLoading)return;integrationError();
    const provider=$('webProvider').value;const url=$('searxngUrl').value.trim();
    if(provider==='searxng'){try{const parsed=new URL(url);if(!['http:','https:'].includes(parsed.protocol))throw new Error();}catch(_){integrationError('Escribe una URL válida de SearXNG que empiece con http:// o https://.');$('searxngUrl').focus();return;}}
    state.integrationLoading=true;$('saveIntegrations').disabled=true;$('refreshIntegrations').disabled=true;$('webToggle').disabled=true;
    try{const data=await api('/api/integrations',{web_provider:provider,searxng_url:url});if(data.web)renderIntegrations(data);else{state.integrations=null;}toast('Configuración de Internet guardada.');}
    catch(e){integrationError(e.message);}
    finally{state.integrationLoading=false;$('refreshIntegrations').disabled=false;$('saveIntegrations').disabled=state.busy||!!state.probe;$('webToggle').disabled=state.busy||state.mode==='research';if(!state.integrations)await refreshIntegrations();}
  }
  function setBusy(busy) {
    state.busy = busy;
    const transferring=state.importingProject||state.importingConversation;
    document.querySelectorAll('.mode-button, .suggestion, #modelSelect, #newConversation, #projectButton, #changeProject, #scopeChange, #chooseFolder, #newFolderButton').forEach(el => el.disabled = busy||transferring);
    document.querySelectorAll('#settingsDialog input, #settingsDialog select, #resetSettings').forEach(el => el.disabled = busy || el.id === 'allowTests' && !state.boot?.capabilities?.isolated_tests);
    $('modelSelect').disabled = busy || !!state.probe || transferring;
    $('attachButton').disabled = busy || state.uploads > 0 || transferring || state.mode==='research';$('attachButton').title=state.mode==='research'?'Para analizar tus archivos, elige Analizar o Agente.':'';
    $('ocrUploads').disabled=busy||state.mode==='research'||state.uploads>0||transferring||state.integrations?.tools?.find(t=>t.id==='ocr')?.available===false;
    $('prompt').readOnly = busy;
    $('submitButton').disabled = state.stopping || state.uploads > 0 || !!state.probe || transferring || (busy && !state.job);
    $('submitButton').classList.toggle('stopping', busy);
    $('submitButton').innerHTML = busy ? icon('stop') + `<span>${state.stopping ? 'Deteniendo…' : 'Detener'}</span>` : icon('play') + `<span>${submitLabel()}</span>`;
    $('webToggle').disabled=busy||transferring||state.integrationLoading||state.mode==='research';
    $('researchOptionsButton').disabled=busy||transferring;document.querySelectorAll('#researchDialog input,#researchDialog select').forEach(el=>el.disabled=busy||transferring);
    $('saveIntegrations').disabled=busy||!!state.probe||state.integrationLoading;
    $('importProjectButton').disabled=busy||!!state.probe||transferring||!state.project;
    $('checkpointButton').disabled=busy||!!state.probe||transferring||state.checkpointLoading||state.changesLoading||!state.project;
    $('detectChangesButton').disabled=state.checkpointLoading||state.changesLoading||transferring||!state.project;
    $('importConversationButton').disabled=busy||!!state.probe||transferring||!state.project;
    renderHistory(); updateFileDirty(); renderSelectedFiles(); updateDataControls();renderCatalog();
    if (!busy) { clearInterval(state.elapsedTimer); state.elapsedTimer = null; $('elapsedLabel').textContent = ''; }
    else if (!state.elapsedTimer) state.elapsedTimer = setInterval(() => {
      const seconds = Math.floor((Date.now() - state.started) / 1000);
      $('elapsedLabel').textContent = seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
    }, 500);
  }
  function setHasMessages(has) { $('workArea').classList.toggle('has-messages', has); }
  function updatePromptHeight() {
    const prompt = $('prompt'); prompt.style.height = 'auto'; prompt.style.height = `${Math.min(prompt.scrollHeight, matchMedia('(max-width:600px)').matches ? 145 : 200)}px`;
  }
  function isNearBottom() { const el = $('transcript'); return el.scrollHeight - el.scrollTop - el.clientHeight < 150; }
  function scrollTranscript(force = false) { if (force || isNearBottom()) requestAnimationFrame(() => $('transcript').scrollTop = $('transcript').scrollHeight); }

  function inlineMarkdown(text) {
    const pieces = String(text).split(/(`[^`\n]+`)/g);
    const emphasis=value=>escapeHTML(value).replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>').replace(/\*([^*\n]+)\*/g,'<em>$1</em>');
    return pieces.map((part, i) => {
      if (i % 2) return `<code>${escapeHTML(part.slice(1,-1))}</code>`;
      let result='',offset=0;
      for(const match of part.matchAll(/\[([^\]\n]+)\]\(([^\s)]+)\)/g)){
        result+=emphasis(part.slice(offset,match.index));
        try{const url=new URL(match[2]);if(!['http:','https:'].includes(url.protocol)||url.username||url.password)throw new Error();result+=`<a href="${escapeHTML(url.href)}" target="_blank" rel="noopener noreferrer">${emphasis(match[1])}</a>`;}
        catch(_){result+=emphasis(match[0]);}
        offset=match.index+match[0].length;
      }
      return result+emphasis(part.slice(offset));
    }).join('');
  }
  function tableCells(line){return line.trim().replace(/^\|/,'').replace(/\|$/,'').replace(/\\\|/g,'\uE000').split('|').map(cell=>cell.trim().replace(/\uE000/g,'|'));}
  function markdown(text) {
    const fragment = document.createDocumentFragment();
    const parts = String(text || '').split(/```/g);
    for (let index = 0; index < parts.length; index++) {
      const part = parts[index];
      if (index % 2) {
        const newline = part.indexOf('\n');
        const language = newline >= 0 ? part.slice(0,newline).trim().slice(0,40) : '';
        const code = newline >= 0 ? part.slice(newline + 1).replace(/\n$/, '') : part;
        const block = document.createElement('div'); block.className = 'code-block';
        const top = document.createElement('div'); top.className = 'code-top';
        const label = document.createElement('span'); label.textContent = language || 'Código';
        const copy = document.createElement('button'); copy.className = 'copy-button'; copy.type = 'button'; copy.innerHTML = icon('copy') + 'Copiar'; copy.addEventListener('click',() => copyText(code));
        const pre = document.createElement('pre'); const el = document.createElement('code'); el.textContent = code; pre.append(el); top.append(label,copy); block.append(top,pre); fragment.append(block);
      } else {
        const lines = part.split('\n'); let paragraph = []; let list = null; let listType = '';
        const flush = () => { if (paragraph.length) { const p = document.createElement('p'); p.innerHTML = paragraph.map(inlineMarkdown).join('<br>'); fragment.append(p); paragraph=[]; } };
        for (let lineIndex=0;lineIndex<lines.length;lineIndex++) {
          const line=lines[lineIndex];
          const separator=lineIndex+1<lines.length?tableCells(lines[lineIndex+1]):[];
          if(line.includes('|')&&separator.length>1&&separator.every(cell=>/^:?-{3,}:?$/.test(cell))){
            flush();list=null;
            const wrap=document.createElement('div');wrap.className='markdown-table-wrap';
            const table=document.createElement('table');table.className='markdown-table';const head=document.createElement('thead');const row=document.createElement('tr');
            const cells=tableCells(line);for(const cell of cells){const th=document.createElement('th');th.scope='col';th.innerHTML=inlineMarkdown(cell);row.append(th);}head.append(row);table.append(head);
            const body=document.createElement('tbody');lineIndex++;
            while(lineIndex+1<lines.length&&lines[lineIndex+1].trim()&&lines[lineIndex+1].includes('|')){
              lineIndex++;const tr=document.createElement('tr');const values=tableCells(lines[lineIndex]);
              for(let column=0;column<Math.max(cells.length,values.length);column++){const td=document.createElement('td');td.innerHTML=inlineMarkdown(values[column]||'');tr.append(td);}body.append(tr);
            }
            table.append(body);wrap.append(table);fragment.append(wrap);continue;
          }
          const heading = line.match(/^(#{1,4})\s+(.+)$/);
          const bullet = line.match(/^\s*(?:([-*])\s+|(\d+)\.\s+)(.*)$/);
          if (heading) { flush(); list=null; const h=document.createElement(heading[1].length<=2?'h3':'h4'); h.innerHTML=inlineMarkdown(heading[2]); fragment.append(h); }
          else if (bullet) { flush(); const kind=bullet[2]?'ol':'ul'; if(!list||listType!==kind){list=document.createElement(kind);listType=kind;fragment.append(list);} const li=document.createElement('li');li.innerHTML=inlineMarkdown(bullet[3]);list.append(li); }
          else if (line.startsWith('> ')) { flush();list=null; const q=document.createElement('blockquote');q.innerHTML=inlineMarkdown(line.slice(2));fragment.append(q); }
          else if (!line.trim()) { flush();list=null; }
          else { list=null;paragraph.push(line); }
        }
        flush();
      }
    }
    return fragment;
  }
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); toast('Copiado.'); }
    catch (_) {
      const textarea=document.createElement('textarea');textarea.value=text;textarea.style.cssText='position:fixed;left:-9999px';document.body.append(textarea);textarea.select();
      try { document.execCommand('copy'); toast('Copiado.'); } catch (_) { toast('No se pudo copiar. Selecciona el texto y usa Ctrl + C.'); } finally { textarea.remove(); }
    }
  }
  function appendUser(content, attachments = [], selectedFiles = [], webEnabled = false) {
    setHasMessages(true);
    const article = document.createElement('article'); article.className = 'message user';
    const label=document.createElement('div');label.className='message-label';label.textContent='TÚ';
    const body=document.createElement('div');body.className='message-body';body.textContent=content;
    article.append(label,body);
    if(webEnabled){const note=document.createElement('div');note.className='message-web';note.innerHTML=icon('globe','small');const span=document.createElement('span');span.textContent='Web habilitada para esta tarea';note.append(span);article.append(note);}
    if(attachments.length){const note=document.createElement('div');note.className='message-attachments';note.innerHTML=icon('attach');const span=document.createElement('span');span.textContent=attachments.map(a=>typeof a==='string'?a:a.name).join(' · ');note.append(span);article.append(note);}
    if(selectedFiles.length){const note=document.createElement('div');note.className='message-attachments project-context';note.innerHTML=icon('folder');const span=document.createElement('span');span.textContent='Archivos del proyecto: '+selectedFiles.map(a=>typeof a==='string'?a:a.path||a.name).join(' · ');note.append(span);article.append(note);}
    $('transcript').append(article);return article;
  }
  function createAssistant(model = '', live = false, mode = state.mode) {
    setHasMessages(true);
    const article=document.createElement('article');article.className='message assistant';
    const header=document.createElement('div');header.className='message-label';header.innerHTML=`<span class="assistant-avatar">${icon('spark')}</span><span>Ollama Studio</span>`;
    const modelLabel=document.createElement('span');modelLabel.className='message-model';modelLabel.textContent=model;header.append(modelLabel);
    const progress=document.createElement('div');progress.className='assistant-status';progress.innerHTML='<span class="spinner"></span><span>Preparando tu tarea…</span>';progress.hidden=!live;
    const thinking=document.createElement('details');thinking.className='thinking';thinking.hidden=true;
    const summary=document.createElement('summary');summary.textContent='Razonamiento del modelo';const thinkingText=document.createElement('div');thinkingText.className='thinking-content';thinking.append(summary,thinkingText);
    const notes=document.createElement('div');
    const actions=document.createElement('div');actions.className='actions';const actionLog=document.createElement('details');actionLog.className='action-log';actionLog.hidden=true;actionLog.open=live;const actionLogTitle=document.createElement('summary');actionLogTitle.textContent='Actividad de la tarea';actionLog.append(actionLogTitle,actions);
    const body=document.createElement('div');body.className='message-body';
    const research=document.createElement('section');research.className='research-result';research.hidden=true;
    const evidence=document.createElement('section');evidence.className='task-evidence';evidence.hidden=true;
    const footer=document.createElement('div');footer.className='result-footer';footer.hidden=true;
    const resultSummary=document.createElement('p');resultSummary.className='result-summary';resultSummary.hidden=true;
    const metrics=document.createElement('details');metrics.className='answer-metrics';metrics.hidden=true;
    article.append(header,progress,thinking,notes,actionLog,research,body,evidence,footer,resultSummary,metrics);$('transcript').append(article);
    return {article,progress,thinking,thinkingText,notes,actions,actionLog,actionLogTitle,body,research,evidence,footer,resultSummary,metrics,modelLabel,text:'',thought:'',actionMap:new Map(),live,mode,projectId:state.project?.id};
  }
  const actionLabels={make_directory:'Crear carpeta',write_file:'Escribir archivo',replace_text:'Editar archivo',read_file:'Leer archivo',read_document:'Leer documento',read_attachment:'Leer adjunto',search_attachment:'Buscar en adjunto',export_document:'Crear documento',list_files:'Explorar carpeta',search_files:'Buscar en el proyecto',search_text:'Buscar en el proyecto',check_file:'Comprobar sintaxis',run_test:'Ejecutar prueba',run_code:'Compilar y probar COBOL',stat_file:'Verificar archivo',stat_path:'Verificar ruta',web_search:'Buscar en Internet',web_read:'Leer página web',search_web:'Buscar en Internet',read_url:'Leer página web',fetch_url:'Leer página web'};
  function actionView(view, action) {
    if(!view)return;
    const id=String(action.id || `${action.name}:${action.path || action.result?.path || '.'}`);
    let card=view.actionMap.get(id);
    if(!card){
      const details=document.createElement('details');details.className='action';
      const summary=document.createElement('summary');const statusIcon=document.createElement('span');statusIcon.className='action-icon';const name=document.createElement('span');name.className='action-name';const path=document.createElement('span');path.className='action-path';const chevron=document.createElement('span');chevron.innerHTML=icon('chevron','action-chevron');summary.append(statusIcon,name,path,chevron);
      const detail=document.createElement('div');detail.className='action-detail';details.append(summary,detail);view.actions.append(details);card={details,statusIcon,name,path,detail,data:{}};view.actionMap.set(id,card);
    }
    view.actionLog.hidden=false;view.actionLogTitle.textContent=`Actividad · ${count(view.actionMap.size)} ${view.actionMap.size===1?'herramienta':'herramientas'}`;card.data={...card.data,...action};const data=card.data;const status=data.result?.ok===false?'error':(data.status || 'running');
    card.details.className=`action ${status}`;card.statusIcon.innerHTML=status==='running'?'<span class="spinner"></span>':icon(status==='error'?'close':'check');
    card.name.textContent=actionLabels[data.name]||data.name||'Herramienta';card.path.textContent=data.path||data.result?.path||'';card.path.title=card.path.textContent;
    card.detail.replaceChildren();
    const result=data.result||{};const message=result.message||result.error||(status==='running'?'Ejecutando la herramienta…':status==='error'?'La herramienta no pudo terminar.':'Operación registrada.');
    const p=document.createElement('p');p.textContent=typeof message==='string'?message:JSON.stringify(message);card.detail.append(p);
    if(result.language==='cobol'){
      for(const [key,label] of [['compilation','Compilación'],['execution','Ejecución']]){const phase=result[key];if(!phase)continue;const title=document.createElement('p');title.className='code-phase';title.textContent=`${label}: ${!phase.attempted?'no realizada':phase.ok?'terminada correctamente':'con error o interrumpida'}${phase.exit_code!=null?` · salida ${phase.exit_code}`:''}`;card.detail.append(title);for(const [field,caption] of [['stdout','Salida'],['stderr','Diagnóstico']]){if(!phase[field])continue;const block=document.createElement('pre');block.textContent=`${caption}:\n${String(phase[field])}`;card.detail.append(block);}}
      if(result.expectation?.provided){const match=document.createElement('p');match.textContent=result.expectation.matched===true?'La salida coincide con la esperada para este caso.':result.expectation.matched===false?'La salida no coincide con la esperada.':'La comparación de salida no llegó a completarse.';card.detail.append(match);}
    }
    if(Array.isArray(result.warnings)){for(const warning of result.warnings){const note=document.createElement('p');note.className='helper-text';note.textContent=String(warning);card.detail.append(note);}}
    if(result.backup){const b=document.createElement('p');b.textContent=`Respaldo: ${result.backup}`;card.detail.append(b);}
    const diff=data.diff||result.diff;
    if(diff){const pre=document.createElement('pre');pre.className='diff-lines';for(const line of String(diff).split('\n')){const span=document.createElement('span');span.className=line.startsWith('+')&&!line.startsWith('+++')?'diff-add':line.startsWith('-')&&!line.startsWith('---')?'diff-remove':'';span.textContent=line||' ';pre.append(span);}card.detail.append(pre);}
    const output=result.output??result.text??result.content;
    if(output && output!==message && result.language!=='cobol'){const pre=document.createElement('pre');pre.textContent=typeof output==='string'?output:JSON.stringify(output,null,2);card.detail.append(pre);}
    if(result.entries){const pre=document.createElement('pre');pre.textContent=result.entries.map(e=>typeof e==='string'?e:`${e.name||e.path}${e.type==='directory'?'/':''}`).join('\n');card.detail.append(pre);}
    if(status==='error')card.details.open=true;
  }
  function renderAssistantText(view) {
    const stick=isNearBottom();
    view.body.replaceChildren(markdown(view.text));
    if (view.firstTextBrowser === undefined && view.browserStarted !== undefined && view.body.textContent.trim()) {
      view.firstTextBrowser = performance.now() - view.browserStarted;
    }
    if(stick)scrollTranscript(true);
  }
  function updateAssistantText(view, text) {
    if (view.textFrame) cancelAnimationFrame(view.textFrame);
    view.textFrame = null;
    view.text = text;
    renderAssistantText(view);
  }
  function appendAssistantText(view, text) {
    view.text += text;
    if (view.textFrame) return;
    view.textFrame = requestAnimationFrame(() => {
      view.textFrame = null;
      if (view.article.isConnected) renderAssistantText(view);
    });
  }
  function uniqueRecords(items, key='path') {
    const output=new Map();
    for(const value of Array.isArray(items)?items:[]){const item=typeof value==='string'?{path:value}:value;if(!item||typeof item!=='object')continue;const id=String(item[key]||item.name||item.file||'');if(!id)continue;output.set(id,{...(output.get(id)||{}),...item,path:item.path||item.file||item.name||id});}
    return Array.from(output.values());
  }
  function verifiedChanges(result) {
    return uniqueRecords(result.changes||result.evidence?.writes||[]).filter(item=>item.changed!==false&&item.verified!==false&&item.ok!==false);
  }
  function renderEvidence(view,result) {
    const evidence=result.evidence||{};
    const reads=uniqueRecords((result.read_files||evidence.reads||[]).map(x=>typeof x==='string'?{path:x,readKey:'project:'+x}:{...x,readKey:`${x.source||'project'}:${x.id||x.path||x.name||''}`}), 'readKey').filter(x=>x.ok!==false);
    const checks=uniqueRecords((result.checks||evidence.checks||[]).map(x=>typeof x==='string'?{path:x}:({...x,checkKey:`${x.tool||x.name||'check'}:${x.path||x.file||''}`})),'checkKey');
    const changes=verifiedChanges(result);const pending=Array.isArray(evidence.pending_reads)?evidence.pending_reads:[];
    const sources=[];const sourceKeys=new Set();for(const source of Array.isArray(evidence.sources)?evidence.sources:[]){if(!source||typeof source!=='object')continue;try{const url=new URL(source.url);if(!['http:','https:'].includes(url.protocol)||sourceKeys.has(url.href))continue;sourceKeys.add(url.href);sources.push({...source,url:url.href,hostname:url.hostname});}catch(_){/* Non-web source addresses are not linked. */}}
    const completion=evidence.completion;const expected=Array.isArray(completion?.expected_files)?completion.expected_files:[];
    view.evidence.replaceChildren();view.evidence.hidden=!reads.length&&!checks.length&&!changes.length&&!pending.length&&!sources.length&&!expected.length;
    if(view.evidence.hidden)return;
    const heading=document.createElement('div');heading.className='evidence-heading';heading.innerHTML=icon('check','small');const title=document.createElement('strong');title.textContent='Resultado registrado';heading.append(title);
    const helper=document.createElement('span');helper.textContent='Datos de las herramientas';heading.append(helper);view.evidence.append(heading);
    if(completion&&(expected.length||checks.length||changes.length)){
      const note=document.createElement('div');note.className='completion-note';const parts=[];
      if(expected.length){const missing=Array.isArray(completion.missing_files)?completion.missing_files:[];parts.push(`${expected.length-missing.length} de ${expected.length} archivos solicitados comprobados`);if(missing.length)parts.push('Pendientes: '+missing.join(', '));}
      if(number(completion.checks_passed))parts.push(`${count(completion.checks_passed)} comprobaciones correctas`);
      if(number(completion.checks_failed))parts.push(`${count(completion.checks_failed)} comprobaciones con error`);
      if(completion.pending_syntax_checks?.length)parts.push('Comprobaciones pendientes: '+completion.pending_syntax_checks.map(item=>typeof item==='string'?item:item.path||'archivo').join(', '));
      note.textContent=parts.join(' · ')||'Cambios guardados con evidencia de las herramientas.';view.evidence.append(note);
    }
    for(const item of reads){if(item.text_complete===false||item.extraction_complete===false||item.coverage?.complete===false){const note=document.createElement('p');note.className='helper-text';note.textContent=`Lectura parcial de ${item.name||item.path}. `+(Array.isArray(item.warnings)?item.warnings.join(' '):'El documento contiene partes que no se pudieron extraer.');view.evidence.append(note);}}
    const counts=document.createElement('div');counts.className='evidence-counts';
    for(const [singular,plural,n] of [['archivo leído','archivos leídos',reads.length],['ruta con cambios','rutas con cambios',changes.length],['comprobación','comprobaciones',checks.length]])if(n){const chip=document.createElement('span');chip.textContent=`${count(n)} ${n===1?singular:plural}`;counts.append(chip);}view.evidence.append(counts);if(pending.length){const note=document.createElement('p');note.className='helper-text';const names=Array.from(new Set(pending.map(item=>item.path||reads.find(read=>read.id===item.id)?.name||'adjunto')));note.textContent='Texto pendiente de incorporar al contexto: '+names.join(' · ')+'. El resultado no acredita una revisión completa de ese texto.';view.evidence.append(note);}
    if(reads.length){const details=document.createElement('details');details.className='evidence-section';const summary=document.createElement('summary');summary.textContent='Texto disponible';details.append(summary);for(const item of reads){const row=document.createElement('div');row.className='evidence-row';const text=document.createElement('span');text.className='read-description';const name=document.createElement('strong');name.textContent=item.name||item.path;const coverage=document.createElement('small');coverage.textContent=item.complete===true?'Completo en el contexto':item.in_context===false||number(item.read_chars)===0?'No disponible en el contexto actual':item.total_chars!=null?`Parcial en el contexto · ${count(item.read_chars)} de ${count(item.total_chars)} caracteres`:'Parcial en el contexto';if(item.text_complete===false||item.extraction_complete===false||item.coverage?.complete===false)coverage.textContent+=' · extracción documental parcial';if(item.received_complete===true&&item.complete!==true)coverage.textContent+=' · enviado completo durante la tarea';else if(number(item.received_chars)>number(item.read_chars))coverage.textContent+=` · ${count(item.received_chars)} caracteres enviados durante la tarea`;text.append(name,coverage);row.append(text);const button=document.createElement('button');button.className='text-button';button.textContent='Abrir';if(item.source==='attachment'&&(item.id||item.attachment_id)){button.onclick=()=>previewAttachment({id:item.id||item.attachment_id,name:item.name||item.path});row.append(button);}else if(item.source!=='attachment'){button.onclick=()=>openEvidenceFile(view,item.path);row.append(button);}details.append(row);}view.evidence.append(details);}
    if(changes.length){const details=document.createElement('details');details.className='evidence-section changes-section';details.open=true;const summary=document.createElement('summary');summary.textContent='Cambios guardados';details.append(summary);for(const change of changes){
      const container=document.createElement('div');container.className='change-entry';const row=document.createElement('div');row.className='evidence-row';const text=document.createElement('span');text.className='change-path';text.textContent=change.path;row.append(text);
      const controls=document.createElement('div');controls.className='change-controls';const open=document.createElement('button');open.className='text-button';open.textContent='Abrir';open.onclick=()=>openEvidenceFile(view,change.path,change.tool==='make_directory'||change.op==='mkdir'||change.type==='directory');controls.append(open);
      if(change.diff){const show=document.createElement('button');show.className='text-button';show.textContent='Ver cambios';const diff=document.createElement('pre');diff.className='diff-lines change-diff';diff.hidden=true;for(const line of String(change.diff).split('\n')){const span=document.createElement('span');span.textContent=line||' ';span.className=line.startsWith('+')&&!line.startsWith('+++')?'diff-add':line.startsWith('-')&&!line.startsWith('---')?'diff-remove':'';diff.append(span);}show.onclick=()=>{diff.hidden=!diff.hidden;show.textContent=diff.hidden?'Ver cambios':'Ocultar cambios';};controls.append(show);container.append(diff);}
      if(change.change_id&&change.backup){const restore=document.createElement('button');restore.className='text-button restore-button';restore.textContent='Restaurar anterior';restore.onclick=()=>restoreChange(view,change,restore);controls.append(restore);}row.append(controls);container.prepend(row);details.append(container);
    }view.evidence.append(details);}
    if(checks.length){const details=document.createElement('details');details.className='evidence-section';const summary=document.createElement('summary');summary.textContent='Comprobaciones realizadas';details.append(summary);for(const check of checks){const row=document.createElement('div');row.className='evidence-check';const good=check.ok===true&&check.verified!==false;row.classList.toggle('failed',!good);row.innerHTML=icon(good?'check':'alert','small');const text=document.createElement('span');text.textContent=`${check.path}: ${check.message||(check.tool==='run_test'?'Prueba ejecutada':'Comprobación de sintaxis')}`;row.append(text);details.append(row);}const note=document.createElement('p');note.className='helper-text';note.textContent='Guardar un archivo o validar su sintaxis no garantiza que todo el proyecto funcione. Aquí solo aparecen las comprobaciones ejecutadas.';details.append(note);view.evidence.append(details);}
    if(sources.length){const details=document.createElement('details');details.className='evidence-section sources-section';details.open=!result.research;const summary=document.createElement('summary');summary.textContent=`Fuentes web · ${count(sources.length)}`;details.append(summary);for(const source of sources){const row=document.createElement('div');row.className='source-entry';const link=document.createElement('a');link.href=source.url;link.target='_blank';link.rel='noopener noreferrer';link.textContent=source.title||source.url;link.title=source.url;const meta=document.createElement('small');const isSearch=/search|news|result|busqueda|búsqueda/i.test(source.kind||'');const kind=isSearch?'Resultado de búsqueda':/read|page|fetch|lectura/i.test(source.kind||'')?'Página consultada':'Fuente registrada';let detail=`${source.hostname} · ${kind}`;if(source.published_at)detail+=` · Publicada: ${String(source.published_at).slice(0,80)}`;if(source.accessed_at)detail+=` · Consultada: ${formatTimestamp(source.accessed_at)}`;if(source.delivered_to_model===false)detail+=' · Aún no incorporada al modelo';else if(source.in_context===false)detail+=' · Fuera del contexto actual';meta.textContent=detail;row.append(link,meta);details.append(row);}const note=document.createElement('p');note.className='helper-text';note.textContent='Un resultado de búsqueda puede contener solo un fragmento. El registro indica qué páginas consultaron las herramientas.';details.append(note);view.evidence.append(details);}
  }
  async function openEvidenceFile(view,path,directory=false){
    if(view.projectId&&state.project?.id!==view.projectId){notice('Este resultado pertenece a otro proyecto. Elige primero su carpeta.');return;}
    openDialog('filesDialog');
    if(directory)await listFiles(path);else await openFile(path);
  }
  async function restoreChange(view,change,button){
    if(state.busy||state.probe){toast('Espera a que termine la tarea en curso.');return;}
    if(!confirm(`¿Restaurar la versión anterior de ${change.path}? Se comprobará que el archivo no haya cambiado desde esta tarea.`))return;
    button.disabled=true;
    try{const result=await api('/api/restore',{project:view.projectId||state.project?.id,change_id:change.change_id});if(result.verified===false)throw new Error('La restauración no pudo verificarse.');button.textContent='Versión anterior restaurada';toast(result.message||'Versión anterior restaurada.');}
    catch(e){button.disabled=false;notice(e.message);}
  }
  function renderResearchResult(view,result){
    const data=result.research;view.research.replaceChildren();view.research.hidden=!data||typeof data!=='object';if(view.research.hidden)return;
    const complete=data.complete===true;view.research.classList.toggle('partial',!complete);
    const header=document.createElement('div');header.className='research-result-heading';header.innerHTML=icon(complete?'check':'alert');
    const heading=document.createElement('strong');heading.textContent=complete?'Investigación completa':'Investigación parcial';header.append(heading);
    const coverage=document.createElement('span');coverage.className='research-coverage';coverage.textContent=`${measured(data.verified_count)!==null?count(data.verified_count):'—'} de ${measured(data.requested_count)!==null?count(data.requested_count):'—'} ${measured(data.requested_count)===1?'fuente':'fuentes'}`;header.append(coverage);view.research.append(header);
    const scope=document.createElement('p');scope.className='research-result-scope';scope.textContent=[researchPeriods[data.period]||data.period,data.timezone].filter(Boolean).join(' · ');view.research.append(scope);
    const warnings=(Array.isArray(data.warnings)?data.warnings:[]).map(item=>typeof item==='string'?item:item.message||item.reason||JSON.stringify(item));
    if(!complete||warnings.length){const note=document.createElement('p');note.className='research-result-note';note.textContent=warnings[0]||'No se reunieron todas las fuentes solicitadas. Revisa los avisos o ajusta el tema y el periodo.';view.research.append(note);}
    if(data.synthesis&&data.synthesis.state!=='not_needed'){const note=document.createElement('p');note.className='helper-text';note.textContent=data.synthesis.state==='generated'?'Incluye una síntesis del modelo con referencias a las fuentes consultadas.':'Se muestran extractos de las fuentes; no se pudo completar una síntesis con referencias válidas.';view.research.append(note);}
    const articles=Array.isArray(data.articles)?data.articles:[];
    if(articles.length){const details=document.createElement('details');details.className='research-source-list';const summary=document.createElement('summary');summary.textContent=`Ver ${articles.length===1?'la fuente seleccionada':`las ${count(articles.length)} fuentes seleccionadas`}`;details.append(summary);
      for(const article of articles){if(!article||typeof article!=='object')continue;const row=document.createElement('div');row.className='research-source';let url;try{url=new URL(article.url);if(!['http:','https:'].includes(url.protocol))url=null;}catch(_){url=null;}
        const title=document.createElement(url?'a':'strong');title.textContent=article.title||article.url||'Fuente';if(url){title.href=url.href;title.target='_blank';title.rel='noopener noreferrer';title.title=url.href;}
        const meta=document.createElement('small');const dateLabel=article.date_status==='verified'?'Fecha comprobada':article.date_status==='missing'?'Fecha no disponible':article.date_status==='unverified'?'Fecha sin comprobar':article.published_at?'Fecha reportada':'Sin fecha confirmada';meta.textContent=[url?.hostname,article.published_at?`${dateLabel}: ${String(article.published_at)}`:dateLabel].filter(Boolean).join(' · ');row.append(title,meta);details.append(row);
      }view.research.append(details);
    }
    const excluded=Array.isArray(data.excluded)?data.excluded:[];
    if(excluded.length||warnings.length>1){const details=document.createElement('details');details.className='research-review';const summary=document.createElement('summary');summary.textContent=`Revisar avisos${excluded.length?` · ${count(excluded.length)} ${excluded.length===1?'fuente descartada':'fuentes descartadas'}`:''}`;details.append(summary);
      const list=document.createElement('ul');for(const warning of warnings.slice(1)){const item=document.createElement('li');item.textContent=warning;list.append(item);}for(const excludedItem of excluded){const item=document.createElement('li');item.textContent=typeof excludedItem==='string'?excludedItem:[excludedItem.title||excludedItem.url,excludedItem.reason||excludedItem.message].filter(Boolean).join(' · ');if(item.textContent)list.append(item);}details.append(list);view.research.append(details);
    }
    const exports=verifiedChanges(result).filter(change=>/\.(pdf|xlsx)$/i.test(change.path||''));
    if(exports.length&&view.projectId){const controls=document.createElement('div');controls.className='research-downloads';for(const file of exports){const link=document.createElement('button');link.type='button';link.className='button quiet compact';link.onclick=()=>downloadFromStudio(`/api/download?project=${encodeURIComponent(view.projectId)}&path=${encodeURIComponent(file.path)}`,String(file.path).split('/').pop());link.innerHTML=icon('download','small');const label=document.createElement('span');label.textContent=/\.pdf$/i.test(file.path)?'Descargar PDF':'Descargar Excel';link.append(label);link.title=file.path;controls.append(link);}view.research.append(controls);}
  }
  function finishAssistant(view, result = {}) {
    if(!view)return;
    view.live=false;view.progress.hidden=true;view.mode=result.mode||view.mode||'chat';view.result=result;
    if(typeof result.text==='string')updateAssistantText(view,result.text);
    if(view.thought)view.thinking.open=false;
    const changes=verifiedChanges(result);const reads=uniqueRecords(result.read_files||result.evidence?.reads||[]);
    const status=result.status||'responded';
    if (result.metrics?.model) view.modelLabel.textContent=result.metrics.model;
    renderAnswerMetrics(view, result.metrics);
    const researchResult=!!result.research||view.mode==='research';const labels=researchResult?{completed:result.research?.complete===true?'Investigación completa':'Investigación parcial',verified:result.research?.complete===true?'Investigación completa':'Investigación parcial',responded:result.research?.complete===true?'Investigación completa':'Investigación parcial',incomplete:'Investigación parcial · revisar',cancelled:'Investigación detenida',error:'Investigación con error · revisar'}:{verified:changes.length?'Cambios guardados':'Información revisada',responded:view.mode==='chat'?'Respuesta':reads.length?'Lectura registrada':'Respuesta del modelo',incomplete:'Pendiente de completar',cancelled:'Tarea detenida',error:'La tarea tuvo un error'};
    view.footer.replaceChildren();view.footer.hidden=false;
    const badge=document.createElement('span');badge.className=`result-badge ${status}`;badge.innerHTML=icon(status==='verified'||status==='completed'?'check':status==='error'||status==='incomplete'?'alert':status==='cancelled'?'stop':'chat');const label=document.createElement('span');label.textContent=labels[status]||'Respuesta recibida';badge.append(label);
    const buttons=document.createElement('div');buttons.className='response-buttons';const copy=document.createElement('button');copy.className='copy-button';copy.innerHTML=icon('copy')+'Copiar';copy.onclick=()=>copyText(view.text);const download=document.createElement('button');download.className='copy-button';download.innerHTML=icon('download')+'Descargar';download.disabled=!view.text;download.onclick=()=>openExport(view);buttons.append(copy,download);view.footer.append(badge,buttons);
    view.resultSummary.hidden=true;view.actionLog.open=!researchResult&&(status==='error'||status==='incomplete');renderResearchResult(view,result);renderEvidence(view,result);
    if((status==='incomplete'||status==='error')&&changes.length){view.resultSummary.hidden=false;view.resultSummary.textContent='La tarea no terminó por completo. Los cambios guardados se conservan y están identificados arriba.';}
  }
  function openExport(view){state.exportView=view;$('exportName').value='Respuesta';$('exportError').hidden=true;openDialog('exportDialog');}
  async function exportResponse(){
    if(!state.exportView)return;const button=$('exportResponse');button.disabled=true;$('exportError').hidden=true;
    try{const result=await api('/api/export',{content:state.exportView.text,title:$('exportName').value.trim()||'Respuesta',format:$('exportFormat').value,project:state.exportView.projectId||state.project?.id});const url=new URL(result.url,location.href);if(url.origin!==location.origin)throw new Error('El servidor no devolvió una descarga local.');await window.StudioSession.download(url.href,result.name||'');$('exportDialog').close();toast(`Documento creado: ${result.name||'descarga lista'}`);if(result.warnings?.length)notice(result.warnings.join(' '));}
    catch(e){$('exportError').textContent=e.message;$('exportError').hidden=false;}finally{button.disabled=false;}
  }
  const noMetric='No disponible';
  const metricCount=value=>measured(value)===null?noMetric:count(value);
  const metricTime=value=>measured(value)===null?noMetric:`${new Intl.NumberFormat('es-MX',{maximumFractionDigits:3}).format(value)} ms`;
  const engineTime=value=>measured(value)===null?noMetric:metricTime(value/1e6);
  const tokenSpeed=value=>measured(value)===null?noMetric:`${Number(value).toFixed(1)} t/s`;
  function renderAnswerMetrics(view, metrics) {
    const root=view.metrics;
    root.hidden=!metrics;
    if (!metrics) return;
    const summary=document.createElement('summary');
    summary.textContent='Rendimiento de la respuesta';
    const definitions=document.createElement('dl');
    const durations=metrics.model_calls||[];
    const generationRate=Object.hasOwn(metrics,'model_tokens_per_second')?metrics.model_tokens_per_second:metrics.speed||null;
    if (measured(generationRate)!==null) summary.textContent+=` · ${tokenSpeed(generationRate)}`;
    const add=(label,value)=>{
      const term=document.createElement('dt');term.textContent=label;
      const detail=document.createElement('dd');detail.textContent=value;
      definitions.append(term,detail);
    };
    const input=Object.hasOwn(metrics,'model_total_input_tokens')?metrics.model_total_input_tokens:metrics.total_input_tokens;
    const output=Object.hasOwn(metrics,'model_total_output_tokens')?metrics.model_total_output_tokens:metrics.total_output_tokens;
    const compute=metrics.compute?.selection;
    const names={auto:'Automático',cpu:'Solo CPU',cuda:'NVIDIA por UUID',all:'Todas las NVIDIA'};
    const profile=compute?[names[compute.mode],...(compute.devices||[]).map(id=>id.slice(-8))].filter(Boolean).join(' · '):null;
    const cards=Array.isArray(metrics.gpu_observed)?metrics.gpu_observed:[];
    const observed=cards.filter(card=>card.runner_observed);
    const gpuName=card=>[card.name,card.id?.slice(-8)].filter(Boolean).join(' · ');
    const vram=observed.filter(card=>measured(card.vram_peak_mib)!==null)
      .map(card=>[gpuName(card),bytes(card.vram_peak_mib*1024**2)].join(' · '));
    const completion={responded:'Respondida',verified:'Verificada',completed:'Completada',incomplete:'Incompleta',cancelled:'Cancelada',error:'Error'};
    add('Modelo',metrics.model||view.modelLabel.textContent||noMetric);
    add('Digest del modelo',metrics.model_digest||noMetric);
    add('Motor Ollama',metrics.engine_version||noMetric);
    add('Perfil de cómputo',profile||noMetric);
    add('GPU con runner observado',observed.length?observed.map(gpuName).join(' / '):cards.some(card=>card.attribution_read)?'Sin runner propio observado':noMetric);
    add('Pico de VRAM por GPU durante la muestra',vram.join(' / ')||noMetric);
    add('VRAM del modelo informada por Ollama',measured(metrics.model_reported_vram_bytes)===null?noMetric:bytes(metrics.model_reported_vram_bytes));
    add('Pico de RAM de Ollama y sus procesos (PSS)',measured(metrics.ollama_pss_peak_bytes)===null?noMetric:bytes(metrics.ollama_pss_peak_bytes));
    add('Contexto configurado',metricCount(metrics.configured_context??metrics.context_limit));
    add('Contexto efectivo informado por Ollama',metricCount(metrics.effective_context));
    add('Tokens de entrada registrados',metricCount(input));
    add('Tokens de entrada en caché',metricCount(metrics.model_cached_input_tokens));
    add('Tokens de salida registrados',metricCount(output));
    add('Total de tokens registrados',measured(input)===null||measured(output)===null?noMetric:count(input+output));
    add('Velocidad de generación',tokenSpeed(generationRate));
    add('Velocidad de procesamiento de entrada',tokenSpeed(metrics.model_prompt_tokens_per_second));
    add('Primer evento de salida del servidor',metricTime(metrics.first_output_ms));
    add('Primer fragmento de razonamiento del servidor',metricTime(metrics.first_thinking_ms));
    add('Primer fragmento de texto del servidor',metricTime(metrics.first_text_ms));
    add('Primer texto añadido en este navegador',metricTime(view.firstTextBrowser));
    add('Admisión e inicio del trabajador',metricTime(metrics.admission_ms));
    add('Tiempo acumulado informado por el motor',metricTime(metrics.model_engine_ms));
    add('Duración de las solicitudes al motor',metricTime(metrics.model_transport_ms));
    add('Procesamiento del backend',metricTime(metrics.backend_worker_ms));
    for(const [label,field] of [['Herramientas','tool_observed_ms'],['Investigación','research_observed_ms'],['Verificación','verification_observed_ms']]){
      if(measured(metrics[field])!==null)add(label,metricTime(metrics[field]));
    }
    add('Tiempo total de la tarea',measured(metrics.elapsed_seconds)===null?noMetric:metricTime(metrics.elapsed_seconds*1000));
    add('Estado final',completion[metrics.completion]||noMetric);
    root.replaceChildren(summary,definitions);
    if (!durations.length) return;
    const title=document.createElement('strong');title.textContent='Llamadas al modelo';
    const list=document.createElement('ol');
    for(const call of durations){
      const raw=call.ollama||{};const item=document.createElement('li');
      item.textContent=[call.completed?'Respuesta final recibida':'Sin respuesta final',
        `Primer paquete ${metricTime(call.first_packet_ms)}`,`Primer fragmento de texto ${metricTime(call.first_text_fragment_ms)}`,
        `Carga ${engineTime(raw.load_duration)}`,`Procesamiento de entrada ${engineTime(raw.prompt_eval_duration)}`,
        `Generación ${engineTime(raw.eval_duration)}`,`Tiempo informado por Ollama ${engineTime(raw.total_duration)}`,
        `Entrada ${metricCount(raw.prompt_eval_count)}`,`En caché ${metricCount(raw.prompt_eval_cached_count)}`,
        `Salida ${metricCount(raw.eval_count)}`].join(' · ');
      list.append(item);
    }
    root.append(title,list);
  }
  function clearMetricSummary(){
    state.metrics=null;
    $('contextLabel').textContent='Contexto sin medir';
    $('contextFill').style.width='0';
    $('tokenLabel').textContent='';
    if ($('metricsDialog').open) renderMetricsDetails();
  }
  function updateMetrics(metrics) {
    state.metrics={...(state.metrics||{}),...metrics};
    const m=state.metrics, percent=measured(m.context_percent);
    $('contextFill').style.width=`${percent===null?0:Math.min(100,Math.max(0,percent))}%`;
    $('contextFill').style.background=percent>=90?'var(--red)':percent>=70?'var(--amber)':'var(--accent)';
    $('contextLabel').textContent=percent===null?'Contexto sin medir':`Contexto: ${m.estimated?'≈':''}${Math.round(percent)}%`;
    $('tokenLabel').textContent=measured(m.prompt_tokens)===null?'':`${shortCount(m.prompt_tokens)} entrada · ${shortCount(m.output_tokens)} salida${m.estimated?' (estimado)':''}${number(m.speed)>0?` · ${tokenSpeed(m.speed)}`:''}`;
    if ($('metricsDialog').open) renderMetricsDetails();
  }
  function renderMetricsDetails() {
    const root=$('metricsDetails');root.replaceChildren();const m=state.metrics;
    if(!m){const p=document.createElement('p');p.className='empty-note';p.textContent='Las métricas aparecerán al iniciar una tarea.';root.append(p);return;}
    function card(label,value,description,wide=false){const d=document.createElement('div');d.className=`metric-card${wide?' wide':''}`;const l=document.createElement('span');l.textContent=label;const v=document.createElement('strong');v.textContent=value;const p=document.createElement('small');p.textContent=description;d.append(l,v,p);root.append(d);}
    const percent=measured(m.context_percent);
    card('Tokens frente al límite',percent===null?noMetric:`${m.estimated?'≈':''}${Math.round(percent)}%`,
      `${metricCount(m.context_estimate)} / ${metricCount(m.context_limit)} tokens · ${m.estimated?'estimados':'contadores de la última llamada'}`,true);
    card('Entrada · último paso',metricCount(m.prompt_tokens),m.estimated?'Estimación de Studio.':'Contador recibido del motor.');
    card('Salida · último paso',metricCount(m.output_tokens),m.estimated?'Estimación de Studio.':'Contador recibido del motor.');
    const totalIn=Object.hasOwn(m,'model_total_input_tokens')?m.model_total_input_tokens:m.total_input_tokens;
    const totalOut=Object.hasOwn(m,'model_total_output_tokens')?m.model_total_output_tokens:m.total_output_tokens;
    card('Tokens acumulados',measured(totalIn)===null||measured(totalOut)===null?noMetric:count(totalIn+totalOut),
      `${metricCount(totalIn)} de entrada · ${metricCount(totalOut)} de salida`);
    card('Velocidad · último paso',tokenSpeed(number(m.speed)>0?m.speed:null),'Tokens de salida divididos por el tiempo de generación informado.');
    card('Primer texto del servidor',metricTime(m.first_text_ms),'Tiempo de la tarea hasta el primer fragmento de texto comunicado.');
    card('Primer razonamiento del servidor',metricTime(m.first_thinking_ms),'Tiempo de la tarea hasta el primer fragmento de razonamiento comunicado.');
    card('Tiempo de la tarea',measured(m.elapsed_seconds)===null?noMetric:metricTime(m.elapsed_seconds*1000),'Incluye las consultas al modelo y las herramientas.');
    const call=(m.model_calls||[]).at(-1)||{};
    card('Modelo y modo aplicado',[m.model,m.compute?.mode].filter(Boolean).join(' · ')||noMetric,m.model_digest?`Digest ${m.model_digest.slice(0,16)}`:'Registro de la ejecución.');
    card('Primer paquete · última llamada',metricTime(call.first_packet_ms),'Tiempo observado por el cliente de Ollama.');
    card('Carga / contexto / generación',[call.load_ms,call.prefill_ms,call.decode_ms].map(metricTime).join(' / '),'Contadores del motor para la última llamada.');
    card('Velocidades de inferencia',[tokenSpeed(m.model_prompt_tokens_per_second),tokenSpeed(m.model_tokens_per_second)].join(' / '),'Entrada · salida. Tasas agregadas por cantidad y duración.');
    card('Contexto efectivo',metricCount(m.effective_context),'Ventana publicada por el motor para el modelo cargado.');
    card('RAM PSS del motor',measured(m.ollama_pss_peak_bytes)===null?noMetric:bytes(m.ollama_pss_peak_bytes),`${m.resource_samples||0} muestras de recursos.`);
    const GPUs=(m.gpu_observed||[]).filter(gpu=>gpu.runner_observed);
    card('GPU con runner observado',GPUs.map(gpu=>`${gpu.name} · ${measured(gpu.vram_peak_mib)===null?noMetric:bytes(gpu.vram_peak_mib*1048576)}`).join(' / ')||noMetric,'VRAM pico atribuida al runner.');
    card('Llamadas / herramientas / investigación',(m.model_calls||[]).length+' / '+metricTime(m.tool_observed_ms)+' / '+metricTime(m.research_observed_ms),'Intervalos registrados por Studio.');
    card('Gestión del historial',m.compressed?'Contexto reducido':'Sin reducción',m.compressed?`${count(m.compactions)} ajustes de contexto. El registro de cambios se conserva.`:'No se reportó una reducción de historial.',true);
    if(m.reduction_kind==='per_source_excerpt')card('Lectura por fuentes','Extractos por llamada','Las fuentes leídas se conservan en el registro; el modelo recibe fragmentos de una fuente por vez.',true);
  }

  async function refreshModels() {
    $('refreshConnection').disabled=true;$('refreshModels').disabled=true;
    try {
      const data=await api('/api/models');state.models=Array.isArray(data.models)?data.models.filter(m=>m.local!==false&&!m.remote_host&&!m.remote_model&&!String(m.name||'').toLowerCase().includes(':cloud')):[];
      updateConnection(data.connected!==false, data.error || (state.models.length?'':'Ollama está conectado, pero no tiene modelos locales disponibles. Descarga uno en Ollama y pulsa Actualizar.'));
      if(data.connected!==false&&!state.models.length){$('connectionBanner').hidden=false;$('connectionBannerText').textContent='Ollama está conectado, pero no hay modelos locales disponibles. Descarga un modelo desde Ollama y pulsa Actualizar.';}
      const prior=state.model||localPrefs.model||state.boot?.defaults?.model||'';
      const select=$('modelSelect');select.replaceChildren();
      if(!state.models.length)select.add(new Option('Sin modelos locales',''));
      else for(const model of state.models)select.add(new Option(model.name,model.name));
      state.model=state.models.some(m=>m.name===prior)?prior:(state.models[0]?.name||'');select.value=state.model;
      renderModelCards();renderCatalog();ComputeStudio.modelOptions();if(state.model)await loadModelInfo();loadOtherModelCapabilities();
    } catch(e){updateConnection(false,e.message);}
    finally{$('refreshConnection').disabled=false;$('refreshModels').disabled=false;}
  }
  async function loadModelInfo() {
    const seq=++state.modelSeq;const model=state.model;if(!model)return;
    try {
      const info=await api(`/api/model?name=${encodeURIComponent(model)}`);if(seq!==state.modelSeq)return;state.modelInfo=info;
      const item=state.models.find(m=>m.name===model);if(item)Object.assign(item,{inspected:true,capabilities:info.capabilities||item.capabilities||[],context_length:info.context_length||item.context_length,model_info:info.model_info||item.model_info,details:info.details||item.details,...(info.recommendation?{recommendation:info.recommendation}:{}),...(info.gpu_recommendations?{gpu_recommendations:info.gpu_recommendations}:{})});
      updateThinkingOptions(info);renderModelCards();renderResourceModel();
    } catch(e){$('thinkingHelp').textContent='No se pudieron consultar las capacidades del modelo. La tarea mostrará un aviso si una opción no es compatible.';}
    savePreferences();
  }
  async function loadCatalog(){
    if(state.catalogLoading)return;state.catalogLoading=true;$('catalogStatus').textContent='Consultando el catálogo y la memoria disponible…';
    try{
      const data=await api('/api/model-catalog');state.catalog=data;
      const path=data.models_path||data.paths?.models_path||state.boot?.portable_info?.models_path;
      $('portableLocation').hidden=!data.portable;if(path)$('portableModelsPath').textContent=path;
      $('catalogStatus').textContent=data.download_enabled?'Consulta el tamaño estimado antes de descargar.':'Para descargar en esta edición, abre una terminal en la carpeta del programa y ejecuta: bash MODELOS.sh';
      renderCatalog();
      if(data.active_download?.id&&!data.active_download.done&&(!state.modelDownload||state.modelDownload.done)){state.modelDownload=data.active_download;renderDownload();pollModelDownload(data.active_download.id);}
    }catch(e){$('catalogStatus').textContent=e.message;}
    finally{state.catalogLoading=false;}
  }
  function renderCatalog(){
    if(!state.catalog)return;
    const root=$('catalogCards');root.replaceChildren();const all=state.catalog.models||[];
    const query=$('catalogSearch').value.trim().toLowerCase();
    const models=all.filter(m=>[m.name,m.tag,m.purpose].some(value=>String(value||'').toLowerCase().includes(query)));
    $('catalogCount').textContent=`${all.length} opciones`;
    const interrupted=Array.from(new Set((state.catalog.incomplete_downloads||[]).map(task=>task.model).filter(Boolean)));
    const recent=$('catalogIncomplete');recent.hidden=!interrupted.length;
    recent.textContent=interrupted.length?`Descargas interrumpidas en esta sesión · ${interrupted.slice(-5).join(', ')}. Puedes reintentarlas.`:'';
    if(!models.length){
      const empty=document.createElement('p');empty.className='empty-note';
      empty.textContent='No hay modelos que coincidan con esta búsqueda.';root.append(empty);
    }
    for(const model of models){
      const installed=state.models.some(m=>m.name===model.tag);const card=document.createElement('article');card.className='catalog-card';
      const heading=document.createElement('div');heading.className='catalog-card-heading';const title=document.createElement('h4');title.textContent=model.name||model.tag;const badge=document.createElement('span');badge.className='catalog-size';badge.textContent=`≈ ${model.size_label||`${model.size_gb} GB`}`;heading.append(title,badge);card.append(heading);
      const tag=document.createElement('code');tag.className='catalog-tag';tag.textContent=model.tag;card.append(tag);
      const purpose=document.createElement('p');purpose.textContent=model.purpose;card.append(purpose);
      const traits=document.createElement('div');traits.className='capability-tags';for(const [key,label] of [['tools','Herramientas'],['vision','Imágenes'],['thinking','Razonamiento']])if(model.capabilities?.includes(key)){const span=document.createElement('span');span.textContent=label;traits.append(span);}
      card.append(traits);
      const files=document.createElement('small');
      const modelInfo=state.models.find(m=>m.name===model.tag);
      const result=modelInfo?probeResultFor(modelInfo):null;
      files.textContent=result?.tools_verified&&!result.stale?'Archivos comprobados en este equipo':model.capabilities?.includes('tools')?'Herramientas nativas indicadas en el catálogo · archivos por comprobar':'Archivos por comprobar · Studio puede intentar el protocolo JSON';
      card.append(files);
      const fit=document.createElement('p');fit.className=`catalog-fit ${model.recommendation?.level||'unknown'}`;fit.textContent=`${model.recommendation?.label||'Sin estimación'} · VRAM orientativa: ${model.vram_gb_estimate} GiB`;fit.title=model.recommendation?.detail||'';card.append(fit);
      if(model.gpu_recommendations?.length){const comparisons=document.createElement('details');comparisons.className='model-comparison';const summary=document.createElement('summary');summary.textContent='Comparar tarjetas gráficas';comparisons.append(summary);for(const gpu of model.gpu_recommendations){const row=document.createElement('div');row.className='model-fit';const name=document.createElement('span');name.textContent=[gpu.gpu,gpu.pci_bus||gpu.device_id?.slice(-8)].filter(Boolean).join(' · ');const value=document.createElement('span');value.className=`fit-label ${gpu.level==='tight'?'tight':gpu.level==='ram'?'large':''}`;value.textContent=gpu.label;row.append(name,value);comparisons.append(row);}card.append(comparisons);}
      const buttons=document.createElement('div');buttons.className='catalog-buttons';const source=document.createElement('a');source.className='text-button';source.textContent='Ficha oficial';if(String(model.source||'').startsWith('https://ollama.com/library/')){source.href=model.source;source.target='_blank';source.rel='noopener noreferrer';}buttons.append(source);
      const button=document.createElement('button');button.className=installed?'button quiet compact':'button primary compact';button.textContent=installed?'Instalado':'Descargar';button.disabled=installed||!state.catalog.download_enabled||state.busy||!!state.probe||!!state.modelDownload&&!state.modelDownload.done;button.setAttribute('aria-label',`${installed?'Modelo instalado':'Descargar'} ${model.name||model.tag}`);button.onclick=()=>{
        if(confirm(`¿Descargar ${model.tag}? Tamaño estimado ${model.size_label||model.size_gb+' GB'}. Espacio disponible ${bytes(state.catalog.free_bytes)}.`))startModelDownload(model.tag);
      };buttons.append(button);card.append(buttons);root.append(card);
    }
  }
  function renderDownload(){
    const data=state.modelDownload;$('modelDownload').hidden=!data;if(!data)return;
    $('modelDownloadName').textContent=data.model||'Descargando modelo';
    const fallback={queued:'Preparando descarga…',downloading:'Descargando…',completed:'Modelo instalado y disponible.',cancelled:'Descarga cancelada. Puedes reintentarlo después.',error:'No se completó la descarga.'};
    $('modelDownloadMessage').textContent=data.error||data.message||fallback[data.status]||'Preparando descarga…';
    const progress=$('modelDownloadProgress');const total=measured(data.total),completed=measured(data.completed);const determinate=total>0&&completed!==null;
    if(determinate)progress.value=Math.min(100,Math.max(0,completed/total*100));else if(data.status==='completed')progress.value=100;else progress.removeAttribute('value');
    progress.hidden=!!data.done&&data.status!=='completed';
    $('modelDownloadBytes').textContent=data.status==='completed'?`Peso instalado: ${bytes(data.installed_bytes||total)}`:determinate?`Capa actual: ${bytes(completed)} de ${bytes(total)} · ${Math.floor(Math.min(100,completed/total*100))}%`:'El progreso total depende de las capas del modelo.';
    if(determinate&&!data.done&&measured(data.bytes_per_second)>0)$('modelDownloadBytes').textContent+=` · ${bytes(data.bytes_per_second)}/s`;
    $('cancelModelDownload').hidden=!!data.done;$('cancelModelDownload').disabled=!data.id||!!data.stopping;
    $('cancelModelDownload').textContent=data.stopping?'Cancelando…':'Cancelar';
  }
  async function startModelDownload(model){
    if(state.busy||state.probe||state.modelDownload&&!state.modelDownload.done)return;
    state.modelDownload={model,status:'queued',done:false};renderDownload();renderCatalog();
    try{const task=await api('/api/models/pull',{model});if(!task.id)throw new Error('No se recibió un identificador de descarga.');state.modelDownload={...state.modelDownload,...task};renderDownload();if(task.done){await refreshModels();renderCatalog();}else await pollModelDownload(task.id);}
    catch(e){state.modelDownload={...state.modelDownload,done:true,status:'error',error:e.message};renderDownload();renderCatalog();}
  }
  async function pollModelDownload(id){
    if(state.downloadPolling===id)return;state.downloadPolling=id;
    try{
      let failures=0;while(state.modelDownload?.id===id&&!state.modelDownload.done){
        try{const task=await api(`/api/model-downloads/${encodeURIComponent(id)}`);failures=0;state.modelDownload={...state.modelDownload,...task};renderDownload();if(task.done){await refreshModels();renderCatalog();if(task.status==='completed')toast(`Modelo instalado: ${task.model||state.modelDownload.model}`);return;}}
        catch(e){if(e.status===404||++failures>=8)throw e;}
        await sleep(1000);
      }
    }catch(e){state.modelDownload={...state.modelDownload,done:true,status:'error',error:`No se pudo seguir la descarga: ${e.message} Abre otra vez el catálogo para comprobar su estado.`};renderDownload();renderCatalog();}
    finally{if(state.downloadPolling===id)state.downloadPolling=false;}
  }
  async function cancelModelDownload(){
    const task=state.modelDownload;if(!task?.id||task.done||task.stopping)return;task.stopping=true;renderDownload();
    try{await api(`/api/model-downloads/${encodeURIComponent(task.id)}/cancel`,{});}
    catch(e){task.stopping=false;renderDownload();toast(e.message);}
  }
  function updateThinkingOptions(info={}) {
    const previous=state.options.think||'off';const select=$('thinking');select.replaceChildren();
    const caps=info.capabilities||[];
    select.add(new Option('Directo · sin razonamiento adicional','off'));
    select.add(new Option('Automático según el modelo','auto'));
    if(caps.includes('thinking'))select.add(new Option('Activado','on'));
    let levels=info.thinking_levels||info.thinking?.levels||info.thinking?.supported||info.thinking?.values||[];
    if(!Array.isArray(levels))levels=[];
    for(const level of levels){if(typeof level==='string'&&!['auto','off','on','true','false'].includes(level)){const names={low:'Bajo',medium:'Medio',high:'Alto',max:'Máximo'};select.add(new Option(names[level]||level,level));}}
    if(!Array.from(select.options).some(o=>o.value===previous))state.options.think='auto';select.value=state.options.think;
    $('thinkingHelp').textContent=caps.includes('thinking')?'Las opciones de esfuerzo dependen del modelo. «Directo» evita el razonamiento adicional cuando está permitido.':'Este modelo no informa razonamiento configurable. El motor adapta la solicitud a sus capacidades.';
  }
  function probeTime(value){if(typeof value==='number')return value<1e12?value*1000:value;const time=Date.parse(value||'');return Number.isFinite(time)?time:0;}
  function probeResultFor(model){const results=[model.last_probe,state.probeResults[model.name]].filter(Boolean).sort((a,b)=>probeTime(b.measured_at)-probeTime(a.measured_at));if(!results.length)return null;const result=results[0];return {...result,stale:!!result.stale||!!(result.model_digest&&model.digest&&result.model_digest!==model.digest)};}
  function appendProbeMemory(container,result,model){
    const when=probeTime(result.measured_at);if(when){const date=document.createElement('small');date.className='probe-date';date.textContent='Medido aquí · '+new Intl.DateTimeFormat('es-MX',{dateStyle:'short',timeStyle:'short'}).format(new Date(when));container.append(date);}
    const before=result.memory_before||{},after=result.memory_after||{};const previous=(before.running||[]).find(m=>(m.name||m.model)===model);const current=(after.running||[]).find(m=>(m.name||m.model)===model);const gpus=after.gpus||[];
    if(!previous&&!current&&!gpus.length)return;const details=document.createElement('details');details.className='probe-memory';const summary=document.createElement('summary');summary.textContent='Memoria medida';details.append(summary);
    if(previous||current){const row=document.createElement('p');row.textContent=`VRAM del modelo · antes: ${previous?bytes(previous.size_vram):'sin cargar'} · después: ${current?bytes(current.size_vram):'no reportada'}`;details.append(row);}
    for(const gpu of gpus){const older=(before.gpus||[]).find(x=>(x.uuid||x.id||x.pci_bus_id)===(gpu.uuid||gpu.id||gpu.pci_bus_id));const row=document.createElement('p');const valid=v=>v!==null&&v!==undefined&&v!==''&&Number.isFinite(Number(v));row.textContent=`${gpu.name} · VRAM usada: ${older&&valid(older.used)?count(older.used)+' MiB antes':'sin lectura anterior'} · ${valid(gpu.used)?count(gpu.used)+' MiB después':'sin lectura posterior'}`;details.append(row);}
    const note=document.createElement('small');note.textContent='La VRAM física también incluye otras aplicaciones. Esta prueba breve no mide la calidad de programación del modelo.';details.append(note);container.append(details);
  }
  function renderModelCards() {
    const root=$('modelCards');root.replaceChildren();const favorites=new Set(localPrefs.favoriteModels||[]);const query=$('modelSearch').value.trim().toLowerCase();const filter=$('modelFilter').value;
    const loaded=new Set((state.runtime?.running||[]).map(m=>m.name||m.model));
    const matches=(m)=>{
      if(filter==='favorites')return favorites.has(m.name);
      if(filter==='loaded')return loaded.has(m.name)||m.loaded;
      if(filter==='tested')return Boolean(probeResultFor(m));
      if(filter==='recommended')return (state.runtime?.recommendations?.[m.name]||m.recommendation)?.level==='recommended';
      return filter==='all'||(m.capabilities||[]).includes(filter);
    };
    const sort=$('modelSort').value;
    const modelInfo=m=>m.model_info||{};
    const textFor=(m,key)=>String(m.details?.[key]||'');
    const ranking=['recommended','tight','multi','ram','insufficient','unknown'];
    const recommendationRank=m=>{const position=ranking.indexOf((state.runtime?.recommendations?.[m.name]||m.recommendation)?.level);return position<0?ranking.length:position;};
    const comparators={size:(a,b)=>number(a.size)-number(b.size),context:(a,b)=>number(b.context_length)-number(a.context_length),
      measured:(a,b)=>number(probeResultFor(b)?.speed)-number(probeResultFor(a)?.speed),
      family:(a,b)=>textFor(a,'family').localeCompare(textFor(b,'family')),
      parameters:(a,b)=>number(modelInfo(b)['general.parameter_count'])-number(modelInfo(a)['general.parameter_count']),
      quantization:(a,b)=>textFor(a,'quantization_level').localeCompare(textFor(b,'quantization_level')),
      compatibility:(a,b)=>recommendationRank(a)-recommendationRank(b)};
    const models=state.models.filter(m=>matches(m)&&(!query||[m.name,m.digest,m.details?.family,m.details?.parameter_size,
      m.details?.quantization_level,modelInfo(m)['general.architecture'],...(m.capabilities||[])].some(text=>String(text??'').toLowerCase().includes(query))))
      .sort((a,b)=>(comparators[sort]?.(a,b)||0)||a.name.localeCompare(b.name));
    if(!models.length){const p=document.createElement('p');p.className='empty-note';p.textContent=state.models.length?'No hay modelos que coincidan con este filtro.':'No hay modelos locales disponibles. Comprueba Ollama y actualiza.';root.append(p);return;}
    for(const m of models){const selected=m.name===state.model;const card=document.createElement('article');card.className=`model-card${selected?' selected':''}`;
      const head=document.createElement('div');head.className='model-card-head';const title=document.createElement('h4');title.textContent=m.name;const favorite=document.createElement('button');favorite.className='favorite-button';favorite.textContent=favorites.has(m.name)?'★':'☆';favorite.setAttribute('aria-label',`${favorites.has(m.name)?'Quitar de':'Añadir a'} favoritos ${m.name}`);favorite.setAttribute('aria-pressed',String(favorites.has(m.name)));favorite.onclick=()=>{const set=new Set(localPrefs.favoriteModels||[]);set.has(m.name)?set.delete(m.name):set.add(m.name);localPrefs.favoriteModels=Array.from(set);savePreferences();renderModelCards();};head.append(title,favorite);card.append(head);
      const detail=document.createElement('p');detail.className='model-detail';detail.textContent=[bytes(m.size),m.details?.parameter_size,m.details?.quantization_level,m.context_length?`Contexto máximo ${count(m.context_length)} tokens`:null].filter(Boolean).join(' · ');card.append(detail);
      const attrs=document.createElement('details');attrs.className='model-comparison';const caption=document.createElement('summary');caption.textContent='Identidad y memoria del modelo';attrs.append(caption);
      const info=modelInfo(m);const params=Object.entries(info).find(([key])=>key.endsWith('.parameter_count'));
      const active=Object.entries(info).find(([key,value])=>key.endsWith('.active_parameter_count')&&Number.isFinite(value));
      const details=[m.digest?`Digest ${m.digest}`:null,info['general.architecture']?`Arquitectura ${info['general.architecture']}`:null,params?`Parámetros totales ${count(params[1])}`:null,
        active?`Parámetros activos informados ${count(active[1])}`:null,
        m.storage?`Capas exclusivas ${bytes(m.storage.exclusive_layer_bytes)} · compartidas ${bytes(Math.max(0,m.storage.size-m.storage.exclusive_layer_bytes))} · ausentes ${count(m.storage.unavailable_layers)}`:null,
        m.name===state.model?`Contexto configurado ${count(state.options.num_ctx)}`:null,
        m.effective_context?`Contexto efectivo ${count(m.effective_context)}`:null,loaded.has(m.name)||m.loaded?'En memoria':null];
      for(const line of details.filter(Boolean)){const text=document.createElement('p');text.className='model-detail';text.textContent=line;attrs.append(text);}card.append(attrs);
      if(m.purpose){
        const purpose=document.createElement('p');
        purpose.className='model-detail';
        purpose.textContent=m.purpose;
        card.append(purpose);
      }
      const result=probeResultFor(m);
      const fileStatus=document.createElement('p');
      fileStatus.className='model-detail';
      fileStatus.textContent=result?.stale?'Archivos · requiere repetir la prueba':result?.tools_verified?'Archivos · comprobados en este equipo':result?'Archivos · sin comprobar en el último intento':'Archivos · pendiente de prueba';
      card.append(fileStatus);
      const caps=document.createElement('div');caps.className='capability-tags';for(const [key,label] of [['completion','Texto y chat'],['embedding','Embeddings'],['tools','Herramientas nativas declaradas'],['vision','Imágenes'],['thinking','Razonamiento']])if(m.capabilities?.includes(key)){const tag=document.createElement('span');tag.textContent=label;caps.append(tag);}if(!m.capabilities?.includes('tools')){const tag=document.createElement('span');tag.textContent=m.inspected||m.capabilities?.length?'Puede intentar con JSON':'Capacidades por consultar';caps.append(tag);}card.append(caps);
      if(m.recommendation){const recommendation=document.createElement('p');recommendation.className=`model-recommendation ${m.recommendation.level||'unknown'}`;const label=document.createElement('strong');label.textContent=m.recommendation.label;const text=document.createElement('span');text.textContent=m.recommendation.detail||'Estimación para el equipo detectado.';recommendation.append(label,text);card.append(recommendation);}
      const comparison=document.createElement('details');comparison.className='model-comparison';const compareTitle=document.createElement('summary');compareTitle.textContent='Comparar tarjetas gráficas';comparison.append(compareTitle);
      const recommendations=m.gpu_recommendations||[];
      for(const f of recommendations){const row=document.createElement('div');row.className='model-fit';const name=document.createElement('span');name.textContent=[f.gpu,f.pci_bus||f.device_id?.slice(-8),f.vram_gib?`${f.vram_gib} GiB`:''].filter(Boolean).join(' · ');const value=document.createElement('span');value.className=`fit-label ${f.level==='tight'?'tight':f.level==='ram'?'large':''}`;value.textContent=f.label||'Sin estimación';value.title=f.detail||'Estimación por tamaño; el contexto consume memoria adicional.';row.append(name,value);comparison.append(row);}if(recommendations.length)card.append(comparison);
      const buttons=document.createElement('div');buttons.className='model-buttons';const choose=document.createElement('button');choose.className=selected?'button quiet selected-model-button':'button quiet';choose.textContent=selected?'Seleccionado':'Usar modelo';choose.disabled=selected||state.busy||!!state.probe;choose.onclick=async()=>{state.model=m.name;$('modelSelect').value=m.name;await loadModelInfo();toast(`Modelo seleccionado: ${m.name}`);};buttons.append(choose);
      const probe=document.createElement('button');probe.className='button quiet';const running=state.probe?.model===m.name;probe.textContent=running?'Detener prueba':'Probar con archivos';probe.disabled=state.busy||!!state.probe&&!running;probe.onclick=()=>running?cancelProbe():startProbe(m.name);buttons.append(probe);card.append(buttons);
      if(running||result){const measurement=document.createElement('div');measurement.className='model-measurement';if(running){measurement.innerHTML='<span class="spinner"></span>';const text=document.createElement('span');text.textContent=state.probe.stopping?'Deteniendo prueba…':'Probando respuesta y herramientas…';measurement.append(text);}else{const title=document.createElement('strong');title.textContent=result.stale?'Prueba de otra versión':result.success?'Prueba básica completada':result.status==='cancelled'?'Prueba detenida':'Revisar prueba';const metrics=document.createElement('p');metrics.textContent=[number(result.speed)>0?`${number(result.speed).toFixed(1)} t/s`:null,result.first_token_ms!=null?`${(number(result.first_token_ms)/1000).toFixed(1)} s al primer token`:null,result.context?`Contexto ${count(result.context)}`:null].filter(Boolean).join(' · ');const tools=document.createElement('p');tools.textContent=result.tools_verified?(result.stale?'Resultado de archivos verificado en la versión anterior. Vuelve a probar este modelo.':'Resultado de archivos verificado.'):'Herramientas sin verificar en esta prueba.';const message=document.createElement('small');message.textContent=result.message||result.error||'';measurement.append(title,metrics,tools,message);appendProbeMemory(measurement,result,m.name);}card.append(measurement);}
      root.append(card);
    }
  }
  async function loadOtherModelCapabilities(){
    for(const model of state.models){if(model.inspected||model.name===state.model)continue;try{const info=await api(`/api/model?name=${encodeURIComponent(model.name)}`);model.capabilities=info.capabilities||[];model.context_length=info.context_length;model.model_info=info.model_info;model.details=info.details||model.details;model.inspected=true;if(info.recommendation)model.recommendation=info.recommendation;if(info.gpu_recommendations)model.gpu_recommendations=info.gpu_recommendations;if($('hardwareDialog').open)renderModelCards();}catch(_){model.inspected=true;}}
  }
  async function startProbe(model){
    if(state.busy||state.probe||state.importingProject||state.importingConversation)return;state.probe={model,id:null,stopping:false};setBusy(state.busy);renderModelCards();
    try{const task=await api('/api/models/probe',{model,options:{...state.options}});state.probe.id=task.id;if(!task.id)throw new Error('El servidor no devolvió el identificador de la prueba.');await pollProbe(task.id,model);}
    catch(e){state.probeResults[model]={success:false,error:e.message,message:e.message,measured_at:new Date().toISOString()};state.probe=null;setBusy(state.busy);renderModelCards();savePreferences();}
  }
  async function cancelProbe(){if(!state.probe?.id||state.probe.stopping)return;state.probe.stopping=true;renderModelCards();try{await api(`/api/model-probes/${encodeURIComponent(state.probe.id)}/cancel`,{});}catch(e){state.probe.stopping=false;toast(e.message);renderModelCards();}}
  async function pollProbe(id,model){
    let failures=0;while(state.probe?.id===id){try{const task=await api(`/api/model-probes/${encodeURIComponent(id)}`);failures=0;if(task.done){state.probeResults[model]={...(task.result||{}),error:task.error||task.result?.error,measured_at:task.result?.measured_at||new Date().toISOString()};state.probe=null;setBusy(state.busy);renderModelCards();savePreferences();refreshRuntime();return;}}catch(e){if(e.status===404||++failures>=8)throw e;}await sleep(1200);}
  }
  function formatTimestamp(value){
    const timestamp=typeof value==='number'?new Date(value<1e12?value*1000:value):new Date(value);
    return Number.isFinite(timestamp.getTime())?new Intl.DateTimeFormat('es-MX',{dateStyle:'short',timeStyle:'short'}).format(timestamp):String(value||'—');
  }
  function runtimeVisible(){
    return document.visibilityState!=='hidden' && !!state.boot &&
      ($('resourcesDialog').open || $('hardwareDialog').open);
  }
  function scheduleRuntime(){
    clearTimeout(state.runtimeTimer);
    state.runtimeTimer=null;
    if (runtimeVisible() && monitorPrefs().interval) state.runtimeTimer=setTimeout(refreshRuntime,monitorPrefs().interval*1000);
    else if (state.runtimeRequest) {
      state.runtimeRequest.controller.abort();
      state.runtimeRequest=null;
      $('refreshResources').disabled=false;
    }
  }
  async function refreshRuntime() {
    if (!runtimeVisible()) return;
    if (state.runtimeRequest) return state.runtimeRequest.promise;
    clearTimeout(state.runtimeTimer);
    state.runtimeTimer=null;
    $('refreshResources').disabled=true;
    const request={controller:new AbortController()};
    state.runtimeRequest=request;
    request.promise=(async()=>{
      try{
        const data=await api(`/api/runtime?context=${encodeURIComponent(state.options.num_ctx)}`,undefined,request.controller.signal);
        if (state.runtimeRequest!==request) return;
        state.runtimeReadAt=data.sampled_at?data.sampled_at*1000:Date.now();
        renderRuntime(data);
        $('resourceError').hidden=!data.error;
        $('resourceError').textContent=data.error||'';
      } catch(e) {
        if (e.name==='AbortError' || state.runtimeRequest!==request) return;
        $('resourceError').textContent=e.message;
        $('resourceError').hidden=false;
        $('resourceReadAt').textContent=state.runtimeReadAt?`Sin lectura nueva · último dato ${formatTimestamp(state.runtimeReadAt)}`:'Sin lectura disponible';
        if (!state.runtime) {
          const message=document.createElement('p');
          message.className='empty-note';
          message.textContent=e.message;
          $('gpuCards').replaceChildren(message);
        }
      } finally {
        if (state.runtimeRequest===request) {
          state.runtimeRequest=null;
          $('refreshResources').disabled=false;
          scheduleRuntime();
        }
      }
    })();
    return request.promise;
  }
  function renderRuntime(data) {
    state.runtime=data;
    const signature=JSON.stringify([data.profile||null,(data.gpus||[]).map(g=>g.id||g.uuid||g.name)]);
    if(signature!==state.machineSignature){state.machineSignature=signature;renderMachineProfile();}
    ComputeStudio.onSample(data);
    if ($('resourcesDialog').open) renderResources(data);
  }
  function resourceBar(id,percent){const value=measured(percent);$(id).style.width=`${value===null?0:Math.min(100,Math.max(0,value))}%`;$(id).parentElement.classList.toggle('unmeasured',value===null);$(id).classList.toggle('high',value!==null&&value>=85);}
  function renderResources(data){
    const cpu=data.cpu||{},ram=data.ram||{};const percent=value=>measured(value)===null?'—':`${Math.round(Number(value))}%`;
    $('resourceCpuPercent').textContent=percent(cpu.percent);resourceBar('resourceCpuBar',cpu.percent);
    $('resourceCpuInfo').textContent=[cpu.name||'Procesador no identificado',measured(cpu.cores)!==null?`${count(cpu.cores)} hilos lógicos`:'Hilos no reportados',measured(cpu.load1)!==null?`Carga 1/5/15 min: ${[cpu.load1,cpu.load5,cpu.load15].map(v=>measured(v)===null?'—':Number(v).toFixed(2)).join(' / ')} (no es porcentaje)`:null].filter(Boolean).join(' · ');
    $('resourceRamPercent').textContent=percent(ram.percent);resourceBar('resourceRamBar',ram.percent);
    $('resourceRamInfo').textContent=measured(ram.used)!==null&&measured(ram.total)!==null?`${bytes(ram.used)} de ${bytes(ram.total)} en uso${measured(ram.available)!==null?` · ${bytes(ram.available)} disponibles`:''}`:'Memoria RAM no reportada por el sistema';
    const gpus=Array.isArray(data.gpus)?data.gpus:[];
    $('resourcesButton').title=`Recursos de esta PC · última lectura ${formatTimestamp(state.runtimeReadAt)}`;
    $('resourceReadAt').textContent=`Última lectura: ${new Intl.DateTimeFormat('es-MX',{hour:'2-digit',minute:'2-digit',second:'2-digit'}).format(new Date(state.runtimeReadAt))}`;
    const root=$('resourceGpuList');root.replaceChildren();
    if(!gpus.length){const empty=document.createElement('p');empty.className='resource-unavailable';empty.textContent=data.gpu_error||'GPU y VRAM: sin lectura disponible. No se detectaron métricas compatibles.';root.append(empty);}
    for(const gpu of gpus){const card=document.createElement('article');card.className='resource-gpu';const title=document.createElement('h3');title.textContent=gpu.name||'GPU sin nombre';const head=document.createElement('div');head.className='resource-gpu-head';const util=document.createElement('strong');util.textContent=`${percent(gpu.util)} de uso`;head.append(title,util);card.append(head);
      const row=document.createElement('div');row.className='resource-gpu-stats';const used=document.createElement('span');used.textContent=`VRAM ${measured(gpu.used)!==null?bytes(Number(gpu.used)*1048576):'—'} / ${measured(gpu.total)!==null?bytes(Number(gpu.total)*1048576):'—'}`;const temp=document.createElement('span');temp.textContent=measured(gpu.temp)!==null?`${count(gpu.temp)} °C`:'Temperatura —';row.append(used,temp);card.append(row);
      const bar=document.createElement('div');bar.className='resource-bar';const fill=document.createElement('i');const pct=measured(gpu.total)>0&&measured(gpu.used)!==null?Number(gpu.used)/Number(gpu.total)*100:null;fill.style.width=`${pct===null?0:Math.min(100,Math.max(0,pct))}%`;bar.classList.toggle('unmeasured',pct===null);fill.classList.toggle('high',pct!==null&&pct>=85);bar.append(fill);card.append(bar);
      if(measured(gpu.free)!==null){const free=document.createElement('small');free.textContent=`${bytes(Number(gpu.free)*1048576)} de VRAM libre`;card.append(free);}
      if(gpu.memory_note||gpu.memory_type==='shared_or_unknown'){const note=document.createElement('small');note.textContent=gpu.memory_note||'Memoria compartida o VRAM dedicada no expuesta por el controlador. No se usa la RAM como si fuera VRAM.';card.append(note);}
      const identity=document.createElement('small');identity.textContent=[gpu.vendor,gpu.kernel_driver||gpu.driver,gpu.measurement_status==='unknown'?'Identificada · sin métricas':null].filter(Boolean).join(' · ');if(identity.textContent)card.append(identity);root.append(card);
    }
    renderResourceModel();
  }
  function renderResourceModel(){
    const model=state.models.find(m=>m.name===state.model);$('resourceModelName').textContent=state.model||'No hay modelo seleccionado';
    if(!model){$('resourceModelEstimate').textContent='Selecciona un modelo para ver su estimación de memoria.';return;}
    const running=Array.isArray(state.runtime?.running)?state.runtime.running:(state.runtime?.running?.models||[]);const active=running.find(m=>(m.name||m.model)===state.model);
    const hardware=state.runtime?.profile?.label||'el perfil actual';
    let text=`Peso en disco: ${bytes(model.size)}. `;
    if(active&&measured(active.size_vram)!==null)text+=`VRAM asignada por Ollama: ${bytes(active.size_vram)}. `;
    const recommendation=state.runtime?.recommendations?.[state.model]||model.recommendation;
    text+=recommendation?`${recommendation.label}. ${recommendation.detail||''} Estimación para ${hardware}; el contexto y otras aplicaciones consumen memoria adicional.`:`Sin estimación específica para ${hardware}. El peso en disco no equivale a la memoria necesaria.`;
    $('resourceModelEstimate').textContent=text;
  }

  function renderMachineProfile(){
    const root=$('currentMachine');root.replaceChildren();root.innerHTML=icon('chip');const details=document.createElement('div');const title=document.createElement('strong');title.textContent=state.runtime?.profile?.label||state.runtime?.gpus?.map(g=>g.name).join(' + ')||'Equipo local';const description=document.createElement('p');description.textContent=state.runtime?.profile?.description||'Los modelos se ejecutan en el servidor Ollama de esta computadora.';details.append(title,description);root.append(details);
    if(state.runtime?.profile?.num_ctx){const apply=document.createElement('button');apply.className='button quiet compact';apply.textContent='Usar contexto sugerido';apply.disabled=state.busy;apply.onclick=()=>{if(state.busy)return;state.options.num_ctx=Number(state.runtime.profile.num_ctx);state.options.num_predict=Math.min(2048,Math.floor(state.options.num_ctx/4));localPrefs.profile='balanced';applySettings();savePreferences();toast(`Contexto ajustado a ${count(state.options.num_ctx)} tokens.`);};details.append(apply);}
    $('profileHelp').textContent=state.runtime?.profile?.label?`Equipo detectado: ${state.runtime.profile.label}. Los perfiles son un punto de partida, no una garantía de memoria disponible.`:'Los perfiles ajustan el contexto y la salida. Puedes cambiar cualquier valor después.';
  }
  function applyPerformanceProfile(profile){
    if(state.busy)return;const base=Math.max(4096,number(state.runtime?.profile?.num_ctx)||8192);const contexts={efficient:Math.min(base,4096),balanced:base,performance:2048,context:Math.min(base*2,32768)};if(!contexts[profile])return;
    state.options.num_ctx=contexts[profile];state.options.num_predict=Math.min(profile==='performance'?256:profile==='efficient'?1024:profile==='context'?4096:2048,Math.floor(state.options.num_ctx/4));state.options.temperature=0.2;state.options.think='off';localPrefs.profile=profile;applySettings();savePreferences();toast('Perfil aplicado. Puedes ajustar los valores individuales.');
  }
  function applySettings() {
    $('interfaceFont').value=document.documentElement.dataset.font||'normal';$('performanceProfile').value=localPrefs.profile||'custom';
    $('temperature').value=state.options.temperature;$('temperatureValue').textContent=String(state.options.temperature);
    for(const [id,key] of [['contextSize','num_ctx'],['maxOutput','num_predict'],['protocol','protocol'],['maxSteps','max_steps']]){
      const el=$(id);const value=String(state.options[key]);if(!Array.from(el.options).some(o=>o.value===value))el.add(new Option(value,value));el.value=value;
    }
    if(!Array.from($('thinking').options).some(o=>o.value===state.options.think))$('thinking').add(new Option(state.options.think,state.options.think));$('thinking').value=state.options.think;
    for(const [id,key] of Object.entries(optionalGeneration)) $(id).value=state.options[key]??'';
    const supported=!!state.boot?.capabilities?.isolated_tests;if(!supported)state.options.allow_tests=false;$('allowTests').checked=!!state.options.allow_tests;$('allowTests').disabled=!supported||state.busy;
    $('testSupport').textContent=supported?'Disponible. Las pruebas usan un entorno aislado, sin red y con el proyecto en solo lectura.':'No disponible en este equipo. Crear, editar archivos y comprobar sintaxis funciona sin esta opción.';
  }
  function readSettings(event) {
    if(event?.target?.id==='interfaceFont'){document.documentElement.dataset.font=$('interfaceFont').value;savePreferences();return;}
    if(state.busy)return;if(event?.target?.id==='performanceProfile'){applyPerformanceProfile($('performanceProfile').value);return;}localPrefs.profile='custom';$('performanceProfile').value='custom';
    state.options={temperature:Number($('temperature').value),num_ctx:Number($('contextSize').value),num_predict:Number($('maxOutput').value),think:$('thinking').value,protocol:$('protocol').value,max_steps:Number($('maxSteps').value),allow_tests:$('allowTests').checked};
    for(const [id,key] of Object.entries(optionalGeneration)){if($(id).value!=='')state.options[key]=Number($(id).value);}
    $('temperatureValue').textContent=String(state.options.temperature);savePreferences();
  }

  async function openProjectPicker() { if(state.busy)return;openDialog('projectDialog');$('newFolderForm').hidden=true;await browseFolder(state.project?.path||state.boot?.home||''); }
  function folderError(text=''){$('folderError').textContent=text;$('folderError').hidden=!text;}
  async function browseFolder(path) {
    const seq=++state.browseSeq;folderError();$('chooseFolder').disabled=true;$('folderEntries').innerHTML='<p class="empty-note">Abriendo carpeta…</p>';
    try {const data=await api(`/api/browse?path=${encodeURIComponent(path)}`);if(seq!==state.browseSeq)return;state.folder=data;$('folderPath').value=data.path;$('folderParent').disabled=!data.parent||data.parent===data.path;
      const shortcuts=data.shortcuts?.length?data.shortcuts:[{name:'Inicio',path:state.boot?.home},{name:'Escritorio',path:state.boot?.desktop},{name:'Documentos',path:state.boot?.documents}].filter(s=>s.path);
      $('folderShortcuts').replaceChildren();for(const shortcut of shortcuts){const b=document.createElement('button');b.className='shortcut-button';b.innerHTML=icon(shortcut.name==='Inicio'?'home':'folder');const label=document.createElement('span');label.textContent=shortcut.name;b.append(label);b.onclick=()=>browseFolder(shortcut.path);$('folderShortcuts').append(b);}
      $('folderEntries').replaceChildren();for(const entry of data.entries||[]){const b=document.createElement('button');b.className='folder-entry';b.innerHTML=icon('folder');const span=document.createElement('span');span.textContent=entry.name;b.append(span);const end=document.createElement('span');end.innerHTML=icon('chevron','end-icon');b.append(end);b.onclick=()=>browseFolder(entry.path);$('folderEntries').append(b);}
      if(!data.entries?.length){const p=document.createElement('p');p.className='empty-note';p.textContent='No hay subcarpetas. Puedes trabajar aquí o crear una carpeta nueva.';$('folderEntries').append(p);}$('chooseFolder').disabled=false;
    }catch(e){if(seq!==state.browseSeq)return;state.folder=null;folderError(e.message);$('folderEntries').replaceChildren();}
  }
  async function selectProject(path) {
    if(state.busy)return;
    folderError();$('chooseFolder').disabled=true;
    try {const data=await api('/api/project',{path});state.project=data.project;state.boot.project=state.project;state.filesPath='.';state.file=null;newConversation();updateScope();refreshConversations();$('projectDialog').close();toast(`Proyecto listo: ${state.project.name}`);$('prompt').focus();}
    catch(e){folderError(e.message);}
    finally{$('chooseFolder').disabled=state.busy||!state.folder;}
  }
  async function newFolder(event) {
    event.preventDefault();if(state.busy)return;const name=$('newFolderName').value.trim();if(!name)return $('newFolderName').focus();folderError();
    const buttons=$('newFolderForm').querySelectorAll('button,input');buttons.forEach(b=>b.disabled=true);
    try {const data=await api('/api/project/new',{parent:state.folder?.path||$('folderPath').value,name});state.project=data.project;state.boot.project=state.project;state.filesPath='.';state.file=null;newConversation();updateScope();refreshConversations();$('projectDialog').close();$('newFolderName').value='';toast(`Carpeta creada: ${state.project.name}`);$('prompt').focus();}
    catch(e){folderError(e.message);}finally{buttons.forEach(b=>b.disabled=false);}
  }

  function applyHistory(page, append=false) {
    const rows=page.conversations||[];
    const existing=append?new Map(state.conversations.map(item=>[item.id,item])):new Map();
    for(const item of rows) existing.set(item.id,item);
    state.conversations=[...existing.values()];
    state.historyTotal=page.total ?? state.conversations.length;
    state.historyCursor=page.next_cursor||null;
  }
  async function refreshConversations(append=false) {
    if(!state.boot || (append && (!state.historyCursor||state.historyRequest))) return;
    state.historyRequest?.abort();
    const request=new AbortController();
    state.historyRequest=request;
    state.historyError='';
    const q=$('historySearch').value.trim();
    const params=new URLSearchParams({limit:String(HISTORY_PAGE_SIZE),q});
    if (state.project?.id) params.set('project',state.project.id);
    if (append) params.set('cursor',state.historyCursor);
    if (!append) {
      state.historyCursor=null;
      state.historyTotal=0;
      state.conversations=[];
    }
    const fromMore=document.activeElement===$('historyMore');
    const previousCount=state.conversations.length;
    renderHistory();
    try{
      const data=await api(`/api/conversations?${params}`,undefined,request.signal);
      if(state.historyRequest!==request) return;
      applyHistory(data,append);
      $('historyStatus').textContent=`${count(state.conversations.length)} de ${count(state.historyTotal)} conversaciones`;
    } catch(error) {
      if(error.name==='AbortError' || state.historyRequest!==request) return;
      state.historyError=`No se pudo cargar el historial. ${error.message}`;
      $('historyStatus').textContent=state.historyError;
    } finally {
      if(state.historyRequest===request){
        state.historyRequest=null;
        renderHistory();
        if(fromMore&&append&&!state.historyError){
          const next=$('history').querySelectorAll('.history-open')[previousCount];
          (next?.disabled?$('historySearch'):next||$('historySearch')).focus();
        }
      }
    }
  }
  function renderHistory() {
    updateDataControls();
    const root=$('history');
    root.setAttribute('aria-busy',String(!!state.historyRequest));
    const all=state.conversations;
    $('historyCount').textContent=state.historyTotal?count(state.historyTotal):'';
    const more=$('historyMore');
    more.hidden=!state.historyError&&!state.historyCursor;
    more.disabled=!!state.historyRequest;
    more.textContent=state.historyError?'Reintentar historial':'Cargar más';
    root.replaceChildren();
    if(!all.length || state.historyError){
      const paragraph=document.createElement('p');
      paragraph.className='sidebar-empty';
      paragraph.textContent=state.historyError||(state.historyRequest?'Cargando conversaciones…':
        $('historySearch').value.trim()?'No hay conversaciones con ese título.':'Tus tareas aparecerán aquí.');
      root.append(paragraph);
    }
    for(const item of all){
      const div=document.createElement('div');
      div.className=`history-item${item.id===state.conversationId?' active':''}`;
      const open=document.createElement('button');open.className='history-open';
      open.disabled=state.busy||state.importingProject||state.importingConversation;
      open.innerHTML=icon('chat');const title=document.createElement('span');title.textContent=item.title||'Nueva tarea';
      open.title=title.textContent;open.append(title);open.onclick=()=>loadConversation(item.id);
      if(item.id===state.conversationId) open.setAttribute('aria-current','true');
      const del=document.createElement('button');del.className='icon-button history-delete';
      del.disabled=open.disabled;del.setAttribute('aria-label',`Eliminar conversación ${item.title||''}`);
      del.title='Eliminar conversación';del.innerHTML=icon('trash','small');del.onclick=()=>deleteConversation(item.id);
      div.append(open,del);root.append(div);
    }
  }
  function newConversation() {
    if(state.busy||state.importingProject||state.importingConversation)return;state.conversationId=null;state.current=null;state.requestId=null;state.metrics=null;state.attachments=[];state.selectedFiles=[];setWebEnabled(false);
    $('transcript').replaceChildren();$('prompt').value='';$('prompt').style.height='';setHasMessages(false);renderAttachments();renderSelectedFiles();notice();renderHistory();
    clearMetricSummary();closeSidebar(false);$('prompt').focus();
  }
  async function loadConversation(id, resuming=false) {
    if(state.busy&&!resuming)return;notice();
    try {const conversation=await api(`/api/conversations/${encodeURIComponent(id)}`);if(conversation.project_id&&state.project?.id!==conversation.project_id&&!resuming)throw new Error('Esta conversación pertenece a otra carpeta. Elige primero su proyecto.');
      state.conversationId=conversation.id;state.current=null;clearMetricSummary();if(!resuming)setWebEnabled(false);$('transcript').replaceChildren();setHasMessages(!!conversation.messages?.length);
      for(const msg of conversation.messages||[]){if(msg.role==='user')appendUser(msg.content||'',msg.attachments||[],msg.selected_files||[],!!msg.web_enabled);else if(msg.role==='assistant'){const view=createAssistant(msg.model||'',false,msg.mode||msg.result?.mode||'chat');for(const action of msg.actions||[])actionView(view,action);updateAssistantText(view,msg.content||'');if(msg.thinking){view.thought=msg.thinking;view.thinkingText.textContent=msg.thinking;view.thinking.hidden=false;}finishAssistant(view,msg.result||{status:'responded',text:msg.content||''});if(msg.result?.metrics)updateMetrics(msg.result.metrics);}}
      state.attachments=[];state.selectedFiles=[];renderAttachments();renderSelectedFiles();renderHistory();closeSidebar();scrollTranscript(true);return conversation;
    }catch(e){notice(e.message);return null;}
  }
  async function deleteConversation(id) {
    if(state.busy)return;
    if(!confirm('¿Eliminar esta conversación? Los archivos del proyecto se conservan.'))return;
    try{await api(`/api/conversations/${encodeURIComponent(id)}/delete`,{});if(state.conversationId===id)newConversation();await refreshConversations();toast('Conversación eliminada.');}catch(e){notice(e.message);}
  }

  function renderResearchFileHint(){
    const total=state.attachments.length+state.selectedFiles.length;$('researchFilesHint').hidden=state.mode!=='research'||!total;
    $('researchFilesHint').textContent=`${count(total)} ${total===1?'archivo reservado':'archivos reservados'} para Analizar o Agente; no se ${total===1?'incluye':'incluyen'} en esta investigación.`;
  }
  function renderSelectedFiles(){
    const root=$('selectedFiles');root.replaceChildren();root.hidden=state.mode==='research'||!state.selectedFiles.length;renderResearchFileHint();
    if(!state.selectedFiles.length)return;const label=document.createElement('span');label.className='context-files-label';label.textContent='En esta tarea';root.append(label);
    for(const file of state.selectedFiles){const chip=document.createElement('div');chip.className='context-file';const open=document.createElement('button');open.className='context-file-open';open.innerHTML=icon('file','small');const name=document.createElement('span');name.textContent=file.path;open.title='Volver a leer el archivo al enviar: '+file.path;open.append(name);open.onclick=()=>{openDialog('filesDialog');openFile(file.path);};const remove=document.createElement('button');remove.className='icon-button small-button';remove.innerHTML=icon('close','small');remove.setAttribute('aria-label',`Quitar ${file.path} del contexto`);remove.disabled=state.busy;remove.onclick=()=>{state.selectedFiles=state.selectedFiles.filter(f=>f.path!==file.path);state.requestId=null;renderSelectedFiles();};chip.append(open,remove);root.append(chip);}
  }
  function useCurrentFile(){
    if(!state.file||state.busy)return;if(state.mode==='research')return toast('Para analizar archivos, elige Analizar o Agente.');const path=state.file.path;
    if(fileIsDirty())return toast('Guarda tus cambios antes de usar este archivo en la tarea.');
    if(state.selectedFiles.some(f=>f.path===path))return toast('El archivo ya está en el contexto de la tarea.');
    if(state.selectedFiles.length>=8)return toast('Puedes seleccionar hasta 8 archivos del proyecto por tarea.');
    state.selectedFiles.push({path,name:path.split('/').pop(),kind:state.file.kind||'text'});state.requestId=null;renderSelectedFiles();toast('Archivo añadido. Se volverá a leer al enviar tu instrucción.');$('filesDialog').close();$('prompt').focus();
  }
  function extractionNote(item){const warnings=Array.isArray(item.warnings)?item.warnings.map(String):[];if(item.text_complete===false||item.coverage?.complete===false)warnings.unshift('Extracción parcial: hay partes del documento que no se pudieron leer.');return [...new Set(warnings)].join(' ');}
  async function previewAttachment(attachment){
    openDialog('attachmentDialog');$('attachmentTitle').textContent=attachment.name||'Vista del archivo';$('attachmentMeta').textContent='Preparando vista…';$('attachmentPreview').textContent='';$('attachmentPreviewNote').textContent='';
    try{const item=await api(`/api/attachments/${encodeURIComponent(attachment.id)}`);$('attachmentMeta').textContent=`${item.name} · ${item.kind==='image'?'Imagen':`${count(item.chars)} caracteres extraídos`}`;const text=item.text||item.preview||'';$('attachmentPreview').textContent=text||'Este archivo no tiene una vista de texto.';$('attachmentPreviewNote').textContent=item.kind==='image'?'La imagen se envía a un modelo que admita visión. Esta vista no sustituye su análisis.':number(item.chars)>text.length?'Vista limitada a los primeros caracteres. El servidor conserva el texto extraído para la tarea.':'Este es el contenido extraído que estará disponible para el modelo.';const note=extractionNote(item);if(note)$('attachmentPreviewNote').textContent+=' '+note;}
    catch(e){$('attachmentMeta').textContent='No se pudo abrir la vista.';$('attachmentPreviewNote').textContent=e.message;}
  }
  function renderAttachments() {
    const root=$('attachments');root.replaceChildren();root.hidden=state.mode==='research';renderResearchFileHint();
    for(const attachment of state.attachments){const chip=document.createElement('div');chip.className='attachment';chip.innerHTML=icon('file');const text=document.createElement('button');text.type='button';text.className='attachment-text';text.title='Ver información extraída';text.onclick=()=>previewAttachment(attachment);const name=document.createElement('span');name.textContent=attachment.name;name.title=attachment.name;const detail=document.createElement('small');detail.textContent=`${bytes(attachment.size)}${attachment.chars?` · ${shortCount(attachment.chars)} caracteres`:attachment.kind==='image'?' · imagen':''}`;text.append(name,detail);const remove=document.createElement('button');remove.type='button';remove.className='icon-button';remove.setAttribute('aria-label',`Quitar ${attachment.name}`);remove.innerHTML=icon('close','small');remove.disabled=state.busy;remove.onclick=()=>{state.attachments=state.attachments.filter(a=>a.id!==attachment.id);state.requestId=null;renderAttachments();};chip.append(text,remove);root.append(chip);}
    if(state.uploads){const span=document.createElement('span');span.className='attachment';span.innerHTML='<span class="spinner"></span>';const text=document.createElement('span');text.textContent='Preparando archivo…';span.append(text);root.append(span);}
  }
  async function toBase64(file) {
    const buffer=new Uint8Array(await file.arrayBuffer());let binary='';for(let offset=0;offset<buffer.length;offset+=32768)binary+=String.fromCharCode(...buffer.subarray(offset,offset+32768));return btoa(binary);
  }
  async function uploadFiles(files) {
    if(state.mode==='research')return toast('Investigar usa tu consulta. Para adjuntar archivos, elige Analizar o Agente.');if(state.busy||state.importingProject||state.importingConversation||!files?.length)return;notice();const useOcr=$('ocrUploads').checked;
    for(const file of Array.from(files)){
      if(state.attachments.length>=8){notice('Puedes adjuntar hasta 8 archivos por tarea.');break;}
      if(file.size>10*1024*1024){notice(`${file.name}: el archivo supera 10 MiB. Divide su contenido antes de adjuntarlo.`);continue;}
      state.uploads++;renderAttachments();setBusy(state.busy);
      try{const upload=await api('/api/upload',{name:file.name,data:await toBase64(file),...(useOcr&&/\.(pdf|png|jpe?g|webp)$/i.test(file.name)?{ocr:true}:{})});if(!upload.id)throw new Error('El servidor no devolvió un identificador para el archivo.');state.attachments.push(upload);state.requestId=null;if(upload.warnings?.length)notice(Array.isArray(upload.warnings)?upload.warnings.join(' '):String(upload.warnings));}
      catch(e){notice(`${file.name}: ${e.message}`);}
      finally{state.uploads--;renderAttachments();setBusy(state.busy);}
    }
    $('prompt').focus();
  }

  function filesError(text=''){$('filesError').textContent=text;$('filesError').hidden=!text;}
  async function openFiles() {if(!state.project)return openProjectPicker();if(state.changesProject!==state.project.id)resetProjectChanges();openDialog('filesDialog');if(!state.file)await listFiles(state.filesPath);}
  async function listFiles(path='.') {
    if(!state.project)return;if(!canLeaveFile())return;state.file=null;$('fileEditorView').hidden=true;$('filesListView').hidden=false;filesError();
    $('filesEntries').innerHTML='<p class="empty-note">Cargando archivos…</p>';
    try {const data=await api(`/api/files?project=${encodeURIComponent(state.project.id)}&path=${encodeURIComponent(path)}`);state.filesPath=data.path||path;$('filesPath').textContent=state.filesPath==='.'?state.project.name:state.filesPath;$('filesPath').title=state.filesPath;$('filesParent').disabled=state.filesPath==='.'||!state.filesPath||state.filesPath==='/';$('filesEntries').replaceChildren();
      for(const entry of data.entries||[]){const b=document.createElement('button');b.className=`file-entry ${entry.type}`;b.innerHTML=icon(entry.type==='directory'?'folder':'file');const label=document.createElement('span');label.textContent=entry.name;b.append(label);if(entry.type!=='directory'){const size=document.createElement('small');size.textContent=bytes(entry.size);b.append(size);}b.onclick=()=>entry.type==='directory'?listFiles(entry.path):openFile(entry.path);$('filesEntries').append(b);}
      if(!data.entries?.length){const p=document.createElement('p');p.className='empty-note';p.textContent='Esta carpeta está vacía. Pídele al agente que cree lo que necesitas.';$('filesEntries').append(p);}
    }catch(e){$('filesEntries').replaceChildren();filesError(e.message);}
  }
  async function openFile(path) {
    if(!canLeaveFile())return;filesError();
    try {const file=await api(`/api/file?project=${encodeURIComponent(state.project.id)}&path=${encodeURIComponent(path)}`);state.file={...file,original:file.content||''};$('filesListView').hidden=true;$('fileEditorView').hidden=false;$('fileName').textContent=file.path||path;$('fileName').title=file.path||path;$('fileContent').value=file.content||'';const wrapsText=file.kind==='document'||/\.(txt|md|markdown|csv|tsv)$/i.test(file.path||path);$('fileContent').wrap=wrapsText?'soft':'off';$('fileContent').classList.toggle('wrap-text',wrapsText);$('fileContent').readOnly=state.busy||file.kind==='document';$('documentReadOnly').hidden=file.kind!=='document';$('documentReadOnly').textContent='Vista de texto del documento. Descarga el original para conservar su formato. '+extractionNote(file);$('saveFile').hidden=file.kind==='document';$('saveFile').parentElement.hidden=file.kind==='document';$('fileSize').textContent=bytes(file.size);$('fileSaveError').hidden=true;$('previewPage').hidden=!/\.html?$/i.test(file.path||path);updateFileDirty();}
    catch(e){filesError(e.message);}
  }
  function fileIsDirty(){return !!state.file&&$('fileContent').value!==state.file.original;}
  function canLeaveFile(){return !fileIsDirty()||confirm('Hay cambios sin guardar en este archivo. ¿Quieres descartarlos?');}
  function updateFileDirty(){const readOnly=state.file?.kind==='document';const dirty=!readOnly&&fileIsDirty();$('fileDirty').textContent=readOnly?'Solo lectura':dirty?'Cambios sin guardar':'Sin cambios';$('fileDirty').style.color=dirty?'var(--amber)':'var(--subtle)';$('saveFile').disabled=!dirty||state.busy||state.importingProject||readOnly;$('fileContent').readOnly=state.busy||state.importingProject||readOnly;$('indentFile').disabled=$('fileContent').readOnly;$('useFileButton').disabled=state.busy||state.mode==='research'||!state.file;}
  async function saveFile(){if(!state.file||state.busy||state.importingProject||state.file.kind==='document'||!fileIsDirty())return;$('saveFile').disabled=true;$('fileSaveError').hidden=true;
    try{const result=await api('/api/file',{project:state.project.id,path:state.file.path,content:$('fileContent').value,expected_sha256:state.file.sha256});if(result.verified===false)throw new Error('El servidor no pudo verificar el contenido guardado.');const file=await api(`/api/file?project=${encodeURIComponent(state.project.id)}&path=${encodeURIComponent(state.file.path)}`);state.file={...file,original:file.content||''};$('fileContent').value=file.content||'';$('fileSize').textContent=bytes(file.size);toast('Archivo guardado y verificado.');}
    catch(e){$('fileSaveError').textContent=e.message;$('fileSaveError').hidden=false;}
    finally{updateFileDirty();}
  }

  async function listProjectTrash(){
    if(!state.project)return;
    const project=state.project.id;
    const root=$('trashEntries');root.replaceChildren();
    openDialog('trashDialog');
    try{
      const data=await api(`/api/project/trash?project=${encodeURIComponent(project)}`);
      if(!data.files.length){root.textContent='La papelera está vacía.';return;}
      for(const item of data.files){
        const row=document.createElement('p');
        const button=document.createElement('button');button.className='button quiet compact';
        button.textContent='Restaurar '+item.path;
        button.onclick=async()=>{
          try{await api('/api/restore',{project,change_id:item.id});await listFiles(state.filesPath);await listProjectTrash();}
          catch(error){row.append(document.createTextNode(error.message));}
        };
        row.append(button);root.append(row);
      }
    }catch(error){root.textContent=error.message;}
  }
  async function openProjectMemory(){
    if(!state.project)return;
    try{
      const value=await api(`/api/project/memory?project=${encodeURIComponent(state.project.id)}`);
      $('projectNotes').value=value.memory;
      $('memoryStatus').textContent='';
      openDialog('memoryDialog');
    }catch(error){filesError(error.message);}
  }
  async function saveProjectMemory(){
    try{
      await api('/api/project/memory',{project:state.project.id,memory:$('projectNotes').value});
      $('memoryStatus').textContent='Memoria guardada para este proyecto.';
    }catch(error){$('memoryStatus').textContent=error.message;}
  }
  async function queryProjectDatabase(format){
    if(!state.project)return;
    const data={project:state.project.id,path:$('sqlitePath').value.trim()};
    if($('sqliteQuery').value.trim())data.sql=$('sqliteQuery').value.trim();
    if(format)data.format=format;
    $('sqliteStatus').textContent='Consultando…';
    try{
      const value=await api('/api/project/sqlite',data);
      if(format){
        await window.StudioSession.download(value.url,value.name);
        $('sqliteStatus').textContent='Exportación disponible.';
      }else{
        $('sqliteResult').textContent=JSON.stringify([value.columns,...value.rows],null,2);
        $('sqliteStatus').textContent=value.message+(value.truncated?' Resultado acotado.':'');
      }
    }catch(error){$('sqliteStatus').textContent=error.message;}
  }
  async function previewProjectPage(){
    if(!state.file||!state.project||!canLeaveFile())return;
    try{
      const value=await api('/api/project/preview',{project:state.project.id,path:state.file.path});
      $('webPreviewFrame').src=value.url;
      openDialog('webPreviewDialog');
    }catch(error){filesError(error.message);}
  }
  async function manageProjectFile(action){
    if(!state.file||!state.project||state.busy||!canLeaveFile())return;
    const file=state.file;
    const body={project:state.project.id,path:file.path,sha256:file.sha256,action};
    if(action==='move'){
      const destination=prompt('Nueva ruta relativa dentro del proyecto',file.path);
      if(!destination||destination===file.path)return;
      body.destination=destination;
    }else if(!confirm(`¿Enviar ${file.path} a la papelera de Studio?`))return;
    try{
      const result=await api('/api/project/file-action',body);
      state.file=null;
      await listFiles(state.filesPath);
      if(action==='trash'&&confirm('Archivo en la papelera de Studio. ¿Quieres recuperarlo ahora?')){
        await api('/api/restore',{project:body.project,change_id:result.change_id});
        await listFiles(state.filesPath);
      }else toast(result.message);
    }catch(error){filesError(error.message);}
  }

  function resetProjectChanges(){
    state.changesProject=state.project?.id||null;$('projectChangeCounts').replaceChildren();$('projectChangeCounts').hidden=true;$('projectChangeList').replaceChildren();$('projectChangesWarnings').hidden=true;$('changesBaseline').textContent='Detecta cambios o marca el estado actual para crear una referencia.';$('projectTransferStatus').hidden=true;
  }
  function renderProjectChanges(data){
    $('projectChangeCounts').replaceChildren();$('projectChangeList').replaceChildren();
    const baseline=!!data.baseline_exists;$('projectChangeCounts').hidden=!baseline;
    $('changesBaseline').textContent=baseline?`Estado de referencia${data.baseline_at?' · '+formatTimestamp(data.baseline_at):''}`:'Aún no hay un estado de referencia. Pulsa «Marcar estado actual» y podrás detectar los cambios posteriores.';
    if(baseline){
      const labels={created:'Nuevos',modified:'Modificados',deleted:'Eliminados'};
      for(const [key,label] of Object.entries(labels)){const chip=document.createElement('span');chip.className=key;chip.textContent=`${count(data.counts?.[key])} ${label.toLowerCase()}`;$('projectChangeCounts').append(chip);}
      for(const change of Array.isArray(data.changes)?data.changes:[]){const row=document.createElement('div');row.className='project-change-row';const status=change.status||'modified';const marker=document.createElement('span');marker.className=`change-marker ${['created','modified','deleted'].includes(status)?status:'modified'}`;marker.textContent=status==='created'?'Nuevo':status==='deleted'?'Eliminado':'Modificado';const path=document.createElement(status==='deleted'?'span':'button');path.className='project-change-path';path.textContent=change.path;path.title=change.path;if(status!=='deleted'){path.type='button';path.onclick=()=>openFile(change.path);}row.append(marker,path);$('projectChangeList').append(row);}
      if(!data.changes?.length){const note=document.createElement('p');note.className='helper-text';note.textContent='No se detectaron cambios respecto al estado marcado.';$('projectChangeList').append(note);}
    }
    const warnings=(Array.isArray(data.warnings)?data.warnings:data.warnings?[data.warnings]:[]).map(item=>typeof item==='string'?item:item.message||JSON.stringify(item));if(data.limited)warnings.unshift('La comparación alcanzó el límite de archivos; puede haber cambios sin mostrar.');$('projectChangesWarnings').textContent=warnings.join(' ');$('projectChangesWarnings').hidden=!warnings.length;
  }
  async function detectProjectChanges(){
    if(!state.project||state.changesLoading||state.checkpointLoading)return;
    const project=state.project.id;state.changesLoading=true;setBusy(state.busy);$('projectChangesPanel').open=true;$('changesBaseline').textContent='Comparando archivos…';
    try{const data=await api(`/api/project/changes?project=${encodeURIComponent(project)}`);if(state.project?.id!==project)return;state.changesProject=project;renderProjectChanges(data);}
    catch(e){if(state.project?.id===project){$('changesBaseline').textContent='No se pudo completar la comparación.';$('projectChangesWarnings').textContent=e.message;$('projectChangesWarnings').hidden=false;}}
    finally{state.changesLoading=false;setBusy(state.busy);}
  }
  async function markProjectCheckpoint(){
    if(!state.project||state.busy||state.probe||state.checkpointLoading||state.changesLoading)return;
    const project=state.project.id;state.checkpointLoading=true;setBusy(state.busy);$('changesBaseline').textContent='Registrando el estado de los archivos…';
    try{await api('/api/project/checkpoint',{project});if(state.project?.id!==project)return;toast('Estado actual marcado. Las próximas comparaciones usarán esta referencia.');}
    catch(e){if(state.project?.id===project){$('projectChangesWarnings').textContent=e.message;$('projectChangesWarnings').hidden=false;$('changesBaseline').textContent='No se pudo marcar el estado actual.';}return;}
    finally{state.checkpointLoading=false;setBusy(state.busy);}
    if(state.project?.id===project)await detectProjectChanges();
  }
  function projectTransferStatus(text,error=false){const root=$('projectTransferStatus');root.textContent=text;root.hidden=!text;root.classList.toggle('error',error);}
  async function importProjectZip(file){
    if(!file||!state.project||state.busy||state.probe||state.importingProject)return;
    if(!/\.zip$/i.test(file.name)){projectTransferStatus('Elige un archivo .zip para importar un proyecto.',true);return;}
    if(file.size>10*1024*1024){projectTransferStatus('El ZIP supera 10 MiB. Prepara un archivo más pequeño; el contenido descomprimido puede ocupar hasta 100 MiB y 2,000 archivos.',true);return;}
    if(!canLeaveFile())return;
    const project=state.project.id;state.importingProject=true;state.file=null;setBusy(state.busy);projectTransferStatus(`Importando ${file.name} en una subcarpeta nueva…`);
    try{const result=await api('/api/project/import',{project,name:file.name,data:await toBase64(file)});if(state.project?.id!==project)return;projectTransferStatus(result.message||`Importados ${count(result.files)} archivos en ${result.folder}.`);state.file=null;await listFiles(result.folder||'.');announce('Proyecto ZIP importado en una subcarpeta nueva.');}
    catch(e){if(state.project?.id===project)projectTransferStatus(e.message,true);}
    finally{state.importingProject=false;setBusy(state.busy);}
  }
  function updateDataControls(){
    $('exportConversationButton').disabled=!state.conversationId||state.busy||state.importingConversation;
    $('conversationDataStatus').textContent=state.importingConversation?'Importando conversación…':state.conversationId?'La copia contiene el texto del historial. No incluye archivos, adjuntos ni acciones ejecutables.':'Abre una conversación para exportarla. Puedes importar una copia JSON al proyecto actual.';
  }
  function exportConversation(){
    if(!state.conversationId||state.busy)return;
    downloadFromStudio(`/api/conversation/export?id=${encodeURIComponent(state.conversationId)}`,'conversacion.json');
  }
  async function downloadFromStudio(path, name) {
    try { await window.StudioSession.download(path, name); }
    catch (error) { toast(`No se pudo descargar. ${error.message}`); }
  }
  async function importConversation(file){
    if(!file||!state.project||state.busy||state.probe||state.importingConversation)return;
    if(file.size>10*1024*1024){$('conversationDataStatus').textContent='El JSON supera 10 MiB. Elige una copia más pequeña.';return;}
    state.importingConversation=true;setBusy(state.busy);const project=state.project.id;
    try{let data;try{data=JSON.parse(await file.text());}catch(_){throw new Error('Este archivo no contiene JSON válido. Selecciona una conversación exportada desde Ollama Studio.');}
      const result=await api('/api/conversation/import',{project,data});const id=result.conversation_id||result.id;if(!id)throw new Error('El servidor no devolvió un identificador de conversación.');
      await refreshConversations();if(state.project?.id===project){$('settingsDialog').close();await loadConversation(id);toast(result.message||'Conversación importada. No se ejecutó ninguna acción.');}
    }catch(e){$('conversationDataStatus').textContent=e.message;state.importError=e.message;}
    finally{state.importingConversation=false;setBusy(state.busy);if(state.importError){$('conversationDataStatus').textContent=state.importError;delete state.importError;}}
  }

  async function submit(event) {
    event?.preventDefault();if(state.importingProject||state.importingConversation)return notice('Espera a que termine la importación.');if(state.busy)return cancelJob();if(state.probe)return notice('Espera a que termine la prueba del modelo o detenla en «Modelos y equipo».');if(state.uploads)return notice('Espera a que termine de prepararse el archivo.');
    const prompt=$('prompt').value.trim() || (state.mode!=='research'&&(state.attachments.length||state.selectedFiles.length)?'Analiza la información que comparto.':'');
    if(!prompt){$('prompt').focus();return;}
    if(!state.model)return notice('Selecciona un modelo local. Si no aparece ninguno, abre «Modelos y equipo» y actualiza la lista.');
    if(state.mode!=='chat'&&!state.project){notice('Elige primero la carpeta donde quieres que trabaje el agente.');return openProjectPicker();}
    if(!state.connected){notice('Ollama no está conectado. Inícialo y pulsa Reintentar.');return;}
    if(state.mode==='research')readResearchSettings();
    notice();const browserStarted=performance.now();state.started=Date.now();state.stopping=false;setBusy(true);
    const sentAttachments=state.mode==='research'?[]:[...state.attachments];const sentFiles=state.mode==='research'?[]:[...state.selectedFiles];const webEnabled=state.mode==='research'||state.webEnabled;const requestId=state.requestId||uuid();state.requestId=requestId;
    const body={request_id:requestId,project:state.project?.id||null,model:state.model,mode:state.mode,web_enabled:webEnabled,prompt,attachment_ids:sentAttachments.map(a=>a.id),selected_files:sentFiles.map(f=>f.path),options:{...state.options}};
    if(state.mode==='research')body.research={...state.research,export_formats:[...state.research.export_formats]};
    if(state.conversationId)body.conversation_id=state.conversationId;
    try{
      const response=await api('/api/run',body);if(!response.job_id)throw new Error('El servidor no devolvió una tarea. Vuelve a intentarlo.');
      const actualMode=response.mode||state.mode;
      const actualWeb=response.web_enabled??webEnabled;
      if(actualMode!==state.mode){
        setBusy(false);setMode(actualMode);
        toast('Saludo enviado en Chat con Web desactivada.');
      }
      state.conversationId=response.conversation_id||state.conversationId;state.job={id:response.job_id,seq:0,webEnabled:actualWeb,mode:actualMode};setBusy(true);state.current=createRunView(prompt,sentAttachments,sentFiles,actualWeb);state.current.browserStarted=browserStarted;clearMetricSummary();setWebEnabled(false,false);state.requestId=null;if(state.mode!=='research'){state.attachments=[];state.selectedFiles=[];}renderAttachments();renderSelectedFiles();$('prompt').value='';$('prompt').style.height='';saveJob();scrollTranscript(true);pollJob();
    }catch(e){setBusy(false);notice(`${e.message}\nTu texto sigue aquí. Al reintentar se conserva el identificador de la solicitud para evitar duplicados.`);}
  }
  function createRunView(prompt,attachments=[],files=[],webEnabled=false){appendUser(prompt,attachments,files,webEnabled);return createAssistant(state.model,true,state.mode);}
  async function cancelJob(){if(!state.busy||state.stopping)return;if(!state.job)return;state.stopping=true;setBusy(true);if(state.current)state.current.progress.lastElementChild.textContent='Deteniendo la tarea…';
    try{await api(`/api/jobs/${encodeURIComponent(state.job.id)}/cancel`,{});announce('Cancelación solicitada. Esperando a que termine la operación en curso.');}
    catch(e){state.stopping=false;setBusy(true);notice(e.message);}
  }
  function consumeEvent(event){
    const view=state.current;if(!view)return;const stick=isNearBottom();
    switch(event.type){
      case 'status':view.progress.hidden=false;view.progress.lastElementChild.textContent=event.text||'Trabajando…';announce(event.text||'Trabajando');break;
      case 'thinking':view.thought+=event.text||'';view.thinking.hidden=false;view.thinking.open=true;view.thinkingText.textContent=view.thought;view.thinkingText.scrollTop=view.thinkingText.scrollHeight;view.progress.lastElementChild.textContent='Pensando…';break;
      case 'delta':view.thinking.open=false;appendAssistantText(view,event.text||'');return;
      case 'message':if(event.text){const p=document.createElement('p');p.className='assistant-note';p.textContent=event.text;view.notes.append(p);}break;
      case 'action':actionView(view,event);if(event.status==='running')view.progress.lastElementChild.textContent=`${actionLabels[event.name]||'Ejecutando herramienta'}…`;break;
      case 'metrics':updateMetrics(event.metrics||event);break;
      case 'warning':{const note=document.createElement('p');note.className='assistant-note warning';note.textContent=event.text||'El agente encontró un problema. Revisa el registro.';view.notes.append(note);announce(note.textContent);break;}
      case 'done':completeJob(event.result||{});break;
    }
    if(stick)scrollTranscript(true);
  }
  async function pollJob(){
    if(state.polling||!state.job)return;state.polling=true;const jobId=state.job.id;let failures=0;
    try{
      while(state.job?.id===jobId){
        try{
          const data=await api(`/api/jobs/${encodeURIComponent(jobId)}?after=${state.job.seq}`);failures=0;
          for(const event of data.events||[]){if(!state.job||state.job.id!==jobId)break;const seq=number(event.seq);if(seq&&seq<=state.job.seq)continue;state.job.seq=Math.max(state.job.seq,seq);consumeEvent(event);}
          if(data.done&&state.job?.id===jobId){completeJob(data.result||{status:'incomplete',text:'El servidor terminó la tarea sin devolver un resultado final. Revisa las acciones registradas.'});break;}
        }catch(e){
          if(e.status===404){
            const text='El servidor ya no encuentra esta tarea. Es posible que se haya reiniciado. Los cambios que alcanzó a guardar permanecen en tu carpeta; revisa Archivos antes de continuar.';
            completeJob({status:'incomplete',text});notice(text);
            try{const fresh=await api('/api/bootstrap');state.boot=fresh;}catch(_){}
            break;
          }
          if(e.status===401){
            notice(e.message);
            if(state.current)state.current.progress.lastElementChild.textContent='Vuelve a abrir Studio desde el lanzador para recuperar el estado de la tarea.';
            break;
          }
          failures++;if(failures===1)notice(`${e.message}\nEstoy intentando recuperar el estado de la tarea; no envíes otra todavía.`);if(state.current)state.current.progress.lastElementChild.textContent='Reconectando para recuperar la tarea…';
        }
        if(state.job?.id===jobId)await sleep(failures?2000:600);
      }
    }finally{state.polling=false;if(state.job&&state.job.id!==jobId)setTimeout(pollJob,0);}
  }
  function completeJob(result){
    if(!state.job)return;
    if(result.metrics)updateMetrics(result.metrics);
    if(result.actions)for(const action of result.actions)actionView(state.current,action);
    finishAssistant(state.current,result);state.job=null;state.stopping=false;setBusy(false);saveJob();announce(result.research?(result.research.complete===true?'Investigación completada. Revisa las fuentes.':'Investigación parcial. Revisa lo que pudo verificarse.'):result.status==='verified'?'Cambios verificados.':result.status==='cancelled'?'Tarea detenida.':'La tarea terminó. Revisa el resultado.');
    if(result.status==='error'&&result.error)notice(typeof result.error==='string'?result.error:JSON.stringify(result.error));
    refreshConversations();if($('filesDialog').open&&!state.file)listFiles(state.filesPath);scrollTranscript();
  }
  async function restoreJob(){let saved;try{if(!state.boot?.portable)saved=JSON.parse(localStorage.getItem('ollama-studio-v3-active-job')||'null');}catch(_){}if(!saved?.id&&state.boot?.active_job)saved={id:state.boot.active_job};if(!saved?.id)return;
    try{const data=await api(`/api/jobs/${encodeURIComponent(saved.id)}?after=0`);saved.conversationId=saved.conversationId||data.conversation_id;if(data.done||('active_job' in state.boot&&state.boot.active_job!==saved.id)){if(!state.boot?.portable)localStorage.removeItem('ollama-studio-v3-active-job');if(saved.conversationId)await loadConversation(saved.conversationId);return;}
      if(saved.projectId && state.project?.id!==saved.projectId){const p=state.boot.projects?.find(x=>x.id===saved.projectId);if(p){state.project=p;updateScope();}}state.conversationId=saved.conversationId;const conversation=saved.conversationId?await loadConversation(saved.conversationId,true):null;if(conversation?.project_id&&state.project?.id!==conversation.project_id){const p=state.boot.projects?.find(x=>x.id===conversation.project_id);if(p){state.project=p;updateScope();}}
      state.started=saved.started||Date.now();state.stopping=false;state.job={id:saved.id,seq:0,webEnabled:!!saved.webEnabled,mode:saved.mode};state.current=createAssistant(saved.model||state.model,true,saved.mode||state.mode);state.current.progress.lastElementChild.textContent='Recuperando la tarea en curso…';setBusy(true);saveJob();for(const event of data.events||[]){if(!state.job)break;state.job.seq=Math.max(state.job.seq,number(event.seq));consumeEvent(event);}if(state.job)pollJob();scrollTranscript(true);
    }catch(e){if(e.status===404){try{if(!state.boot?.portable)localStorage.removeItem('ollama-studio-v3-active-job');}catch(_){}notice('La tarea anterior ya no está activa. Revisa sus archivos e historial antes de volver a solicitar cambios.');}else notice('Hay una tarea anterior cuyo estado no se pudo recuperar. Reinicia el servidor si ya no está funcionando.');}
  }

  function bindEvents(){
    $('composer').addEventListener('submit',submit);
    $('prompt').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&!state.busy){e.preventDefault();submit();}});
    $('prompt').addEventListener('input',()=>{updatePromptHeight();state.requestId=null;});
    $('newConversation').onclick=newConversation;
    document.querySelectorAll('.mode-button').forEach(b=>b.onclick=()=>setMode(b.dataset.mode));
    $('modelSelect').onchange=async()=>{if(state.busy)return;state.model=$('modelSelect').value;await loadModelInfo();};
    ['projectButton','changeProject','scopeChange'].forEach(id=>$(id).onclick=openProjectPicker);
    ['settingsButton','topSettings'].forEach(id=>$(id).onclick=()=>{applySettings();updateDataControls();openDialog('settingsDialog');if(!state.integrations)refreshIntegrations();});
    $('filesButton').onclick=openFiles;
    $('hardwareButton').onclick=()=>{renderModelCards();openDialog('hardwareDialog');ComputeStudio.open();refreshRuntime();loadCatalog();if(!state.models.length){ComputeStudio.showTab('modelsPanel');$('catalogPanel').open=true;}};
    $('catalogSearch').oninput=renderCatalog;
    $('catalogPanel').addEventListener('toggle',()=>{if($('catalogPanel').open&&!state.catalog)loadCatalog();});
    $('cancelModelDownload').onclick=cancelModelDownload;
    $('resourcesButton').onclick=()=>{renderResourceModel();openDialog('resourcesDialog');ComputeStudio.openResources();refreshRuntime();};
    $('refreshResources').onclick=refreshRuntime;
    $('webToggle').onclick=toggleWeb;
    $('researchOptionsButton').onclick=()=>{renderResearchSettings();openDialog('researchDialog');};
    ['researchKind','researchCount','researchPeriod','researchTimezone','researchPdf','researchXlsx'].forEach(id=>$(id).addEventListener('change',readResearchSettings));
    $('researchCount').addEventListener('input',()=>{const value=Number($('researchCount').value);if(Number.isInteger(value)&&value>=1&&value<=10)readResearchSettings();});
    $('diagnoseWeb').onclick=diagnoseInternet;
    $('webProvider').onchange=()=>integrationError();
    $('saveIntegrations').onclick=saveIntegrations;$('refreshIntegrations').onclick=refreshIntegrations;
    $('integrationsSection').addEventListener('toggle',()=>{if($('integrationsSection').open&&!state.integrations)refreshIntegrations();});
    $('contextButton').onclick=()=>{renderMetricsDetails();openDialog('metricsDialog');};
    ['refreshConnection','retryConnection','refreshModels'].forEach(id=>$(id).onclick=()=>{if(!state.boot)return location.reload();return refreshModels();});
    $('closeNotice').onclick=()=>notice();
    $('menuButton').onclick=openSidebar;
    $('closeMenu').onclick=()=>closeSidebar();
    $('sidebarBackdrop').onclick=()=>closeSidebar();
    mobileMenu.addEventListener('change',()=>{
      const returnFocus=mobileMenu.matches&&$('sidebar').contains(document.activeElement);
      closeSidebar(false);
      if(returnFocus)$('menuButton').focus();
    });
    closeSidebar(false);
    $('historySearchForm').onsubmit=event=>{
      event.preventDefault();clearTimeout(state.historyTimer);refreshConversations();
    };
    $('historySearch').oninput=()=>{
      clearTimeout(state.historyTimer);
      state.historyRequest?.abort();
      state.historyTimer=setTimeout(refreshConversations,200);
    };
    $('historyMore').onclick=()=>refreshConversations(!state.historyError);
    $('themeButton').onclick=()=>{document.documentElement.dataset.theme=document.documentElement.dataset.theme==='light'?'dark':'light';savePreferences();};
    document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>closeDialog(b.dataset.close));
    document.querySelectorAll('dialog').forEach(dialog=>{
      dialog.addEventListener('click',e=>{
        if(e.target!==dialog)return;
        const area=dialog.getBoundingClientRect();
        if(e.clientX<area.left||e.clientX>area.right||e.clientY<area.top||e.clientY>area.bottom)closeDialog(dialog.id);
      });
      dialog.addEventListener('close',()=>{
        if(dialog.id==='resourcesDialog'||dialog.id==='hardwareDialog')scheduleRuntime();
        const invoker=dialogInvokers.get(dialog);
        if(invoker?.isConnected)invoker.focus();
      });
    });
    document.addEventListener('visibilitychange',()=>{
      if(runtimeVisible())refreshRuntime();else scheduleRuntime();
    });
    $('filesDialog').addEventListener('cancel',e=>{if(!canLeaveFile())e.preventDefault();});
    document.addEventListener('keydown',e=>{
      if(sidebarKeys(e))return;
      if(e.key.toLowerCase()==='n'&&!e.metaKey&&!e.ctrlKey&&!e.altKey&&!/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName)&&!document.querySelector('dialog[open]')){
        e.preventDefault();newConversation();
      }
    });
    document.querySelectorAll('.suggestion').forEach(b=>b.onclick=()=>{$('prompt').value=b.dataset.prompt;state.requestId=null;updatePromptHeight();$('prompt').focus();});
    $('folderPathForm').onsubmit=e=>{e.preventDefault();browseFolder($('folderPath').value.trim());};
    $('folderParent').onclick=()=>state.folder?.parent&&browseFolder(state.folder.parent);
    $('chooseFolder').onclick=()=>state.folder&&selectProject(state.folder.path);
    $('newFolderButton').onclick=()=>{$('newFolderForm').hidden=!$('newFolderForm').hidden;if(!$('newFolderForm').hidden)$('newFolderName').focus();};
    $('newFolderForm').onsubmit=newFolder;
    $('attachButton').onclick=()=>$('fileInput').click();
    $('fileInput').onchange=e=>{uploadFiles(e.target.files);e.target.value='';};
    let dragDepth=0;
    document.addEventListener('dragenter',e=>{if(!Array.from(e.dataTransfer?.types||[]).includes('Files'))return;e.preventDefault();dragDepth++;if(!state.busy&&state.mode!=='research')$('composer').classList.add('dragging');});
    document.addEventListener('dragover',e=>{if(Array.from(e.dataTransfer?.types||[]).includes('Files'))e.preventDefault();});
    document.addEventListener('dragleave',()=>{dragDepth=Math.max(0,dragDepth-1);if(!dragDepth)$('composer').classList.remove('dragging');});
    document.addEventListener('drop',e=>{if(!e.dataTransfer?.files?.length)return;e.preventDefault();dragDepth=0;$('composer').classList.remove('dragging');uploadFiles(e.dataTransfer.files);});
    ['interfaceFont','performanceProfile','temperature','thinking','contextSize','maxOutput','protocol','maxSteps','allowTests',...Object.keys(optionalGeneration)].forEach(id=>$(id).addEventListener('input',readSettings));
    $('resetSettings').onclick=()=>{state.options={...initialOptions};localPrefs.profile='custom';applySettings();savePreferences();toast('Preferencias restablecidas.');};
    $('retryPreferences').onclick=flushPreferences;
    $('openMaintenance').onclick=async()=>{
      const button=$('openMaintenance'), status=$('maintenanceStatus');
      button.disabled=true;
      status.textContent='Iniciando el asistente de mantenimiento…';
      try {
        await api('/api/open-maintenance',{});
        status.textContent='Se inició el lanzador del asistente. Revisa si el navegador abrió una nueva pestaña.';
      } catch (error) {
        status.textContent=error.message;
      } finally { button.disabled=false; }
    };
    $('revokeAccess').onclick=async()=>{
      if (!canLeaveFile()) return;
      const button=$('revokeAccess');
      button.disabled=true;
      try { await window.StudioSession.revoke(); }
      catch (_) { /* El módulo retira el acceso de esta pestaña al terminar. */ }
      location.reload();
    };
    window.addEventListener('online',flushPreferences);
    $('refreshFiles').onclick=()=>listFiles(state.filesPath);
    $('filesParent').onclick=()=>{const path=state.filesPath.replace(/\/$/,'');const parent=path.includes('/')?path.slice(0,path.lastIndexOf('/')):'.';listFiles(parent||'.');};
    $('fileBack').onclick=()=>listFiles(state.filesPath);
    $('fileContent').oninput=updateFileDirty;
    $('fileContent').addEventListener('keydown',event=>{
      if(!event.target.readOnly&&(event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='s'){
        event.preventDefault();saveFile();
      }
    });
    $('indentFile').onclick=()=>{
      const editor=$('fileContent');
      if(editor.readOnly)return;
      editor.setRangeText('  ',editor.selectionStart,editor.selectionEnd,'end');
      editor.focus();
      updateFileDirty();
    };
    $('downloadProject').onclick=()=>{
      if(state.project)downloadFromStudio(`/api/project/export?project=${encodeURIComponent(state.project.id)}`);
    };
    $('downloadFile').onclick=()=>{
      const path=state.file?.path;
      if(path&&state.project)downloadFromStudio(`/api/download?project=${encodeURIComponent(state.project.id)}&path=${encodeURIComponent(path)}`,path.split('/').pop());
    };
    $('projectMemory').onclick=openProjectMemory;$('saveProjectNotes').onclick=saveProjectMemory;
    $('sqliteOpen').onclick=()=>openDialog('sqliteDialog');
    $('projectTrash').onclick=listProjectTrash;
    $('sqliteRun').onclick=()=>queryProjectDatabase();
    $('sqliteCSV').onclick=()=>queryProjectDatabase('csv');
    $('sqliteExcel').onclick=()=>queryProjectDatabase('xlsx');
    $('previewPage').onclick=previewProjectPage;
    $('webPreviewDialog').addEventListener('close',()=>$('webPreviewFrame').removeAttribute('src'));
    $('moveProjectFile').onclick=()=>manageProjectFile('move');
    $('trashProjectFile').onclick=()=>manageProjectFile('trash');
    $('saveFile').onclick=saveFile;$('useFileButton').onclick=useCurrentFile;$('exportResponse').onclick=exportResponse;$('modelSearch').oninput=renderModelCards;$('modelFilter').onchange=renderModelCards;$('modelSort').onchange=renderModelCards;
    $('detectChangesButton').onclick=detectProjectChanges;$('checkpointButton').onclick=markProjectCheckpoint;
    $('importProjectButton').onclick=()=>$('projectZipInput').click();$('projectZipInput').onchange=e=>{const file=e.target.files?.[0];e.target.value='';importProjectZip(file);};
    $('exportConversationButton').onclick=exportConversation;$('importConversationButton').onclick=()=>$('conversationJsonInput').click();$('conversationJsonInput').onchange=e=>{const file=e.target.files?.[0];e.target.value='';importConversation(file);};
    window.addEventListener('beforeunload',e=>{if(fileIsDirty()){e.preventDefault();e.returnValue='';}});
  }
  async function boot(){
    if(location.protocol==='file:'){$('app').hidden=true;$('directFile').hidden=false;return;}
    bindEvents();
    ComputeStudio.init({api, download:downloadFromStudio, refresh:()=>{refreshRuntime();refreshModels();},
      models:()=>state.models, monitor:monitorPrefs, setMonitor:(interval,history)=>{localPrefs.monitor_interval=interval;localPrefs.monitor_history=history;savePreferences();scheduleRuntime();if(interval)refreshRuntime();}});
    try{
      const data=await api('/api/bootstrap');state.boot=data;loadPreferences();$('portableSettings').hidden=!data.portable;$('portableRootPath').textContent=data.portable_info?.root||'';state.project=data.project||null;applyHistory(data.history||data);state.options={...initialOptions};
      for(const key of [...Object.keys(initialOptions),...Object.values(optionalGeneration)]){if(data.defaults?.[key]!==undefined)state.options[key]=data.defaults[key];if(localPrefs.options?.[key]!==undefined)state.options[key]=localPrefs.options[key];}
      state.model=localPrefs.model||data.defaults?.model||'';$('versionLabel').textContent=`Versión ${data.release||data.version||'3'}`;updateScope();applySettings();renderHistory();setMode('agent');
      const projectOnLaunch=state.project?.id;
      await refreshModels();refreshIntegrations();await restoreJob();
      if(state.project?.id!==projectOnLaunch)refreshConversations();
      if(data.portable&&!state.models.length){openDialog('hardwareDialog');ComputeStudio.showTab('modelsPanel');ComputeStudio.open();$('catalogPanel').open=true;loadCatalog();refreshRuntime();}
    }catch(e){
      updateConnection(false,e.message);
      notice(e.status===401?'Abre Ollama Studio desde su lanzador para recuperar el acceso de esta pestaña.':
        'No se pudo iniciar la interfaz. Abre Ollama Studio desde su lanzador y vuelve a intentarlo.');
      $('modelSelect').replaceChildren(new Option(e.status===401?'Acceso local requerido':'Servidor no disponible',''));
    }
  }
  boot();
})();
