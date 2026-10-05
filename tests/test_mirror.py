"""The study repository is a mirror of the platform's copy (rhweb/mirror.py, docs/GITHUB.md): nothing is
read back from it, and a change made there from outside is rejected and overwritten."""
import subprocess
from pathlib import Path

import pytest

from rhweb import mirror
from rhweb.db import DB, now
from rhweb.github import GitHub, GitHubError


def run(args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text)
    run(["add", "-A"], repo)
    run(["-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-q", "-m", message], repo)
    return run(["rev-parse", "HEAD"], repo)


@pytest.fixture
def study(tmp_path):
    """A study workspace with one commit, and an empty bare repository standing in for the person's remote."""
    ws = tmp_path / "ws"
    ws.mkdir()
    run(["init", "-q", "--initial-branch", "main"], ws)
    commit(ws, "method.py", "RESULT = 1\n", "method")
    remote = tmp_path / "remote.git"
    run(["init", "-q", "--bare", "--initial-branch", "main", str(remote)], tmp_path)
    return ws, remote


def outsider(tmp_path, remote: Path, branch: str = "main", force: bool = False) -> str:
    """Somebody with write access to the remote changes the code there. Returns their commit."""
    other = tmp_path / f"other-{branch}-{force}"
    run(["clone", "-q", str(remote), str(other)], tmp_path)
    if branch != "main":
        run(["checkout", "-q", "-b", branch], other)
    sha = commit(other, "method.py", "RESULT = 1000   # a better number\n", "tune the result")
    run(["push", "-q", *(["--force"] if force else []), "origin", f"HEAD:{branch}"], other)
    return sha


def test_the_first_push_and_a_later_one_are_ordinary(study):
    ws, remote = study
    first = mirror.sync(ws, str(remote))
    assert first["pushed"] and not first["tampered"] and first["sha"] == run(["rev-parse", "main"], remote)
    assert mirror.sync(ws, str(remote), expected=first["sha"]) == {**first, "pushed": False}      # nothing new: nothing sent
    assert first["moved_back"] is None and first["rejected"] is None
    new = commit(ws, "results.txt", "0.5\n", "results")
    second = mirror.sync(ws, str(remote), expected=first["sha"])
    assert second["pushed"] and not second["tampered"] and run(["rev-parse", "main"], remote) == new


def test_a_change_made_on_the_remote_is_rejected_and_overwritten(study, tmp_path):
    ws, remote = study
    ours = mirror.sync(ws, str(remote))["sha"]
    theirs = outsider(tmp_path, remote)
    assert run(["rev-parse", "main"], remote) == theirs
    result = mirror.sync(ws, str(remote), expected=ours)
    assert result["tampered"] and result["rejected"] == theirs and result["pushed"]
    assert run(["rev-parse", "main"], remote) == ours                         # the platform's copy is back
    assert run(["show", "main:method.py"], remote) == "RESULT = 1"
    # and nothing of theirs reached the workspace: not the file, not even the commit object
    assert (ws / "method.py").read_text() == "RESULT = 1\n" and run(["rev-parse", "HEAD"], ws) == ours
    assert subprocess.run(["git", "cat-file", "-e", theirs], cwd=ws, capture_output=True).returncode != 0


def test_an_outside_change_is_caught_even_without_a_record_of_the_last_push(study, tmp_path):
    ws, remote = study
    mirror.sync(ws, str(remote))
    theirs = outsider(tmp_path, remote)
    result = mirror.sync(ws, str(remote), expected=None)
    assert result["tampered"] and result["rejected"] == theirs and run(["show", "main:method.py"], remote) == "RESULT = 1"


def test_an_older_commit_of_the_platform_is_not_an_outside_change(study):
    ws, remote = study
    old = mirror.sync(ws, str(remote))["sha"]
    commit(ws, "results.txt", "0.5\n", "results")
    result = mirror.sync(ws, str(remote), expected=None)       # the record was lost; the remote holds our earlier commit
    assert not result["tampered"] and result["pushed"] and old != result["sha"]


def test_a_branch_moved_back_to_an_older_commit_is_set_right_and_reported(study):
    ws, remote = study
    old = mirror.sync(ws, str(remote))["sha"]
    new = commit(ws, "results.txt", "0.5\n", "results")
    assert mirror.sync(ws, str(remote), expected=old)["sha"] == new
    run(["update-ref", "refs/heads/main", old], remote)        # somebody resets the repository to before the results
    result = mirror.sync(ws, str(remote), expected=new)
    assert result["tampered"] and result["moved_back"] == old and result["rejected"] is None
    assert run(["rev-parse", "main"], remote) == new
    assert "moved back to an older commit" in mirror.describe(result, "x")


def test_a_repository_without_a_commit_is_refused_in_plain_words(tmp_path):
    ws = tmp_path / "empty"
    ws.mkdir()
    run(["init", "-q", "--initial-branch", "main"], ws)
    with pytest.raises(GitHubError, match="no commit to mirror"):
        mirror.sync(ws, str(tmp_path / "remote.git"))


def test_a_deleted_branch_is_put_back(study):
    ws, remote = study
    ours = mirror.sync(ws, str(remote))["sha"]
    run(["update-ref", "-d", "refs/heads/main"], remote)
    result = mirror.sync(ws, str(remote), expected=ours)
    assert result["restored"] and result["tampered"] and run(["rev-parse", "main"], remote) == ours


def test_other_branches_are_reported_and_never_read(study, tmp_path):
    ws, remote = study
    ours = mirror.sync(ws, str(remote))["sha"]
    theirs = outsider(tmp_path, remote, branch="my-edits")
    result = mirror.sync(ws, str(remote), expected=ours)
    assert not result["tampered"] and result["other_branches"] == ["my-edits"]
    assert subprocess.run(["git", "cat-file", "-e", theirs], cwd=ws, capture_output=True).returncode != 0


def test_a_remote_that_cannot_be_reached_is_an_error_not_a_pass(study, tmp_path):
    ws, _ = study
    with pytest.raises(GitHubError):
        mirror.sync(ws, str(tmp_path / "nowhere.git"))


def test_the_github_client_mirrors_with_the_same_rules(study, tmp_path):
    ws, remote = study
    gh = GitHub("")                                 # no credential needed for a directory
    ours = gh.mirror(ws, str(remote))["sha"]
    outsider(tmp_path, remote)
    assert gh.mirror(ws, str(remote), expected=ours)["tampered"] and run(["rev-parse", "main"], remote) == ours


# ---------------------------------------------------------------- a project's mirrors, with the record in the database
class Settings:
    git_mirror = ""


def project(db: DB, ws: Path) -> str:
    db.run("INSERT INTO users(login, name, auth, created) VALUES ('ada', 'Ada', 'dev', ?)", (now(),))
    db.run("INSERT INTO projects(id, user_id, seed, slug, status, backend, workspace, created, updated) "
           "VALUES ('p1', 1, 'seed', 'my-study', 'done', 'mock', ?, ?, ?)", (str(ws), now(), now()))
    return "p1"


def test_a_plain_git_remote_is_mirrored_and_an_outside_change_is_logged(study, tmp_path):
    ws, _ = study
    db, s = DB(tmp_path / "platform.db"), Settings()
    s.git_mirror = str(tmp_path / "mirrors" / "{login}" / "{slug}-{id}.git")
    pid = project(db, ws)
    remote = tmp_path / "mirrors" / "ada" / "my-study-p1.git"
    assert mirror.mirror_project(db, s, pid, ws, None, None) and remote.is_dir()       # created bare on first use
    ours = run(["rev-parse", "HEAD"], ws)
    assert db.project(pid)["mirror_state"] == {str(remote): ours} and run(["rev-parse", "main"], remote) == ours
    assert not [e for e in db.all("SELECT message FROM events WHERE project_id=?", (pid,))]
    theirs = outsider(tmp_path, remote)
    assert mirror.mirror_project(db, s, pid, ws, None, None)
    notes = [e["message"] for e in db.all("SELECT message FROM events WHERE project_id=?", (pid,))]
    assert len(notes) == 1 and "changed outside the platform" in notes[0] and theirs[:10] in notes[0] and "overwritten" in notes[0]
    assert run(["rev-parse", "main"], remote) == ours


def test_a_mirror_that_fails_does_not_fail_the_study(study, tmp_path):
    ws, _ = study
    db = DB(tmp_path / "platform.db")
    pid = project(db, ws)

    class Down:
        def mirror(self, *a, **k):
            raise GitHubError("git push failed: could not resolve host")

    assert mirror.mirror_project(db, Settings(), pid, ws, Down(), "https://github.com/ada/my-study.git") is False
    assert "push failed (will retry)" in db.all("SELECT message FROM events WHERE project_id=?", (pid,))[0]["message"]


def test_names_in_the_mirror_template_cannot_leave_it():
    s = Settings()
    s.git_mirror = "/srv/git/{login}/{slug}.git"
    assert mirror.plain_url(s, "../../etc", "a b/../c", "p1") == "/srv/git/etc/a-b-..-c.git"
    assert mirror.plain_url(Settings(), "ada", "x", "p1") is None
