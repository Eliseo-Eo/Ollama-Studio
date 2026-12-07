"""Paquete pequeño y completo para tests de identidad, sin descargar dependencias."""
import hashlib
import json
from pathlib import Path
import shutil

from installation_identity import register_staged

SOURCE = Path(__file__).resolve().parents[1]
FILES = ('PORTABLE', 'VERSION', 'INSTALAR.sh', 'INICIAR.sh', 'DETENER.sh', 'DESINSTALAR.sh', 'portable_fallback.sh',
         'portable_runtime.py', 'installation_identity.py', 'portable_uninstall.py', 'runtime_setup.py',
         'release_activation.py', 'local_session.py', 'engine_profile.py', 'engine_control.py', 'process_limits.py', 'private_logs.py')


def prepared(root, *, runtime=False):
    staged = root.parent / (root.name + ' preparando')
    staged.mkdir(mode=0o700)
    files = []
    names = FILES
    if runtime:
        from tools.runtime_compatibility import LOCK_FILES, RUNTIME_FILES
        names = (*FILES, *RUNTIME_FILES, *sorted(LOCK_FILES))
    for name in names:
        source = SOURCE / name
        file = staged / name
        file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, file)
        file.chmod(0o755 if source.stat().st_mode & 0o111 else 0o644)
        data = file.read_bytes()
        files.append({'path': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                      'mode': oct(file.stat().st_mode & 0o777)})
    manifest = {'application': 'Ollama Studio', 'root_folder': 'Ollama-Studio',
                'version': (staged / 'VERSION').read_text().strip(), 'files': files}
    (staged / 'RELEASE.json').write_text(json.dumps(manifest))
    register_staged(staged, root, manifest)
    staged.rename(root)
    return manifest
