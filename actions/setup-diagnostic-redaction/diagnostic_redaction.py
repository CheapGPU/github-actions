#!/usr/bin/env python3
"""Redact a diagnostic value before printing it or storing it in an artifact."""

import argparse
import atexit
import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path


class RedactionError(ValueError):
    """The diagnostic value was not published."""


_lock = threading.Lock()
_connection = _output = _process = None


def registered_secrets(environment):
    """Collect exact values already supplied to the caller's process."""
    return {
        value
        for name, value in environment.items()
        if value
        and (
            name == "AWS_SECRET_ACCESS_KEY"
            or re.search(r"(?:TOKEN|PASSWORD|SECRET|CREDENTIAL|API_KEY)$", name)
        )
    }


@atexit.register
def close():
    global _connection, _output, _process
    if _process is None:
        return
    _output.close()
    _connection.close()
    try:
        _process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        _process.kill()
        _process.wait()
    _connection = _output = _process = None


def _start():
    global _connection, _output, _process
    executable = os.environ.get("CHEAPGPU_DIAGNOSTIC_VECTOR")
    if not executable:
        raise RedactionError("diagnostic redaction tool is not installed")
    directory = Path(__file__).resolve().parent
    parent, child = socket.socketpair()
    try:
        with child:
            process = subprocess.Popen(
                [executable, "--config-yaml", str(directory / "diagnostic_redaction.yaml")],
                cwd=directory,
                stdin=child,
                stdout=child,
                stderr=subprocess.DEVNULL,
                # The engine receives registered values over stdin only.
                env={},
            )
    except OSError as error:
        parent.close()
        raise RedactionError(
            f"diagnostic redaction tool could not start (errno={error.errno})"
        ) from None
    # Bound the time a diagnostic reader waits for the Vector subprocess.
    parent.settimeout(10)
    _connection, _output, _process = parent, parent.makefile("rb"), process


def redact(value, *, secrets=(), decode_json=False):
    # Some tools emit a multi-line credential as separate physical lines.
    values = {line for item in secrets for line in [item, *item.splitlines()] if line}
    envelope = {
        "event": value,
        "secrets": sorted(values, key=len, reverse=True),
        "decode_json": decode_json,
    }
    with _lock:
        if _process is None:
            _start()
        try:
            _connection.sendall(json.dumps(envelope, ensure_ascii=False).encode("utf-8") + b"\n")
            response = _output.readline()
            if not response:
                raise EOFError()
            result = json.loads(response)
            if not isinstance(result, dict) or set(result) != {"event"}:
                raise ValueError("unexpected redaction envelope")
            return result["event"]
        except (OSError, ValueError, EOFError) as error:
            close()
            raise RedactionError(
                f"diagnostic redaction failed ({type(error).__name__}, errno={getattr(error, 'errno', None)})"
            ) from None


def write_text(source, secrets):
    for line in source:
        sys.stdout.write(redact(line.removesuffix("\n"), secrets=secrets, decode_json=True))
        if line.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()


def filter_text_input(secrets):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    try:
        write_text(sys.stdin, secrets)
    except RedactionError as error:
        print(error, file=sys.stderr, flush=True)
        # Keep reading after a policy failure so the producer can finish
        # cleanup and report its own exit instead of losing its output pipe.
        for _ in sys.stdin:
            pass
        return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", type=Path, help="read diagnostic text from a file or - for stdin")
    args = parser.parse_args()
    try:
        secrets = registered_secrets(os.environ)
        if args.text == Path("-"):
            sys.exit(filter_text_input(secrets))
        if args.text is not None:
            with args.text.open(encoding="utf-8", errors="replace") as source:
                write_text(source, secrets)
        else:
            for line in sys.stdin:
                print(json.dumps(redact(json.loads(line), secrets=secrets)), flush=True)
    except RedactionError as error:
        sys.exit(str(error))
    except (ValueError, OSError):
        sys.exit("diagnostic input could not be redacted")
