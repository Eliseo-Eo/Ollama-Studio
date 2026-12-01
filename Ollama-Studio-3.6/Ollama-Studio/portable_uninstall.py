#!/usr/bin/env python3
"""Preview and remove only this private installation; never follow saved paths."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sys

from portable_runtime import (APP_ROOT, FolderLock, InstanceLock, PortableError, layout,
                              owned_process_records, process_identity, read_json, stop_instance)


def validate_root(root):
    raw = Path(root).absolute()
    if raw.is_symlink():
        raise PortableError('La carpeta de instalación es un enlace; no se elimina.')
    root = raw.resolve(strict=True)
    protected = {Path('/'), Path.home().resolve(), Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(), Path('/home'), Path('/tmp'),
                 Path('/var'), Path('/usr'), Path('/opt'), Path('/srv'),
                 Path('/etc'), Path('/workspace'), Path('/mnt'), Path('/media')}
    if root in protected or len(root.parts) < 3:
        raise PortableError('Esta ubicación no es una carpeta de aplicación válida para desinstalar.')
    for name in ('PORTABLE', 'INICIAR.sh', 'portable_runtime.py'):
        marker = root / name
        if marker.is_symlink() or not marker.is_file():
            raise PortableError('No se reconoce una copia completa de Ollama Studio en esta carpeta.')
    if (root / '.portable').is_symlink():
        raise PortableError('.portable es un enlace. No se seguirá ni eliminará su destino.')
    assert_no_mounts(root)
    return root


def assert_no_mounts(root):
    """Never recursively remove an external filesystem mounted inside the app."""
    try:
        lines = Path('/proc/self/mountinfo').read_text().splitlines()
    except OSError as exc:
        raise PortableError('No se pudo comprobar si hay discos montados dentro de la carpeta.') from exc
    for line in lines:
        fields = line.split()
        if len(fields) < 5:
            continue
        decoded = re.sub(r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), fields[4])
        mount = Path(decoded)
        if mount == root or mount.is_relative_to(root):
            raise PortableError('Hay un punto de montaje dentro de la aplicación. Desmóntalo antes de desinstalar: ' + str(mount))


def disk_usage_without_links(root):
    total = 0
    if not root.is_dir() or root.is_symlink():
        return total
    for directory, folders, files in os.walk(root, followlinks=False):
        folders[:] = [name for name in folders if not (Path(directory) / name).is_symlink()]
        for name in files:
            path = Path(directory) / name
            try:
                if not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                continue
    return total


def plan(root, *, keep_projects=False):
    root = validate_root(root)
    target = root / '.portable' if keep_projects else root
    return {
        'application': 'Ollama-Studio', 'root': str(root),
        'mode': 'keep-projects' if keep_projects else 'all',
        'remove': [str(target)] if target.exists() else [],
        'estimated_bytes': disk_usage_without_links(target),
        'keep': [str(root / 'projects'), 'Código de la aplicación'] if keep_projects else [],
        'never_remove': ['Proyectos externos', 'Ollama del sistema', 'Controladores GPU',
                         'Paquetes del sistema', 'Perfil del navegador'],
        'installation_manifest': read_json(root / '.portable/install-manifest.json'),
        'global_uninstall_commands': [],
    }


def running_with_root_marker(root):
    """Also detect incomplete state files; refuse deletion while a child lives."""
    found = []
    expected = b'STUDIO_PORTABLE_ROOT=' + os.fsencode(root)
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal() or int(proc.name) == os.getpid():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            environment = (proc / 'environ').read_bytes().split(b'\0')
            if expected in environment:
                found.append(int(proc.name))
        except OSError:
            continue
    return found


def remove_owned_tree(target):
    if not target.exists():
        return
    if target.is_symlink() or not target.is_dir():
        raise PortableError('El destino cambió; se conservó sin eliminar.')
    if not shutil.rmtree.avoids_symlink_attacks:
        raise PortableError('Este Python no admite eliminación protegida frente a enlaces.')
    original = target.stat()
    parent_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        now = os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
        if (original.st_dev, original.st_ino) != (now.st_dev, now.st_ino):
            raise PortableError('La carpeta cambió durante la operación; no se eliminó.')
        shutil.rmtree(target.name, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)


def uninstall(root, *, keep_projects=False):
    if os.geteuid() == 0:
        raise PortableError('Desinstala con el mismo usuario que instaló Studio, sin sudo.')
    root = validate_root(root)
    paths = layout(root, create=False)
    base = root / '.portable'
    guard = root / '.studio-uninstalling'
    if guard.is_symlink():
        raise PortableError('El marcador de desinstalación es un enlace inesperado.')
    if guard.exists():
        try:
            fields = guard.read_text().strip().split()
            if len(fields) != 2 or not all(field.isdecimal() for field in fields):
                raise ValueError()
            owner = process_identity(int(fields[0]))
            if owner and owner['start_ticks'] == fields[1]:
                raise PortableError('Otra desinstalación está activa para esta carpeta.')
            guard.unlink()
        except (OSError, ValueError) as exc:
            raise PortableError('No se pudo identificar el marcador de desinstalación pendiente; se conserva.') from exc
    # The guard is intentionally private to this root and blocks new bootstrap
    # or runtime invocations while we hold the installation's runtime lock.
    fd = os.open(guard, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    identity = process_identity(os.getpid())
    os.write(fd, (str(os.getpid()) + ' ' + identity['start_ticks'] + '\n').encode())
    os.close(fd)
    try:
        stop_instance(paths)
        remaining = running_with_root_marker(root)
        if remaining:
            raise PortableError('Hay procesos de esta copia sin cerrar. Ejecuta DETENER.sh antes de desinstalar. PID: ' + ', '.join(map(str, remaining)))
        assert_no_mounts(root)
        if base.is_dir():
            run = base / 'run'
            with InstanceLock(paths, allow_uninstall=True):
                # Recheck after the lock; no application can now claim readiness.
                state = read_json(run / 'instance.json')
                if owned_process_records(paths, state) or running_with_root_marker(root):
                    raise PortableError('Una tarea sigue activa. Se conserva la carpeta.')
                remove_owned_tree(base if keep_projects else root)
        elif not keep_projects:
            with FolderLock(paths, allow_uninstall=True):
                remove_owned_tree(root)
    finally:
        with contextlib.suppress(FileNotFoundError):
            guard.unlink()
    return {'removed': str(base if keep_projects else root), 'kept_projects': keep_projects}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Desinstalar únicamente esta copia de Ollama Studio, sin Internet ni sudo.')
    parser.add_argument('--preview', action='store_true', help='Mostrar el plan sin cambiar archivos ni detener procesos')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--all', action='store_true', help='Eliminar esta carpeta completa, incluidos modelos, conversaciones y proyectos internos')
    modes.add_argument('--keep-projects', action='store_true', help='Eliminar solo .portable; conservar código y projects/')
    parser.add_argument('--yes', action='store_true', help='Confirmación no interactiva; exige también --confirm-root con la ruta exacta')
    parser.add_argument('--confirm-root', help='Ruta absoluta exacta para confirmar una ejecución no interactiva')
    args = parser.parse_args(argv)
    try:
        proposal = plan(APP_ROOT, keep_projects=args.keep_projects)
        print(json.dumps(proposal, ensure_ascii=False, indent=2))
        if args.preview:
            return 0
        if args.yes:
            if args.confirm_root != str(APP_ROOT) or not (args.all or args.keep_projects):
                raise PortableError('--yes exige --all o --keep-projects y --confirm-root con la ruta exacta mostrada.')
        else:
            if not sys.stdin.isatty():
                raise PortableError('No se eliminó nada. Ejecuta en una terminal o usa --preview para revisar el plan.')
            if not args.all and not args.keep_projects:
                answer = input('\n1: conservar código/proyectos y borrar instalación privada\n2: borrar TODA esta carpeta, incluidos proyectos internos\n0: cancelar\nElige 1, 2 o 0: ').strip()
                if answer not in {'1', '2'}:
                    print('Cancelado. No se eliminó nada.')
                    return 0
                args.keep_projects = answer == '1'
                proposal = plan(APP_ROOT, keep_projects=args.keep_projects)
                print('\nSe eliminará: ' + ', '.join(proposal['remove']))
            answer = input('\nPara confirmar escribe el nombre de esta carpeta (' + APP_ROOT.name + '): ').strip()
            if answer != APP_ROOT.name:
                print('Cancelado. No se eliminó nada.')
                return 0
        result = uninstall(APP_ROOT, keep_projects=args.keep_projects)
        print('\nDesinstalación completada: ' + result['removed'])
        if args.keep_projects:
            print('Se conservaron el código y projects/. El próximo INICIAR.sh volverá a preparar las dependencias.')
        print('No se modificaron el Ollama del sistema, sus modelos, proyectos externos ni controladores GPU.')
        return 0
    except (OSError, PortableError, ValueError) as exc:
        print('Desinstalación detenida: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
