# Modelos y compatibilidad

Filtra los modelos instalados por estado, favoritos o capacidades declaradas por Ollama. Ordénalos por etiqueta, tamaño, contexto o rendimiento comprobado. Los detalles incluyen el digest, cuantización, arquitectura, contexto publicado y espacio de capas exclusivas cuando se puede leer su manifiesto local. La VRAM de un modelo cargado se consulta en el motor. La fuente editorial del catálogo y los resultados de «Probar con archivos» se identifican por separado.

La estimación utiliza el perfil activo, la VRAM disponible por dispositivo, el peso del modelo y el contexto. Usa metadatos del modelo para estimar caché KV en FP16 cuando están disponibles. Los resultados dependen del motor, de la RAM y de otras aplicaciones. Un presupuesto repartido entre GPU necesita verificación mediante inferencia.

El catálogo inicial funciona sin Internet. La consulta voluntaria de una etiqueta exacta comprueba el manifiesto en el registro oficial y presenta su digest y el tamaño de capas. Las descargas se autorizan por separado desde el catálogo local. El progreso informa bytes del bloque actual y velocidad observada. Puedes cancelar y repetir la descarga de un bloque incompleto al elegir la misma etiqueta.
