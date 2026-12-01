# Modelos de Ollama Studio

Catálogo consultado el 1 de diciembre de 2026. Las etiquetas corresponden a variantes concretas. La descarga se inicia al elegir un modelo.

| Número | Etiqueta | Descarga aproximada | VRAM orientativa a 4K | Uso orientativo |
| --- | --- | --- | --- | --- |
| 1 | `qwen2.5-coder:1.5b` | 0.99 GB | 2.5 GiB | Código sencillo y tareas pequeñas con poca memoria. |
| 2 | `qwen2.5-coder:3b` | 1.9 GB | 3.5 GiB | Programación ligera, carpetas y edición de archivos. |
| 3 | `qwen3.5:2b` | 2.7–3.1 GB | 4.5 GiB | Asistente general ligero con análisis de imágenes. |
| 4 | `qwen3.5:4b` | 3.3–4.0 GB | 5.5 GiB | Asistente general, documentos, imágenes y herramientas. |
| 5 | `gemma3:4b` | 3.4 GB | 5.5 GiB | Conversación y análisis visual; herramientas mediante compatibilidad JSON. |
| 6 | `qwen2.5-coder:7b` | 4.7 GB | 7 GiB | Código y correcciones de mayor alcance. |
| 7 | `qwen3:8b` | 5.2 GB | 8 GiB | Razonamiento y análisis de texto; sin visión. |
| 8 | `qwen3.5:9b` | 6.6–7.6 GB | 10.5 GiB | Trabajo general con documentos, imágenes y herramientas en GPU de 16 GiB. |
| 9 | `qwen2.5-coder:14b` | 9.0 GB | 12 GiB | Edición y análisis de código en proyectos mayores. |
| 10 | `qwen3:14b` | 9.3 GB | 12.5 GiB | Razonamiento y análisis de texto con más memoria disponible. |
| 11 | `qwen2.5-coder:0.5b` | 398 MB | 1.5 GiB | Fragmentos de código y explicaciones breves. |
| 12 | `qwen3:0.6b` | 523 MB | 1.5 GiB | Chat breve y pruebas de texto. |
| 13 | `qwen3:1.7b` | 1.4 GB | 2.5 GiB | Conversación ligera y resúmenes cortos. |
| 14 | `qwen3:4b` | 2.5 GB | 4.0 GiB | Asistente general de texto y razonamiento. |

Los tamaños de descarga proceden de las fichas oficiales de Ollama. GB son unidades decimales; GiB es memoria binaria. La columna VRAM es una estimación de planificación de Studio, no una medición ni un mínimo oficial. Cambian la cuantización, el contexto, las imágenes y las aplicaciones abiertas. Una GPU puede estar identificada aunque el controlador no permita usarla o medir su VRAM.

En una GTX 1660 Ti con 6 GiB, empieza por Qwen Coder 3B; los modelos de 4B pueden dejar menos margen. En una RTX 4060 Ti hay que distinguir 8 y 16 GiB. Con 16 GiB —por ejemplo una RTX 5080— hay candidatos mayores como Qwen 3.5 9B o Qwen Coder 14B. Comprueba cada modelo con **Probar**; esto no demuestra cuál es el mejor para todos los trabajos.

El programa prioriza VRAM libre medida de una GPU; no suma automáticamente varias tarjetas ni presenta RAM como VRAM. El catálogo conserva la indicación de desconocido cuando no tiene una medición. El modelo mayor no garantiza mejor resultado para cualquier tarea.

En la comprobación real, Qwen Coder 1.5B creó y leyó archivos, pero repitió acciones y agotó el contexto de una tarea de 4K. Úsalo para comprobar la instalación o trabajos sencillos; evalúa un modelo mayor para un agente de programación. Studio conserva los cambios comprobados y señala las tareas incompletas. Aumentar el contexto también consume más memoria.

## Elegir y descargar

En el primer inicio escribe números separados por espacios. También puedes usar `bash MODELOS.sh`, o la sección **Descargar modelos** en la interfaz. La descarga web muestra el progreso de la capa actual. Ollama puede conservar bloques parciales para reintentarlos; todos quedan en `.portable/models/`.

## Fuentes oficiales

- https://ollama.com/library/qwen2.5-coder/tags
- https://ollama.com/library/qwen3.5/tags
- https://ollama.com/library/qwen3/tags
- https://ollama.com/library/gemma3/tags
