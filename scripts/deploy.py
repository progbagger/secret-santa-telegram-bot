"""Одноэтапное обновление бота в доверенном checkout на сервере."""

import argparse
import fcntl
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,60}")
STOPPED = {"created", "exited", "dead"}


class DeployError(Exception):
    pass


def report(message: str) -> None:
    print(message, flush=True)


@dataclass(frozen=True, slots=True)
class BotContainer:
    id: str
    image: str
    status: str
    health: str
    restart_policy: str


class Deployment:
    def __init__(self, project: str, sha: str, state_directory: Path, lock_fd: int) -> None:
        self.project = project
        self.sha = sha
        self.lock_fd = lock_fd
        self.started_revision = state_directory / "started-revision"
        self.image_prefix = f"{project}-bot:"
        self.image = self.image_prefix + sha

    def run(
        self, *command: str, timeout: int = 30, allowed: tuple[int, ...] = (0,)
    ) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                command,
                env=os.environ | {"BOT_IMAGE": self.image},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                pass_fds=(self.lock_fd,),
                # Новые файлы в checkout копируются в образ, где их читает UID бота.
                umask=0o022 if command[:2] == ("git", "switch") else -1,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise DeployError(f"{' '.join(command[:2])}: превышено время ожидания") from None
        if result.returncode not in allowed:
            # Вывод Docker/Alembic может содержать значения окружения или данные бота.
            raise DeployError(f"{' '.join(command[:2])}: код выхода {result.returncode}")
        return result

    def compose(self, *args: str, timeout: int = 30) -> str:
        return self.run("docker", "compose", "--project-name", self.project, *args, timeout=timeout).stdout.strip()

    def is_ancestor(self, older: str, newer: str) -> bool:
        return self.run("git", "merge-base", "--is-ancestor", older, newer, allowed=(0, 1)).returncode == 0

    def containers(self) -> list[BotContainer]:
        ids = self.run(
            "docker",
            "ps",
            "--all",
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project={self.project}",
            "--filter",
            "label=com.docker.compose.service=bot",
        ).stdout.splitlines()
        if not ids:
            return []
        output = self.run(
            "docker",
            "container",
            "inspect",
            "--format",
            "{{.Id}} {{.Config.Image}} {{.State.Status}} "
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} "
            "{{if .HostConfig.RestartPolicy.Name}}{{.HostConfig.RestartPolicy.Name}}{{else}}no{{end}}",
            *ids,
        ).stdout
        return [BotContainer(*line.split()) for line in output.splitlines()]

    def deploy(self) -> None:
        if self.run("git", "status", "--porcelain").stdout:
            raise DeployError("В рабочем каталоге есть локальные изменения")
        journal = Path(".production/state.json")
        if journal.exists() and json.loads(journal.read_text())["trial"] is not None:
            raise DeployError("Сначала заверши пробную выкладку прежнего workflow")

        self.run("git", "fetch", "--no-tags", "origin", "refs/heads/main", timeout=120)
        kind = self.run("git", "cat-file", "-t", self.sha, allowed=(0, 128)).stdout.strip()
        if kind != "commit" or not self.is_ancestor(self.sha, "FETCH_HEAD"):
            raise DeployError("SHA не принадлежит origin/main")

        if self.started_revision.exists():
            started = self.started_revision.read_text().strip()
            if not SHA.fullmatch(started):
                raise DeployError("Некорректный SHA в состоянии деплоя")
            if started != self.sha and self.is_ancestor(self.sha, started):
                report(f"Пропущен устаревший SHA {self.sha}: уже начато обновление до {started}")
                return
            if not self.is_ancestor(started, self.sha):
                raise DeployError("Истории запрошенного SHA и последней попытки разошлись")

        previous = self.containers()
        if sum(container.status not in STOPPED for container in previous) > 1:
            raise DeployError("В проекте уже есть несколько активных контейнеров бота")
        for container in previous:
            if container.image == self.image and container.status == "running" and container.health == "healthy":
                if container.restart_policy != "unless-stopped":
                    self.run("docker", "update", "--restart", "unless-stopped", container.id)
                report(f"Версия {self.sha} уже работает")
                return
            previous_sha = container.image.removeprefix(self.image_prefix)
            if (
                container.image.startswith(self.image_prefix)
                and SHA.fullmatch(previous_sha)
                and previous_sha != self.sha
                and self.is_ancestor(self.sha, previous_sha)
            ):
                report(f"Пропущен устаревший SHA {self.sha}: есть более новая версия {previous_sha}")
                return

        if self.run("git", "cat-file", "-e", f"{self.sha}:scripts/deploy-ssh.py", allowed=(0, 128)).returncode != 0:
            raise DeployError("Этот SHA ещё не поддерживает деплой через systemd")
        self.run("git", "switch", "--detach", "--no-overwrite-ignore", self.sha)
        report(f"Сборка образа для {self.sha}")
        self.compose("build", "bot", timeout=900)
        self.compose("up", "--detach", "--wait", "--wait-timeout", "60", "--no-recreate", "postgres", timeout=90)

        temporary = self.started_revision.with_suffix(".tmp")
        temporary.write_text(f"{self.sha}\n")
        temporary.replace(self.started_revision)
        for container in previous:
            self.run("docker", "update", "--restart", "no", container.id)
            if container.status not in STOPPED:
                self.run("docker", "stop", "--time", "15", container.id)
        if any(container.status not in STOPPED for container in self.containers()):
            raise DeployError("Прежний poller не остановлен")

        if "proxy" in self.compose("config", "--services").splitlines():
            # На первом деплое Compose заменит proxy при изменении пути к bind mount.
            report("Проверка готовности прокси")
            self.compose("up", "--detach", "--no-deps", "--wait", "--wait-timeout", "60", "proxy", timeout=90)

        report("Применение миграций PostgreSQL")
        self.compose(
            "run",
            "--rm",
            "--no-deps",
            "--pull",
            "never",
            "-T",
            "--name",
            f"{self.project}-deploy-migrate",
            "migrate",
            timeout=300,
        )
        report("Запуск бота и проверка готовности")
        self.compose(
            "up",
            "--detach",
            "--no-build",
            "--no-deps",
            "--pull",
            "never",
            "--force-recreate",
            "--wait",
            "--wait-timeout",
            "90",
            "bot",
            timeout=120,
        )
        active = [container for container in self.containers() if container.status not in STOPPED]
        if len(active) != 1 or (active[0].image, active[0].status, active[0].health) != (
            self.image,
            "running",
            "healthy",
        ):
            raise DeployError("Собранный образ не запущен как единственный здоровый poller")
        self.run("docker", "update", "--restart", "unless-stopped", active[0].id)
        report(f"Версия {self.sha} развёрнута, бот готов")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="имя постоянного проекта Docker Compose")
    parser.add_argument("--state-directory", type=Path, default=Path(".production"))
    parser.add_argument("sha", help="полный SHA коммита из main")
    args = parser.parse_args()
    if not SHA.fullmatch(args.sha) or not PROJECT.fullmatch(args.project):
        parser.error("Нужны полный SHA и корректное имя проекта Compose")

    os.umask(0o077)
    try:
        directory = args.state_directory
        directory.mkdir(mode=0o700, exist_ok=True)
        with (directory / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DeployError("Уже выполняется другая операция деплоя") from None
            Deployment(args.project, args.sha, directory, lock.fileno()).deploy()
    except DeployError as error:
        report(f"Ошибка деплоя: {error}")
        return 1
    except (OSError, ValueError, KeyError) as error:
        report(f"Ошибка окружения деплоя ({type(error).__name__})")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
