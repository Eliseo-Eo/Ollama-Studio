# Ollama Studio 3.9.0 RC1

## Empezar con 3.9.0 RC1

En Linux con glibc, extrae el ZIP y abre `ABRIR_INSTALADOR.sh` con tu usuario. El asistente elige una carpeta padre y prepara una subcarpeta exclusiva llamada `Ollama-Studio`. Si el escritorio no abre un script con doble clic, ejecuta `bash ABRIR_INSTALADOR.sh`. El arranque ordinario de una copia preparada es `bash INICIAR.sh`. En terminal se puede crear una copia dedicada con `bash INSTALAR.sh --destino /ruta/padre`.

El asistente verifica el entorno, el backend y la interfaz antes de anunciar éxito. El motor privado y los modelos son independientes del Ollama del sistema. Tras preparar los componentes, usa `bash INICIAR.sh --offline --no-model` para funcionamiento sin red. El lanzador abre una sesión local. Si caduca o si abriste directamente la dirección del puerto, vuelve a usar el lanzador del mismo usuario.

La opción Mantenimiento en la instalación dedicada permite verificar, reparar, medir, limpiar, actualizar desde ZIP compatible y revisar una desinstalación. Conserva el ZIP por separado. Una copia de código sin registro de instalación puede ejecutarse para desarrollo, pero el desinstalador la protege. [Instalación](INSTALACION.md) · [Desinstalación](DESINSTALACION.md) · [Verificación](VERIFICACION.md).

**Tu espacio de trabajo para conversar, analizar documentos, investigar y trabajar con archivos.**

Esta edición utiliza una carpeta principal llamada **Ollama-Studio**. Su Python, dependencias, Ollama privado, modelos, conversaciones, preferencias y cachés se guardan dentro. El proyecto inicial también se crea ahí. No necesita Python, Ollama ni Conda previamente instalados y no instala un servicio del sistema.

## Cómputo y rendimiento

Abre «Modelos y equipo» para elegir Automático, Solo CPU, una o varias NVIDIA o todas las compatibles. «Aplicar configuración» espera a las tareas de Studio y reinicia únicamente el motor privado. Recursos muestra el estado del equipo y los procesos atribuibles. Benchmarks compara perfiles con el mismo digest y exporta sus resultados. [Hardware](docs/HARDWARE_390.md) · [Modelos](docs/MODELOS_390.md) · [Benchmarks](docs/BENCHMARKS_390.md)

La candidata para Linux x86_64 conserva el mismo motor y candados que 3.8.2 RC3. El dictamen físico de varias GPU requiere un equipo con esa configuración. [Instalación y regreso a la generación previa](INSTALACION.md)

## Empezar

Para elegir la ubicación, consultar el equipo, seleccionar componentes y seguir el avance en el navegador, ejecuta `bash ABRIR_INSTALADOR.sh`. El lanzador usa Python 3.10 o posterior si está disponible y prepara un intérprete temporal cuando hace falta.

Descomprime el ZIP. Abre una terminal dentro de **Ollama-Studio** y ejecuta:

```bash
bash INICIAR.sh
```

La primera vez necesita Internet para preparar las dependencias y el motor. Usa las utilidades base habituales de Linux (Bash, tar, SHA256 y flock). Muestra lo que instala y ofrece un catálogo de modelos. Elige uno para comenzar; puedes descargar más desde **Modelos y equipo**. Los siguientes inicios reutilizan la instalación.

La dirección de la interfaz se imprime en la terminal. Comienza buscando un puerto libre desde **8765**. El Ollama de esta copia utiliza un puerto privado desde **11435**, separado de un Ollama que ya tengas instalado.

Para iniciar una instalación preparada sin descargar nada:

```bash
bash INICIAR.sh --offline
```

Cierra con **Ctrl+C** en la terminal de inicio o:

```bash
bash DETENER.sh
```

## Qué puedes pedirle

- «Crea una carpeta mi-web y dentro index.html, styles.css y app.js para una página de mi negocio».
- «Lee el archivo que adjunto y resume sus puntos importantes».
- «Revisa estos archivos, corrige los errores y comprueba la sintaxis».
- «Investiga este tema con cinco fuentes y guarda el resultado en PDF y Excel».
- «Explica qué cambió en este proyecto y qué falta comprobar».

El modo **Agente** puede modificar el proyecto elegido. **Analizar** trabaja en lectura. **Chat** conversa y usa la información adjunta. **Investigar** consulta fuentes de Internet y puede exportar el informe. La conversación aparece arriba y el cuadro para escribir abajo.

## Funciones

En Archivos puedes consultar SQLite de solo lectura, exportar una consulta, guardar instrucciones del proyecto, abrir una vista previa HTML y recuperar archivos de la papelera. El agente puede leer SQLite y aplicar fuentes públicas antes de crear un entregable. El intento automático tras un cierre se limita a trabajos sin escrituras que deban repetirse.

| Área | Incluido |
| --- | --- |
| Archivos | Carpetas, lectura, escritura, reemplazos, hashes, diferencias y respaldos de archivos reemplazados. |
| Código | Generación y edición; comprobación automática de sintaxis de los archivos modificados compatibles. Las pruebas de ejecución requieren habilitar la opción y que el sistema admita el aislamiento. |
| Documentos | Texto/código, DOCX, XLSX, PPTX, ODT y PDF; OCR con Tesseract. Word incluye encabezados, pies, tablas y partes relacionadas, con avisos de cobertura. |
| Imágenes | Visión cuando el modelo la admite, u OCR de texto. |
| Exportación | TXT, Markdown, CSV, DOCX, PDF y XLSX auténticos; PDF con fuentes Unicode incluidas. |
| Internet | Búsqueda, lectura de páginas públicas, fechas, fuentes, extractos y síntesis con referencias cuando hay fuentes y presupuesto suficientes. |
| Proyectos | ZIP exportable/importable, referencia de archivos y detección de cambios. |
| Recursos | CPU, RAM, GPU y VRAM cuando el equipo permite medirlos. No se inventan valores si falta una lectura. |
| Modelos | Catálogo de catorce opciones, tamaño aproximado antes de descargar, tamaño real instalado y orientación para la GPU detectada. |
| Contexto | Tokens, porcentaje de contexto, reducción de historial y velocidad reportada por Ollama, con indicación de estimaciones. |
| Preferencias | Tema, texto, favoritos, generación e investigación guardados con los datos privados. |

La elección del modelo influye en la calidad. La aplicación comprueba archivos y resultados de herramientas; eso no demuestra por sí solo que un programa tenga el comportamiento correcto para todos los casos.

## Una carpeta para la instalación

| Ubicación | Contenido |
| --- | --- |
| `.portable/env` | Python y paquetes privados. |
| `.portable/ollama` | Motor Ollama de esta copia. |
| `.portable/models` | Modelos descargados. |
| `.portable/data` | Historial, adjuntos, preferencias, exportaciones y respaldos. |
| `.portable/home`, `cache`, `config`, `tmp` | Directorios privados usados por los procesos administrados. |
| `.portable/logs` | Informes y registros de instalación/ejecución. |
| `.portable/install-manifest.json` | Inventario de componentes administrados. |
| `projects/Inicio` | Proyecto de trabajo inicial. |

Puedes elegir un proyecto externo desde la interfaz. Sus archivos conservan su ubicación y los cambios que solicites se hacen allí. El desinstalador no elimina esos proyectos externos.

## Desinstalar

```bash
bash DESINSTALAR.sh
```

El desinstalador muestra el alcance, cierra los procesos de esta copia y pide escribir el nombre de la carpeta. Permite:

1. **Conservar proyectos y código:** quitar las dependencias, modelos, conversaciones y otros datos privados.
2. **Borrar toda la carpeta:** quitar también el programa y los proyectos internos.

También puedes revisar el alcance sin eliminar nada:

```bash
bash DESINSTALAR.sh --preview
```

Para borrar manualmente, detén antes esta copia con `bash DETENER.sh` y después elimina la carpeta **Ollama-Studio**.

El controlador gráfico, el navegador, un Ollama global previo y los archivos que hayas guardado fuera de esta carpeta pertenecen al equipo. Esta edición no los instala ni los elimina. Consulta [DESINSTALACION.md](DESINSTALACION.md).

## Requisitos

- Linux con glibc, arquitectura x86_64 o ARM64. Ubuntu es el objetivo principal.
- Una carpeta propia con permiso de escritura y espacio para dependencias, motor y modelos.
- Internet para la preparación inicial, descargas y funciones web. Conversar y trabajar con modelos/archivos descargados funciona sin Internet.
- Para GPU NVIDIA: controlador compatible ya instalado en el sistema. El programa consulta GPU/VRAM e intenta usar la aceleración mediante Ollama.
- La ejecución protegida depende de que el kernel permita los namespaces usados por Bubblewrap. Si no están disponibles, el programa informa la limitación; la edición y la mayoría de comprobaciones de sintaxis siguen disponibles.
- OCR, Git, PHP y GnuCOBOL con su compilador (x86_64) son opcionales en una instalación nueva. Se eligen por separado desde el instalador gráfico o con `bash INSTALAR.sh --ocr` y `bash INSTALAR.sh --developer-tools`. El análisis de imágenes depende del modelo de visión.

No es una máquina virtual ni un contenedor Docker. El entorno privado separa la instalación y los datos; los procesos comparten el kernel del equipo.

## Comandos útiles

| Comando | Para qué sirve |
| --- | --- |
| `bash INICIAR.sh` | Preparar lo faltante y abrir Studio. |
| `bash INICIAR.sh --offline` | Reutilizar lo instalado sin descargas. |
| `bash INICIAR.sh --no-open --no-model` | Iniciar sin navegador ni selector de terminal. |
| `bash INSTALAR.sh` | Preparar dependencias y motor sin descargar modelos ni abrir servidores. |
| `bash MODELOS.sh` | Abrir el selector de modelos. |
| `bash INICIAR.sh --model 2` | Seleccionar la segunda opción del catálogo. |
| `bash DIAGNOSTICO.sh` | Revisar la instalación sin iniciar el servicio. |
| `bash VALIDAR.sh` | Ejecutar las regresiones locales y comprobar sintaxis. |
| `bash INSTALAR.sh --extra-tools` | Agregar OCR, Git, PHP y, en x86_64, GnuCOBOL/GCC. |
| `bash INSTALAR.sh --repair` | Reparar dependencias y motor, conservando modelos y datos. |
| `bash DETENER.sh` | Cerrar los procesos de esta copia. |
| `bash DESINSTALAR.sh` | Desinstalación guiada. |

Detén Studio antes de ejecutar `bash VALIDAR.sh`; el validador necesita usar la copia sin tareas activas.

No uses `sudo` para iniciar o instalar Studio. La instalación privada no modifica los paquetes del sistema.

## Actualización y migración

Detén Studio y exporta un respaldo desde Mantenimiento. Para actualizar una RC2 o RC3 registrada, abre el asistente de la distribución 3.9.0, selecciona la raíz instalada y revisa el ZIP. Si el destino usa un contrato de dependencias distinto, prepara una instalación en otra carpeta y restaura los datos desde el respaldo. Para una copia 3.8.1 preparada, usa el recorrido de migración de [Instalación privada](INSTALACION.md).

La guía de [actualización RC3](docs/ACTUALIZACION_RC3.md) explica el cotejo de la huella, la reversión y la verificación Ed25519 independiente.

## Límites claros

- Búsqueda web requiere conexión y algunos sitios rechazan la lectura automática. No incorpora un navegador interactivo con sesiones, clics o JavaScript.
- La lectura de Excel usa fórmulas y valores guardados; no sustituye su motor de cálculo. DOC/XLS/PPT antiguos requieren conversión.
- OCR y extracción pueden ser parciales; los avisos acompañan la lectura. OCR de PDF se limita a diez páginas.
- PDF no cubre todos los caracteres del mundo; los glifos ausentes se identifican con su código Unicode y una advertencia. Algunos emojis son monocromos.
- No incorpora generación de imágenes, terminal general, Git automático ni un IDE completo.
- Restaurar repone archivos reemplazados con respaldo; no es un deshacer global de una tarea.
- ZIP de proyectos: hasta 2,000 archivos, 4,000 entradas, 100 MiB expandidos y 10 MiB comprimidos. Las credenciales y dependencias excluidas no forman parte del respaldo.
- Los modelos no vienen dentro del ZIP. Descargas el que elijas una vez preparada la aplicación.

## Continuar en Codex

Abre esta carpeta completa como proyecto. Incluye `AGENTS.md`, arquitectura, criterios de aceptación, pruebas y una guía para GitHub. Los datos privados y modelos están excluidos mediante `.gitignore`.

- [Cambios de la versión](CHANGELOG.md)
- [Validación y límites de las pruebas](VERIFICACION.md)
- [Arquitectura](docs/ARQUITECTURA.md)
- [Trabajo en Codex y contribuciones](CONTRIBUTING.md)
- [Instalación](INSTALACION.md)
- [Modelos](MODELOS.md)

### Referencias de componentes

- [Ollama: instalación Linux](https://docs.ollama.com/linux)
- [Ollama: variables, modelos y contexto](https://docs.ollama.com/faq)
- [Ollama: compatibilidad de GPU](https://docs.ollama.com/gpu)
- Las fuentes de PDF y el ejecutable de arranque incluyen sus licencias y manifiestos en `vendor/fonts` y `bootstrap`.
