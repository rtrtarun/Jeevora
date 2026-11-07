import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "scripts" / "deploy.sh"


@pytest.fixture
def host(tmp_path: Path) -> dict[str, object]:
    """A fake `just` that records its calls and fails `prod-deploy` for the tag named in FAIL_TAG."""
    log = tmp_path / "calls.log"
    fake = tmp_path / "bin" / "just"
    fake.parent.mkdir()
    fake.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$* TAG=$TAG" >> "$CALLS"\n'
        '[ "$1" = prod-deploy ] && [ "$TAG" = "${FAIL_TAG:-}" ] && exit 1\n'
        '[ "$1" = prod-rollback ] && [ -n "${FAIL_ROLLBACK:-}" ] && exit 1\n'
        "exit 0\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}", "CALLS": str(log),
           "DEPLOY_STATE_FILE": str(tmp_path / "state")}  # fmt: skip
    return {"env": env, "log": log, "state": tmp_path / "state"}


def _run(host: dict[str, object], *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {**host["env"], **extra}  # type: ignore[dict-item]
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True)


def test_a_good_release_is_recorded(host: dict[str, object]) -> None:
    result = _run(host, "1.2.0", "jeevora.example.org")
    assert result.returncode == 0
    assert Path(str(host["state"])).read_text().strip() == "1.2.0"
    assert "prod-deploy jeevora.example.org TAG=1.2.0" in Path(str(host["log"])).read_text()


def test_a_failed_smoke_test_rolls_back_to_the_previous_release(host: dict[str, object]) -> None:
    assert _run(host, "1.0.0", "h.example.org").returncode == 0
    result = _run(host, "1.1.0", "h.example.org", FAIL_TAG="1.1.0")
    assert result.returncode == 1
    assert "prod-rollback 1.0.0 h.example.org" in Path(str(host["log"])).read_text()
    assert Path(str(host["state"])).read_text().strip() == "1.0.0"  # still the release that works


def test_a_failed_first_release_has_nothing_to_roll_back_to(host: dict[str, object]) -> None:
    result = _run(host, "1.0.0", "h.example.org", FAIL_TAG="1.0.0")
    assert result.returncode == 1 and "prod-rollback" not in Path(str(host["log"])).read_text()


def test_a_failed_rollback_is_reported_distinctly(host: dict[str, object]) -> None:
    assert _run(host, "1.0.0", "h.example.org").returncode == 0
    assert _run(host, "1.1.0", "h.example.org", FAIL_TAG="1.1.0", FAIL_ROLLBACK="1").returncode == 3


@pytest.mark.parametrize(("tag", "name"), [("1.0;rm", "h.example.org"), ("1.0", "h.example.org;id"), ("$(id)", "h")])
def test_unsafe_arguments_are_refused_before_anything_runs(host: dict[str, object], tag: str, name: str) -> None:
    result = _run(host, tag, name)
    assert result.returncode == 2 and not Path(str(host["log"])).exists()
