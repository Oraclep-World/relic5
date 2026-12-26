"""bin/relic5-auto, the scan step only: which folders it hands to relic-scan, and that an empty or missing one is loud."""
import os
import pathlib
import subprocess

import pytest

AUTO = pathlib.Path(__file__).resolve().parent.parent / "bin" / "relic5-auto"


def run(tmp: pathlib.Path, roots: str | None, mode: int = 0o644) -> tuple[int, str, str]:
    home = tmp / "home"
    fake = home / ".local" / "bin" / "relic-scan"
    fake.parent.mkdir(parents=True)
    (home / "relic5" / "logs").mkdir(parents=True)
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >"$HOME/args"\necho said by the scan\nexit 9\n')   # 9: the run stops here
    fake.chmod(0o755)
    if roots is not None:
        conf = home / ".config" / "relic5" / "scan-roots.txt"
        conf.parent.mkdir(parents=True)
        conf.write_text(roots)
        conf.chmod(mode)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    r = subprocess.run([AUTO], env=env, capture_output=True, text=True, timeout=30)
    args = home / "args"
    return r.returncode, r.stdout, args.read_text() if args.exists() else "NOT CALLED"


def folder(p: pathlib.Path) -> str:
    (p / "project").mkdir(parents=True)
    (p / "project" / "a.jsonl").touch()
    return str(p)


@pytest.mark.parametrize("roots", [None, "", "# nothing yet\n\n"])
def test_without_a_root_in_the_list_nothing_changes(tmp_path: pathlib.Path, roots: str | None) -> None:
    rc, out, args = run(tmp_path, roots)
    assert args.splitlines() == ["run"] and rc == 1 and "step scan rc=9" in out and "said by the scan" in out


def test_every_root_is_handed_over_beside_the_home(tmp_path: pathlib.Path) -> None:
    a, b = folder(tmp_path / "old chats"), folder(tmp_path / "b*")
    folder(tmp_path / "bb")                                  # must not come in through the star
    assert run(tmp_path, f"# old\n{a}\n\n{b}")[2].splitlines() == ["run", "--root", str(tmp_path / "home"), "--root", a, "--root", b]


@pytest.mark.parametrize("made", [False, True])
def test_one_root_without_transcripts_fails_before_the_scan(tmp_path: pathlib.Path, made: bool) -> None:
    bad = tmp_path / "bad"
    if made:
        bad.mkdir()
    rc, out, args = run(tmp_path, f"{folder(tmp_path / 'good')}\n{bad}\n")
    assert args == "NOT CALLED" and rc == 1 and "step scan rc=1" in out and f"no transcripts under {bad}" in out


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_a_list_that_cannot_be_read_fails(tmp_path: pathlib.Path) -> None:
    rc, out, args = run(tmp_path, folder(tmp_path / "a"), mode=0o000)
    assert args == "NOT CALLED" and rc == 1 and "step scan rc=1" in out
