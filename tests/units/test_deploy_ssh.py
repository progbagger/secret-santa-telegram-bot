import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40


@pytest.mark.parametrize(
    "original_command", ["", "trial", f"deploy {SHA[:7]}", f"deploy {SHA} extra", f"deploy\t{SHA}", "shell"]
)
def test_ssh_forced_command_rejects_requests_other_than_deploy_with_a_full_sha(
    original_command: str, tmp_path: Path
) -> None:
    # arrange
    environment = os.environ | {"SSH_ORIGINAL_COMMAND": original_command}

    # act
    result = subprocess.run(
        [sys.executable, "-I", ROOT / "scripts/deploy-ssh.py", "request"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=5,
    )

    # assert
    assert result.returncode == 1
    assert result.stderr.strip() == "SSH-ключ разрешает только deploy с полным SHA"
