"""One bounded web operation, invoked by web_tools with JSON on stdin.

Only this child imports the optional DDGS dependency. No environment proxy,
automatic backend selection, browser profile or conversation is supplied.
"""
from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path
import sys
from urllib.parse import urlencode

# The parent invokes -I. Add only this installed application's trusted folder.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_tools import DDGS_VERSION, SafeHTTP, WebError, extract_page, searxng_endpoint


def _plain_ddgs_transport():
    """Disable DDGS' randomized browser fingerprint inside this child only."""
    import ddgs.http_client as http_module
    original = http_module.primp
    if getattr(original, "_studio_direct_transport", False):
        return

    def plain_client(*args, **kwargs):
        if args or kwargs.get("proxy") is not None or kwargs.get("verify", True) is not True:
            raise WebError("La búsqueda requiere conexión directa y verificación TLS.")
        kwargs.update(proxy=None, timeout=min(kwargs.get("timeout") or 12, 12), verify=True,
                      impersonate=None, impersonate_os=None)
        client = original.Client(**kwargs)
        client.headers_update({"User-Agent": "OllamaStudio/3.2 (web-search)"})
        return client

    class DirectTransport:
        _studio_direct_transport = True
        Client = staticmethod(plain_client)

        def __getattr__(self, name):
            return getattr(original, name)

    # Keep HttpClient.__init__, request/get/post and all instance attributes
    # untouched. Only this module's Client factory changes; TimeoutError and
    # any other primp attributes are delegated to the original dependency.
    http_module.primp = DirectTransport()


def ddgs_search(query, kind, max_results, time_range=None):
    try:
        installed = importlib.metadata.version("ddgs")
    except importlib.metadata.PackageNotFoundError as exc:
        raise WebError(f"Falta la integración opcional DDGS. Instala ddgs=={DDGS_VERSION} con el instalador Web o configura SearXNG.") from exc
    if installed != DDGS_VERSION:
        raise WebError(f"Esta integración requiere ddgs=={DDGS_VERSION}; está instalada {installed}. Usa el instalador Web de esta versión.")
    from ddgs.ddgs import DDGS
    from ddgs.engines import ENGINES
    # DDGS otherwise silently falls back to auto if a backend is absent.
    if not isinstance(ENGINES.get(kind), dict) or "duckduckgo" not in ENGINES[kind]:
        raise WebError("La versión instalada no ofrece DuckDuckGo para esta búsqueda; no se probaron otros proveedores.")
    _plain_ddgs_transport()
    DDGS.threads = 1
    client = DDGS(timeout=12, proxy=None, verify=True)
    operation = client.news if kind == "news" else client.text
    try:
        arguments = {"region": "mx-es", "safesearch": "moderate", "max_results": max_results, "backend": "duckduckgo"}
        if time_range is not None:
            if time_range not in {'day', 'week', 'month'}:
                raise WebError("El rango de búsqueda no es compatible.")
            arguments['timelimit'] = {'day': 'd', 'week': 'w', 'month': 'm'}[time_range]
        result = operation(query, **arguments)
    except Exception as exc:
        raise WebError("DuckDuckGo no pudo completar la búsqueda (puede haber un bloqueo, límite o error de conexión). No se reintentó con otro proveedor. Detalle: " + str(exc)[:400]) from exc
    return result


def perform(payload):
    if not isinstance(payload, dict):
        raise WebError("Solicitud de integración inválida.")
    if payload.get("operation") == "read":
        if set(payload) != {"operation", "url"}:
            raise WebError("La lectura no admite parámetros adicionales.")
        return {"ok": True, "page": extract_page(SafeHTTP().fetch(payload["url"]))}
    required = {"operation", "provider", "searxng_url", "query", "kind", "max_results"}
    if payload.get("operation") != "search" or not required.issubset(payload) or set(payload) - required - {'time_range'}:
        raise WebError("Operación de integración desconocida.")
    query, kind, maximum = payload["query"], payload["kind"], payload["max_results"]
    if not isinstance(query, str) or not 1 <= len(query) <= 500 or kind not in {"text", "news"} or type(maximum) is not int or not 1 <= maximum <= 6:
        raise WebError("Parámetros de búsqueda inválidos.")
    time_range = payload.get('time_range')
    if time_range not in {None, 'day', 'week', 'month'} or (time_range == 'week' and payload['provider'] != 'ddgs'):
        raise WebError("El rango de búsqueda no es compatible.")
    if payload["provider"] == "ddgs":
        results = ddgs_search(query, kind, maximum, time_range=time_range)
    elif payload["provider"] == "searxng":
        endpoint = searxng_endpoint(payload["searxng_url"])
        parameters = {"q": query, "format": "json", "categories": "news" if kind == "news" else "general", "language": "es-MX"}
        if time_range is not None:
            parameters['time_range'] = time_range
        url = endpoint + "?" + urlencode(parameters)
        response = SafeHTTP().fetch(url, endpoint=endpoint)
        try:
            value = json.loads(response["body"].decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise WebError("SearXNG no devolvió JSON. Habilita el formato json en su configuración y revisa la URL /search.") from exc
        if not isinstance(value, dict) or not isinstance(value.get("results"), list):
            raise WebError("SearXNG devolvió un formato de resultados desconocido.")
        results = value["results"]
    else:
        raise WebError("Proveedor no permitido.")
    if not isinstance(results, list):
        raise WebError("El proveedor no devolvió una lista de resultados.")
    limited = []
    for item in results[:30]:
        if isinstance(item, dict):
            limited.append({key: str(item[key])[:4096 if key in {"url", "href"} else 1000] for key in
                            ("url", "href", "title", "body", "content", "snippet", "publishedDate", "published_at", "date")
                            if item.get(key) is not None})
        if len(limited) >= maximum:
            break
    return {"ok": True, "results": limited}


def main():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (18, 18))
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    except (ImportError, OSError, ValueError):
        pass
    try:
        raw = sys.stdin.buffer.read(12001)
        if len(raw) > 12000:
            raise WebError("Solicitud web demasiado grande.")
        result = perform(json.loads(raw))
    except Exception as exc:
        result = {"ok": False, "error": str(exc)[:1800] or "No se pudo completar la operación web.",
                  **(exc.details() if isinstance(exc, WebError) else {})}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
