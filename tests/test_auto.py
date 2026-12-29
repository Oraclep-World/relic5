"""bin/relic5-auto run from a copy, with a made-up HOME and stand-ins that only write their name to a log."""
import os, shutil, subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAIN = ["scan", "extract", "push", "index", "embed"]


def stand_in(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def env(tmp_path):
    home, app, log = tmp_path / "home", tmp_path / "app", tmp_path / "steps.log"
    (home / "relic5/logs").mkdir(parents=True)
    (app / "bin").mkdir(parents=True)
    shutil.copy(os.path.join(REPO, "bin/relic5-auto"), app / "bin/relic5-auto")
    say = 'echo {} >>"$STEPS_LOG"'
    # $HOME/.local/bin is first on the script's PATH, so these win over anything installed
    stand_in(home / ".local/bin/relic-scan", say.format("scan"))
    stand_in(home / ".local/bin/relic-extract", say.format("extract"))
    stand_in(home / ".local/bin/relic5", say.format("index"))
    stand_in(app / "bin/relic5-push", say.format("push"))
    stand_in(app / ".venv/bin/relic5", say.format("embed"))
    e = {k: v for k, v in os.environ.items() if not k.startswith("RELIC5_")}
    e.update(HOME=str(home), RELIC5_AUTO_LOCK=str(tmp_path / "auto.lock"), STEPS_LOG=str(log))
    return tmp_path, app, log, e


def run(env, hook=None):
    tmp, app, log, e = env
    if hook is not None:
        e = dict(e, RELIC5_BEFORE_PUSH=str(hook))
    r = subprocess.run([str(app / "bin/relic5-auto")], env=e, capture_output=True, text=True, timeout=60)
    return r, log.read_text().split()


GO = 'echo go >"$RELIC5_BEFORE_PUSH_GO"\n'


def hook(path, end="exit 0"):
    return stand_in(path, 'echo before-push >>"$STEPS_LOG"\n' + GO + end)


@pytest.mark.parametrize("value", [None, ""], ids=["not-set", "empty"])
def test_without_hook(env, value):
    r, steps = run(env, value)
    assert r.returncode == 0, r.stdout + r.stderr
    assert steps == PLAIN


@pytest.mark.parametrize("name", ["hook", "a folder/the hook"], ids=["plain", "space-in-path"])
def test_hook_ok_stands_before_push(env, name):
    r, steps = run(env, hook(env[0] / name))
    assert r.returncode == 0, r.stdout + r.stderr
    assert steps == ["scan", "extract", "before-push", "push", "index", "embed"]


@pytest.mark.parametrize("end", ["exit 1", "exit 2", "kill -KILL $$", "kill -TERM $$"],
                         ids=["exit-1", "exit-2", "sigkill", "sigterm"])
def test_hook_failure_stops(env, end):
    r, steps = run(env, hook(env[0] / "hook", end))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "before-push failed: stop (nothing pushed)" in r.stdout
    assert steps == ["scan", "extract", "before-push"]


@pytest.mark.parametrize("kind", ["missing", "not-executable"])
def test_hook_that_cannot_run_stops(env, kind):
    path = env[0] / "hook"
    if kind == "not-executable":
        hook(path).chmod(0o644)
    r, steps = run(env, path)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "before-push failed: stop (nothing pushed)" in r.stdout
    assert steps == ["scan", "extract"]


@pytest.mark.parametrize("value", ["true", "ts", "bin/hook"])
def test_hook_must_be_a_full_path(env, value):
    r, steps = run(env, value)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "before-push failed: stop (nothing pushed)" in r.stdout
    assert steps == ["scan", "extract"]


@pytest.mark.parametrize("body", ["", "\n", "# only a comment\n", "#!/bin/sh\n", "#!/usr/bin/python3\n", "#!/bin/sh\nexit 0\n",
                                  "#!/bin/sh\necho no >\"$RELIC5_BEFORE_PUSH_GO\"\n"],
                         ids=["empty", "line-end", "comment", "cut-sh", "cut-python", "says-nothing", "says-no"])
def test_hook_that_does_not_say_go_stops(env, body):
    path = env[0] / "hook"
    path.write_text(body)
    path.chmod(0o755)
    r, steps = run(env, path)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "before-push failed: stop (nothing pushed)" in r.stdout
    assert steps == ["scan", "extract"]


def test_answer_file_is_gone_afterwards(env):
    tmp = env[0] / "tmp"
    tmp.mkdir()
    r, steps = run((*env[:3], dict(env[3], TMPDIR=str(tmp))), hook(env[0] / "hook"))
    assert r.returncode == 0 and "push" in steps
    assert list(tmp.iterdir()) == []
