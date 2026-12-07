# Desinstalar Ollama Studio

## Procedimiento de 3.8.2

Abre Mantenimiento → Desinstalar y revisa la eliminación completa, que es el alcance inicial visible. El plan muestra la identidad, la ruta y el espacio estimado. Escribe la ruta exacta en el campo antes de confirmar. Selecciona **Conservar código y proyectos internos** si sólo quieres retirar la parte privada. El resultado distingue eliminación parcial, raíz ausente y cierre del asistente. Un puerto ajeno que reutilice el puerto anterior se informa.

Por terminal usa `bash DESINSTALAR.sh --all` o `bash DESINSTALAR.sh --keep-projects` e introduce el destino solicitado. Para automatización, guarda primero el plan con `bash DESINSTALAR.sh --preview --save-plan --all`. Luego usa `bash DESINSTALAR.sh --all --yes --plan-id ID --confirm-root RUTA`. Cada confirmación caduca y sólo sirve una vez. La distribución sin identidad, el repositorio, proyectos externos y ubicaciones de otros usuarios quedan fuera. Si aparece contenido ajeno dentro de la raíz o cambió la propiedad, revisa la causa antes de reintentar. Esta edición no borra sin un intérprete capaz de validar la identidad.

La limpieza o desinstalación muestran bloques asignados y una estimación superior. Enlaces, archivos abiertos, reflinks, snapshots y otras escrituras del mismo volumen pueden alterar la liberación observada.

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

La limpieza de «Registros» conserva la identificación del entorno necesaria para iniciar sin Internet y verificar actualizaciones. La retirada completa elimina estos inventarios junto con el entorno privado.

Se rechazan raíces de instalación enlazadas y puntos de montaje internos. Los enlaces que puedan existir dentro de los proyectos no se siguen al eliminar la carpeta.
