import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "select-release.sh"
SHA = "a" * 40
GREEN_CI = {"head_sha": SHA, "event": "pull_request", "conclusion": "success"}


@pytest.mark.parametrize(
    ("pull_request_overrides", "workflow_runs", "expected"),
    [
        ({}, [GREEN_CI], 0),
        ({"state": "closed"}, [GREEN_CI], 1),
        ({"base": {"ref": "develop"}}, [GREEN_CI], 1),
        ({"head": {"sha": "b" * 40}}, [GREEN_CI], 1),
        ({}, [], 1),
        ({}, [GREEN_CI | {"head_sha": "b" * 40}], 1),
        ({}, [GREEN_CI | {"conclusion": "failure"}], 1),
        ({}, [GREEN_CI | {"event": "push"}], 1),
    ],
    ids=["no-review", "closed", "wrong-base", "stale-head", "no-run", "other-sha", "failed-ci", "not-pr-ci"],
)
def test_trial_requires_open_pr_and_green_ci_for_its_current_sha(
    tmp_path: Path, pull_request_overrides: dict[str, object], workflow_runs: list[dict[str, str]], expected: int
) -> None:
    # arrange
    response = {
        "state": "open",
        "base": {"ref": "main"},
        "head": {"sha": SHA},
    } | pull_request_overrides
    fake = tmp_path / "gh"
    fake.write_text(
        '#!/bin/sh\ncase "$2" in\n  */pulls/12) printf "%s\\n" "$FAKE_PR";;\n  *) printf "%s\\n" "$FAKE_CI";;\nesac\n'
    )
    fake.chmod(0o700)
    environment = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_REPOSITORY": "example/secret-santa-bot",
        "OPERATION": "trial",
        "PR_NUMBER": "12",
        "TRIAL_ID": "",
        "SOURCE_SHA": SHA,
        "FAKE_PR": json.dumps(response),
        "FAKE_CI": json.dumps({"workflow_runs": workflow_runs}),
    }

    # act
    result = subprocess.run(["bash", str(SCRIPT)], env=environment, capture_output=True, text=True, timeout=10)

    # assert
    assert result.returncode == expected, result.stderr


@pytest.mark.parametrize(("arch", "available"), [("arm64", True), ("amd64", True), ("amd64", False)])
def test_main_trial_selects_artifact_for_requested_arch(tmp_path: Path, arch: str, available: bool) -> None:
    # arrange
    fake = tmp_path / "gh"
    fake.write_text(
        '#!/bin/sh\ncase "$2" in\n'
        '  */workflows/*/runs\\?*) printf "%s\\n" "$FAKE_RUNS";;\n'
        '  */100/artifacts\\?name=release-1) printf "true\\n";;\n'
        '  */101/artifacts\\?name=release-"$TARGET_ARCH"-1) printf "%s\\n" "$ARTIFACT_AVAILABLE";;\n'
        '  */101/artifacts\\?name=release-*-1) printf "true\\n";;\n'
        '  */artifacts\\?*) printf "false\\n";;\n'
        "esac\n"
    )
    fake.chmod(0o700)
    runs = [
        {"id": run, "head_sha": SHA, "head_branch": "main", "event": "push", "conclusion": "success", "run_attempt": 1}
        for run in (100, 101)
    ]
    output = tmp_path / "outputs"
    environment = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "example/secret-santa-bot",
        "GITHUB_OUTPUT": str(output),
        "OPERATION": "trial",
        "PR_NUMBER": "",
        "TRIAL_ID": "",
        "SOURCE_SHA": SHA,
        "FAKE_RUNS": json.dumps({"workflow_runs": runs}),
        "TARGET_ARCH": arch,
        "ARTIFACT_AVAILABLE": "true" if available else "false",
    }

    # act
    result = subprocess.run(["bash", str(SCRIPT), arch], env=environment, capture_output=True, text=True, timeout=10)

    # assert
    if available:
        assert result.returncode == 0, result.stderr
        assert output.read_text() == f"release_run=101\nimage_artifact=release-{arch}-1\n"
    else:
        assert result.returncode == 1
        assert f"артефакт {arch}" in result.stderr
        assert not output.exists()
