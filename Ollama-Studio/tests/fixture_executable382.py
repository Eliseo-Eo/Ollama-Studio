"""Execute a trusted Python fixture even when the interpreter path contains spaces."""
import shlex
import sys


def python_fixture(body):
    launcher = "'''exec' " + shlex.quote(sys.executable) + " \"$0\" \"$@\" # '''\n"
    return '#!/bin/sh\n' + launcher + body
