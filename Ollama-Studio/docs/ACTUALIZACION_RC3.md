# Actualizar a Ollama Studio 3.8.2 RC3

1. Detén la copia instalada y exporta las categorías que quieras conservar en un respaldo externo al programa.
2. Descomprime el ZIP de RC3 en una carpeta distinta. Desde esa distribución abre `ABRIR_INSTALADOR.sh`, selecciona el destino registrado y abre «Actualizar o volver a una generación anterior».
3. Selecciona el ZIP. El asistente verifica que el prefijo instalado se pueda reutilizar. Coteja la huella SHA-256 con la publicada por un canal de confianza y activa la generación. Al volver a iniciar, comprueba la versión y tus datos. Usa «Revertir actualización» desde el asistente de RC3 para recuperar la generación anterior.

El selector cambia después de comprobar la salud del candidato. La compatibilidad exige los mismos requisitos y candados de Conda y PyPI y las mismas referencias del motor. El inventario se contrasta con la plataforma, arquitectura, ruta y perfil de la instalación. Si existe un motor privado, también se comprueban su manifiesto y ejecutable. Para un cambio incompatible, prepara un destino independiente y restaura cada categoría en un destino vacío. Para migrar desde una copia 3.8.1 preparada, usa su recorrido específico.

Tras actualizar una instalación cuya base es RC2, para el siguiente mantenimiento abre el asistente desde la distribución RC3 o desde Studio con RC3 activo. La actualización por generaciones conserva la base original y sus iniciadores.

La huella SHA-256 y el manifiesto verifican integridad. La verificación Ed25519 con `tools/release_signature.py` se ejecuta por separado, con una clave pública y su huella obtenidas a través de un canal confiable. Este candidato local carece de una firma oficial de distribución. La [guía de RC2](CIERRE_RC2.md) conserva la sintaxis para la herramienta.
