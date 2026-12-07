# Instalación privada de Ollama Studio

## Crear una copia dedicada

1. Conserva el ZIP y descomprímelo en una carpeta de distribución. Abre `ABRIR_INSTALADOR.sh` y elige la carpeta padre de la instalación.
2. Selecciona base, motor, OCR o herramientas de desarrollo. El asistente muestra el espacio libre y marca las estimaciones. Antes de declarar éxito ejecuta comprobaciones con archivos temporales propios. El entorno base puede instalarse sin motor; conversación y modelos necesitan el motor.
3. Abre la copia desde su asistente o con `bash INICIAR.sh`. Usa `--offline --no-model` para omitir red y selector una vez preparado el contenido. Un modelo requiere una descarga explícita previa.

En terminal usa `bash INSTALAR.sh --destino /ruta/padre [--sin-motor] [--ocr] [--developer-tools]`. Si falta Python 3.10 del host, el asistente gráfico puede preparar un intérprete efímero y eliminarlo al salir. Los paquetes, modelos, archivos privados y registros quedan bajo la instalación elegida.

## Mantenimiento, actualización y traslado

- **Reparar.** Detén Studio y ejecuta Reparar componentes. Se comprueba Python y los opcionales del perfil. Restaurar archivos de la aplicación requiere un ZIP verificado y compatible.
- **Actualizar o revertir.** Detén Studio y revisa el ZIP local desde el asistente de la distribución nueva. Compara su SHA-256 con la publicación por un canal confiable. El asistente comprueba la compatibilidad del destino y, antes de activar, verifica la salud del candidato. Los datos conservan su ubicación. Consulta el recorrido para RC2 y la migración entre contratos en [Actualización RC3](docs/ACTUALIZACION_RC3.md).
- **Migrar 3.8.1.** Detén la copia anterior. Elige un destino nuevo e indica la ruta de la 3.8.1 preparada. El asistente copia datos, proyectos internos y modelos, conservando el origen. No vuelve a descargar los modelos transferidos. Prevé espacio para dos copias si el volumen no permite clonación por bloques.
- **Mover.** Si cambió el prefijo exacto de Conda, prepara el entorno con Internet en la nueva ruta. En una copia registrada, el cambio de ubicación invalida la autorización destructiva; conserva la copia original y migra sus datos o solicita reparación de identidad antes de intentar eliminarla.
- **Diagnóstico.** El asistente puede exportar su inventario de capacidades sin sesión, conversaciones ni contenido de proyectos. La API directa de Ollama sigue siendo una API loopback con su propio alcance de seguridad.

En el asistente puedes instalar en la carpeta actual o escoger una carpeta padre. Se copia la distribución verificada a `Ollama-Studio` y ahí se preparan el motor, los módulos y los modelos seleccionados. Los perfiles de mantenimiento cambian el entorno mediante un respaldo recuperable. El espacio físico liberado al limpiar caché puede diferir del tamaño lógico por archivos compartidos mediante enlaces duros.

Abre el asistente gráfico con `bash ABRIR_INSTALADOR.sh`. Si aún no hay Python 3.10 o posterior, el lanzador prepara temporalmente el intérprete que abre la página. `bash INSTALAR.sh` es la entrada autónoma que prepara su propio Python.

Una instalación nueva usa el perfil base para conversación, búsqueda, PDF con texto, exportación, Python, JavaScript y pruebas aisladas. Activa OCR solo si necesitas escaneos. Usa la casilla de desarrollo para Git, PHP y, en x86_64, GnuCOBOL/GCC. En consola puedes usar `bash INSTALAR.sh --ocr` y `bash INSTALAR.sh --developer-tools`. Las instalaciones completas existentes conservan sus herramientas.

## Preparación normal

En la carpeta **Ollama-Studio**, ejecuta `bash INICIAR.sh` con tu usuario normal. El arranque incluye un ejecutable micromamba verificado para crear Python y dependencias sin Python/Conda/Ollama previos. Todos sus directorios de entorno, paquetes y caché están dentro de `.portable`.

Luego prepara el motor Ollama con versión y SHA256 fijados, inicia una instancia local privada y ofrece el catálogo de modelos. La pantalla informa avances y guarda un inventario de lo instalado. No ejecuta un script remoto de instalación ni configura systemd, apt o paquetes globales.

`bash INSTALAR.sh` realiza solo la preparación, sin descargar modelos ni abrir el servidor. `bash MODELOS.sh` ofrece modelos posteriormente.

## Reutilización y reparación

El instalador compara arquitectura, prefijo del entorno y firma de las dependencias. Si están completos y coinciden, los reutiliza. `--offline` comprueba lo presente y falla con un diagnóstico claro si falta algo, sin iniciar una instalación por Internet.

`bash INSTALAR.sh --repair` repara el entorno y el motor. Un motor anterior o dañado se conserva como respaldo antes de publicar una descarga verificada. No se borran los modelos para reparar el ejecutable.

La reubicación de los datos internos se realiza al abrir la copia en su nueva ubicación; los proyectos externos siguen apuntando a su ubicación elegida. Cambiar de arquitectura requiere un entorno binario nuevo.

## Dependencias

Python 3.12, certificados, zona horaria, Poppler, Tesseract, Git, Node, PHP CLI, ReportLab, utilidades de archivo, Bubblewrap, libseccomp y DDGS se preparan de forma privada. GnuCOBOL se añade en x86_64, donde existe el paquete seleccionado. Las versiones realmente resueltas se registran en `.portable/logs/environment.json`.

El controlador NVIDIA y las capacidades del kernel son del sistema operativo. Si falta aceleración GPU se informa su estado; no se instala ni sustituye un controlador del equipo.

## Puertos y servidor

Interfaz: busca un puerto libre desde 8765. Ollama privado: desde 11435. La dirección efectiva aparece en la terminal y en los registros de esta copia. No se detiene un proceso desconocido para liberar un puerto.

En un servidor sin escritorio: `bash INICIAR.sh --no-open --no-model`. La aplicación escucha en loopback. Para verla desde otra computadora puedes usar un túnel SSH hacia el puerto efectivo; no expongas su API local como un servicio público.

## Inventario, cierre y eliminación

Consulta `.portable/install-manifest.json`, `.portable/logs/` y `bash DIAGNOSTICO.sh`. El cierre utiliza identidades de los procesos y un identificador de esta instancia.

Para eliminar utiliza `bash DESINSTALAR.sh`; consulta [DESINSTALACION.md](DESINSTALACION.md). El desinstalador funciona sin red y tiene una alternativa Bash si el Python privado falta o está dañado.


## Actualización desde 3.8.2 RC3

Usa la distribución 3.9.0 RC1 y selecciona la copia registrada en Mantenimiento. Coteja el SHA-256 del ZIP antes de activar. La base y las generaciones comparten el prefijo verificado. El perfil de cómputo conserva una proyección que RC3 puede abrir al revertir. La opción experimental de reparto se aplica en 3.9.0. Los benchmarks guardados están dentro de los datos privados y pueden retirarse en Limpieza.
