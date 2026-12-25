"""Ограниченная SSH-команда и вход для службы деплоя."""

import os
import re
import socket
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

ADDRESS = Path("/run/secret-santa-bot-deploy.sock")
COMMAND = re.compile(rb"deploy ([0-9a-f]{40})")
SHA = re.compile(rb"[0-9a-f]{40}\n")
OK = b"\0OK\n"
ERROR = b"\0ERROR\n"


def request(original_command: bytes) -> int:
    if not (command := COMMAND.fullmatch(original_command)):
        print("SSH-ключ разрешает только deploy с полным SHA", file=sys.stderr)
        return 1

    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(1500)
            connection.connect(str(ADDRESS))
            connection.sendall(command[1] + b"\n")
            connection.shutdown(socket.SHUT_WR)
            with connection.makefile("rb") as response:
                while line := response.readline(1024):
                    if line in (OK, ERROR):
                        return 0 if line == OK else 1
                    print(line.decode("utf-8", errors="replace").rstrip("\n"), flush=True)
    except OSError:
        pass
    print("Служба деплоя не вернула результат", file=sys.stderr)
    return 1


def serve(connection: socket.socket, command: tuple[str, ...]) -> int:
    def send(payload: bytes) -> None:
        # Потеря SSH-соединения не должна прерывать начатый деплой.
        with suppress(OSError):
            connection.sendall(payload)

    connection.settimeout(5)
    try:
        with connection.makefile("rb") as incoming:
            payload = incoming.read(42)
        if not SHA.fullmatch(payload):
            send("Нужен один полный SHA\n".encode())
            send(ERROR)
            return 1

        with subprocess.Popen(
            (*command, payload[:-1].decode("ascii")),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        ) as process:
            assert process.stdout is not None
            for line in process.stdout:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
                send(line)
            code = process.wait()
    except OSError:
        send("Не удалось запустить операцию деплоя\n".encode())
        send(ERROR)
        return 1

    send(OK if code == 0 else ERROR)
    return int(code != 0)


def main() -> int:
    match sys.argv[1:]:
        case ["request"]:
            return request(os.environb.get(b"SSH_ORIGINAL_COMMAND", b""))
        case ["serve"]:
            os.environ.clear()
            os.environ.update(
                {
                    "HOME": "/root",
                    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                    "DOCKER_HOST": "unix:///var/run/docker.sock",
                    "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_TERMINAL_PROMPT": "0",
                }
            )
            command = (
                "/usr/bin/python3.14",
                "-I",
                "/usr/local/libexec/secret-santa-bot-deploy.py",
                "--project",
                "secret-santa-telegram-bot",
                "--state-directory",
                "/var/lib/secret-santa-bot-deploy",
            )
            with socket.socket(fileno=0) as connection:
                return serve(connection, command)
        case _:
            return 2


if __name__ == "__main__":
    raise SystemExit(main())
