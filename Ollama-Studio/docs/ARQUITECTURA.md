# Arquitectura de Ollama Studio

## Contratos de 3.8.2

La distribución canónica verifica el manifiesto antes de publicar una raíz con identidad. Los planes de retirada comprueban la identidad y la propiedad en la ejecución. El selector de generación reside en el árbol privado y cambia atómicamente después de la verificación de salud. El entorno y los datos conservan su prefijo. La migración de 3.8.1 es explícita hacia una instalación nueva.

El usuario abre el navegador desde un lanzador local. El canal de entrega del código usa credenciales del par local. El navegador guarda la sesión por origen y pestaña. Las lecturas privadas y escrituras requieren la credencial y las vistas previas tienen permisos de corta vida. La API mínima pública sólo informa salud y versión. El motor privado y los procesos del mismo UID definen límites del aislamiento de seguridad.

## Inicio y propiedad de datos

`INICIAR.sh` prepara el entorno mediante `portable_bootstrap.sh` y lanza `portable_runtime.py`. El supervisor crea la instancia privada de Ollama y el servidor de interfaz, identifica sus procesos y conserva registros bajo `.portable/run`. `DETENER.sh` y `DESINSTALAR.sh` actúan sobre esa copia. `portable_fallback.sh` permite cierre/desinstalación sin un Python privado funcional.

`portable_migration.py` reubica referencias internas conservando los proyectos externos. `portable_catalog.py` define las diez opciones de descarga y sus estimaciones; `portable_features.py` administra descargas solicitadas explícitamente.

## Servidor y frontend

`ollama_studio.py` sirve HTML/CSS/JS locales, valida solicitudes, guarda preferencias e historial y coordina trabajos cancelables. Se limita a loopback con validación Host/Origin y token para mutaciones. `studio_preferences.py` valida las preferencias persistidas.

El frontend de `web/` conserva conversación arriba y compositor abajo. Separa actividad, evidencias y resultados. Consulta recursos cada tres segundos durante tareas/paneles, cada diez en reposo visible y pausa al ocultarse.

## Agente

`agent_engine.py` admite herramientas nativas y protocolo JSON. Las órdenes se validan antes de ejecutarse. El registro completo de recibos queda fuera del contexto; la proyección enviada al modelo es acotada. Antes del cierre se comprueban entregables explícitos y sintaxis de archivos compatibles modificados.

`evidence.completion` describe requisitos mecánicos. `objective_verified` permanece falso: no se certifica automáticamente la calidad semántica completa del trabajo.

`workspace_tools.py` limita rutas y usa descriptores de directorio, hashes, escritura atómica y respaldos. `process_limits.py` aplica límites heredados y supervisión agregada de recursos para pruebas generales. `cobol_runner.py` tiene su compilación/ejecución aislada con controles específicos.

## Documentos

`attachments.py` extrae contenido y cobertura. `document_exports.py` crea formatos reales; `unicode_pdf.py` utiliza las fuentes incluidas cuando el contenido necesita Unicode. `archive_limits.py` comparte restricciones de exportación e importación.

La lectura de documentos y su presencia en el contexto son dos aspectos distintos; ambos deben conservar sus avisos y recibos.

## Investigación

`applied_research.py` acota la recuperación de fuentes públicas y separa la lectura de la fase de edición. El diario de trabajo puede guardar el resultado de la lectura y recuperar una tarea sin repetir escrituras.

`web_tools.py` y `web_search_worker.py` implementan búsqueda/HTTP con TLS, destinos, tiempos y tamaños limitados. `research_routing.py` distingue peticiones web. `research_engine.py` reúne fuentes, selecciona extractos a temperatura cero y puede hacer una síntesis conjunta con referencias.

El servidor verifica que las fuentes y citas de apoyo existan en los extractos; no certifica por sí solo la interpretación completa del modelo. Si falla la síntesis, conserva los extractos y declara la limitación.

## Equipo

`hardware_monitor.py` obtiene medidas del sistema. `model_advisor.py` y el catálogo orientan por memoria reportada y contexto. La RAM no equivale a VRAM y no se suma automáticamente la memoria de varias GPU. El tamaño de descarga tampoco es el consumo completo al ejecutar un modelo.
