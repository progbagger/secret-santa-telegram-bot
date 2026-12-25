import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "send-release.sh"
SHA = "a" * 40
IMAGE = "sha256:" + "b" * 64


@pytest.mark.parametrize(
    ("arch", "declared_platform", "loaded_platform", "failure"),
    [
        ("arm64", None, "linux/amd64", "Для production нужен артефакт linux/arm64"),
        ("arm64", "linux/arm64", "linux/amd64", "Платформа образа linux/amd64"),
        ("amd64", "linux/arm64", "linux/arm64", "Для production нужен артефакт linux/amd64"),
        ("arm64", "linux/arm64", "linux/arm64", None),
        ("amd64", "linux/amd64", "linux/amd64", None),
    ],
)
def test_trial_connects_to_ssh_only_for_image_matching_production_architecture(
    tmp_path: Path, arch: str, declared_platform: str | None, loaded_platform: str, failure: str | None
) -> None:
    # arrange
    release = tmp_path / "release"
    release.mkdir()
    archive = b"image archive"
    (release / "image.tar.gz").write_bytes(archive)
    manifest = {"sha": SHA, "image": IMAGE, "archive_sha256": hashlib.sha256(archive).hexdigest()}
    if declared_platform is not None:
        manifest["platform"] = declared_platform
    (release / "release.json").write_text(json.dumps(manifest))

    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\ncase "$2" in\n  load) exit 0;;\n  inspect) printf "%s\\n" "$LOADED_PLATFORM";;\nesac\n'
    )
    docker.chmod(0o700)
    ssh = tmp_path / "ssh"
    ssh.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$RUNNER_TEMP/ssh.log"\n'
        'case "$*" in *"has-image"*) printf "present\\n";; esac\n'
    )
    ssh.chmod(0o700)
    environment = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "OPERATION": "trial",
        "GITHUB_RUN_ID": "101",
        "SOURCE_SHA": SHA,
        "PRODUCTION_ARCH": arch,
        "LOADED_PLATFORM": loaded_platform,
        "SSH_HOST": "example.org",
        "SSH_PORT": "22",
        "SSH_USER": "deploy",
        "SSH_KEY": "test-key",
        "SSH_KNOWN_HOSTS": "test-known-hosts",
        "DEPLOY_DIRECTORY": "/opt/apps/secret-santa-bot",
        "COMPOSE_PROJECT": "secret-santa-bot",
    }

    # act
    result = subprocess.run(["bash", str(SCRIPT)], env=environment, capture_output=True, text=True, timeout=10)

    # assert
    ssh_log = tmp_path / "ssh.log"
    if failure:
        assert result.returncode == 1
        assert failure in result.stderr
        assert not ssh_log.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert f"has-image {IMAGE}" in ssh_log.read_text()
        assert f"trial 101 {IMAGE}" in ssh_log.read_text()
