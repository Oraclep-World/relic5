"""bin/relic5-push against a fake hub: ssh runs the command here with HOME = the hub's home; rsync is real."""
import os, subprocess

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_SSH = """#!/bin/sh
while [ "$1" = "-o" ] || [ "$1" = "-l" ]; do shift 2; done
shift   # host
export HOME="$FAKE_HUB_HOME"
cd "$HOME" && exec sh -c "$*"
"""


@pytest.fixture
def env(tmp_path):
    src, hub, fb = tmp_path / "extract", tmp_path / "hubhome", tmp_path / "fakebin"
    for d in (src / "text", src / "tools", src / "report", hub, fb):
        d.mkdir(parents=True)
    (src / "text/2026-10.parquet").write_bytes(b"x" * 1000)
    (src / "text/.2026-11.parquet.part").write_bytes(b"half")
    (src / "tools/2026-10.parquet").write_bytes(b"y" * 10)
    (src / "report/report.json").write_text("{}")
    (fb / "ssh").write_text(FAKE_SSH)
    (fb / "ssh").chmod(0o755)
    e = dict(os.environ, PATH=f"{fb}:{os.environ['PATH']}", FAKE_HUB_HOME=str(hub), RELIC5_SRC=str(src),
             RELIC5_HUB="hub", RELIC5_MACHINE="m5", RELIC5_GIT="0",
             RELIC5_NEW_MACHINE="1", RELIC5_MACHINE_FILE=str(tmp_path / "no-name-file"),
             RELIC5_EXCLUDE_SESSIONS_FILE=str(tmp_path / "no-exclude-file"),
             RELIC5_EXCLUDE_ROWS_FILE=str(tmp_path / "no-rows-file"),
             RELIC5_PUSH_STATE=str(tmp_path / "own-state"),
             RELIC5_PRIVATE_STAGE=str(tmp_path / "own-stage"))   # never this machine's cache or state folder   # never read the real exclude list   # never walk this machine's real ghq tree
    return src, hub, e


def push(e, *args):
    return subprocess.run([os.path.join(REPO, "bin/relic5-push"), *args], env=e, capture_output=True, text=True)


def test_push_streams_only(env):
    src, hub, e = env
    r = push(e)
    assert r.returncode == 0, r.stderr
    base = hub / "relic5/parts/m5"
    assert (base / "text/2026-10.parquet").stat().st_size == 1000
    assert (base / "tools/2026-10.parquet").exists()
    assert not (base / "report").exists()                       # derived reports stay home
    assert not (base / "text/.2026-11.parquet.part").exists()   # half-written part never sent
    assert os.path.getmtime(base / "text/2026-10.parquet") == pytest.approx(os.path.getmtime(src / "text/2026-10.parquet"), abs=1)
    assert "stream text     files=1" in r.stdout
    v = __import__("json").load(open(base / "_versions.json"))
    assert v["machine"] == "m5" and "relic-scan" in v and v["relic5-push"]
    # the stamp is the commit that last changed the script, not HEAD: identical copies installed at different
    # commits must not read as different versions (2026-10-24: eae351e, 039a4ee, a8e7f33 were one script)
    own = subprocess.run(["git", "-C", os.path.join(REPO, "bin"), "log", "-1", "--format=%h", "--", "relic5-push"],
                         capture_output=True, text=True).stdout.strip()
    assert v["relic5-push"] == own
    evs = [__import__("json").loads(l) for l in open(hub / "relic5/logs/jobs.jsonl")]
    assert [e["state"] for e in evs] == ["start", "done"] and evs[1]["unit"] == "bytes" and evs[1]["done"] > 0


def test_second_push_sends_nothing_and_never_deletes(env):
    src, hub, e = env
    push(e)
    (src / "tools/2026-10.parquet").unlink()
    r = push(e)
    assert r.returncode == 0
    assert "stream text     files=0" in r.stdout
    assert (hub / "relic5/parts/m5/tools/2026-10.parquet").exists()   # no --delete


def test_refuses_symlinked_target(env, tmp_path):
    src, hub, e = env
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (hub / "relic5/parts").mkdir(parents=True)
    os.symlink(elsewhere, hub / "relic5/parts/m5")
    r = push(e)
    assert r.returncode == 1 and "refuse" in r.stderr
    assert list(elsewhere.iterdir()) == []


def test_bad_machine_name(env):
    _, _, e = env
    assert push(dict(e, RELIC5_MACHINE="../x")).returncode == 2


def test_waits_for_extract_lock(env):
    src, _, e = env
    (src / ".lock").touch()
    holder = subprocess.Popen(["perl", "-MFcntl=:flock", "-e", 'open(F,"<",$ARGV[0]); flock(F,LOCK_EX); print "held\\n"; $|=1; sleep 30',
                               str(src / ".lock")], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline() == "held\n"
        r = push(e)
        assert r.returncode == 75 and "relic-extract is running" in r.stderr
    finally:
        holder.kill()
    assert push(e).returncode == 0


def test_local_hub_needs_no_ssh(env, tmp_path):
    src, _, e = env
    home = tmp_path / "selfhome"
    home.mkdir()
    e = dict(e, RELIC5_HUB="local", HOME=str(home), PATH="/usr/bin:/bin:/opt/homebrew/bin")   # no fake ssh on PATH
    r = push(e)
    assert r.returncode == 0, r.stderr
    assert (home / "relic5/parts/m5/text/2026-10.parquet").exists()


def test_an_http_hub_url_means_ssh_to_its_host(env):
    src, hub, e = env
    r = push(dict(e, RELIC5_HUB="http://hub:8795", RELIC5_HUB_USER="tester"))       # what relic-chain exports for its SYNC check
    assert r.returncode == 0, r.stderr
    assert "-> tester@hub:" in r.stdout and (hub / "relic5/parts/m5/text/2026-10.parquet").exists()


def test_a_loopback_hub_url_means_local(env, tmp_path):
    src, _, e = env
    home = tmp_path / "selfhome"
    home.mkdir()
    e = dict(e, RELIC5_HUB="http://127.0.0.1:8795", HOME=str(home), PATH="/usr/bin:/bin:/opt/homebrew/bin")   # no fake ssh on PATH
    r = push(e)
    assert r.returncode == 0, r.stderr
    assert "-> local:" in r.stdout and (home / "relic5/parts/m5/text/2026-10.parquet").exists()


def test_push_sends_the_chain_sync_line(env, tmp_path):
    src, hub, e = env
    log = tmp_path / "relic-chain.log"
    log.write_text("x\n2026-10-23 23:10:15 SYNC OK  text|868825 thinking|1 tools|2\nchain start\n")
    assert push(dict(e, RELIC5_CHAIN_LOG=str(log))).returncode == 0
    import json as _j
    assert _j.load(open(hub / "relic5/parts/m5/_sync.json"))["line"] == "2026-10-23 23:10:15 SYNC OK  text|868825 thinking|1 tools|2"


def test_extra_memory_root_gets_its_own_home(env, tmp_path):
    """RELIC5_MEMORY_ROOTS: another user's exported notes go to <parent>-<home>, never on top of this account's."""
    src, hub, e = env
    home, export = tmp_path / "me", tmp_path / "nat-export"
    for h, text in ((home / ".claude", "mine"), (export / ".claude", "nat's")):
        d = h / "projects/-opt-x/memory"
        d.mkdir(parents=True)
        (d / "note.md").write_text(text)
    r = push(dict(e, HOME=str(home), RELIC5_MEMORY_ROOTS=str(export / ".claude")))
    assert r.returncode == 0, r.stderr
    mem = hub / "relic5/parts/m5/memory"
    assert (mem / "claude/-opt-x/memory/note.md").read_text() == "mine"
    assert (mem / "nat-export-claude/-opt-x/memory/note.md").read_text() == "nat's"


def test_git_logs_of_every_ghq_repo(env, tmp_path):
    """Each repo of `ghq list` goes as one raw git log; a repo whose refs did not move is not read again."""
    src, hub, e = env
    root, fb = tmp_path / "ghq", tmp_path / "fakebin"
    repo = root / "github.com/acme/widget"
    repo.mkdir(parents=True)
    g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True,
                                  env=dict(os.environ, GIT_AUTHOR_DATE="2025-03-25T16:28:00+07:00", GIT_COMMITTER_DATE="2025-03-25T16:28:00+07:00"))
    g("init", "-q")
    g("-c", "user.name=Nat", "-c", "user.email=n@x", "commit", "-q", "--allow-empty", "-m",
      "Fix template paths\n\n🤖 Generated with [Claude Code](https://claude.ai/code)\n\nCo-Authored-By: Claude <noreply@anthropic.com>")
    (root / "github.com/acme/empty").mkdir(parents=True)   # not a repo: skipped, nothing sent
    (fb / "ghq").write_text(f"#!/bin/sh\n[ \"$1\" = root ] && echo {root} && exit 0\nprintf '%s\\n' {repo} {root}/github.com/acme/empty\n")
    (fb / "ghq").chmod(0o755)
    cache = tmp_path / "gitcache"
    e = dict(e, RELIC5_GIT="1", RELIC5_GIT_CACHE=str(cache))
    r = push(e)
    assert r.returncode == 0, r.stderr
    log = (hub / "relic5/parts/m5/git/github.com/acme/widget.log").read_text()
    h, author, _, name, _, subject, body = log.rstrip("\x1e\n").split("\x1f")
    assert len(h) == 40 and author == "2025-03-25T16:28:00+07:00" and name == "Nat" and subject == "Fix template paths"
    assert "Co-Authored-By: Claude" in body
    assert not list((hub / "relic5/parts/m5/git").rglob("*.refs")) and not (hub / "relic5/parts/m5/git/github.com/acme/empty.log").exists()
    assert "stream git" in r.stdout
    before = os.path.getmtime(cache / "github.com/acme/widget.log")
    os.utime(cache / ".stamp", (0, 0))   # due again, but the refs did not move
    assert push(e).returncode == 0
    assert os.path.getmtime(cache / "github.com/acme/widget.log") == before


def test_git_repo_paths_always_carry_the_host(env, tmp_path):
    """mba's ghq root is ~/Code/github.com: its repos still land as github.com/<org>/<repo>.log."""
    src, hub, e = env
    root, fb = tmp_path / "Code/github.com", tmp_path / "fakebin"
    repo = root / "acme/widget"
    repo.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=N", "-c", "user.email=n@x", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    (fb / "ghq").write_text(f"#!/bin/sh\n[ \"$1\" = root ] && echo {root} && exit 0\necho {repo}\n")
    (fb / "ghq").chmod(0o755)
    r = push(dict(e, RELIC5_GIT="1", RELIC5_GIT_CACHE=str(tmp_path / "c")))
    assert r.returncode == 0, r.stderr
    assert (hub / "relic5/parts/m5/git/github.com/acme/widget.log").exists()


def test_an_unknown_machine_name_is_refused_unless_new_on_purpose(env, tmp_path):
    """2026-10-25: a push run by hand on the Air took its hostname and opened parts/nats-macbook-air beside mba."""
    src, hub, e = env
    e = {k: v for k, v in e.items() if k not in ("RELIC5_NEW_MACHINE", "RELIC5_MACHINE")}
    r = push(e)
    assert r.returncode == 2 and "has no machine" in r.stderr and not (hub / "relic5/parts").exists()
    name = tmp_path / "machine"
    name.write_text("mba\n")
    e["RELIC5_MACHINE_FILE"] = str(name)
    assert push(e).returncode == 2                      # the name file names it, but mba is new to this hub too
    assert push(e | {"RELIC5_NEW_MACHINE": "1"}).returncode == 0 and (hub / "relic5/parts/mba/text").is_dir()
    r = push(e)                                         # known now: pushes without the flag
    assert r.returncode == 0, r.stderr


def test_private_team_never_leaves_the_machine(env, tmp_path):
    """relic5#9: rows, memory notes and git logs of a private team's repos are filtered out before they are sent."""
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    pq.write_table(pa.table({"sid": ["a", "b", "c"], "cat": ["oraclep-world-mobi-oracle", "oraclep-world-tinky-oracle", None],
                             "text": ["SECRET", "ok", "ok2"]}), src / "text/2026-10.parquet")
    (src / "tools/2026-10.parquet").unlink()
    home = tmp_path / "me"
    for proj, text in (("-home-x-Oraclep-World-mobi-oracle", "SECRET"), ("-home-x-Oraclep-World-tinky-oracle", "fine")):
        d = home / ".claude/projects" / proj / "memory"
        d.mkdir(parents=True)
        (d / "note.md").write_text(text)
    team = tmp_path / "private.yaml"
    team.write_text("name: private\nmembers: [mobi, newhouse]\n")
    e = dict(e, HOME=str(home), RELIC5_PRIVATE_TEAM=str(team), RELIC5_CONFIG="0", RELIC5_SCAN=str(tmp_path / "noscan"))
    r = push(e)
    assert r.returncode == 0, r.stderr
    assert "private: mobi-oracle newhouse-oracle (rows dropped this push: 1)" in r.stdout
    base = hub / "relic5/parts/m5"
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == ["ok", "ok2"]
    assert (base / "memory/claude/-home-x-Oraclep-World-tinky-oracle/memory/note.md").exists()
    assert not list((base / "memory").rglob("*mobi-oracle*"))
    # a named team file that cannot be read refuses the whole push (fail closed)
    assert push(dict(e, RELIC5_PRIVATE_TEAM=str(tmp_path / "gone.yaml"))).returncode == 2
    team.write_text("name: private\n")
    assert push(e).returncode == 2


def test_member_added_later_is_refiltered(env, tmp_path):
    """ferris on relic5#9: a house that joins the private team later must be filtered out of months already staged
    (the stage cache keyed only on the source's size + mtime, so those months went out unfiltered)."""
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    pq.write_table(pa.table({"sid": ["a", "b"], "cat": ["oraclep-world-mobi-oracle", "oraclep-world-tinky-oracle"],
                             "text": ["SECRET", "ok"]}), src / "text/2026-10.parquet")
    (src / "tools/2026-10.parquet").unlink()
    team = tmp_path / "private.yaml"
    team.write_text("members: [newhouse]\n")
    e = dict(e, HOME=str(tmp_path / "me"), RELIC5_PRIVATE_TEAM=str(team), RELIC5_CONFIG="0",
             RELIC5_SCAN=str(tmp_path / "noscan"), RELIC5_PRIVATE_STAGE=str(tmp_path / "stage"))
    assert push(e).returncode == 0
    team.write_text("members: [mobi, newhouse]\n")
    assert push(e).returncode == 0
    assert pq.read_table(hub / "relic5/parts/m5/text/2026-10.parquet").column("text").to_pylist() == ["ok"]


def test_excluded_session_never_leaves_the_machine(env, tmp_path):
    """relic5#12: a session listed in the exclude file is dropped from every stream part and meta/sessions.parquet,
    with or without a private team; a bad file refuses the push; the stage cache follows the list."""
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    bad, good = "11111111-2222-3333-4444-555555555555", "99999999-8888-7777-6666-555555555555"
    tbl = pa.table({"sid": [bad, good, good], "cat": ["x-a", "x-b-oracle", "x-b-oracle"], "text": ["s1", "k1", "k2"]})
    pq.write_table(tbl, src / "text/2026-10.parquet")
    (src / "tools/2026-10.parquet").unlink()
    scan = tmp_path / "scan"
    (scan / "meta").mkdir(parents=True)
    pq.write_table(pa.table({"sid": [bad, good], "cat": ["x-a", "x-b-oracle"]}), scan / "meta/sessions.parquet")
    ex = tmp_path / "ex.txt"
    ex.write_text(f"# synthetic\n\n{bad}  # trailing note\n")
    e = dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(scan), RELIC5_EXCLUDE_SESSIONS_FILE=str(ex),
             RELIC5_PRIVATE_STAGE=str(tmp_path / "stage"))
    r = push(e)
    assert r.returncode == 0, r.stderr
    base = hub / "relic5/parts/m5"
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == ["k1", "k2"]
    assert pq.read_table(base / "meta/sessions.parquet").column("sid").to_pylist() == [good]
    # combined with a private team: either condition drops the row
    team = tmp_path / "private.yaml"
    team.write_text("members: [b]\n")
    r = push(dict(e, RELIC5_PRIVATE_TEAM=str(team)))
    assert r.returncode == 0, r.stderr
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == []
    # list shrinks -> cached stage is rebuilt (the exclude list is part of the signature)
    ex.write_text("# nobody\n")
    assert push(e).returncode == 0
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == ["s1", "k1", "k2"]
    # missing file = no exclusions; present but invalid or unreadable = refuse
    assert push(dict(e, RELIC5_EXCLUDE_SESSIONS_FILE=str(tmp_path / "nope.txt"))).returncode == 0
    ex.write_text("not-a-uuid\n")
    assert push(e).returncode == 2
    ex.write_text(bad + "\n")
    ex.chmod(0)
    if os.geteuid() != 0:
        assert push(e).returncode == 2
    ex.chmod(0o644)


def test_excluded_rows_never_leave_the_machine(env, tmp_path):
    """A listed message is dropped with all its chunks from every stream; the rest of its chat, and the same key in
    another chat, stay. A bad file, a part without keys or a row that is nowhere refuses the push. Made-up data."""
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, b = "11111111-2222-3333-4444-555555555555", "99999999-8888-7777-6666-555555555555"
    k1, k2, k3 = "a1" * 16, "b2" * 16, "c3" * 16
    def part(stream, rows, month="2026-10"):
        pq.write_table(pa.table({"sid": [r[0] for r in rows], "msgkey": [r[1] for r in rows], "chunk": [r[2] for r in rows],
                                 "cat": ["x-b-oracle"] * len(rows), "text": [r[3] for r in rows]}), src / stream / f"{month}.parquet")
    part("text", [(a, k1, 0, "bad 0"), (a, k1, 1, "bad 1"), (a, k2, 0, "keep"), (b, k1, 0, "other chat"), (None, None, 0, "no key")])
    part("text", [(a, k3, 0, "old month")], "2026-09")
    part("tools", [(a, k1, 0, "bad tool"), (b, k3, 0, "tool")])
    scan = tmp_path / "scan"
    (scan / "meta").mkdir(parents=True)
    pq.write_table(pa.table({"sid": [a, b], "cat": ["x-b-oracle", "x-b-oracle"]}), scan / "meta/sessions.parquet")
    ex = tmp_path / "rows.txt"
    ex.write_text(f"# synthetic\n\n  {a.upper()}\t{k1.upper()}  # note\r\n")
    e = dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(scan), RELIC5_PRIVATE_STAGE=str(tmp_path / "stage"),
             RELIC5_EXCLUDE_ROWS_FILE=str(ex))
    base = hub / "relic5/parts/m5"
    def got(name): return pq.read_table(base / name).column("text").to_pylist()
    r = push(e)
    assert r.returncode == 0, r.stderr
    assert got("text/2026-10.parquet") == ["keep", "other chat", "no key"] and got("tools/2026-10.parquet") == ["tool"]
    assert got("text/2026-09.parquet") == ["old month"]
    assert pq.read_table(base / "meta/sessions.parquet").column("sid").to_pylist() == [a, b]   # the chat itself stays
    assert "excluded-rows: 1 (rows dropped this push: 3)" in r.stdout and k1 not in r.stdout + r.stderr
    assert push(e).returncode == 0                       # the reused stage copy still finds the row
    # one more row, in a month that was sent before: its copy is made anew and sent
    ex.write_text(f"{a} {k1}\n{a} {k3}\n")
    assert push(e).returncode == 0
    assert got("text/2026-09.parquet") == []
    # with the session list: either drops the row, and a listed row of a listed session is still found
    sess = tmp_path / "ex.txt"
    sess.write_text(a + "\n")
    assert push(dict(e, RELIC5_EXCLUDE_SESSIONS_FILE=str(sess))).returncode == 0
    assert got("text/2026-10.parquet") == ["other chat", "no key"]
    sess.write_text("# nobody\n")                         # off the list again: emptied first, then the file may go
    assert push(dict(e, RELIC5_EXCLUDE_SESSIONS_FILE=str(sess))).returncode == 0
    # the list is gone: refused, the row does not come back by itself
    ex.rename(tmp_path / "moved")
    r = push(e)
    assert r.returncode == 2 and "is gone" in r.stderr
    assert got("text/2026-09.parquet") == []
    # taken off the list: the row comes back
    ex.write_text("# nobody\n")
    assert push(e).returncode == 0
    assert got("text/2026-10.parquet")[:2] == ["bad 0", "bad 1"] and got("text/2026-09.parquet") == ["old month"]
    ex.unlink()
    assert push(e).returncode == 0                       # an emptied list may go
    # refuse, and send nothing: a row that is nowhere (first push and with a warm stage), bad lines, unreadable
    ex.write_text(f"{a} {k1}\n{a} {'d4' * 16}\n")
    for _ in range(2):
        r = push(e)
        assert r.returncode == 1 and "1 of 2 listed rows are in no part" in r.stderr and "d4d4" not in r.stderr
    assert got("text/2026-10.parquet")[0] == "bad 0"
    for line in (a, k1, f"{a} {k1[:-1]}", f"{a} {k1} x", f"{a}:{k1}"):
        ex.write_text(line + "\n")
        assert push(e).returncode == 2, line
    ex.write_text(f"{a} {k1}\n")
    ex.chmod(0)
    if os.geteuid() != 0:
        assert push(e).returncode == 2
    ex.chmod(0o644)
    # a part without message keys cannot be filtered by row
    pq.write_table(pa.table({"sid": [a], "cat": ["x-b-oracle"], "text": ["x"]}), src / "tools/2026-10.parquet")
    r = push(e)
    assert r.returncode == 1 and "cannot filter single rows" in r.stderr


@pytest.mark.parametrize("name", ["ROWS", "SESSIONS"])
def test_a_list_that_cannot_be_trusted_sends_nothing(env, tmp_path, name):
    """Each way in which a list is there but does not say what it should: refused at a FIRST push, no message on the hub."""
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, b, k = "11111111-2222-3333-4444-555555555555", "99999999-8888-7777-6666-555555555555", "a1" * 16
    var, listed = f"RELIC5_EXCLUDE_{name}_FILE", f"{a} {k}" if name == "ROWS" else a
    (src / "tools/2026-10.parquet").unlink()
    pq.write_table(pa.table({"sid": [a, b], "msgkey": [k, "b2" * 16], "cat": ["x", "x"], "text": ["bad", "keep"]}), src / "text/2026-10.parquet")
    lists = tmp_path / "lists"
    lists.mkdir()
    ex = lists / "list.txt"
    e = dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(tmp_path / "scan"), **{var: str(ex)})
    part = hub / "relic5/parts/m5/text/2026-10.parquet"
    def refused(why):
        r = push(e)
        assert r.returncode == 2 and why in r.stderr and not part.exists(), (why, r.returncode, r.stderr)
    ex.symlink_to(tmp_path / "nowhere")
    refused("empty or cannot be read")
    ex.unlink()
    ex.write_text("")
    refused("empty or cannot be read")
    ex.write_bytes(f"# old line ends\r{listed}\r".encode())
    refused("carriage return")
    ex.write_text(listed + "\n")
    ex.write_bytes(b"\0" * 70)                             # what a crash can leave: the right size, all zeros
    refused("NUL bytes")
    ex.write_bytes(b"# mine\n" + b"\0" * 70)
    refused("NUL bytes")
    # the list cannot be looked for: on the way up stands no folder that can be entered
    away = tmp_path / "away"
    (tmp_path / "deadlink").symlink_to(tmp_path / "nowhere")
    away.write_text("a file")
    here = e[var]
    for where in (tmp_path / "deadlink/list.txt", tmp_path / "deadlink/deeper/list.txt", away / "list.txt"):
        e[var] = str(where)
        refused("cannot look into")
    e[var] = here
    ex.write_text(listed + "\n")
    if os.geteuid() != 0:
        lists.chmod(0o600)
        refused("cannot look into")
        (lists / "sub").mkdir() if os.access(lists, os.X_OK) else None
        e[var] = str(lists / "sub/list.txt")
        refused("cannot look into")                          # closed further up
        e[var] = here
        lists.chmod(0o700)
    assert push(e).returncode == 0 and pq.read_table(part).column("text").to_pylist() == ["keep"]
    # the list emptied, then only a dry run, then the list gone: still refused
    ex.write_text("# nobody\n")
    assert push(e, "-n").returncode == 0
    ex.unlink()
    r = push(e)
    assert r.returncode == 2 and "is gone" in r.stderr
    assert pq.read_table(part).column("text").to_pylist() == ["keep"]


def test_the_first_list_after_an_unfiltered_push_is_sent(env, tmp_path):
    """The filtered copy must not look like the file the hub has: rsync skips on equal size and time."""
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, k = "11111111-2222-3333-4444-555555555555", "a1" * 16
    (src / "tools/2026-10.parquet").unlink()
    f = src / "text/2026-10.parquet"
    pq.write_table(pa.table({"sid": [a, a], "msgkey": [k, "b2" * 16], "cat": ["x", "x"], "text": ["bad", "keep"]}), f)
    os.utime(f, (1_700_000_000, 1_700_000_000))
    ex = tmp_path / "rows.txt"
    e = dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(tmp_path / "scan"), RELIC5_EXCLUDE_ROWS_FILE=str(ex))
    assert push(e).returncode == 0
    part = hub / "relic5/parts/m5/text/2026-10.parquet"
    assert int(part.stat().st_mtime) == 1_700_000_000
    ex.write_text(f"{a} {k}\n")
    assert push(e).returncode == 0
    assert pq.read_table(part).column("text").to_pylist() == ["keep"] and int(part.stat().st_mtime) != 1_700_000_000


def test_a_part_replaced_between_the_two_reads(env, tmp_path):
    """The extractor may write a part anew while the push looks at it: the mask must be the one of the rows that are written."""
    import sys
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, k, k2 = "11111111-2222-3333-4444-555555555555", "a1" * 16, "b2" * 16
    (src / "tools/2026-10.parquet").unlink()
    f, new = src / "text/2026-10.parquet", tmp_path / "new.parquet"
    def part(rows, to): pq.write_table(pa.table({"sid": [a, a], "msgkey": [r[0] for r in rows], "cat": ["x", "x"], "text": [r[1] for r in rows]}), to)
    part([(k, "bad"), (k2, "keep")], f)
    part([(k2, "keep"), (k, "bad")], new)                    # the same rows, the other way round
    ex, site = tmp_path / "rows.txt", tmp_path / "site"
    ex.write_text(f"{a} {k}\n")
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import os, shutil, pyarrow.parquet as pq\n"
        "real = pq.read_table\n"
        "def read_table(p, *a, **kw):\n"
        "    t = real(p, *a, **kw)\n"
        f"    if kw.get('columns') and os.path.exists({str(new)!r}): os.replace({str(new)!r}, p)\n"
        "    return t\n"
        "pq.read_table = read_table\n")
    r = push(dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(tmp_path / "scan"), RELIC5_EXCLUDE_ROWS_FILE=str(ex),
                  PYTHONPATH=str(site), RELIC5_PY=os.environ.get("RELIC5_PY", sys.executable)))
    assert r.returncode == 0, r.stderr
    assert not new.exists()                                   # it really was replaced in between
    assert pq.read_table(hub / "relic5/parts/m5/text/2026-10.parquet").column("text").to_pylist() == ["keep"]


def test_a_listed_message_with_a_new_key_in_a_replaced_part_refuses(env, tmp_path):
    """Found in the first look, under another key in the read that is written: that is not found, so nothing is sent."""
    import sys
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, k, k2 = "11111111-2222-3333-4444-555555555555", "a1" * 16, "b2" * 16
    (src / "tools/2026-10.parquet").unlink()
    new, ex, site = tmp_path / "new.parquet", tmp_path / "rows.txt", tmp_path / "site"
    for key, to in ((k, src / "text/2026-10.parquet"), (k2, new)):
        pq.write_table(pa.table({"sid": [a], "msgkey": [key], "cat": ["x"], "text": ["bad"]}), to)
    ex.write_text(f"{a} {k}\n")
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import os, pyarrow.parquet as pq\n"
        "real = pq.read_table\n"
        "def read_table(p, *a, **kw):\n"
        "    t = real(p, *a, **kw)\n"
        f"    if kw.get('columns') and os.path.exists({str(new)!r}): os.replace({str(new)!r}, p)\n"
        "    return t\n"
        "pq.read_table = read_table\n")
    r = push(dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(tmp_path / "scan"), RELIC5_EXCLUDE_ROWS_FILE=str(ex),
                  PYTHONPATH=str(site), RELIC5_PY=os.environ.get("RELIC5_PY", sys.executable)))
    assert not new.exists() and r.returncode == 1 and "1 of 1 listed rows are in no part" in r.stderr, r.stderr
    assert not (hub / "relic5/parts/m5/text/2026-10.parquet").exists()


def test_a_part_without_rows_is_no_trouble_for_a_row_list(env, tmp_path):
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, k = "11111111-2222-3333-4444-555555555555", "a1" * 16
    t = pa.table({"sid": [a], "msgkey": [k], "cat": ["x"], "text": ["bad"]})
    pq.write_table(t, src / "text/2026-10.parquet")
    pq.write_table(t.slice(0, 0), src / "tools/2026-10.parquet")
    ex = tmp_path / "rows.txt"
    ex.write_text(f"{a} {k}\n")
    r = push(dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(tmp_path / "scan"), RELIC5_EXCLUDE_ROWS_FILE=str(ex)))
    assert r.returncode == 0, r.stderr
    assert pq.read_table(hub / "relic5/parts/m5/tools/2026-10.parquet").num_rows == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root enters every folder")
def test_a_mark_that_cannot_be_looked_for_refuses(env, tmp_path):
    """The list gone and the folder of the marks closed: "no mark" would be a guess."""
    src, hub, e = env
    shut = tmp_path / "shut"
    (shut / "state").mkdir(parents=True)
    shut.chmod(0)
    r = push(dict(e, RELIC5_PUSH_STATE=str(shut / "state")))
    shut.chmod(0o700)
    assert r.returncode == 2 and "cannot look into" in r.stderr
    assert not (hub / "relic5/parts/m5/text/2026-10.parquet").exists()


@pytest.mark.parametrize("name", ["ROWS", "SESSIONS"])
def test_a_list_that_is_away_or_empty_for_a_moment_is_not_an_emptied_one(env, tmp_path, name):
    """An editor may move the old file aside and write the new one (away when it is read, back right after) or write it
    anew in place (empty right after the last check)."""
    import shutil
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, b, k = "11111111-2222-3333-4444-555555555555", "99999999-8888-7777-6666-555555555555", "a1" * 16
    (src / "tools/2026-10.parquet").unlink()
    pq.write_table(pa.table({"sid": [a, b], "msgkey": [k, "b2" * 16], "cat": ["x", "x"], "text": ["bad", "keep"]}), src / "text/2026-10.parquet")
    ex, aside = tmp_path / "list.txt", tmp_path / "aside"
    ex.write_text((f"{a} {k}" if name == "ROWS" else a) + "\n")
    e = dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(tmp_path / "scan"), **{f"RELIC5_EXCLUDE_{name}_FILE": str(ex)})
    part = hub / "relic5/parts/m5/text/2026-10.parquet"
    assert push(e).returncode == 0
    ex.rename(aside)
    fake, perl = tmp_path / "fakebin/perl", shutil.which("perl")
    def after_the_read(what):                                 # the reader runs, and right after it the list changes
        fake.write_text(f"#!/bin/sh\n{perl} \"$@\"; rc=$?\n{what}\nexit $rc\n")
        fake.chmod(0o755)
    after_the_read(f"mv '{aside}' '{ex}'")
    r = push(e)
    assert ex.exists() and not aside.exists()                 # it really came back during the push
    assert r.returncode == 2 and "is gone" in r.stderr, r.stderr
    assert pq.read_table(part).column("text").to_pylist() == ["keep"]
    fake.unlink()
    assert push(e).returncode == 0                            # the next push is a good one again
    assert pq.read_table(part).column("text").to_pylist() == ["keep"]
    after_the_read(f": > '{ex}'")
    assert push(e).returncode == 0
    assert ex.read_text() == ""                               # it really was emptied during the push
    assert pq.read_table(part).column("text").to_pylist() == ["keep"]
    r = push(e)                                               # and an empty file is still no emptied list
    assert r.returncode == 2 and "empty or cannot be read" in r.stderr


def two_chats(env, tmp_path, name):
    """chat a holds a listed message (or is listed itself), chat b stays; one good push is done"""
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, e = env
    a, b, k = "abcdef11-2222-3333-4444-555555555555", "99999999-8888-7777-6666-555555555555", "a1" * 16
    (src / "tools/2026-10.parquet").unlink()
    pq.write_table(pa.table({"sid": [a, b], "msgkey": [k, "b2" * 16], "cat": ["x", "y-oracle"], "text": ["bad", "keep"]}), src / "text/2026-10.parquet")
    scan, ex = tmp_path / "scan", tmp_path / "list.txt"
    (scan / "meta").mkdir(parents=True)
    pq.write_table(pa.table({"sid": [a, b], "cat": ["x", "y-oracle"], "title": ["bad", "keep"]}), scan / "meta/sessions.parquet")
    ex.write_text((f"{a} {k}" if name == "ROWS" else a) + "\n")
    e = dict(e, HOME=str(tmp_path / "me"), RELIC5_CONFIG="0", RELIC5_SCAN=str(scan), **{f"RELIC5_EXCLUDE_{name}_FILE": str(ex)})
    r = push(e)
    assert r.returncode == 0, r.stderr
    return a, b, ex, e, hub / "relic5/parts/m5"


BOTH = pytest.mark.parametrize("name", ["ROWS", "SESSIONS"])


@BOTH
@pytest.mark.parametrize("how", ["kill -9 $$", "exit 0", "printf 'private=;sessions=;ro'"])
def test_a_reader_that_dies_sends_nothing(env, tmp_path, name, how):
    """No memory, or cut short in the middle: that is no empty list, and the mark stays."""
    import pyarrow.parquet as pq
    a, b, ex, e, base = two_chats(env, tmp_path, name)
    fake = tmp_path / "fakebin/perl"
    fake.write_text(f"#!/bin/sh\n{how}\n")
    fake.chmod(0o755)
    assert push(e).returncode == 2
    fake.unlink()
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == ["keep"]
    ex.unlink()
    assert "is gone" in push(e).stderr


@BOTH
def test_the_mark_outlives_the_cache_and_a_push_that_failed(env, tmp_path, name):
    import shutil
    a, b, ex, e, base = two_chats(env, tmp_path, name)
    line = ex.read_text()
    shutil.rmtree(tmp_path / "own-stage")
    ex.unlink()
    r = push(e)
    assert r.returncode == 2 and "is gone" in r.stderr        # cache emptied and list gone
    ex.write_text("\n")
    r = push(e)
    assert r.returncode == 2 and "says nothing" in r.stderr   # only an empty line: not emptied on purpose
    ex.write_text("# nobody\n")
    fake = tmp_path / "fakebin/rsync"
    fake.write_text("#!/bin/sh\nexit 12\n")
    fake.chmod(0o755)
    assert push(e).returncode == 1
    fake.unlink()
    ex.unlink()
    assert "is gone" in push(e).stderr                        # a failed push took no mark away
    ex.write_text("# nobody\n")
    assert push(e).returncode == 0
    ex.unlink()
    assert push(e).returncode == 0                            # a good one did


@BOTH
def test_titles_and_summaries_of_what_is_listed_stay_here(env, tmp_path, name):
    import json
    import pyarrow.parquet as pq
    src, hub, _ = env
    a, b, ex, e, base = two_chats(env, tmp_path, name)
    t = pq.read_table(base / "meta/sessions.parquet").to_pylist()
    assert [(r["sid"], r["title"]) for r in t] == ([(a, None), (b, "keep")] if name == "ROWS" else [(b, "keep")])
    lines = [json.dumps({"sid": a.upper(), "answer": "bad"}), json.dumps({"sid": b, "answer": "keep"}), "half a li"]
    lines += [json.dumps({"sid": x, "answer": "bad"}) for x in (f" {a} ", None, [a])]
    (src / "report/session-readings.jsonl").write_text("\n".join(lines) + "\n")
    (src / "report/readings.jsonl").write_text('{"unit": "2026-10-01 day", "answer": "bad"}\n')
    assert push(e).returncode == 0
    out = hub / "relic5/readings"
    assert (out / "sessions/m5.jsonl").read_text() == lines[1] + "\n"
    assert not (out / "m5.jsonl").exists()                    # a window reading names no session: it stays here
    ex.write_text("# nobody\n")
    assert push(e).returncode == 0
    assert (out / "m5.jsonl").exists() and len((out / "sessions/m5.jsonl").read_text().splitlines()) == 6
    ex.write_text(f"{a} {'a1' * 16}\n" if name == "ROWS" else a + "\n")
    (src / "report/session-readings.jsonl").write_text(lines[0] + "\n")
    assert push(e).returncode == 0
    assert (out / "sessions/m5.jsonl").read_text() == ""      # no line left: the hub does not keep the older file


def test_summaries_of_private_repos_stay_here(env, tmp_path):
    import json
    import pyarrow.parquet as pq
    src, hub, _ = env
    a, b, ex, e, base = two_chats(env, tmp_path, "ROWS")
    ex.write_text("# nobody\n")
    cut = json.dumps({"sid": a, "en": "~"}).encode().replace(b"~", b"\xe0\xb8") + b"\n"   # a Thai letter cut in two
    (src / "report/session-readings.jsonl").write_bytes(cut + "".join(json.dumps({"sid": s}) + "\n" for s in (b, "unknown")).encode())
    r = push(dict(e, RELIC5_PRIVATE="y-oracle"))
    assert r.returncode == 0 and "warning" not in r.stderr
    assert (hub / "relic5/readings/sessions/m5.jsonl").read_bytes() == cut
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == ["bad"]
    assert push(dict(e, RELIC5_PRIVATE="Y-Oracle")).returncode == 0        # written with capitals: the same repo
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == ["bad"]
    r = push(dict(e, RELIC5_PRIVATE="y-oracle y-oracle-oracle"))
    assert "1 of 2 private repos have no session" in r.stderr and "y-oracle" not in r.stderr


def test_a_session_list_and_parts_it_does_not_fit(env, tmp_path):
    import pyarrow as pa, pyarrow.parquet as pq
    src, hub, _ = env
    a, b, ex, e, base = two_chats(env, tmp_path, "SESSIONS")
    pq.write_table(pa.table({"sid": [a.upper(), b], "cat": ["x", "x"], "text": ["bad", "keep 2"]}), src / "text/2026-11.parquet")
    r = push(e)
    assert r.returncode == 0 and "warning" not in r.stderr
    assert pq.read_table(base / "text/2026-11.parquet").column("text").to_pylist() == ["keep 2"]   # capitals in the part
    ex.write_text(f"{a}\n{a[:-1]}6\n")                       # one wrong digit
    r = push(e)
    assert r.returncode == 0 and "1 of 2 listed sessions are not in the session table" in r.stderr and a[:-1] not in r.stderr
    pq.write_table(pa.table({"cat": ["x"], "text": ["bad"]}), src / "tools/2026-10.parquet")
    r = push(e)
    assert r.returncode == 1 and "no sid column" in r.stderr
    assert not (base / "tools/2026-10.parquet").exists()


@BOTH
def test_a_staged_month_that_left_the_source_is_filtered_too(env, tmp_path, name):
    """Listed after the month was staged; the hub's folder is new, so the staged copy is what it gets."""
    import shutil
    import pyarrow.parquet as pq
    src, hub, _ = env
    a, b, ex, e, base = two_chats(env, tmp_path, name)
    line = ex.read_text()
    ex.write_text("# nobody\n")
    e = dict(e, RELIC5_PRIVATE="z-oracle")                    # keeps the stage in use
    assert push(e).returncode == 0
    assert pq.read_table(base / "text/2026-10.parquet").num_rows == 2
    shutil.copy(src / "text/2026-10.parquet", src / "text/2026-11.parquet")
    (src / "text/2026-10.parquet").unlink()
    shutil.rmtree(base)
    ex.write_text(line)
    r = push(e)
    assert r.returncode == 0, r.stderr
    for m in ("10", "11"):
        assert pq.read_table(base / f"text/2026-{m}.parquet").column("text").to_pylist() == ["keep"]
    (src / "text/2026-11.parquet").unlink()                   # now it stands in staged copies only, already taken out
    for _ in range(2):
        r = push(e)
        assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("line", ["[x; y]", "[y; x]", "[x;y]", "[y, x;z]", "[a;end, y]", "[y$(id)]"])
def test_a_bad_name_in_the_private_team_sends_nothing(env, tmp_path, line):
    src, hub, _ = env
    a, b, ex, e, base = two_chats(env, tmp_path, "ROWS")
    before = (base / "text/2026-10.parquet").read_bytes()
    team = tmp_path / "private.yaml"
    team.write_text(f"members: {line}\n")
    ex.write_text("# nobody\n")
    r = push(dict(e, RELIC5_PRIVATE_TEAM=str(team)))
    assert r.returncode == 2 and "bad private house name" in r.stderr
    assert (base / "text/2026-10.parquet").read_bytes() == before


def test_a_copy_of_an_older_filter_is_not_used_again(env, tmp_path):
    """Same source, same list: only the number of the filter says that the staged copy is an old one."""
    import re
    import pyarrow.parquet as pq
    src, hub, _ = env
    a, b, ex, e, base = two_chats(env, tmp_path, "SESSIONS")
    stage = tmp_path / "own-stage"
    for d, f in (("text", "2026-10.parquet"), ("meta", "sessions.parquet")):
        sig = stage / d / f".{f}.src"
        old = re.sub(r"filter=\d+ ", "", sig.read_text())
        assert old != sig.read_text()
        sig.write_text(old)
        (stage / d / f).write_bytes((src / "text/2026-10.parquet" if d == "text" else tmp_path / "scan/meta/sessions.parquet").read_bytes())
    assert push(e).returncode == 0
    assert pq.read_table(base / "text/2026-10.parquet").column("text").to_pylist() == ["keep"]
    assert pq.read_table(base / "meta/sessions.parquet").column("sid").to_pylist() == [b]


@BOTH
def test_a_slow_push_leaves_the_mark_of_a_later_one(env, tmp_path, name):
    """This push read a list emptied on purpose; while it sends, another one reads a new line and sets its mark."""
    import shutil
    a, b, ex, e, base = two_chats(env, tmp_path, name)
    mark, fake = tmp_path / f"own-state/had-{name.lower()}", tmp_path / "fakebin/rsync"
    assert mark.exists()
    ex.write_text("# nobody\n")
    fake.write_text(f"#!/bin/sh\nprintf 4711-1 > '{mark}'\nexec {shutil.which('rsync')} \"$@\"\n")
    fake.chmod(0o755)
    assert push(e).returncode == 0
    assert mark.read_text() == "4711-1"
    fake.unlink()
    assert push(e).returncode == 0
    assert not mark.exists()                                  # nobody in between: it goes


def test_the_log_of_a_repo_named_private_stays_home(env, tmp_path):
    """By its name, also when it was read by an older push; the setting adds names and never takes this away."""
    src, hub, e = env
    root, fb, cache = tmp_path / "ghq", tmp_path / "fakebin", tmp_path / "gitcache"
    names = ["widget", "acme-books-private", "Private-notes", "privet"]
    for n in names:
        repo = root / "github.com/acme" / n
        repo.mkdir(parents=True)
        for a in (["init", "-q"], ["-c", "user.name=N", "-c", "user.email=n@x", "commit", "-q", "--allow-empty", "-m", "one"]):
            subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
    (fb / "ghq").write_text(f"#!/bin/sh\n[ \"$1\" = root ] && echo {root} && exit 0\nls -d {root}/github.com/acme/*\n")
    (fb / "ghq").chmod(0o755)
    e = dict(e, RELIC5_GIT="1", RELIC5_GIT_CACHE=str(cache), RELIC5_GIT_EVERY="0")
    here = tmp_path / "here"
    here.mkdir()
    for n in ("some-private", "wide"):
        (here / n).write_text("")
    def run(**kw):
        subprocess.run(["rm", "-rf", str(hub / "relic5")], check=True)
        # in a folder with files that a careless * would turn the patterns into: names of no repo here
        return subprocess.run([os.path.join(REPO, "bin/relic5-push")], env=dict(e, **kw), capture_output=True, text=True, cwd=here)
    def sent(**kw):
        r = run(**kw)
        assert r.returncode == 0, r.stderr
        return sorted(p.stem for p in (hub / "relic5/parts/m5/git").rglob("*.log"))
    assert sent() == ["privet", "widget"] and not list(cache.rglob("*rivate*"))
    for more in ("", " ", "nothing", "Widget"):
        assert sent(RELIC5_GIT_SKIP=more) == ["privet", "widget"], more
    for more, warned in (("widget", False), ("wid*", False), ("Widget", True), ("widget wdiget", True)):
        assert ("no repo here is called" in run(RELIC5_GIT_SKIP=more).stderr) == warned, more
    for bad in ("widget,privet", "acme/widget", "widget/", "$(id)", "wid;get"):
        r = run(RELIC5_GIT_SKIP=bad)
        assert r.returncode == 2 and "bare repo names" in r.stderr and not (hub / "relic5").exists(), bad
    assert sent(RELIC5_GIT_SKIP="wid*") == ["privet"]
    assert sent(RELIC5_GIT_SEND_PRIVATE="1") == sorted(names)
    assert sent() == ["privet", "widget"]                     # the older logs still lie in the cache
    assert sent(RELIC5_GIT_SKIP="wid* privet", RELIC5_GIT_SEND_PRIVATE="1") == ["Private-notes", "acme-books-private"]


@pytest.mark.parametrize("how", [{}, {"RELIC5_GIT_SKIP": "books"}, {"RELIC5_PRIVATE": "books"}])
def test_a_worktree_of_a_repo_that_stays_home_stays_too(env, tmp_path, how):
    """git log --all in a worktree prints the log of the repo it belongs to, whatever its folder is called."""
    src, hub, e = env
    pytest.importorskip("pyarrow")
    root, fb, cache = tmp_path / "ghq", tmp_path / "fakebin", tmp_path / "gitcache"
    org = root / "github.com/acme"
    home = "books" if how else "books-private"
    for n, wt in ((home, "wt-7"), ("widget", "wt-8")):
        (org / n).mkdir(parents=True)
        for a in (["init", "-q"], ["-c", "user.name=N", "-c", "user.email=n@x", "commit", "-q", "--allow-empty", "-m", f"of {n}"],
                  ["worktree", "add", "-q", str(org / wt), "-b", wt]):
            subprocess.run(["git", "-C", str(org / n), *a], check=True, capture_output=True)
    (fb / "ghq").write_text(f"#!/bin/sh\n[ \"$1\" = root ] && echo {root} && exit 0\nls -d {org}/*\n")
    (fb / "ghq").chmod(0o755)
    old = cache / "github.com/acme/wt-7.log"                   # read by an older push
    old.parent.mkdir(parents=True)
    old.write_text(f"of {home}")
    for f in (src / "text/2026-10.parquet", src / "tools/2026-10.parquet"):
        f.unlink()                                            # made-up bytes: a private list would want to read them
    r = push(dict(e, RELIC5_GIT="1", RELIC5_GIT_CACHE=str(cache), RELIC5_GIT_EVERY="0", RELIC5_PY=os.environ.get("RELIC5_PY", "python3"),
                  RELIC5_SCAN=str(tmp_path / "noscan"), RELIC5_CONFIG="0", **how))
    assert r.returncode == 0, r.stderr
    assert sorted(p.stem for p in (hub / "relic5/parts/m5/git").rglob("*.log")) == ["widget", "wt-8"]
    # nor inside the hour, when no log is read again; and the cache is left alone, a dry run changes nothing there
    subprocess.run(["rm", "-rf", str(hub / "relic5")], check=True)
    before = sorted((str(p), p.stat().st_mtime_ns) for p in cache.rglob("*.log"))
    e = dict(e, RELIC5_GIT="1", RELIC5_GIT_CACHE=str(cache), RELIC5_PY=os.environ.get("RELIC5_PY", "python3"),
             RELIC5_SCAN=str(tmp_path / "noscan"), RELIC5_CONFIG="0", **how)
    assert push(e, "-n").returncode == 0 and not (hub / "relic5/parts/m5/git").exists()
    assert push(e).returncode == 0
    assert sorted(p.stem for p in (hub / "relic5/parts/m5/git").rglob("*.log")) == ["widget", "wt-8"]
    assert sorted((str(p), p.stat().st_mtime_ns) for p in cache.rglob("*.log")) == before
    if how:                                                   # the name is set a minute after a push that sent and cached everything
        plain = {k: v for k, v in e.items() if k not in how}
        assert push(dict(plain, RELIC5_GIT_EVERY="0")).returncode == 0
        assert sorted(p.stem for p in (hub / "relic5/parts/m5/git").rglob("*.log")) == ["books", "widget", "wt-7", "wt-8"]
        subprocess.run(["rm", "-rf", str(hub / "relic5")], check=True)
        assert push(dict(e, RELIC5_GIT_EVERY="3600")).returncode == 0
        assert sorted(p.stem for p in (hub / "relic5/parts/m5/git").rglob("*.log")) == ["widget", "wt-8"]


def test_which_repo_a_folder_belongs_to(env, tmp_path):
    """A clone under another name, a folder git cannot place, one that is gone, and a pattern that git's own words fit."""
    import shutil
    src, hub, e = env
    root, fb, cache = tmp_path / "ghq", tmp_path / "fakebin", tmp_path / "gitcache"
    org = root / "github.com/acme"
    git = lambda *a: subprocess.run(["git", *map(str, a)], check=True, capture_output=True)
    for n in ("widget", "gone", "lost"):
        (org / n).mkdir(parents=True)
        git("-C", org / n, "init", "-q")
        git("-C", org / n, "-c", "user.name=N", "-c", "user.email=n@x", "commit", "-q", "--allow-empty", "-m", n)
    for n, url in (("plain", "git@github.com:acme/books-private.git"), ("plain2", "https://github.com/acme/Private/"), ("plain3", "host:open.git")):
        git("clone", "-q", org / "widget", org / n)
        git("-C", org / n, "remote", "set-url", "origin", url)
    git("clone", "-q", "--bare", org / "widget", tmp_path / "hidden-private.git")
    git("-C", tmp_path / "hidden-private.git", "worktree", "add", "-q", org / "wt-9", "-b", "nine")
    (org / "link").symlink_to(tmp_path / "hidden-private.git")
    git("clone", "-q", org / "widget", tmp_path / "far-private")
    git("-C", tmp_path / "far-private", "remote", "remove", "origin")
    (org / "link2").symlink_to(tmp_path / "far-private")      # ghq lists links
    git("clone", "-q", "--bare", org / "widget", tmp_path / "tale-private/.bare")
    git("-C", tmp_path / "tale-private/.bare", "remote", "remove", "origin")
    git("-C", tmp_path / "tale-private/.bare", "worktree", "add", "-q", org / "wt-10", "-b", "ten")
    (fb / "ghq").write_text(f"#!/bin/sh\n[ \"$1\" = root ] && echo {root} && exit 0\nls -d {org}/*\n")
    (fb / "ghq").chmod(0o755)
    e = dict(e, RELIC5_GIT="1", RELIC5_GIT_CACHE=str(cache), RELIC5_GIT_EVERY="0", RELIC5_CONFIG="0")
    def sent(**kw):
        shutil.rmtree(hub / "relic5", ignore_errors=True)
        r = push(dict(e, **kw))
        assert r.returncode == 0, r.stderr
        return sorted(p.stem for p in (hub / "relic5/parts/m5/git").rglob("*.log")), r.stderr
    assert sent()[0] == ["gone", "lost", "plain3", "widget"]
    shutil.rmtree(org / "gone")
    shutil.rmtree(org / "lost/.git")
    (org / "lost/.git").write_text("gitdir: /nowhere\n")
    for every in ("3600", "0"):
        got, err = sent(RELIC5_GIT_EVERY=every)
        assert got == ["plain3", "widget"] and "lost stays home: git cannot say" in err
    got, err = sent(RELIC5_GIT_SKIP="*git*")                  # git says .git for every ordinary repo: that is no name
    assert got == ["plain3", "widget"] and "no repo here is called" in err
    git("clone", "-q", "--bare", org / "widget", org / "books2.git")
    git("-C", org / "books2.git", "remote", "remove", "origin")
    git("-C", org / "books2.git", "worktree", "add", "-q", org / "wt-11", "-b", "eleven")
    assert sent()[0] == ["books2.git", "plain3", "widget", "wt-11"]
    assert sent(RELIC5_GIT_SKIP="books2")[0] == ["plain3", "widget"]
    shutil.rmtree(org / "books2.git")
    shutil.rmtree(org / "wt-11")
    got, err = sent(RELIC5_GIT_SKIP="open")
    assert got == ["widget"] and "no repo here" not in err


def test_ways_a_private_log_could_go_under_another_name(env, tmp_path):
    """Each folder below holds the commits of books-private; only `open` and what is its own may go."""
    import shutil
    src, hub, e = env
    root, fb, cache, away = tmp_path / "ghq", tmp_path / "fakebin", tmp_path / "gitcache", tmp_path / "away"
    org = root / "github.com/acme"
    git = lambda *a: subprocess.run(["git", "-c", "user.name=N", "-c", "user.email=n@x", *map(str, a)], check=True, capture_output=True)
    for p, msg in ((away / "books-private", "SECRET"), (org / "open", "fine")):
        p.mkdir(parents=True)
        git("-C", p, "init", "-q")
        git("-C", p, "commit", "-q", "--allow-empty", "-m", msg)
    books = away / "books-private"
    git("clone", "-q", org / "open", org / "two-remotes")
    git("-C", org / "two-remotes", "remote", "add", "old", books)
    git("-C", org / "two-remotes", "fetch", "-q", "old")
    git("clone", "-q", f"{books}/.git", org / "ends-in-git")
    git("clone", "-q", books, org / "ends-in-slashes")
    git("-C", org / "ends-in-slashes", "remote", "set-url", "origin", "host:acme/books-private//")
    git("-C", books, "worktree", "add", "-q", away / "wt", "-b", "wt")
    git("clone", "-q", away / "wt", org / "of-a-worktree")
    (fb / "ghq").write_text(f"#!/bin/sh\n[ \"$1\" = root ] && echo {root} && exit 0\nls -d {org}/* {tmp_path}/root2/*/*/* 2>/dev/null\n")
    (fb / "ghq").chmod(0o755)
    e = dict(e, RELIC5_GIT="1", RELIC5_GIT_CACHE=str(cache), RELIC5_CONFIG="0")
    def sent(every="0", **kw):
        shutil.rmtree(hub / "relic5", ignore_errors=True)
        r = push(dict(e, RELIC5_GIT_EVERY=every, **kw))
        assert r.returncode == 0, r.stderr
        logs = {p.stem: p.read_text() for p in (hub / "relic5/parts/m5/git").rglob("*.log")}
        assert not [n for n, t in logs.items() if "SECRET" in t], sorted(logs)
        return sorted(logs), r.stderr
    everything = e | {"RELIC5_GIT_SEND_PRIVATE": "1", "RELIC5_GIT_EVERY": "0"}
    assert push(everything).returncode == 0                   # known-bad: all of them do hold it, and are in the cache now
    held = sorted(p.stem for p in (hub / "relic5/parts/m5/git").rglob("*.log") if "SECRET" in p.read_text())
    assert held == ["ends-in-git", "ends-in-slashes", "of-a-worktree", "two-remotes"]
    for every in ("3600", "0"):
        assert sent(every)[0] == ["open"]
        assert sent(every, GIT_DIR=str(org / "open/.git"))[0] == ["open"]
    # the folder name used again inside the hour: what goes is the log of the repo that stands there now
    shutil.rmtree(org / "ends-in-git")
    git("clone", "-q", org / "open", org / "ends-in-git")
    assert sent("3600")[0] == ["ends-in-git", "open"]
    # a name that is a pattern takes no other log along
    git("clone", "-q", org / "open", org / "of*")
    assert sent("3600")[0] == ["ends-in-git", "of*", "open"]
    # a second ghq root goes too
    (tmp_path / "root2/github.com/acme").mkdir(parents=True)
    git("clone", "-q", org / "open", tmp_path / "root2/github.com/acme/second")
    assert "second" in sent("0")[0]
    # a git that does not know the flag prints it back and says it went well
    real = shutil.which("git")
    (fb / "git").write_text(f"""#!/bin/sh
for a; do [ "$a" = --path-format=absolute ] && printf '%s\\n.git\\n' "$a" && exit 0; done
exec {real} "$@"
""")
    (fb / "git").chmod(0o755)
    got, err = sent("3600")
    assert got == [] and "git cannot say" in err
