"""Comprueba el contrato de los candados y el inventario del prefijo privado."""
import argparse
import importlib.metadata
import json
from pathlib import Path
import re
import sys


PLATFORMS = {'x86_64': 'linux-64', 'aarch64': 'linux-aarch64'}
_SHA = r'[0-9a-f]{64}'
_CONDA_HEADER = re.compile(
    rf'version: 1\nmetadata:\n  content_hash:\n    (?P<platform>linux-64|linux-aarch64): {_SHA}\n'
    r'  channels:\n  - url: https://conda.anaconda.org/conda-forge\n    used_env_vars: \[\]\n'
    r'  platforms:\n  - (?P=platform)\n  sources:\n  - portable-environment.txt\n'
)
_CONDA_PACKAGE = re.compile(
    r'- name: (?P<name>[\w.-]+)\n  version: (?P<version>"[^"\n]+")\n  manager: conda\n'
    r'  platform: (?P<platform>linux-64|linux-aarch64)\n  dependencies: (?P<depends>\{[^\n]*\})\n'
    r'  url: https://conda.anaconda.org/conda-forge/(?P<subdir>linux-64|linux-aarch64|noarch)/'
    r'(?P<archive>[A-Za-z0-9_.+\-]+\.(?:conda|tar\.bz2))\n'
    rf'  hash:\n    sha256: (?P<sha>{_SHA})\n  category: main\n  optional: false'
)
_WHEEL = re.compile(
    r'(?P<name>[\w.-]+) @ (?P<url>https://files\.pythonhosted\.org/packages/[a-f0-9/]+/'
    r'(?P<file>[A-Za-z0-9_.+\-]+\.whl)) --hash=sha256:(?P<sha>[0-9a-f]{64})'
)


def _lines(text):
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith('#')]


def conda_records(text, platform=None):
    """Lee la estructura explícita que genera el proyecto, sin un intérprete YAML."""
    document = '\n'.join(_lines(text))
    header, separator, content = document.partition('package:\n')
    match = _CONDA_HEADER.fullmatch(header)
    if not separator or not match or (platform is not None and platform != match['platform']):
        raise ValueError('La cabecera del candado Conda no corresponde a la plataforma.')
    target = match['platform']
    result = {}
    for value in re.split(r'\n(?=- name: )', content):
        record = _CONDA_PACKAGE.fullmatch(value)
        if not record or record['platform'] != target or record['subdir'] not in (target, 'noarch'):
            raise ValueError('Un paquete del candado Conda no tiene metadatos válidos para esta plataforma.')
        name = record['name']
        version = json.loads(record['version'])
        filename = record['archive']
        prefix = f'{name}-{version}-'
        if name in result or not filename.startswith(prefix):
            raise ValueError('El artefacto no coincide con el nombre y versión del paquete Conda.')
        extension = '.conda' if filename.endswith('.conda') else '.tar.bz2'
        build = filename.removeprefix(prefix).removesuffix(extension)
        depends = json.loads(record['depends'])
        if not build or not isinstance(depends, dict) or not all(isinstance(v, str) for v in depends.values()):
            raise ValueError('El candado Conda no declara un build y dependencias válidas.')
        result[name] = (version, build, record['subdir'], record['sha'])
    if 'python' not in result:
        raise ValueError('El candado Conda no incluye el intérprete privado.')
    return result


def wheel_records(text, platform=None):
    result = {}
    for line in _lines(text):
        record = _WHEEL.fullmatch(line)
        if not record:
            raise ValueError('El candado PyPI contiene una rueda sin procedencia o SHA-256 válido.')
        name = re.sub(r'[-_.]+', '-', record['name']).lower()
        parts = record['file'].removesuffix('.whl').split('-')
        if (len(parts) not in (5, 6) or re.sub(r'[-_.]+', '-', parts[0]).lower() != name
                or not re.fullmatch(r'\d[\w.+]*', parts[1]) or name in result):
            raise ValueError('La rueda fijada no coincide con su paquete declarado.')
        if platform and parts[-1] != 'any':
            architecture = 'x86_64' if platform == 'linux-64' else 'aarch64'
            if not all(tag.startswith('manylinux') and tag.endswith('_'+architecture)
                       for tag in parts[-1].split('.')):
                raise ValueError('La rueda de PyPI corresponde a otra arquitectura.')
        result[name] = (parts[1], record['url'], record['sha'])
    if 'ddgs' not in result:
        raise ValueError('El candado PyPI no incluye DDGS.')
    return result


def expected_packages(lock):
    return {name: record[-1] for name, record in conda_records(lock.read_text(encoding='utf-8')).items()}


def verify(prefix, conda_lock, pypi_lock):
    conda = conda_records(conda_lock.read_text(encoding='utf-8'))
    records = {}
    for file in (prefix/'conda-meta').glob('*.json'):
        if file.is_symlink():
            raise ValueError('El inventario Conda contiene un enlace.')
        entry = json.loads(file.read_text(encoding='utf-8'))
        name = entry['name']
        if name in records:
            raise ValueError('El inventario Conda contiene paquetes duplicados.')
        records[name] = (entry['version'], entry['build'], entry['subdir'], entry['sha256'])
    if records != conda:
        names = sorted(key for key in records.keys() | conda.keys() if records.get(key) != conda.get(key))
        raise ValueError('El entorno Conda difiere del candado en: ' + ', '.join(names[:12]))
    wheels = wheel_records(pypi_lock.read_text(encoding='utf-8'))
    for name, (version, url, sha) in wheels.items():
        dist = importlib.metadata.distribution(name)
        origin = json.loads(dist.read_text('direct_url.json') or '{}')
        hashes = (origin.get('archive_info') or {}).get('hashes') or {}
        if dist.version != version or origin.get('url') != url or hashes.get('sha256') != sha:
            raise ValueError('Una rueda instalada difiere de la fijada para el buscador: ' + name)
    return {'conda':len(records), 'python_wheels':len(wheels)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('conda', type=Path)
    parser.add_argument('pypi', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(Path(sys.prefix), args.conda, args.pypi),ensure_ascii=False))
    except (OSError, ValueError, KeyError, AttributeError, importlib.metadata.PackageNotFoundError) as exc:
        parser.exit(2, f'{exc}\n')


if __name__ == '__main__':
    main()
