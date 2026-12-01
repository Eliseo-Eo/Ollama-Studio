# Mantener Ollama Studio en GitHub

El paquete está preparado como proyecto fuente. No se ha creado ni publicado un repositorio en tu cuenta: eso requiere que elijas la cuenta, el nombre y la visibilidad. Puedes empezar con un repositorio privado y cambiar la visibilidad después.

## Primera publicación

1. En GitHub crea un repositorio vacío, por ejemplo `ollama-studio`. El paquete ya contiene README y `.gitignore`; evita inicializarlos otra vez en GitHub.
2. Abre una terminal en la carpeta del código y ejecuta:

```bash
git init -b main
git status
git add .
git diff --cached --stat
git diff --cached
git commit -m "Ollama Studio 3.6.0"
```

Si es tu primera vez con Git y el commit pide una identidad, configura tu nombre y tu correo para este repositorio. Sustituye los valores de ejemplo; puedes usar el correo privado `noreply` que aparece en los ajustes de correo de tu cuenta de GitHub. Después repite el comando `git commit`:

```bash
git config user.name "Tu nombre"
git config user.email "TU_CORREO_DE_GIT"
git commit -m "Ollama Studio 3.6.0"
```

3. Copia la URL real que GitHub muestra para tu repositorio. En el siguiente ejemplo sustituye `TU_USUARIO` y el nombre del repositorio:

```bash
git remote add origin https://github.com/TU_USUARIO/ollama-studio.git
git push -u origin main
git tag -a v3.6.0 -m "Ollama Studio 3.6.0"
git push origin v3.6.0
```

Usa el flujo de autenticación de GitHub para Git. No escribas tokens en el código, en el repositorio ni en la URL del remoto.

## Qué se sube

Se versionan el código, la interfaz, las pruebas, las instrucciones y los iniciadores. `.gitignore` excluye entornos Python, informes de instalación, cachés, archivos ZIP, credenciales típicas y carpetas de datos locales. Los datos habituales de Studio y el Ollama que instala este asistente se guardan fuera del repositorio, en la carpeta de usuario.

No copies tus conversaciones, documentos personales, modelos, contraseñas o bases de datos dentro del repositorio. Si utilizas `--data-dir`, elige una ruta fuera de la carpeta del código. `.gitignore` ayuda con rutas previstas, pero no revisa semánticamente cada archivo ni retira del seguimiento archivos que ya estaban versionados. Comprueba el diff antes de publicar.

## Trabajar en cambios

```bash
git switch -c mejora/nombre-del-cambio
```

Haz una modificación concreta, ejecuta las pruebas correspondientes y revisa el diff. Después guarda un commit y abre una solicitud de cambios hacia `main`. Para corregir un error, añade una prueba que reproduzca el problema cuando corresponda.

El archivo `.github/workflows/checks.yml` configura comprobaciones en Ubuntu 22.04 y 24.04 al subir cambios. Esta configuración está incluida; no se ha ejecutado en tu cuenta de GitHub todavía. No utiliza claves de Ollama ni servicios de IA de pago.

## Publicar otra versión

1. Actualiza `VERSION`, `CHANGELOG.md` y las instrucciones que hayan cambiado.
2. Ejecuta pruebas y prepara un ZIP limpio con código, documentos y scripts. Excluye `.git`, `.portable`, `.venv`, `.installation`, projects, datos personales y modelos.
3. Crea una etiqueta de versión y una Release de GitHub con ese ZIP y sus notas.

Usa números con un significado consistente: corrección `3.6.1`, nuevas funciones compatibles `3.7.0`, cambios incompatibles importantes `4.0.0`. No incluyas actualizaciones automáticas silenciosas del código en el arranque: una Release permite revisar qué cambió.

## Llevarlo a otra PC

Puedes descargar el ZIP de una Release sin instalar Git. Descomprímelo y ejecuta `bash INICIAR.sh`; el iniciador preparará las dependencias de esa computadora.

Si prefieres colaborar sobre el código, clona el repositorio con Git y trabaja con ramas. Conserva tus cambios locales antes de actualizar; no uses `git reset --hard` para resolver una actualización con trabajo pendiente.

## Licencia

No se ha impuesto una licencia de distribución a tu código. Antes de hacerlo público, elige la licencia que quieras para el proyecto y añade su archivo LICENSE. Las herramientas de terceros y los modelos conservan sus propias licencias; no copies modelos en la Release del programa.

## Edición portable

Nunca subas `.portable/` ni `projects/`. Contienen modelos, historial y datos personales. `bootstrap/` incluye gestores oficiales (aproximadamente 42 MB entre ambas arquitecturas), su procedencia y licencia. Puedes distribuirlos en la Release y omitir los binarios del repositorio fuente; en ese caso el bootstrap necesitará curl o wget para descargarlos. Mantén `portable-environment.txt`, hashes fijados, pruebas y documentación juntos. No publiques automáticamente los registros de tus tareas.
