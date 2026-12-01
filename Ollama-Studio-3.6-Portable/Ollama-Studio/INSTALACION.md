# Instalación privada 3.6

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
