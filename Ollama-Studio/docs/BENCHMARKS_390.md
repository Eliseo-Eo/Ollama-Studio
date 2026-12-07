# Benchmarks y métricas

En «Modelos y equipo» abre Benchmarks. Selecciona un modelo ya instalado y fija prompt, contexto, salida, temperatura, semilla y repeticiones. Puedes añadir una respuesta exacta como criterio básico. Usa la misma etiqueta y digest al comparar perfiles. Studio limita la prueba y rechaza un presupuesto que rebase su margen de RAM.

La condición fría descarga el modelo de memoria antes de cada muestra. La condición caliente ejecuta un calentamiento fuera del cronómetro. La primera ejecución tras arrancar un motor puede incluir inicialización adicional. Con menos de 20 muestras, la tabla omite p95. Conserva las mediciones individuales para distinguir una prueba exploratoria de una comparación estable.

La cancelación interrumpe la solicitud. Si la prueba cambió de perfil, el supervisor vuelve al perfil anterior incluso tras una cancelación. El historial privado conserva hasta 24 resultados exportables como CSV, JSON y XLSX. JSON conserva configuración, muestras, digest y telemetría. Un benchmark omite las descargas y usa el motor local.

El primer paquete del cliente, el primer texto que muestra Studio y los tiempos reportados por Ollama corresponden a relojes y etapas diferentes. La decodificación divide los tokens de salida por `eval_duration`. Los tokens de entrada divididos por `prompt_eval_duration` describen la evaluación del prompt. Para tareas con múltiples llamadas se agregan tokens y duraciones de la misma clase. Los picos son máximos de las muestras disponibles. [Contadores de la API de chat](https://docs.ollama.com/api/chat)
