# Ollama Studio 3.8.2 RC2

## Actualizar, revertir y recuperar

Desde Mantenimiento, revisa el ZIP local y copia la huella SHA-256 desde la publicación que confías. El asistente comprueba la generación con una muestra temporal de historial y preferencias, activa el selector y conserva la generación anterior. Detén Studio antes de actualizar o revertir. Una interrupción de preparación puede revisarse con «Revisar preparación interrumpida». La instancia activa usa un prefijo fijo. Para cambios que exijan otro runtime o esquema de datos, prepara un destino independiente. Desde 3.8.1 utiliza «Migrar una instalación 3.8.1» y conserva su raíz durante la comprobación.

Si hay una retirada interrumpida, la ruta de la cuarentena figura en el error. Desde una distribución RC2 verificada y con Python 3.10 o posterior, ejecuta:

```bash
python3 -B portable_uninstall.py --recover /ruta/padre/.studio-retirada-ID --confirm-root /ruta/padre/Ollama-Studio
```

La recuperación considera el diario de esa operación y el contenido que quedó en cuarentena. Conserva una instalación nueva que se haya creado en la ruta original. Si aparecen archivos no registrados, conserva la cuarentena para revisión.

## Conservar datos

Abre «Conservar y restaurar datos» antes de retirar la instalación. Selecciona categorías y una carpeta de respaldo nueva, externa a cualquier instalación de Studio. Guarda la huella del recibo. Usa esa ruta y huella para restaurar cada categoría en una instalación preparada con la categoría vacía. Exporta el almacén de modelos como conjunto para conservar capas compartidas. El recibo no forma parte del desinstalador y los respaldos externos se conservan.

## Dependencias y autenticidad

Los perfiles de Linux x86_64 y ARM64 incluyen paquetes Conda con SHA-256 e inventario por plataforma, y ruedas PyPI identificadas por URL y SHA-256 para CPython 3.12. Los catálogos de hardware y el entorno del navegador conservan sus límites documentados. La presencia de un candado no certifica la plataforma.

El ZIP lleva un manifiesto de integridad. Para verificar una firma Ed25519 separada, obtén la clave pública y verifica su huella a través de un canal independiente:

```bash
python3 -B tools/release_signature.py fingerprint editor-publica.pem
python3 -B tools/release_signature.py verify Ollama-Studio-3.8.2-RC2-Portable.zip editor-publica.pem release.sig --trusted-fingerprint HUELLA_SHA256
```

Una firma generada con una clave de laboratorio acredita el funcionamiento del proceso. La firma de publicación requiere una clave confiable del editor.
