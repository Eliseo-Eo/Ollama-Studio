"""Compare a linked Conda prefix and PyPI versions with the locked platform profile."""
import argparse
import importlib.metadata
import json
from pathlib import Path
import re
import sys


def expected_packages(lock):
    expected = {}
    name = None
    for line in lock.read_text(encoding='utf-8').splitlines():
        if line.startswith('- name: '):
            name = line.removeprefix('- name: ')
        elif name and line.startswith('    sha256: '):
            sha = line.removeprefix('    sha256: ')
            if name in expected or not re.fullmatch(r'[0-9a-f]{64}', sha):
                raise ValueError('El candado contiene huellas inválidas.')
            expected[name] = sha
            name = None
    if not expected or name is not None:
        raise ValueError('El candado no contiene un inventario completo.')
    return expected


def verify(prefix, conda_lock, pypi_lock):
    conda = expected_packages(conda_lock)
    records = {}
    for file in (prefix/'conda-meta').glob('*.json'):
        entry = json.loads(file.read_text(encoding='utf-8'))
        records[entry['name']] = entry['sha256']
    if records != conda:
        names = sorted(key for key in records.keys() | conda.keys() if records.get(key) != conda.get(key))
        raise ValueError('El entorno Conda difiere del candado en: ' + ', '.join(names[:12]))
    pypi = 0
    for line in pypi_lock.read_text(encoding='utf-8').splitlines():
        if not line or line.startswith('#'):
            continue
        wheel = re.fullmatch(r'([\w.-]+) @ https://files\.pythonhosted\.org/\S+/[^/]+?-(\d[^-]*)-[^/]+\.whl --hash=sha256:[0-9a-f]{64}', line)
        if not wheel or importlib.metadata.version(wheel[1]) != wheel[2]:
            raise ValueError('Una rueda instalada difiere de la fijada para el buscador.')
        pypi += 1
    return {'conda':len(records), 'python_wheels':pypi}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('conda', type=Path)
    parser.add_argument('pypi', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(Path(sys.prefix), args.conda, args.pypi),ensure_ascii=False))
    except (OSError, ValueError, KeyError, importlib.metadata.PackageNotFoundError) as exc:
        parser.exit(2, f'{exc}\n')


if __name__ == '__main__':
    main()
