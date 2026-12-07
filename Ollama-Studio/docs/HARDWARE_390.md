# Hardware y selección de cómputo

El centro de cómputo muestra por separado el perfil solicitado, el aplicado y los runners observados. Selecciona Automático, Solo CPU, las NVIDIA disponibles o UUID individuales. En Automático se conservan las restricciones del entorno. Si CUDA viene filtrado por índice, la selección explícita se deshabilita porque el índice puede corresponder a un orden diferente del inventario NVIDIA.

El cambio espera a las tareas activas. Puedes cancelar la espera o detener la tarea por su propio control. Durante el reinicio el supervisor cierra sólo el motor de esta copia y publica el perfil después de verificar versión, PID y puerto. Si el perfil falla, se intenta restaurar el anterior. El estado de cómputo admite la reversión a una versión que sólo entiende el formato original. Para reparar un perfil indisponible, selecciona CPU o abre Mantenimiento.

Cada tarjeta muestra VRAM global, enlace PCIe negociado y máximo, sensores y atribución cuando el controlador identifica el runner. La utilización global corresponde al dispositivo entero. La aplicación no dispone de una medida continua del trabajo de cómputo por PID. AMD, Intel y Vulkan se muestran cuando se detectan y su selección explícita queda pendiente.

El reparto experimental usa `OLLAMA_SCHED_SPREAD` de Ollama y está disponible al elegir al menos dos UUID. La memoria física combinada sólo orienta el dimensionamiento. [Configuración de Ollama 0.40.19](https://github.com/ollama/ollama/blob/v0.40.19/envconfig/config.go) · [Selección de GPU](https://docs.ollama.com/gpu)

En Recursos puedes elegir 1, 3 o 5 segundos, o pausar las consultas. Las gráficas conservan hasta 60 lecturas por pestaña. En la memoria por proceso, PSS prorratea páginas compartidas y RSS incluye las páginas compartidas completas. Los contadores de discos muestran actividad observada sobre intervalos entre muestras.

Al terminar una respuesta, una lectura adicional de procesos comprueba el runner mientras siga vivo. Reutiliza el inventario de tarjetas y deja intacta la frecuencia de consulta de sensores. Un pico de RAM o VRAM sólo cubre las muestras observadas.

Desde una instalación registrada puedes ejecutar `python3 -B tools/diagnostico_hardware.py`. Guarda JSON y CSV en `.portable/data/benchmarks/diagnostico/` con alias de dispositivos y datos del equipo, sin rutas personales ni variables de entorno.
