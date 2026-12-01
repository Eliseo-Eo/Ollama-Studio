# Desinstalar Ollama Studio

Esta edición instala sus componentes dentro de **Ollama-Studio/.portable/**. Los proyectos creados por defecto están en **Ollama-Studio/projects/**. No registra un servicio del sistema ni instala paquetes globales con `apt`, `pip` o `sudo`.

## Revisar antes de eliminar

```bash
bash DESINSTALAR.sh --preview
```

La vista previa no detiene procesos ni borra archivos. Indica qué carpeta se eliminaría y qué elementos externos se conservan.

## Desinstalación interactiva

```bash
bash DESINSTALAR.sh
```

Elige una opción y confirma escribiendo el nombre de la carpeta:

1. **Conservar proyectos y código:** elimina `.portable`, con Python, herramientas, Ollama privado, modelos, conversaciones, preferencias, cachés, registros y respaldos de los motores. Conserva `projects/` y los archivos del programa. El siguiente inicio vuelve a instalar las dependencias.
2. **Borrar toda la carpeta:** elimina también el código y los proyectos internos. Guarda fuera de la carpeta los trabajos que quieras conservar antes de confirmar.

Se cierran solamente los procesos identificados como pertenecientes a esta copia. Si no puede confirmar un cierre seguro, la eliminación se detiene. El desinstalador funciona sin Internet y dispone de recuperación mediante Bash cuando falta o está dañado el Python privado.

También puedes seleccionar el alcance con `--keep-projects` o `--all`; ambos piden confirmación en la terminal. Para automatización hay `--yes`, que además exige el alcance y `--confirm-root` con la ruta absoluta exacta mostrada en la vista previa.

## Eliminar manualmente

Primero ejecuta `bash DETENER.sh` y comprueba que terminó correctamente. Después puedes borrar la carpeta completa desde el administrador de archivos. No la borres mientras Ollama o una tarea estén ejecutándose.

## Qué se conserva fuera de la carpeta

El Ollama instalado previamente en el sistema, sus modelos, los controladores de la GPU, el navegador, sus datos y los proyectos que abriste desde otras ubicaciones no pertenecen a esta instalación y se conservan. Las modificaciones que hayas pedido en un proyecto externo también permanecen allí. Los archivos que hayas descargado o copiado manualmente a otra carpeta permanecen en esa ubicación.

La instalación privada mantiene sus inventarios en `.portable/install-manifest.json` y `.portable/logs/environment.json`. Esos archivos describen componentes; el desinstalador no ejecuta órdenes ni utiliza destinos de eliminación proporcionados por su contenido.

Se rechazan raíces de instalación enlazadas y puntos de montaje internos. Los enlaces que puedan existir dentro de los proyectos no se siguen al eliminar la carpeta.
