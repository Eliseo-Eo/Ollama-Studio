# Desarrollo y distribución en GitHub

Trabaja en la raíz del clon con `main` siguiendo `origin/main`. El código vive en `Ollama-Studio/`. Revisa el alcance de tus cambios antes de guardarlos.

```bash
git status
git add .
git diff --cached --stat
git commit -m "Descripción de los cambios"
git push origin main
```

Usa tu autenticación de GitHub y tu identidad local de Git. Mantén fuera del repositorio los modelos, conversaciones, adjuntos, credenciales, respaldos y entornos instalados. `.gitignore` cubre sus rutas habituales. Revisa el contenido nuevo antes de publicarlo.

## Validación y empaquetado

- Ejecuta `bash VALIDAR.sh` desde una instalación de ensayo. El flujo `.github/workflows/checks.yml` de la raíz del repositorio también comprueba el código en Ubuntu 22.04 y 24.04.
- Actualiza `VERSION` y, para una candidata, `RELEASE_CHANNEL.txt`. Documenta los cambios y genera el ZIP con `python3 -B tools/package_release.py --output /ruta/al/paquete.zip` desde `Ollama-Studio/`.
- Verifica el archivo exacto y su SHA-256 en una instalación separada. Etiqueta el commit que produjo los mismos bytes del ZIP. Si se decide publicar el ZIP, incluye su huella y notas de alcance.

Los modelos y las herramientas de terceros conservan sus licencias. Mantén las licencias y las referencias de los binarios oficiales de `bootstrap/` junto a los requisitos y candados del código.
