"""Create a verified dedicated installation before running the private bootstrap."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools'), str(ROOT)]
from release_activation import active_code
from release_health import validate_release
from setup_target import destination, prepare


def main():
    parser = argparse.ArgumentParser(description='Instala en una carpeta dedicada y prueba cada servicio seleccionado.')
    parser.add_argument('--destino', required=True, help='Ruta absoluta de la carpeta padre')
    parser.add_argument('--sin-motor', action='store_true', help='Sólo entorno de Studio')
    parser.add_argument('--ocr', action='store_true')
    parser.add_argument('--developer-tools', action='store_true')
    parser.add_argument('--migrar-desde', help='Ruta de una 3.8.1 de origen preparada y detenida')
    options = parser.parse_args()
    try:
        target = destination(ROOT, options.destino)
        flag = threading.Event()
        prepare(ROOT, target, import_from=options.migrar_desde, cancel=flag)
        flags = []
        if options.ocr:
            flags.append('--ocr')
        if options.developer_tools:
            flags.append('--developer-tools')
        script = 'portable_bootstrap.sh' if options.sin_motor else 'INSTALAR.sh'
        subprocess.run(['/bin/bash', str(target/script), *flags], cwd=target, check=True)
        result = validate_release(active_code(target), target, engine=not options.sin_motor, cancel=flag)
        print(f"Instalación {result['version']} verificada en {target}.")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'La instalación no se completó: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
