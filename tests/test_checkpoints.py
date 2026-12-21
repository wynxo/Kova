"""Per-turn change review and local checkpoints, independent of git (issue #52)."""

import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from kova.checkpoints import BlobStore, ChangeTracker, apply_restore, preview, revert_plan
from kova.client import KovaClient, KovaError
from kova.config import ensure_token, load_config
from kova.server import create_app
from kova.tools.core import FileSession
from tests.fake_model import FakeModel, text, tool


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "notes.txt").write_text("one\ntwo\n")
    return root


@pytest.fixture
def server(tmp_path, project, monkeypatch):
    """A running app whose working folder is a real project directory."""
    monkeypatch.setenv("KOVA_HOME", str(tmp_path / "home"))
    cfg = load_config()
    cfg.files_path = project
    app = create_app(cfg, transport=FakeModel([]).transport)
    with TestClient(app) as http:
        yield KovaClient("http://testserver", ensure_token(cfg.home), http=http), cfg, app, project


def stream(client, app, chat_id, message, scripts):
    """Run one turn against the scripted model, returning its events."""
    app.state.agent.transport = FakeModel(scripts).transport
    return list(client.stream_message(chat_id, message))


def _changed_paths(project):
    """The paths git reports as changed, so checkpoint artifacts would show up."""
    status = subprocess.run(["git", "status", "--porcelain"], cwd=project,
                            capture_output=True, text=True, check=True).stdout
    return sorted(line[3:].strip() for line in status.splitlines())


def test_turn_edits_are_reviewable(server):
    client, cfg, app, project = server
    chat = client.create_chat(cwd=str(project), permission="auto")
    events = stream(client, app, chat["id"], "fix the notes", [
        tool("edit_file", {"path": "notes.txt", "old_text": "one", "new_text": "ONE"}),
        text("Done"),
    ])

    change = next(event for event in events if event["type"] == "tool_result")["file_change"]
    assert change["path"] == "notes.txt"
    assert "-one" in change["diff"] and "+ONE" in change["diff"]

    review = next(event for event in events if event["type"] == "review")
    assert review["checkpoint_id"]
    assert review["root"] == str(project)
    assert review["files"] == [{"path": "notes.txt", "status": "modified",
                                "additions": 1, "deletions": 1}]
    assert (project / "notes.txt").read_text() == "ONE\ntwo\n"

    checkpoints = client.list_checkpoints(chat["id"])
    assert [checkpoint["id"] for checkpoint in checkpoints] == [review["checkpoint_id"]]
    assert checkpoints[0]["label"] == "fix the notes"
    assert checkpoints[0]["root"] == str(project)
    assert client.get_chat(chat["id"])["messages"][-1]["role"] == "assistant"

    diff = client.checkpoint_diff(chat["id"], review["checkpoint_id"], "notes.txt")
    assert diff["status"] == "modified"
    assert "-one" in diff["diff"] and "+ONE" in diff["diff"]
    assert diff["before"].replace("\r\n", "\n") == "one\ntwo\n"
    assert diff["after"].replace("\r\n", "\n") == "ONE\ntwo\n"


def test_restore_puts_files_back_and_never_touches_git(server):
    client, cfg, app, project = server
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    base = ["git", "-c", "user.email=t@example.com", "-c", "user.name=test"]
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run([*base, "add", "."], cwd=project, check=True)
    subprocess.run([*base, "commit", "-qm", "base"], cwd=project, check=True)

    chat = client.create_chat(cwd=str(project), permission="auto")
    events = stream(client, app, chat["id"], "change the notes", [
        tool("edit_file", {"path": "notes.txt", "old_text": "two", "new_text": "TWO"}),
        tool("write_file", {"path": "new.txt", "content": "fresh\n"}),
        text("Done"),
    ])
    review = next(event for event in events if event["type"] == "review")
    assert {entry["path"]: entry["status"] for entry in review["files"]} == {
        "notes.txt": "modified", "new.txt": "added"}
    assert (project / "new.txt").exists()
    assert _changed_paths(project) == ["new.txt", "notes.txt"]

    result = client.restore_checkpoint(chat["id"], review["checkpoint_id"])
    assert result["ok"] is True
    assert result["restored"] == ["notes.txt"] and result["deleted"] == ["new.txt"]
    assert result["failed"] == []
    assert (project / "notes.txt").read_text() == "one\ntwo\n"
    assert not (project / "new.txt").exists()
    # The repository is exactly as committed: checkpoints live outside it.
    assert _changed_paths(project) == []
    assert (cfg.home / "checkpoints").is_dir()
    assert not (project / ".git" / "checkpoints").exists()


def test_checkpoints_are_scoped_to_one_chat(server):
    client, cfg, app, project = server
    chat = client.create_chat(cwd=str(project), permission="auto")
    other = client.create_chat(cwd=str(project), permission="auto")
    stream(client, app, chat["id"], "edit", [
        tool("edit_file", {"path": "notes.txt", "old_text": "one", "new_text": "ONE"}),
        text("Done"),
    ])

    assert len(client.list_checkpoints(chat["id"])) == 1
    assert client.list_checkpoints(other["id"]) == []

    client.delete_chat(chat["id"])
    with pytest.raises(KovaError) as gone:
        client.list_checkpoints(chat["id"])
    assert gone.value.status == 404
    assert app.state.store.list_checkpoints(chat["id"]) == []


def test_a_turn_without_file_changes_has_no_review(server):
    client, cfg, app, project = server
    chat = client.create_chat(cwd=str(project), permission="auto")
    events = stream(client, app, chat["id"], "just talk", [text("Hello")])
    assert not [event for event in events if event["type"] == "review"]
    assert client.list_checkpoints(chat["id"]) == []


def test_chat_mode_never_checkpoints(server):
    client, cfg, app, project = server
    chat = client.create_chat(mode="chat", cwd=str(project))
    events = stream(client, app, chat["id"], "hello", [text("Hi")])
    assert not [event for event in events if event["type"] == "review"]
    assert client.list_checkpoints(chat["id"]) == []


def test_restore_refuses_while_a_turn_is_running(server):
    client, cfg, app, project = server
    chat = client.create_chat(cwd=str(project), permission="auto")
    events = stream(client, app, chat["id"], "edit", [
        tool("edit_file", {"path": "notes.txt", "old_text": "one", "new_text": "ONE"}),
        text("Done"),
    ])
    checkpoint_id = next(event for event in events if event["type"] == "review")["checkpoint_id"]

    class Running:
        def done(self):
            return False

    app.state.chat_turns[chat["id"]] = {Running()}
    try:
        response = client.http.post(
            f"/chats/{chat['id']}/checkpoints/{checkpoint_id}/restore",
            headers={"Authorization": f"Bearer {client.token}"})
    finally:
        app.state.chat_turns.pop(chat["id"], None)
    assert response.status_code == 409
    assert (project / "notes.txt").read_text() == "ONE\ntwo\n"


def test_blob_store_deduplicates_and_round_trips(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    digest = blobs.put(b"hello")
    assert digest == blobs.put(b"hello")
    assert blobs.get(digest) == b"hello"
    assert blobs.text(digest) == "hello"
    assert blobs.text(None) is None
    assert [path for path in (tmp_path / "blobs").rglob("*") if path.is_file()] == [blobs._path(digest)]


@pytest.mark.parametrize("digest", [
    "../outside",
    "../../etc/passwd",
    "g" * 64,
    "a" * 63,
    "a" * 64 + "/extra",
])
def test_blob_store_rejects_invalid_digests_without_path_access(tmp_path, digest):
    blobs = BlobStore(tmp_path / "blobs")
    with pytest.raises(ValueError, match="Invalid checkpoint blob digest"):
        blobs.get(digest)
    assert not blobs.has(digest)
    assert blobs.text(digest) is None


def test_change_tracker_keeps_the_first_state_of_a_turn(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    target = root / "a.txt"
    target.write_text("first")
    blobs = BlobStore(tmp_path / "blobs")
    tracker = ChangeTracker(blobs, root)

    tracker.note(target)
    target.write_text("second")
    tracker.note(target)  # a later write in the same turn must not overwrite the first state
    target.write_text("third")

    files, skipped = tracker.finish()
    assert skipped == [] and set(files) == {"a.txt"}
    assert files["a.txt"]["status"] == "modified"
    assert blobs.text(files["a.txt"]["before"]) == "first"
    assert blobs.text(files["a.txt"]["after"]) == "third"
    assert (files["a.txt"]["additions"], files["a.txt"]["deletions"]) == (1, 1)


def test_change_tracker_ignores_paths_outside_the_working_folder(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    tracker = ChangeTracker(BlobStore(tmp_path / "blobs"), root)
    tracker.note(outside)
    assert not tracker.touched


def test_change_tracker_skips_files_over_the_size_cap(tmp_path, monkeypatch):
    from kova import checkpoints

    monkeypatch.setattr(checkpoints, "MAX_FILE_BYTES", 4)
    root = tmp_path / "project"
    root.mkdir()
    target = root / "big.bin"
    target.write_bytes(b"123456789")
    tracker = ChangeTracker(BlobStore(tmp_path / "blobs"), root)
    tracker.note(target)
    files, skipped = tracker.finish()
    assert files == {} and skipped == ["big.bin"]


def test_revert_plan_uses_the_state_before_the_earliest_touch():
    rows = [
        {"id": 1, "files": {"a": {"before": None, "after": "x"}}},
        {"id": 2, "files": {"a": {"before": "x", "after": "y"}, "b": {"before": None, "after": "z"}}},
        {"id": 3, "files": {"a": {"before": "y", "after": "w"}}},
    ]
    assert revert_plan(rows, 2) == [("a", "x"), ("b", None)]
    assert revert_plan(rows, 1) == [("a", None), ("b", None)]


def test_apply_restore_writes_recorded_files_and_removes_created_ones(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    digest = blobs.put(b"original")
    root = tmp_path / "project"
    root.mkdir()
    (root / "keep.txt").write_text("changed")
    (root / "created.txt").write_text("new")

    result = apply_restore(root, [("keep.txt", digest), ("created.txt", None)], blobs)
    assert result == {"restored": ["keep.txt"], "deleted": ["created.txt"], "failed": []}
    assert (root / "keep.txt").read_text() == "original"
    assert not (root / "created.txt").exists()


def test_preview_returns_a_unified_diff(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    result = preview(blobs, "notes.txt", {"before": blobs.put(b"one\n"), "after": blobs.put(b"ONE\n"),
                                          "status": "modified", "additions": 1, "deletions": 1})
    assert "-one" in result["diff"] and "+ONE" in result["diff"]
    assert result["before"] == "one\n" and result["after"] == "ONE\n"
    assert result["truncated"] is False


def test_live_diff_is_tracked_and_turn_to_date(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    root = tmp_path / "project"
    root.mkdir()
    target = root / "example.txt"
    target.write_text("original\n")
    tracker = ChangeTracker(blobs, root)
    assert tracker.diff_for("example.txt") is None
    tracker.note(target)
    target.write_text("intermediate\n")
    tracker.note(target)
    target.write_text("<script>alert(1)</script>\n")
    change = tracker.diff_for("example.txt")
    assert "-original" in change["diff"]
    assert "+<script>" in change["diff"]
    assert "intermediate" not in change["diff"]
    assert tracker.diff_for("../outside.txt") is None
    target.unlink()
    assert tracker.diff_for("example.txt")["status"] == "deleted"



def test_file_session_preview_is_bounded_and_never_writes(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    target = root / "notes.txt"
    target.write_text("before\n")
    files = FileSession(root)
    prepared = files.prepare("edit_file", {"path": "notes.txt"})
    diff = files.preview("edit_file", {
        "path": "notes.txt", "old_text": "before", "new_text": "after"
    }, prepared)
    assert diff and "-before" in diff and "+after" in diff
    assert target.read_text() == "before\n", "preview must not apply the proposed edit"
    assert files.preview("edit_file", {
        "path": "notes.txt", "old_text": "missing", "new_text": "after"
    }, prepared) is None


def test_file_session_preview_handles_new_files_and_rejects_ambiguous_edits(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    files = FileSession(root)
    new_file = root / "new.txt"
    prepared = files.prepare("write_file", {"path": "new.txt"})
    diff = files.preview("write_file", {"path": "new.txt", "content": "hello\n"}, prepared)
    assert diff and "b/new.txt" in diff and "+hello" in diff
    assert not new_file.exists(), "previewing a new file must not create it"

    target = root / "repeated.txt"
    target.write_text("same\nsame\n")
    repeated = files.prepare("edit_file", {"path": "repeated.txt"})
    assert files.preview("edit_file", {
        "path": "repeated.txt", "old_text": "same", "new_text": "changed"
    }, repeated) is None, "ambiguous single replacements must not show a misleading diff"


def test_file_session_preview_skips_binary_and_oversized_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    files = FileSession(root)
    binary = root / "binary.dat"
    binary.write_bytes(b"header\x00payload")
    prepared = files.prepare("write_file", {"path": "binary.dat"})
    assert files.preview("write_file", {"path": "binary.dat", "content": "text"}, prepared) is None

    large = root / "large.txt"
    large.write_bytes(b"x" * 200_001)
    prepared = files.prepare("write_file", {"path": "large.txt"})
    assert files.preview("write_file", {"path": "large.txt", "content": "text"}, prepared) is None


def test_file_edit_stream_orders_preview_apply_and_final_diff(server):
    client, cfg, app, project = server
    chat = client.create_chat(cwd=str(project), permission="auto")
    target = project / "notes.txt"
    original = target.read_text(encoding="utf-8")
    events = stream(client, app, chat["id"], "change the notes", [
        tool("edit_file", {"path": "notes.txt", "old_text": "one", "new_text": "ONE"}),
        text("Done"),
    ])

    staged = next(i for i, event in enumerate(events) if event["type"] == "file_edit_staged")
    applying = next(i for i, event in enumerate(events) if event["type"] == "file_edit_started")
    completed = next(i for i, event in enumerate(events) if event["type"] == "file_edit_completed")
    result = next(i for i, event in enumerate(events) if event["type"] == "tool_result")
    assert staged < applying < completed < result
    assert "-one" in events[staged]["diff"] and "+ONE" in events[staged]["diff"]
    assert events[staged]["phase"] == "staged"
    assert events[applying]["phase"] == "applying"
    assert events[completed]["phase"] == "applied"
    assert events[completed]["file_change"]["path"] == "notes.txt"
    assert target.read_text(encoding="utf-8") != original



def test_apply_restore_rejects_parent_symlink_without_touching_outside(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    target = outside / "keep.txt"
    target.write_text("outside")
    link = root / "nested"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable on this runner")

    result = apply_restore(root, [("nested/keep.txt", blobs.put(b"restored"))], blobs)

    assert result["restored"] == []
    assert result["failed"] and result["failed"][0]["path"] == "nested/keep.txt"
    assert target.read_text() == "outside"


def test_apply_restore_refuses_symlinked_root(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    real_root = tmp_path / "real-project"
    alias = tmp_path / "project-link"
    real_root.mkdir()
    target = real_root / "notes.txt"
    target.write_text("outside")
    try:
        alias.symlink_to(real_root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable on this runner")

    result = apply_restore(alias, [("notes.txt", blobs.put(b"restored"))], blobs)

    assert result["restored"] == []
    assert result["failed"] and result["failed"][0]["path"] == "notes.txt"
    assert target.read_text() == "outside"


def test_apply_restore_recreates_missing_parent_directories(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    root = tmp_path / "project"
    root.mkdir()

    result = apply_restore(root, [("nested/deep/notes.txt", blobs.put(b"restored"))], blobs)

    assert result == {"restored": ["nested/deep/notes.txt"], "deleted": [], "failed": []}
    assert (root / "nested" / "deep" / "notes.txt").read_bytes() == b"restored"


def test_apply_restore_rejects_symlink_targets_and_traversal(tmp_path):
    blobs = BlobStore(tmp_path / "blobs")
    root = tmp_path / "project"
    outside = tmp_path / "outside.txt"
    root.mkdir()
    outside.write_text("outside")
    link = root / "linked.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("file symlinks are unavailable on this runner")

    result = apply_restore(root, [
        ("linked.txt", None),
        ("../outside.txt", blobs.put(b"do not write")),
    ], blobs)

    assert result["deleted"] == [] and result["restored"] == []
    assert [row["path"] for row in result["failed"]] == ["linked.txt", "../outside.txt"]
    assert link.is_symlink() and outside.read_text() == "outside"


def test_multiple_file_edits_stream_failures_and_remain_rollbackable(server):
    client, cfg, app, project = server
    chat = client.create_chat(cwd=str(project), permission="auto")
    events = stream(client, app, chat["id"], "write two files, then try the missing edit", [
        tool("write_file", {"path": "first.txt", "content": "first"}),
        tool("write_file", {"path": "nested/second.txt", "content": "second"}),
        tool("edit_file", {"path": "missing.txt", "old_text": "old", "new_text": "new"}),
        text("The two writes succeeded; the missing-file edit failed."),
    ])

    applied = [event for event in events if event["type"] == "file_edit_completed"]
    failed = [event for event in events if event["type"] == "file_edit_failed"]
    assert [event["path"] for event in applied] == ["first.txt", "nested/second.txt"]
    assert [event["path"] for event in failed] == ["missing.txt"]
    assert all(event["phase"] == "applied" for event in applied)
    assert failed[0]["phase"] == "failed"

    review = next(event for event in events if event["type"] == "review")
    normalize_path = lambda value: str(value).replace(chr(92), "/")
    assert {normalize_path(row["path"]) for row in review["files"]} == {"first.txt", "nested/second.txt"}
    assert (project / "first.txt").read_text() == "first"
    assert (project / "nested" / "second.txt").read_text() == "second"

    restored = client.restore_checkpoint(chat["id"], review["checkpoint_id"])
    assert restored["ok"] is True and restored["failed"] == []
    assert {normalize_path(path) for path in restored["deleted"]} == {"first.txt", "nested/second.txt"}
    assert not (project / "first.txt").exists()
    assert not (project / "nested" / "second.txt").exists()
