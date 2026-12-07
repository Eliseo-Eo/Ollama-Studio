# Continuar el proyecto en Codex

Abre la carpeta **Ollama-Studio** completa. `AGENTS.md` resume las reglas duraderas del proyecto y los comandos de pruebas.

## Ciclo de trabajo

1. Identificar un resultado observable que falla o una función concreta por añadir.
2. Leer el módulo afectado y reproducir el caso con datos temporales.
3. Hacer el cambio y una regresión útil.
4. Ejecutar las pruebas pertinentes; cuando cambien protocolos, instalación o almacenamiento, ejecutar la suite completa.
5. Revisar diferencias, actualizar documentación y empaquetar desde el código limpio.

## Qué no debe subirse a GitHub

`.portable`, modelos, proyectos personales, conversaciones, adjuntos, exportaciones, registros, credenciales y entornos de desarrollo. Verifica el estado de Git antes de publicar; `.gitignore` ayuda a evitar inclusiones accidentales.

No se necesita crear una cuenta remota para ejecutar Studio. Un repositorio sirve para desarrollar y distribuir versiones del código.

## Prueba de aceptación en tu equipo

- Preparar una carpeta nueva, sin Python/Ollama en PATH, utilizando los binarios del arranque incluido.
- Elegir un modelo, conversar y pedir dos archivos con comprobación de sintaxis.
- Leer Word con encabezado y un PDF; exportar Unicode y una tabla Excel.
- Reiniciar, comprobar preferencias e historial, iniciar offline.
- Verificar CPU/RAM/GPU/VRAM y medir inferencia con el modelo exacto.
- Probar desinstalación únicamente en una copia temporal y comprobar que un proyecto externo se conserva.

## Pruebas opcionales de navegador

`tools/qa_browser.py --output RUTA --browser /ruta/chromium` usa el servicio real con un modelo controlado y proyectos temporales. Requiere Playwright. Instala cualquier dependencia de desarrollo en un entorno dentro de esta carpeta y exclúyelo de Git; no es una dependencia de ejecución de la aplicación.

La auditoría anterior encontró fallos que una suite verde no cubría. Una prueba nueva debe validar efectos y límites, no limitarse a repetir la implementación.
