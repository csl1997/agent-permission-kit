"""Run repeated CLI cases through main() with the fixture's process state.

For serial unittest use only. Keep actual child processes for smoke tests,
audit hooks, interpreter options, terminals and potentially blocking FIFOs.
"""

import contextlib
import importlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch


def run_cli(script, *args, cwd, env, real=False, timeout=60, text=False, stdin=""):
    argv = list(map(str, (script, *args)))
    if real:
        return subprocess.run([sys.executable, "-B", *argv], cwd=cwd, env=env,
                              input=stdin if text else stdin.encode(), capture_output=True,
                              encoding="utf-8" if text else None, timeout=timeout)

    def installer(command, *, check):
        # Intercept only sync's Python dispatch. Run the exact installer and
        # preserve output ordering and bytes. Git still runs as a subprocess.
        if check or command[:2] != [sys.executable, "-B"]:
            raise AssertionError("Unexpected installer invocation")
        result = run_cli(*command[2:], cwd=Path.cwd(), env=dict(os.environ))
        sys.stdout.buffer.write(result.stdout)
        sys.stderr.buffer.write(result.stderr)
        return result

    with contextlib.ExitStack() as stack:
        enter = stack.enter_context
        enter(contextlib.chdir(cwd))
        enter(patch.dict(os.environ, env, clear=True))
        enter(patch.object(tempfile, "tempdir", None))
        enter(patch.object(sys, "path", [str(Path(script).parent), *sys.path]))
        enter(patch.object(sys, "argv", argv))
        enter(patch.object(sys, "dont_write_bytecode", True))
        for name, data in (("stdin", stdin.encode()), ("stdout", b""), ("stderr", b"")):
            stream = enter(io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", write_through=True))
            enter(patch.object(sys, name, stream))
        module = importlib.import_module(Path(script).stem)
        if not Path(module.__file__).samefile(script):
            raise AssertionError("Wrong CLI module")
        if module.__name__ == "sync":
            enter(patch.object(module, "subprocess", SimpleNamespace(run=installer)))
        try:
            status = module.main()
        except SystemExit as exc:
            status = exc.code
            if status is not None and not isinstance(status, int):
                print(status, file=sys.stderr)
                status = 1
        output = [stream.buffer.getvalue() for stream in (sys.stdout, sys.stderr)]
        if text:
            output = [data.decode().replace("\r\n", "\n") for data in output]
        return subprocess.CompletedProcess(argv, status or 0, *output)
