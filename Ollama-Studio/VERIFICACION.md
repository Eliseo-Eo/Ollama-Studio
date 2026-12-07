# Verificación de Ollama Studio

## Alcance de la candidata 3.8.2

`bash VALIDAR.sh` es la comprobación de regresión de la copia privada. Para validar por completo una descarga se necesita además preparar el ZIP nuevo, abrir el asistente en un navegador, verificar instalación y cancelación, y desinstalar una copia de ensayo conservando señuelos externos. La evidencia de 3.8.1 que sigue es histórica. Los resultados de esta candidata se entregan en los informes de implementación junto con los casos pendientes.

## Pruebas de la edición 3.8.0

- El instalador copió una distribución verificada a una carpeta temporal elegida y preparó el perfil base con los módulos adicionales y el motor desmarcados. La desinstalación conservó el proyecto al elegir esa opción. La eliminación completa retiró la copia de ensayo.
- El lanzador comprobó un intérprete temporal preparado con el gestor incluido. La vista previa de Chromium ejecutó un script relativo que calculó 42.
- Con modelos ya descargados, se leyó un capítulo oficial de Python, el modelo creó un archivo con `for` y se comprobó que imprime 1, 2 y 3. Un segundo ensayo señaló un error lógico en la línea 2 de un Python. El resumen del PDF conservó las cantidades proporcionadas, y el modelo de visión identificó un gato en una foto de prueba.
- En una GTX 1660 Ti, una solicitud breve con `qwen2.5-coder:3b` y contexto de 4096 terminó en unos 2.9 segundos. Ollama reportó 2 163 568 803 bytes del modelo en VRAM. El resultado corresponde a esta solicitud breve.
- SQLite, exportación CSV, memoria del proyecto, papelera y el límite de reanudación sin repetición de escrituras se comprueban con proyectos descartables.

## Informe histórico de la versión 3.6.0

**Versión 3.6.0 · Revisión: 30 de noviembre de 2026.**

Este informe distingue comprobaciones automatizadas con respuestas controladas, instalación real e inferencia con un modelo descargado. Aprobar las pruebas de software no certifica la inteligencia del modelo ni elimina todos los errores posibles.

## Resultado automatizado

**513 casos descubiertos: 512 aprobados y uno omitido con motivo explícito; sin fallos ni errores, en 31.029 segundos al ejecutar exactamente `bash VALIDAR.sh` dentro de la instalación preparada.** El caso omitido requiere la integración real de GnuCOBOL con el aislamiento del kernel.

La suite se ejecuta con el **Python 3.12 privado realmente instalado** y el PATH completo de sus herramientas. El validador conserva HOME y cachés privados, coloca los proyectos temporales de QA en un directorio único dentro de `projects`, los elimina al finalizar y mantiene un bloqueo contra la desinstalación concurrente. Se comprobó que no dejó directorios de QA residuales. Incluye el servidor HTTP, archivos y documentos reales en carpetas temporales, protocolos de herramientas, cancelación, supervisión de procesos, instalación, preferencias y desinstalación. Las respuestas simuladas de Ollama se identifican como fixtures; no cuentan como inferencia real.

También se comprobó la gramática de Python 3.10 en **63 archivos Python**, la sintaxis de **10 scripts Bash** y `web/app.js` mediante Node. Esto no equivale a haber ejecutado todas las versiones de Python o distribuciones de Linux.

## Instalación real

Se creó una instalación independiente en Linux x86_64. El bootstrap preparó Python y dependencias dentro de `.portable`, sin instalar Python, pip, apt, servicios o paquetes globales. Se utilizaron las utilidades base del host. No se ejecutó una instalación en una máquina virtual totalmente vacía; los casos sin Python del sistema se verifican con fixtures específicos del instalador.

| Componente | Versión observada |
| --- | --- |
| Python | 3.12.16 |
| Ollama | 0.40.19 |
| ReportLab | 4.5.1 |
| DDGS | 9.16.1 |
| Poppler | 26.11.0 |
| Tesseract | 5.5.5 |
| Node.js | 24.22.3 |
| PHP CLI | 8.5.13 |
| Git | 2.56.1 |
| GnuCOBOL | 3.2.0 |
| Bubblewrap | 0.13.1 |
| util-linux | 2.42.4 |
| libseccomp | 2.6.2 |

Se resolvieron **137 paquetes Conda**. El inventario de la instalación de prueba se conserva en `bootstrap/VALIDATED-PACKAGES-linux-64.json`, sin rutas privadas. Es un registro de lo instalado, no un archivo que garantice resolver exactamente todas las dependencias transitivas en otra fecha. Cada instalación guarda su propio inventario.

El archivo oficial de Ollama amd64, de aproximadamente 1.65 GB, se descargó y verificó mediante su SHA256 antes de instalarlo. El selector/API de Studio descargó `qwen2.5-coder:1.5b`: **986,062,089 bytes** según la API. El catálogo local confirmó su presencia. El modelo y sus pesos no forman parte del ZIP de distribución.

Se repitió la preparación con `--offline` y `--repair`; ambas reutilizaron el entorno ya completo. Cuando se cambia la lista de dependencias, la ruta o la arquitectura, los casos de regresión verifican la reparación y la conservación de modelos/proyectos.

## Inicio, puertos, cierre y reinicio

Una prueba de integración ocupó previamente los puertos 8765 y 11435 con servicios de control. Studio y su Ollama privado escogieron 8766 y 11436. Los servicios anteriores siguieron funcionando.

En la prueba posterior con el modelo real:

- El primer `DETENER.sh` terminó con código cero y retiró el registro de instancia.
- Se inició de nuevo con `--offline`.
- La API reconoció el mismo modelo; tamaños y tiempos de modificación de sus archivos no cambiaron.
- El segundo `DETENER.sh` terminó igualmente con código cero y retiró el registro de instancia.

Los procesos administrados reciben HOME, XDG, temporales, modelos y cachés de GPU/compilación privados. La carpeta personal real solo se comunica como una pista para el selector de carpetas. Las pruebas de propiedad de procesos rechazan un proceso ajeno aunque use el nombre de un script de Studio en sus argumentos.

## Desinstalación real completada

Después de terminar las pruebas se desinstaló **la instalación real de ensayo**, que contenía el motor, el modelo descargado y las dependencias:

1. `--preview --keep-projects`: terminó sin modificar archivos.
2. `--keep-projects`: eliminó `.portable` y conservó el código y los hashes de todos los archivos de los proyectos de prueba.
3. Se confirmó que el Python privado ya no existía.
4. `--all`: funcionó mediante el fallback Bash y eliminó la carpeta restante.
5. Un archivo testigo situado fuera de la carpeta permaneció intacto en ambos pasos.

Las tres órdenes terminaron con código cero. Los registros de QA quedaron fuera de la copia eliminada. La fuente utilizada para preparar el ZIP no era esa copia y se conserva intacta.

Las regresiones adicionales prueban rechazo de rutas inseguras, mounts, enlaces, procesos ajenos y carreras con una instalación activa. El borrado completo sigue siendo irreversible para los proyectos internos; el modo interactivo informa el alcance antes de pedir confirmación.

## Modelo local real: resultados y velocidad

Se utilizó **qwen2.5-coder:1.5b, Q4_K_M**, contexto de 8192, en un entorno de QA con CPU y sin una GPU NVIDIA disponible. Ollama informó `size_vram: 0`.

| Petición | Resultado observado | Tiempo completo observado |
| --- | --- | ---: |
| Confirmar en una frase que funciona localmente | Respondió «Sí, estoy funcionando localmente.» | 3.38 s |
| Crear `prueba-local/uno.txt` con UNO y `dos.txt` con DOS | Carpeta y ambos archivos presentes; contenidos exactos comprobados leyendo disco. El modelo repitió escrituras y activó el cierre por repetición. | 52.78 s |
| Crear `programa.py` y comprobar sintaxis | **Tarea incompleta**: el modelo escribió `program.py`; el controlador informó el nombre pendiente y la comprobación que faltaba. No anunció un éxito total. | 29.71 s |

El primer caso incluyó aproximadamente **3.07 s hasta el primer texto** y una velocidad de decodificación de **44.62 tokens/s** informada por Ollama. Los últimos pasos de los otros dos casos reportaron **36.64** y **32.93 tokens/s**. Esas cifras describen llamadas concretas en CPU; no son el rendimiento completo del agente, un promedio estadístico ni un benchmark de GTX 1660 Ti, RTX 4060 Ti o RTX 5080. Leer el contexto, cargar el modelo y ejecutar herramientas también consumen tiempo.

El resultado global de esa prueba real se conserva como **parcial**, porque la tercera petición no se completó. El modelo de 1.5B permite comprobar instalación y tareas sencillas; no se presenta como un agente fiable para proyectos complejos. El indicador de acciones verificadas acredita efectos de herramientas, no cumplimiento semántico completo.

La prueba real motivó dos correcciones posteriores: reconocer ambos nombres en «uno.txt con el texto UNO y dos.txt con el texto DOS», y ejecutar las comprobaciones pendientes antes de cerrar por repetición. Las regresiones nuevas omiten deliberadamente el segundo archivo o generan sintaxis incorrecta y exigen un resultado incompleto. No convierten un nombre incorrecto en un éxito. Se repitió además la tercera petición con el modelo real y el código corregido: **34.09 s**, una comprobación automática de sintaxis aprobada para `program.py` y cero comprobaciones pendientes. El modelo volvió a equivocarse en el nombre; `programa.py` siguió señalado como faltante y la tarea conservó el estado incompleto. El cierre normal de esa sesión también terminó correctamente.

## Archivos, documentos y exportación

Las regresiones usan documentos y archivos reales generados en directorios temporales:

- DOCX: cuerpo, tablas, encabezados, pies y partes relacionadas; conservación de advertencias y cobertura incompleta a través de adjuntos, servidor y herramientas del agente.
- Texto y código: lectura, escritura, reemplazo, hashes, detección de cambios externos y respaldos. Las extensiones COBOL se reconocen como texto.
- PDF, DOCX y XLSX: exportación a contenedores auténticos y relectura del contenido. Excel no se recalcula.
- PDF Unicode: fuentes incluidas, acentos, símbolos y emoji monocromo; comprobación independiente mediante extracción con Poppler. Un PDF de tres páginas con 45 filas se inspeccionó visualmente en su primera y última página.
- Caracteres sin glifo: sustitución visible con el código Unicode y advertencia, sin prometer una cobertura universal de alfabetos o emojis.
- ZIP: más de 1000 archivos en una ida y vuelta real; conservación de directorios vacíos, rechazo de rutas inseguras, límites compartidos de importación/exportación y tratamiento explícito del texto muy compresible.

La edición conserva OCR local con Tesseract y Poppler. No se atribuye a un modelo de texto capacidad de visión: el análisis visual depende de las capacidades del modelo seleccionado. El OCR puede ser parcial y conserva sus límites de páginas, caracteres y tiempo.

## Agente y contexto

Los casos controlados comprueban lectura antes de sobrescribir, validación del lote antes de ejecutar, operaciones verificadas en disco, restauración, lectura completa requerida, modo de lectura y recuperación de tareas interrumpidas.

Una regresión reproduce una tarea de **12 archivos**, con contenido pequeño y contexto de **4K**, en protocolos nativo y JSON. La tarea concluye sin perder el registro de operaciones. El historial compacto enviado al modelo usa una proyección limitada; el registro completo y la evidencia permanecen fuera de esa reducción.

Se muestran por separado archivos solicitados, archivos guardados, comprobaciones registradas y pendientes. La comprobación de entregables por nombres explícitos es una ayuda de verificación, no un intérprete infalible de cualquier petición en lenguaje natural.

## Investigación e Internet

La suite cubre búsqueda, lectura de fuentes, filtros de fecha, direcciones IPv4/IPv6, errores HTTP, extracción truncada, fuentes duplicadas y exportación, mediante fixtures y servidores HTTP locales. DDGS se instaló de verdad en el entorno privado.

La síntesis nueva puede combinar varias fuentes cuando hay material y contexto suficientes. Se comprueban identificadores de fuente, citas de apoyo exactas y coherencia de datos numéricos básicos. Esto **no equivale a una certificación semántica de cada afirmación**. Si la salida no pasa esos controles, se mantiene el resumen extractivo y se indica el resultado.

Las pruebas verifican la consulta de compatibilidad de razonamiento, selección de extractos con temperatura cero y límite de 512 tokens, y síntesis con la temperatura del usuario y presupuesto de contexto. Una pregunta general sobre qué son las noticias no obliga por sí sola a buscar información reciente.

**No se completó aquí una investigación pública de extremo a extremo en la red del usuario.** Los sitios pueden bloquear la lectura automática, exigir JavaScript o requerir autenticación. Studio informa el bloqueo y conserva las fuentes que sí pudo leer. El lector público mantiene TLS y sus validaciones de destino; no se debilitaron para hacer pasar una fuente.

## Ejecución y COBOL

Se instalaron realmente GnuCOBOL, su compilador C y las herramientas privadas de aislamiento. Un programa fijo e inocuo de QA compiló y ejecutó correctamente con el compilador privado. Esto prueba el toolchain instalado, no la ejecución aislada de código arbitrario.

**La prueba real dentro del sandbox no pudo completarse en este host:** Bubblewrap informó `NETLINK_ROUTE ... Operation not permitted`. Una prueba independiente y constante con `/usr/bin/true`, sin el filtro del programa, falló igual. No se redujo la protección para ejecutar de todos modos. El caso opcional lo comunica como una omisión.

El ejecutor general añade un supervisor Linux que recoge descendientes, incluso si cambian de sesión o su padre termina rápidamente. Se probaron cancelación, timeout, salida inmediata del padre, identidad PID, API de señales opcional ausente y límites de procesos con muchos hilos del usuario. Las cuotas por árbol son heredadas y muestreadas; no son una reserva de memoria mediante cgroups ni un contenedor completo.

## Interfaz, preferencias y métricas

Las preferencias se validan y guardan atómicamente en datos privados del servidor. Las pruebas HTTP verifican token de sesión, valores fuera de rango, relectura después de reiniciar y rechazo de recibos de modelo falsificados. La interfaz serializa los guardados y ofrece reintento si falla uno.

El JavaScript pasó comprobación de sintaxis. El chat conserva el compositor abajo, tablas, enlaces HTTP(S), código y registros expandibles. Los recursos se consultan cada tres segundos durante actividad o con el panel abierto, cada diez segundos en reposo visible y se pausan cuando la pestaña está oculta.

**No se completó una prueba visual nueva en navegador para 3.6.** El acceso del navegador de revisión al servidor local y la preparación del navegador de QA quedaron bloqueados en este entorno. No se presenta una captura de una versión anterior como validación de esta. Se incluye `tools/qa_browser.py` para una comprobación posterior con navegador autorizado, modelo controlado y archivos temporales.

CPU/RAM se consultaron en el entorno disponible; NVIDIA/AMD/Intel, VRAM desconocida y asesor de memoria conservan casos controlados. No hay medición física en las tarjetas del usuario. Las recomendaciones del catálogo son estimaciones, no garantías de que un modelo entre con cualquier contexto o carga adicional.

## Alcance y pendientes para el equipo destino

- Instalación real comprobada en Linux x86_64. ARM64 tiene selección y componentes de arranque, pero no una instalación física probada en esta revisión.
- No es un paquete para Windows, macOS o Linux con musl, ni sustituye al controlador GPU del sistema.
- La primera preparación y la descarga de un modelo necesitan Internet. La inferencia con componentes ya descargados y el trabajo con documentos locales pueden reutilizarse offline.
- El desinstalador elimina lo administrado por esta copia, no paquetes de instalaciones anteriores, el navegador, controladores o proyectos externos.
- No incluye generación de imágenes, navegación interactiva autenticada, una terminal general o todas las funciones de Codex.
- La generación/edición de código está disponible; comprobar sintaxis no demuestra que una aplicación completa funcione correctamente.
- Faltan validación física de GPU, ejecución aislada en el kernel del destino y una revisión visual completa de esta edición en escritorio y móvil.
- No se ha realizado una auditoría externa de seguridad ni se ofrece una calificación numérica que sugiera esa certificación.

## Reproducir y continuar

Detén Studio y ejecuta desde una instalación preparada:

```bash
bash VALIDAR.sh
```

Para diagnóstico sin arrancar servidores:

```bash
bash DIAGNOSTICO.sh
```

El repositorio incluye `AGENTS.md`, `CONTRIBUTING.md`, `docs/ARQUITECTURA.md` y `tools/package_release.py`. El ZIP usa una raíz **Ollama-Studio**, conserva permisos de scripts, contiene un manifiesto SHA256 por archivo y excluye el entorno, modelos y datos de QA. Las pruebas locales no descargan modelos ni modifican proyectos personales.
