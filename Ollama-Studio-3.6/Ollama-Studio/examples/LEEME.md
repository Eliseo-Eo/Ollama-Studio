# Ejemplo: investigar y probar un bucle COBOL

`for_cobol.cob` contiene un programa de consola que cuenta del 1 al 5 mediante `PERFORM VARYING`. Su salida esperada es exactamente `1\n2\n3\n4\n5\n` (cada número en una línea, incluida la nueva línea final).

## Probar el recorrido completo desde Studio

1. Inicia Studio con `bash INICIAR.sh` y elige un modelo local.
2. Selecciona una carpeta propia de trabajo, distinta de la carpeta del código de Studio.
3. Comprueba las herramientas en **Preferencias → Internet y herramientas**.
4. Selecciona **Agente**. Activa **Web** para esta tarea si quieres investigar en Internet.
5. Envía esta instrucción:

> Investiga en la documentación oficial cómo se hace el equivalente de un for en GnuCOBOL. Lee la fuente, cita su enlace y crea ejemplos/contar.cob en formato libre. El programa debe imprimir del 1 al 5, uno por línea. Compílalo y ejecútalo con run_code; compara la salida con los cinco números y la nueva línea final. Si falla, corrígelo y repite la prueba. Indica por separado qué archivo creaste, si compiló, si se ejecutó y si su salida coincidió.

La búsqueda inicial necesita Internet. Si tienes la información y el modelo descargado, puedes crear y probar el ejemplo con **Web apagada**. También puedes copiar `for_cobol.cob` de este paquete dentro de tu proyecto, seleccionarlo desde **Archivos** y pedir que se pruebe con esa salida esperada.

## Qué se comprueba

El servidor compila una copia temporal de las fuentes y después ejecuta el binario en otro aislamiento, sin acceso a la red ni a tu carpeta personal. El original permanece en el proyecto. El detalle de la acción muestra compilación, ejecución y comparación de salida; comprobar sintaxis por sí solo no ejecuta el programa.

Un compilador ausente, una restricción de Bubblewrap, un error o un límite alcanzado se informa como tal. La aplicación no ejecuta el código sin aislamiento para evitar ese error. Este ejemplo cubre un programa de consola pequeño, no la instalación o la prueba de un sistema empresarial completo.

La entrega incluye pruebas automatizadas del flujo. Consulta **VERIFICACION.md**: en el entorno de preparación no estaba disponible GnuCOBOL y la ejecución real del ejemplo no se presenta como realizada.

Referencia del compilador: [Manual oficial de GnuCOBOL](https://gnucobol.sourceforge.io/doc/gnucobol.html).
