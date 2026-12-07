"""Canal heredado entre Studio y el supervisor del motor. Solo admite perfiles."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import socket
import stat
import threading
import uuid

from engine_profile import OPERATION, normalize_selection

PACKET = 8192


def receive(channel):
    raw = channel.recv(PACKET + 1)
    if not raw:
        raise EOFError('El supervisor del motor dejó de responder.')
    if len(raw) > PACKET:
        raise ValueError('El mensaje de cómputo supera el límite.')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('El mensaje de cómputo debe ser un objeto.')
    return data


def send(channel, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    if len(raw) > PACKET:
        raise ValueError('El mensaje de cómputo supera el límite.')
    channel.sendall(raw)


def request(value):
    if (set(value) != {'id', 'selection', 'persist'} or not isinstance(value['id'], str)
            or not OPERATION.fullmatch(value['id']) or type(value['persist']) is not bool):
        raise ValueError('Operación de cómputo inválida.')
    return value['id'], normalize_selection(value['selection']), value['persist']


class ComputeChannel:
    def __init__(self, channel):
        self.channel = channel
        channel.settimeout(150)
        self.lock = threading.Lock()

    @classmethod
    def inherited(cls, descriptor):
        channel = socket.socket(fileno=descriptor)
        channel.set_inheritable(False)
        if channel.family != socket.AF_UNIX or channel.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_SEQPACKET:
            channel.close()
            raise ValueError('No se recibió el canal privado de cómputo.')
        return cls(channel)

    def change(self, selection, *, persist, operation=None):
        operation = operation or uuid.uuid4().hex
        with self.lock:
            try:
                send(self.channel, {'id': operation, 'selection': selection, 'persist': persist})
                result = receive(self.channel)
                if result.get('id') != operation:
                    raise ValueError('La respuesta del supervisor no corresponde a esta operación.')
                return result
            except (OSError, EOFError, ValueError) as exc:
                self.channel.close()
                raise ValueError('Se perdió el canal privado. Reinicia Studio desde su iniciador.') from exc

    def close(self):
        self.channel.close()


@contextmanager
def engine_activity(run, *, exclusive):
    """Coordina el selector con el catálogo CLI abierto desde otra terminal."""
    if Path(run).is_symlink():
        raise ValueError('La carpeta privada de ejecución es un enlace.')
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(Path(run)/'engine-activity.lock', flags, 0o600), 'r+') as lock:
        meta = os.fstat(lock.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError('El bloqueo de cómputo no es privado.')
        try:
            fcntl.flock(lock, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('El motor está cambiando de perfil o hay una operación de modelos en terminal.') from None
        yield
