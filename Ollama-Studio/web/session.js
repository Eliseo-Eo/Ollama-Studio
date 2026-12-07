'use strict';
window.StudioSession = (() => {
  const storageKey = 'ollama-studio-local-access';
  const headerName = 'X-Studio-Session';
  const invalid = 'Vuelve a abrir Ollama Studio o el instalador desde su lanzador para recuperar el acceso.';
  const match = /^#studio-access=([A-Za-z0-9_-]{43})$/.exec(location.hash);
  if (match) history.replaceState(null, '', location.pathname + location.search);
  let token = null;
  try { token = sessionStorage.getItem(storageKey); } catch (_) { /* A private tab may disable storage. */ }

  function save(value) {
    token = value;
    try {
      if (value) sessionStorage.setItem(storageKey, value);
      else sessionStorage.removeItem(storageKey);
    } catch (_) { /* Retain only in-memory access if storage is unavailable. */ }
  }

  const ready = (async () => {
    if (!match) return;
    try {
      const response = await window.fetch('/api/session', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({code: match[1]}), cache: 'no-store', credentials: 'omit',
        mode: 'same-origin', redirect: 'error', referrerPolicy: 'same-origin', referrer: location.origin + '/',
      });
      if (response.ok) {
        const data = await response.json();
        if (typeof data.session === 'string' && /^[A-Za-z0-9_-]{43}$/.test(data.session)) save(data.session);
      }
    } catch (_) { /* The application will display an actionable access/connectivity error. */ }
  })();

  async function authenticated(path, options = {}) {
    await ready;
    const target = new URL(path, location.origin);
    if (target.origin !== location.origin || !target.pathname.startsWith('/api/')) {
      throw new TypeError('La sesión sólo admite solicitudes a la API local de esta pestaña.');
    }
    const headers = new Headers(options.headers);
    if (token) headers.set(headerName, token);
    const reply = await window.fetch(target, {
      ...options, headers, cache:'no-store', credentials:'omit', mode:'same-origin',
      redirect:'error', referrerPolicy:'same-origin', referrer: location.origin + '/',
    });
    if (reply.status === 401) save(null);
    return reply;
  }

  async function download(path, suggestedName) {
    const response = await authenticated(path);
    if (!response.ok) {
      if (response.status === 401) throw new Error(invalid);
      let error;
      try { error = (await response.json()).error; } catch (_) { /* Fall back to HTTP status. */ }
      throw new Error(typeof error === 'string' ? error : `No se pudo descargar el archivo (${response.status}).`);
    }
    const disposition = response.headers.get('Content-Disposition') || '';
    const extended = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
    const plain = /filename="([^"]+)"/i.exec(disposition);
    let name = suggestedName || plain?.[1] || 'descarga';
    if (extended) {
      try { name = decodeURIComponent(extended[1]); } catch (_) { /* Use the safe fallback. */ }
    }
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = name;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function revoke() {
    try { await authenticated('/api/session/revoke', {method:'POST'}); }
    finally { save(null); }
  }

  return Object.freeze({fetch: authenticated, download, revoke});
})();
