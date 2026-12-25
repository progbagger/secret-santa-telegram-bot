"""Управление пробным релизом в production. Запускается на сервере из доверенного checkout."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic, sleep
from typing import BinaryIO, Literal

IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
CHECKSUM = re.compile(r"[0-9a-f]{64}")
REVISION = re.compile(r"[A-Za-z0-9_]{1,32}")
TRIAL_ID = re.compile(r"[1-9][0-9]{0,19}")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,60}")


class DeployError(Exception):
    pass


def report(message: str) -> None:
    print(message, flush=True)


def run_docker(
    *args: str,
    image: str | None = None,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    timeout: int = 30,
    lock: int | None = None,
) -> str:
    env = os.environ | {"BOT_IMAGE": image} if image else None
    try:
        result = subprocess.run(
            ["docker", *args],
            env=env,
            stdin=stdin if stdin is not None else subprocess.DEVNULL,
            stdout=stdout if stdout is not None else subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=() if lock is None else (lock,),
            timeout=timeout,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        # Docker/Alembic могут вывести данные запроса или значения из окружения.
        raise DeployError(f"Docker: {args[0]}, код выхода {error.returncode}") from None
    except subprocess.TimeoutExpired:
        raise DeployError(f"Docker: {args[0]}, превышено время ожидания") from None
    return result.stdout.decode().strip() if stdout is None else ""


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@dataclass(frozen=True)
class Version:
    container: str
    image: str


@dataclass
class Trial:
    id: str
    candidate: Version
    before: str
    target: str
    rollback: str
    phase: Literal["starting", "ready", "confirming", "rolling_back"] = "starting"


class Deployment:
    def __init__(self, project: str, directory: Path, ready_timeout: int) -> None:
        self.project = project
        self.directory = directory
        self.ready_timeout = ready_timeout
        self.journal = directory / "state.json"
        self.migration_container = f"{project}-release-migrate"
        self.active: Version | None = None
        self.trial: Trial | None = None
        self.finished: dict[str, str] = {}
        self.lock_fd: int | None = None

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.directory.mkdir(mode=0o700, exist_ok=True)
        with (self.directory / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DeployError("Другой процесс уже управляет релизом") from None
            self.lock_fd = lock.fileno()
            if self.journal.exists():
                state = json.loads(self.journal.read_text())
                if state["project"] != self.project:
                    raise DeployError("Журнал принадлежит другому проекту Compose")
                self.active = Version(**state["active"])
                if (trial := state["trial"]) is not None:
                    self.trial = Trial(**(trial | {"candidate": Version(**trial["candidate"])}))
                self.finished = state["finished"]
            try:
                yield
            finally:
                self.lock_fd = None

    def save(self) -> None:
        if self.active is None:
            raise DeployError("Нет принятой версии")
        state = {
            "project": self.project,
            "active": asdict(self.active),
            "trial": asdict(self.trial) if self.trial else None,
            "finished": self.finished,
        }
        temporary = self.journal.with_suffix(".tmp")
        with temporary.open("w") as file:
            json.dump(state, file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.journal)
        sync_directory(self.directory)

    def docker(self, *args: str, stdin: BinaryIO | None = None, timeout: int = 30) -> str:
        # Docker удерживает блокировку, даже если SSH оборвётся раньше завершения команды.
        return run_docker(*args, stdin=stdin, timeout=timeout, lock=self.lock_fd)

    def compose(
        self,
        *args: str,
        image: str | None = None,
        stdout: BinaryIO | None = None,
        timeout: int = 30,
    ) -> str:
        return run_docker(
            "compose",
            "--project-name",
            self.project,
            *args,
            image=image,
            stdout=stdout,
            timeout=timeout,
            lock=self.lock_fd,
        )

    def bot_containers(self) -> list[str]:
        return self.docker(
            "ps",
            "--all",
            "--filter",
            f"label=com.docker.compose.project={self.project}",
            "--filter",
            "label=com.docker.compose.service=bot",
            "--format",
            "{{.Names}}",
        ).splitlines()

    def check_containers(self, *expected: Version) -> None:
        allowed = {version.container: version.image for version in expected}
        for name in self.bot_containers():
            image = self.docker("container", "inspect", "--format", "{{.Image}}", name)
            if allowed.get(name) != image:
                raise DeployError(f"В проекте найден неожиданный контейнер бота: {name}")

    def retain_image(self, image: str) -> None:
        self.docker("image", "tag", image, f"{self.project}-release:{image.removeprefix('sha256:')}")

    def adopt(self, image: str) -> None:
        if self.active is not None:
            raise DeployError("Работающая версия уже принята под управление")
        containers = self.bot_containers()
        if len(containers) != 1:
            raise DeployError("Для принятия под управление нужен ровно один контейнер бота")
        version = Version(containers[0], image)
        self.check_containers(version)
        self.wait_ready(version)
        revision = self.revision()
        self.retain_image(image)
        self.docker("update", "--restart", "unless-stopped", version.container)
        self.active = version
        self.save()
        report(f"Принята версия {image}, ревизия БД {revision}")

    def database(self, command: str, *args: str, stdout: BinaryIO | None = None, timeout: int = 30) -> str:
        return self.compose(
            "exec",
            "-T",
            "postgres",
            "sh",
            "-ec",
            'exec "$0" -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"',
            command,
            *args,
            stdout=stdout,
            timeout=timeout,
        )

    def revision(self) -> str:
        psql = ("-X", "-v", "ON_ERROR_STOP=1", "-At", "-c")
        if not self.database("psql", *psql, "SELECT to_regclass('alembic_version')"):
            return "base"
        revision = self.database("psql", *psql, "SELECT version_num FROM alembic_version")
        if not revision:
            return "base"
        if not REVISION.fullmatch(revision):
            raise DeployError("База должна иметь одну ревизию Alembic")
        return revision

    def target_revision(self, image: str) -> str:
        try:
            heads = self.compose(
                "run", "--rm", "-T", "--no-deps", "--pull", "never", "migrate", "alembic", "heads", image=image
            ).splitlines()
        except DeployError as error:
            raise DeployError(f"Не удалось определить ревизию образа: {error}") from None
        if len(heads) != 1 or not REVISION.fullmatch(heads[0].removesuffix(" (head)")):
            raise DeployError("Образ должен иметь одну головную ревизию Alembic")
        return heads[0].removesuffix(" (head)")

    def backup(self, trial_id: str) -> None:
        directory = self.directory / "backups"
        directory.mkdir(mode=0o700, exist_ok=True)
        backup = directory / f"{trial_id}.dump"
        temporary = backup.with_suffix(".partial")
        with temporary.open("wb") as file:
            self.database("pg_dump", "--format=custom", stdout=file, timeout=300)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(backup)
        sync_directory(directory)
        report(f"Дамп PostgreSQL сохранён: {backup}")

    def wait_ready(self, version: Version) -> None:
        deadline = monotonic() + self.ready_timeout
        while True:
            running, health = self.docker(
                "container",
                "inspect",
                "--format",
                "{{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                version.container,
            ).split()
            if running == "true" and health == "healthy":
                return
            if running != "true" or health in ("none", "unhealthy") or monotonic() >= deadline:
                raise DeployError(f"Контейнер {version.container} не готов (running={running}, health={health})")
            sleep(1)

    def stop(self, container: str) -> None:
        self.docker("update", "--restart", "no", container)
        self.docker("stop", "--time", "15", container)
        status = self.docker("container", "inspect", "--format", "{{.State.Status}}", container)
        if status not in ("created", "exited"):
            raise DeployError(f"Контейнер {container} не остановлен: {status}")

    def clear_migration(self) -> None:
        names = self.docker("ps", "--all", "--format", "{{.Names}}").splitlines()
        if self.migration_container in names:
            self.stop(self.migration_container)
            self.docker("rm", self.migration_container)

    def migrate(self, image: str, direction: str, revision: str) -> None:
        report(f"Alembic {direction} {revision}")
        self.compose(
            "run",
            "--detach",
            "-T",
            "--no-deps",
            "--pull",
            "never",
            "--name",
            self.migration_container,
            "migrate",
            "alembic",
            direction,
            revision,
            image=image,
        )
        if self.docker("wait", self.migration_container, timeout=300) != "0":
            raise DeployError(f"Alembic {direction} завершился с ошибкой")
        self.clear_migration()

    def start_trial(self, trial_id: str, image: str, checksum: str) -> None:
        active = self.active
        if active is None:
            raise DeployError("Сначала прими текущую работающую версию под управление (adopt)")
        if self.trial is not None:
            if self.trial.id == trial_id and self.trial.candidate.image == image and self.trial.phase == "ready":
                self.check_containers(active, self.trial.candidate)
                self.wait_ready(self.trial.candidate)
                report(f"Пробный запуск {trial_id} уже готов: {image}")
                return
            raise DeployError(f"Сначала заверши пробный запуск {self.trial.id} (этап: {self.trial.phase})")
        self.check_containers(active)
        self.wait_ready(active)
        if active.image == image:
            report(f"Образ уже подтверждён: {image}, ревизия БД {self.revision()}")
            return
        if trial_id in self.finished:
            raise DeployError(f"Пробный запуск {trial_id} уже завершён; начни новый запуск в Actions")

        self.load_image(image, checksum)
        platform = self.docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
        server_platform = self.docker("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
        if platform != server_platform:
            raise DeployError(f"Платформа образа {platform} не совпадает с платформой Docker {server_platform}")

        self.retain_image(image)
        before, target = self.revision(), self.target_revision(image)
        report(f"Пробный запуск {trial_id}: {active.image} → {image}; Alembic {before} → {target}")
        policy = json.loads(Path(__file__).with_name("migration-rollback.json").read_text())
        rollback = "compatible" if before == target else policy.get(f"{before}:{target}")
        if rollback not in ("compatible", "downgrade", "manual"):
            raise DeployError(f"Для перехода {before}:{target} не задана политика отката")
        candidate_name = f"{self.project}-release-bot"
        if candidate_name == active.container:
            candidate_name += "-next"
        self.backup(trial_id)
        self.trial = Trial(trial_id, Version(candidate_name, image), before, target, rollback)
        self.save()

        try:
            self.stop(active.container)
            if before != target:
                self.migrate(image, "upgrade", target)
            if self.revision() != target:
                raise DeployError("Ревизия после обновления не совпадает с целевой")
            self.compose(
                "run", "--detach", "-T", "--no-deps", "--pull", "never", "--name", candidate_name, "bot", image=image
            )
            self.check_containers(active, self.trial.candidate)
            self.wait_ready(self.trial.candidate)
            self.docker("update", "--restart", "unless-stopped", candidate_name)
            self.trial.phase = "ready"
            self.save()
        except DeployError as failure:
            report(f"Пробный запуск не удался: {failure}")
            try:
                self.finish(trial_id, "rollback")
            except DeployError as recovery:
                raise DeployError(f"Восстановление не удалось: {recovery}") from None
            raise DeployError("Предыдущая версия восстановлена после сбоя пробного запуска") from None

        report(f"Пробный запуск {trial_id} готов: {image}, Alembic {target}. Доступны подтверждение и откат.")

    def finish(self, trial_id: str, operation: Literal["confirm", "rollback"]) -> None:
        active, trial = self.active, self.trial
        if self.finished.get(trial_id) == operation:
            report(f"Операция {operation} для {trial_id} уже завершена")
            return
        if active is None or trial is None or trial.id != trial_id:
            raise DeployError(f"Нет незавершённого пробного запуска с ID {trial_id}")
        self.check_containers(active, trial.candidate)
        if operation == "confirm":
            self.confirm(active, trial)
        else:
            self.rollback(active, trial)
        self.finished[trial.id] = operation
        self.trial = None
        self.save()

    def confirm(self, active: Version, trial: Trial) -> None:
        if trial.phase not in ("ready", "confirming"):
            raise DeployError(f"Нельзя подтвердить релиз на этапе {trial.phase}")
        self.wait_ready(trial.candidate)
        if self.revision() != trial.target:
            raise DeployError("Ревизия БД изменилась после пробного запуска")
        trial.phase = "confirming"
        self.save()
        if active.container in self.bot_containers():
            self.stop(active.container)
            self.docker("rm", active.container)
        self.active = trial.candidate
        report(f"Подтверждён {trial.id}: {trial.candidate.image}, Alembic {trial.target}")

    def rollback(self, active: Version, trial: Trial) -> None:
        if trial.phase == "confirming":
            raise DeployError("Подтверждение уже началось; заверши его повторным confirm")
        trial.phase = "rolling_back"
        self.save()
        candidate_present = trial.candidate.container in self.bot_containers()
        if candidate_present:
            self.stop(trial.candidate.container)
        self.clear_migration()

        revision = self.revision()
        if revision != trial.before:
            if revision != trial.target or trial.rollback == "manual":
                raise DeployError(
                    f"Ревизия {revision}; требуется ручное восстановление до {trial.before}. Дамп не применялся."
                )
            if trial.rollback == "downgrade":
                self.migrate(trial.candidate.image, "downgrade", trial.before)
                revision = self.revision()
                if revision != trial.before:
                    raise DeployError(f"Ожидалась ревизия {trial.before}, получена {revision}")

        self.docker("start", active.container)
        self.wait_ready(active)
        self.docker("update", "--restart", "unless-stopped", active.container)
        if candidate_present:
            self.docker("rm", trial.candidate.container)
        report(f"Откат {trial.id} завершён: {active.image}, Alembic {revision}")

    def image_exists(self, image: str) -> bool:
        return image in self.docker("image", "ls", "--all", "--no-trunc", "--quiet").splitlines()

    def load_image(self, image: str, checksum: str) -> None:
        if self.image_exists(image):
            return
        with TemporaryFile(dir=self.directory) as archive:
            shutil.copyfileobj(sys.stdin.buffer, archive)
            archive.seek(0)
            if hashlib.file_digest(archive, "sha256").hexdigest() != checksum:
                raise DeployError("Контрольная сумма архива образа не совпала")
            archive.seek(0)
            self.docker("image", "load", stdin=archive, timeout=300)
        if not self.image_exists(image):
            raise DeployError(f"Архив не содержит ожидаемый образ {image}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="имя постоянного проекта Docker Compose")
    parser.add_argument("--ready-timeout", type=int, default=75, help="секунды ожидания готовности polling")
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser("adopt").add_argument("image")
    operations.add_parser("has-image").add_argument("image")
    trial_parser = operations.add_parser("trial")
    trial_parser.add_argument("trial_id")
    trial_parser.add_argument("image")
    trial_parser.add_argument("checksum")
    operations.add_parser("confirm").add_argument("trial_id")
    operations.add_parser("rollback").add_argument("trial_id")
    args = parser.parse_args()

    if not PROJECT.fullmatch(args.project) or args.ready_timeout < 1:
        parser.error("Неверное имя проекта или время ожидания")
    if hasattr(args, "image") and not IMAGE_ID.fullmatch(args.image):
        parser.error("Требуется полное значение sha256:… для образа")
    if hasattr(args, "trial_id") and not TRIAL_ID.fullmatch(args.trial_id):
        parser.error("ID пробного запуска — числовой ID запуска Actions")
    if args.operation == "trial" and not CHECKSUM.fullmatch(args.checksum):
        parser.error("Требуется SHA-256 архива образа")

    os.umask(0o077)
    deployment = Deployment(args.project, Path(".production"), args.ready_timeout)
    try:
        if args.operation == "has-image":
            report("present" if deployment.image_exists(args.image) else "missing")
            return 0
        with deployment.locked():
            if args.operation == "adopt":
                deployment.adopt(args.image)
            elif args.operation == "trial":
                deployment.start_trial(args.trial_id, args.image, args.checksum)
            else:
                deployment.finish(args.trial_id, args.operation)
    except DeployError as error:
        report(f"Ошибка: {error}")
        return 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        report(f"Ошибка журнала или окружения ({type(error).__name__}); проверь состояние на сервере")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
