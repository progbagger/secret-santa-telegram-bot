import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "select-release.sh"
SHA = "a" * 40


@pytest.mark.parametrize(
    ("head", "reviews", "ci", "expected"),
    [
        (SHA, [{"state": "APPROVED", "commit": {"oid": SHA}}], True, 0),
        (SHA, [{"state": "APPROVED", "commit": {"oid": SHA}}], False, 1),
        (SHA, [{"state": "DISMISSED", "commit": {"oid": SHA}}], True, 1),
        (SHA, [{"state": "APPROVED", "commit": {"oid": "b" * 40}}], True, 1),
        ("b" * 40, [{"state": "APPROVED", "commit": {"oid": SHA}}], True, 1),
        (SHA, [{"state": "APPROVED", "commit": {"oid": SHA}}, {"state": "CHANGES_REQUESTED"}], True, 1),
    ],
)
def test_trial_requires_green_ci_and_current_commit_approval(
    tmp_path: Path, head: str, reviews: list[dict[str, object]], ci: bool, expected: int
) -> None:
    # arrange
    response = {
        "data": {
            "repository": {
                "pullRequest": {
                    "state": "OPEN",
                    "baseRefName": "main",
                    "headRefOid": head,
                    "reviewDecision": None,
                    "latestOpinionatedReviews": {"pageInfo": {"hasNextPage": False}, "nodes": reviews},
                }
            }
        }
    }
    fake = tmp_path / "gh"
    fake.write_text(
        '#!/bin/sh\ncase "$2" in\n  graphql) printf "%s\\n" "$FAKE_PR";;\n  *) printf "%s" "$FAKE_CI";;\nesac\n'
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
        "FAKE_CI": "true\n" if ci else "false\n",
    }

    # act
    result = subprocess.run(["bash", str(SCRIPT)], env=environment, capture_output=True, text=True, timeout=10)

    # assert
    assert result.returncode == expected, result.stderr
