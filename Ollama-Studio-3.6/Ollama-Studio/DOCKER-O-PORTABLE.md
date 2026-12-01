# Carpeta portable y Docker: qué cambia

**Esta entrega es la edición portable.** Incluye un entorno privado, Ollama y sus modelos dentro de la carpeta; no instala Docker ni incluye un despliegue Compose.

## Elegir según tu objetivo

| Necesidad | Esta edición portable | Un despliegue Docker bien configurado |
| --- | --- | --- |
| Mantener las dependencias de Studio separadas | Python y herramientas privadas en `.portable/env` | Dependencias dentro de la imagen del contenedor |
| Conservar todo lo propio de la aplicación en una carpeta | Motor, modelos, datos, cachés y proyectos internos están juntos | Se debe diseñar la ubicación de los datos; las imágenes las administra Docker |
| Aislar procesos y sistema de archivos | Ejecuta procesos de tu usuario y restringe las herramientas al proyecto | Añade aislamiento de procesos, red y sistema de archivos; comparte el kernel del equipo |
| Usar NVIDIA | Requiere el controlador del equipo | Requiere el controlador y la integración de NVIDIA con el motor de contenedores |
| Acceder a un trabajo de tu PC | Seleccionas la carpeta del proyecto | Debes montar expresamente las carpetas que podrá ver y modificar |
| Quitar la instalación | Detener esta copia y borrar su carpeta | Eliminar contenedores y después sus datos e imágenes según la configuración |

Docker ofrece un límite de aislamiento más fuerte que una carpeta de dependencias. No es una máquina virtual completa y los permisos que se le concedan siguen importando. [Conceptos de contenedores de Docker](https://docs.docker.com/learn/content/what-is-a-container/).

## Por qué borrar el contenedor no siempre borra sus modelos

Los volúmenes conservan datos más allá de la vida del contenedor. Esto permite actualizar el programa sin perder modelos o conversaciones. Los directorios del equipo montados mediante bind mounts también conservan sus archivos. [Volúmenes](https://docs.docker.com/engine/storage/volumes/) y [bind mounts](https://docs.docker.com/engine/storage/bind-mounts/).

En un proyecto Compose, `docker compose down` detiene y elimina sus contenedores y redes correspondientes. La opción `--volumes` añade los volúmenes declarados y anónimos aplicables; no elimina volúmenes externos. Las imágenes tienen una opción independiente, `--rmi`. Los directorios montados desde tu equipo y la caché de construcción requieren una gestión aparte. Estos comandos son una explicación; esta edición no trae un archivo Compose para ejecutarlos. [Referencia de Compose down](https://docs.docker.com/reference/cli/docker/compose/down/).

La aplicación Docker, el controlador NVIDIA y su integración con contenedores permanecen instalados después de retirar Studio. La guía de NVIDIA requiere el controlador del equipo y configurar el motor compatible. [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).

## Recomendación para tus equipos

Para abrir Studio como programa personal y poder quitar sus componentes borrando una carpeta, esta edición portable evita un motor de contenedores adicional. En un servidor que ya administre Docker, una edición Compose sería una opción razonable para arranque, reinicios y despliegues repetibles. La elección no hace más inteligente al modelo; cambian la instalación y el aislamiento.

En ambos casos el programa necesita permiso para modificar los trabajos que le entregues. Los proyectos externos seleccionados y las descargas del navegador permanecen en sus ubicaciones. Ninguna opción promete eliminar el historial del navegador ni todos los registros del sistema operativo.

## Eliminar esta edición

1. Ejecuta `bash DETENER.sh` o pulsa Ctrl+C en su terminal.
2. Conserva fuera de la carpeta los trabajos que quieras guardar.
3. Borra la carpeta de esta edición. Esto también elimina modelos, conversaciones y respaldos internos.

Las instalaciones previas de Python, Ollama, Poppler u otras herramientas que hiciste en el sistema conservan su ubicación. Studio Portable no las desinstala.
