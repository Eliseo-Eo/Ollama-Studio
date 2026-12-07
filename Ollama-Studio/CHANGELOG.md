# Cambios

## 3.9.0 RC1 · Cómputo, modelos y rendimiento

- Selector NVIDIA por UUID y CPU, perfiles persistentes y reinicio del motor privado con recuperación.
- Telemetría de PCIe, GPU por proceso, CPU, memoria, SWAP y discos.
- Inventario de modelos con información del motor, catálogo consultable y recomendaciones según el perfil.
- Tiempos y tokens por llamada y benchmarks fríos o calientes exportables.

## 3.8.2 RC3 · Compatibilidad del entorno durante el mantenimiento

- La revisión del ZIP, la actualización y la reversión contrastan los candados de Conda y PyPI, las referencias del motor y el entorno privado registrado.
- Un cambio incompatible indica cómo migrar a una instalación separada mediante respaldo. La vista previa gráfica se vincula al destino examinado.

## 3.8.2 · Base, seguridad y mantenimiento portable (candidata)

- Identidad por instalación ligada al directorio. Confirmación de eliminación de uso único, protección de la distribución y cierre del asistente tras el recibo.
- Sesiones autorizadas para la API de Studio y el asistente, incluida la descarga de archivos.
- Instalador con cancelación, progreso en bytes cuando está disponible y comprobación real de funcionamiento.
- Almacenamiento por categorías, preparación de generaciones compatibles, reversión y migración explícita desde 3.8.1 a una ubicación nueva.
- Historial paginado, mejoras de teclado, contraste y tamaños de pantalla, menos sondeo y preservación de métricas medidas por Ollama.

## 3.8.1 · Clima y entregables web

- Pronósticos por ciudad con Open-Meteo, independientes del buscador general.
- Verificación de la página esperada en solicitudes de creación web y generación de las diez tablas de multiplicar como archivo HTML ejecutable.

## 3.8.0 · Proyectos e instalación

- Destino elegible, inventario, selección de modelos y desinstalación desde el instalador gráfico.
- Agente con investigación previa y reanudación segura antes de escrituras.
- SQLite de solo lectura con exportación, memoria por proyecto, papelera y vista previa web.

## 3.7.2 · Instalación base

- Instalador en el navegador con selección de componentes y progreso de paquetes, descarga y verificación.
- Las instalaciones nuevas preparan un entorno base. El comando `bash INSTALAR.sh --extra-tools` añade OCR, Git, PHP y COBOL en x86_64.
- Las instalaciones completas existentes se siguen reutilizando con sus modelos, archivos y herramientas.

## 3.7.1 · Chat, recursos y modelos

- Los saludos independientes pasan a Chat con Web desactivada.
- Recursos muestra GPU y VRAM en la barra principal.
- El panel distingue modelos instalados, añade búsqueda al catálogo y ofrece cuatro opciones ligeras adicionales.

## 3.7.0 · Modelos y exportación

- Ollama Studio se presenta con el mismo nombre en la interfaz, los iniciadores y el paquete.
- Las tarjetas de modelos instalados muestran el uso sugerido del catálogo y el resultado de la prueba de archivos.
- Exportación CSV desde la interfaz y el agente, con celdas delimitadas y protección de fórmulas al abrir en hojas de cálculo.
- El empaquetador excluye respaldos y extensiones habituales de pesos de modelos.

## 3.6.0 · Instalación privada y estabilización

- Carpeta de distribución Ollama-Studio y desinstalador con vista previa, conservación opcional de proyectos y alternativa sin Python.
- Cierre de procesos descendientes de esta copia, identificación más estricta y exclusión entre inicio y eliminación.
- Reparación del motor privado sin borrar modelos ni datos; firma de dependencias para reutilizar o actualizar el entorno.
- Dependencias privadas ampliadas: ReportLab, Bubblewrap, libseccomp, utilidades de límites y GnuCOBOL/GCC en x86_64.
- Preferencias persistidas y validadas en el servidor, con estado de guardado y reintento visible.
- Presupuesto de contexto acotado: se conserva el registro completo fuera de los mensajes del modelo.
- Comprobación de entregables explícitos y sintaxis automática de archivos modificados compatibles.
- Lectura DOCX de encabezados, pies y partes relacionadas, con cobertura y advertencias persistentes.
- COBOL y más extensiones de código admitidas como adjuntos.
- Límites ZIP compartidos y verificación de importabilidad de las exportaciones.
- PDF Unicode con fuentes y licencias incluidas; avisos para glifos no disponibles.
- Investigación con síntesis de fuentes y referencias, control de pensamiento y alternativa extractiva.
- Preguntas generales sobre noticias disponibles sin conexión.
- Lecturas de recursos actualizadas mientras la página está visible; tablas y enlaces seguros en el chat.
- Guías para continuar en Codex, script de validación y empaquetador con manifiesto de hashes.

La verificación de archivos y sintaxis no certifica el comportamiento completo de una aplicación. Consulta VERIFICACION.md para los resultados de esta entrega.

---

# Cambios

## 3.5.0 Portable — 2026-11-30

- Nueva edición autocontenida: Python, herramientas, Ollama, modelos y estado dentro de la carpeta.
- Gestor inicial incluido para x86_64 y ARM64, descargas oficiales verificadas por SHA256.
- Motor privado en loopback, puertos independientes, supervisor y cierre solo de procesos propios.
- Diez opciones locales en terminal y en la interfaz, descarga con progreso por capa y cancelación.
- Primer proyecto interno, datos separados y navegador sin almacenamiento persistente propio de preferencias.
- Recuperación de dependencias después de mover la carpeta, conservando modelos y proyectos.
- Poppler, OCR español/inglés, Node.js, Git y PHP 8.5 privados; ninguna instalación global.
- Conserva las herramientas de archivos, documentos, investigación y métricas de 3.4.
- Detiene ciclos de escrituras verificadas sin cambios con un único cierre sin herramientas; conserva las obligaciones pendientes y el estado incompleto cuando corresponda.

## 3.4.0 — 2026-11-30

- Corregido un fallo real del lector HTTP: el bucle podía tocar un socket cerrado después de recibir el cuerpo y producir `Bad file descriptor`. Un intento posterior por IPv6 podía ocultar ese error.
- Transporte con prioridad IPv4, alternativa IPv6 validada, mensajes por fase y dirección, límites de tiempo y soporte acotado de gzip/deflate. Se conserva la verificación TLS y de destinos públicos.
- Extracción preferente del artículo principal y metadatos de publicación; la fecha de consulta o modificación no se usa como publicación.
- Modo **Investigar**: búsqueda y lectura controladas por el servidor, de 1 a 10 fuentes, períodos y zona horaria, deduplicación y registro independiente del contexto del modelo.
- Resúmenes extractivos comprobables: el modelo local selecciona fragmentos de cada fuente. Si no puede completar la selección, el servidor conserva extractos con un aviso explícito.
- Informes PDF/Excel con contenidos, URLs y fechas; la cobertura parcial no se presenta como completa. Los documentos se guardan en el proyecto con el mismo registro de escrituras verificadas.
- Peticiones explícitas de noticias en Chat/Agente con Web activada pueden usar ese recorrido automáticamente; Chat conserva sus permisos de solo lectura.
- Botón **Comprobar Internet** para probar el lector y el proveedor desde la PC. Distingue una dependencia instalada de una solicitud real que haya respondido.
- Cuando se pide leer una página, el agente solicita su texto antes de aceptar una respuesta basada únicamente en enlaces. Una falla de acceso no se presenta como ausencia de información.
- Conversación y compositor conservan su disposición. Los ajustes de investigación y el detalle de herramientas quedan plegados para mantener clara la interfaz.
- Instalación de la base de zonas horarias cuando falte y corrección de encabezados huérfanos al exportar PDF.

## 3.3.0 — 2026-11-30

- Instalación inicial y reparación de dependencias desde el iniciador, con detección de capacidades, informe y reutilización de componentes.
- Instalación opcional de Ollama para el usuario desde archivos oficiales; selección inicial de modelo y arranque local.
- Detección adicional de GPU Linux y carga media de CPU, sin inventar métricas ausentes.
- Tiempo total de tarea y tiempo hasta la primera salida visible en el panel de contexto y actividad.
- Recorrido de comprobación, compilación y ejecución aislada de ejemplos COBOL.
- Preparación del repositorio: versión central, exclusiones de datos, guía de GitHub y workflow de pruebas.

## 3.2.0 — 2026-11-30

- Búsqueda y lectura web por tarea, fuentes registradas y errores explícitos.
- OCR local para imágenes y PDF escaneados.
- Monitor CPU/RAM/GPU/VRAM y orientación de memoria.
- Importación ZIP, conversación JSON y detección de cambios.

## 3.1.0 — 2026-11-30

- Conversación arriba y compositor abajo.
- Mejoras de lectura de archivos seleccionados, evidencias, contexto, exportaciones y prueba de modelos.
