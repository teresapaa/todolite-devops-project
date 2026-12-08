"""Operator checks for flagctl: preview a rollout, and don't shrink it by accident.

These tests point FLAGS_FILE at a temp file. They never touch the repo's flags.json.
"""
import json
from types import SimpleNamespace

import pytest

import flagctl
import flags
from conftest import create_user


@pytest.fixture
def flag_file(tmp_path, monkeypatch):
    path = tmp_path / "flags.json"
    path.write_text(json.dumps({
        "priority_flag": {"enabled": True, "rollout": 40},
        "empty_state_nudge": {"enabled": True, "rollout": 50},
    }))
    monkeypatch.setattr(flags, "FLAGS_FILE", path)
    monkeypatch.delenv("FLAGS_KILL", raising=False)
    return path


def user(uid, role="user", is_active=True):
    return SimpleNamespace(id=uid, email=f"u{uid}@example.com", role=role, is_active=is_active)


def find_id(flag, low, high, start=1):
    uid = start
    while uid < 20000:
        bucket = flags.bucket(flag, uid)
        if low <= bucket < high:
            return uid
        uid += 1
    raise RuntimeError(f"no user id with bucket in [{low}, {high})")


def test_plan_shows_who_would_turn_on_and_writes_nothing(flag_file, capsys, monkeypatch):
    stay = find_id("priority_flag", 0, 40)
    added = find_id("priority_flag", 40, 70)
    off = find_id("priority_flag", 70, 100)
    admin = find_id("priority_flag", 70, 100, start=off + 1)
    monkeypatch.setattr(flagctl, "iter_users", lambda: [
        user(stay), user(added), user(off), user(admin, role="admin"),
    ])
    before = flag_file.read_text()

    flagctl.cmd_plan(SimpleNamespace(flag="priority_flag", rollout=70))

    out = capsys.readouterr().out
    assert f"u{added}@example.com" in out
    assert "Would turn ON (1)" in out
    assert "Would turn OFF (0)" in out
    assert "Stay ON (1)" in out
    assert "No file was written." in out
    assert "Admins (bypass rollout) (1)" in out
    assert flag_file.read_text() == before


def test_plan_warns_when_a_lower_rollout_removes_users(flag_file, capsys, monkeypatch):
    removed = find_id("priority_flag", 20, 40)
    monkeypatch.setattr(flagctl, "iter_users", lambda: [user(removed)])

    flagctl.cmd_plan(SimpleNamespace(flag="priority_flag", rollout=20))

    out = capsys.readouterr().out
    assert "WARNING" in out
    assert "Would turn OFF (1)" in out
    assert f"u{removed}@example.com" in out
    assert "--allow-shrink" in out


def test_plan_says_a_disabled_flag_reaches_nobody(flag_file, capsys, monkeypatch):
    flag_file.write_text(json.dumps({"priority_flag": {"enabled": False, "rollout": 40}}))
    monkeypatch.setattr(flagctl, "iter_users", lambda: [user(find_id("priority_flag", 0, 40))])

    flagctl.cmd_plan(SimpleNamespace(flag="priority_flag", rollout=100))

    out = capsys.readouterr().out
    assert "disabled" in out
    assert "Would turn ON (0)" in out


def test_plan_leaves_deactivated_users_off(flag_file, capsys, monkeypatch):
    """A deactivated account is logged out on the server, so plan must not count it as ON."""
    added = find_id("priority_flag", 40, 70)
    stay = find_id("priority_flag", 0, 40)
    inactive = user(added, is_active=False)
    monkeypatch.setattr(flagctl, "iter_users", lambda: [inactive])

    flagctl.cmd_plan(SimpleNamespace(flag="priority_flag", rollout=70))

    out = capsys.readouterr().out
    assert "Would turn ON (0)" in out
    assert "Inactive (deactivated) (1)" in out
    assert f"u{added}@example.com" in out
    bucket = flags.bucket("priority_flag", stay)
    assert flagctl.effective("priority_flag", user(stay, is_active=False)) == f"OFF (inactive) (b={bucket:02d})"
    assert flagctl.effective("priority_flag", user(stay)).startswith("ON ")


def test_plan_unknown_flag_does_not_write(flag_file):
    before = flag_file.read_text()
    with pytest.raises(SystemExit, match="no usable flag"):
        flagctl.cmd_plan(SimpleNamespace(flag="nope", rollout=10))
    assert flag_file.read_text() == before


def test_set_can_raise_the_rollout(flag_file, capsys):
    flagctl.cmd_set(SimpleNamespace(flag="priority_flag", on=False, off=False, rollout=70))
    saved = json.loads(flag_file.read_text())
    assert saved["priority_flag"] == {"enabled": True, "rollout": 70}
    assert saved["empty_state_nudge"]["rollout"] == 50
    assert "priority_flag" in capsys.readouterr().out


def test_set_refuses_to_lower_the_rollout(flag_file):
    before = flag_file.read_text()
    with pytest.raises(SystemExit, match="refusing to lower") as exc:
        flagctl.cmd_set(SimpleNamespace(
            flag="priority_flag", on=False, off=False, rollout=10, allow_shrink=False))
    assert "plan priority_flag --rollout 10" in str(exc.value)
    assert flag_file.read_text() == before


def test_set_allow_shrink_lowers_the_rollout(flag_file):
    flagctl.cmd_set(SimpleNamespace(
        flag="priority_flag", on=False, off=False, rollout=10, allow_shrink=True))
    assert json.loads(flag_file.read_text())["priority_flag"]["rollout"] == 10


def test_set_rejects_a_rollout_outside_0_100(flag_file):
    before = flag_file.read_text()
    with pytest.raises(SystemExit):
        flagctl.cmd_set(SimpleNamespace(flag="priority_flag", on=False, off=False, rollout=150))
    assert flag_file.read_text() == before


def test_kill_turns_the_flag_off_and_keeps_the_rollout(flag_file, capsys):
    flagctl.cmd_kill(SimpleNamespace(flag="priority_flag"))
    saved = json.loads(flag_file.read_text())["priority_flag"]
    assert saved == {"enabled": False, "rollout": 40}
    assert "Kill switch active" in capsys.readouterr().out


@pytest.mark.parametrize("bad_rollout", [None, "abc", [1]])
def test_kill_works_when_the_rollout_is_broken(flag_file, capsys, bad_rollout):
    """The emergency switch must never be blocked by a bad rollout value."""
    flag_file.write_text(json.dumps({"priority_flag": {"enabled": True, "rollout": bad_rollout}}))
    flagctl.cmd_kill(SimpleNamespace(flag="priority_flag"))
    saved = json.loads(flag_file.read_text())["priority_flag"]
    assert saved == {"enabled": False, "rollout": bad_rollout}
    assert "Kill switch active" in capsys.readouterr().out


def test_set_refuses_to_change_a_broken_rollout(flag_file):
    flag_file.write_text(json.dumps({"priority_flag": {"enabled": True, "rollout": None}}))
    before = flag_file.read_text()
    with pytest.raises(SystemExit, match="not an integer"):
        flagctl.cmd_set(SimpleNamespace(
            flag="priority_flag", on=False, off=False, rollout=50, allow_shrink=False))
    assert flag_file.read_text() == before


def test_status_survives_a_hand_edited_file_and_shows_what_the_server_uses(
        flag_file, capsys, monkeypatch, app):
    flag_file.write_text(json.dumps({
        "priority_flag": True,                                  # not an object
        "quick_add": {"enabled": "false", "rollout": 150},      # string, out of range
        "empty_state_nudge": {"enabled": True, "rollout": 40},  # fine
    }))
    monkeypatch.setattr(flagctl, "app_context", app.app_context)
    create_user(app, "alice")

    flagctl.cmd_status(SimpleNamespace())

    rows = {line.split()[0]: line for line in capsys.readouterr().out.splitlines() if line.strip()}
    assert "INVALID" in rows["priority_flag"]
    assert "100%" in rows["quick_add"] and "server uses 100%" in rows["quick_add"]
    assert "live" not in rows["quick_add"], '"false" is not True: the server keeps it off'
    assert "live" in rows["empty_state_nudge"]
    assert "server uses" not in rows["empty_state_nudge"]
    assert "alice@example.com" in rows


def test_set_refuses_a_broken_flag_entry(flag_file):
    flag_file.write_text(json.dumps({"priority_flag": "yes"}))
    with pytest.raises(SystemExit):
        flagctl.cmd_set(SimpleNamespace(flag="priority_flag", on=True, off=False, rollout=None))
    assert json.loads(flag_file.read_text())["priority_flag"] == "yes"
