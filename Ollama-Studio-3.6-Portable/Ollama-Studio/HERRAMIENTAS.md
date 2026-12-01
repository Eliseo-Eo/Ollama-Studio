# Herramientas de Ollama Studio 3.6 Portable

## Preparación privada

`bash INICIAR.sh` prepara las herramientas dentro de `.portable/env`. No necesita instalar Python primero. `bash INSTALAR.sh --repair` revisa y repara esta preparación. La lista concreta y las versiones resueltas se registran en `.portable/logs/environment.json`.

| Herramienta | Uso |
| --- | --- |
| Python | Servidor, control del agente, lectura de Office y operaciones de archivos. |
| Ollama privado | Inferencia de los modelos locales descargados. |
| Poppler | Extraer texto de PDF y preparar páginas para OCR. |
| Tesseract | Reconocer texto en imágenes y escaneos. |
| ReportLab y fuentes incluidas | PDF Unicode. |
| DDGS | Búsqueda web sin clave; necesita Internet y disponibilidad del proveedor. |
| Node | Comprobar sintaxis JavaScript. |
| PHP CLI | Comprobar sintaxis PHP; no inicia un servidor PHP de tus proyectos. |
| Git | Disponible en el entorno para desarrollo; no implica herramientas Git autónomas del agente. |
| Bubblewrap | Aislamiento requerido para las pruebas de ejecución. Depende de las funciones permitidas por el kernel. |
| util-linux y libseccomp | Límites y filtros del ejecutor COBOL. |
| GnuCOBOL/GCC | Compilar ejemplos COBOL en x86_64, donde se prepara el paquete disponible. |

## Ejecución de código

Guardar código y comprobar su sintaxis no equivale a ejecutarlo. Las pruebas generales están desactivadas inicialmente y solo se habilitan cuando el aislamiento requerido funciona. El proyecto se monta en lectura, la red se separa y se limitan tiempo, salida y recursos.

El ejecutor COBOL trabaja con una copia de sus fuentes y COPY. Compilación y ejecución tienen resultados separados. Un código de salida cero no demuestra que todos los casos de negocio funcionen; una comparación de salida comprueba el caso concreto pedido.

Si el sistema no permite el aislamiento, Studio lo informa sin reducir la protección para ejecutar de todos modos. La edición y la lectura siguen disponibles.

## Documentos

La lectura de Word contempla cuerpo, tablas y partes relacionadas; conserva advertencias cuando existen objetos no extraídos o relaciones incompletas. Excel utiliza fórmulas y valores almacenados y no recalcula. Los formatos antiguos DOC/XLS/PPT requieren conversión previa.

Los PDF Unicode utilizan fuentes libres locales. Un glifo que falta se representa con su código y un aviso; DOCX/Markdown conservan el texto original. No hay fuentes ni scripts descargados por la página al renderizar el chat.

## Internet

La web se activa por tarea. Se pueden buscar y leer páginas públicas, con validación TLS, límites, fechas y fuentes. No se inicia sesión ni se eluden bloqueos. El usuario puede configurar un servidor SearXNG propio.

Investigar selecciona extractos con temperatura 0 y un máximo de 512 tokens por selección. La síntesis final usa la temperatura elegida dentro del presupuesto de contexto. El razonamiento se transmite cuando el modelo declara compatibilidad. Si no se valida una síntesis con referencias, se conservan los extractos.

## Diagnóstico

Usa **Preferencias → Internet y herramientas**, **Modelos y equipo**, **Recursos** o `bash DIAGNOSTICO.sh`. Las métricas no disponibles se muestran como tales. El programa no convierte RAM compartida en VRAM dedicada.
