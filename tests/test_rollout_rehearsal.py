"""Rollout rehearsal: the Dec 15 demo, run as a test.

The operator changes the flag with the real CLI (flagctl.main with argv), and every
check asks the running server over HTTP, one page load per signed-in user. So these
tests cover the whole path an operator relies on: flagctl writes flags.json, the
server re-reads it on the next request, and /healthz reports what the server uses.

Run it alone with a step-by-step log:  pytest tests/test_rollout_rehearsal.py -v -s
The repo's flags.json is never touched (FLAGS_FILE points at a temp file).
"""
import json
import sys
from types import SimpleNamespace

import pytest

import flagctl
import flags
from conftest import create_user, login_as
from models import Todo, User, db

FLAG = "priority_flag"
USERS = 40
RAMP = (0, 10, 25, 50, 75, 100)


@pytest.fixture
def flag_file(tmp_path, monkeypatch):
    path = tmp_path / "flags.json"
    path.write_text(json.dumps({FLAG: {"enabled": True, "rollout": 0}}))
    monkeypatch.setattr(flags, "FLAGS_FILE", path)
    monkeypatch.delenv("FLAGS_KILL", raising=False)
    return path


@pytest.fixture
def team(app, flag_file, monkeypatch):
    """40 users and one admin, each signed in on their own client with one todo."""
    ids = [create_user(app, f"user{n}") for n in range(USERS)]
    admin = create_user(app, "admin", role="admin")
    with app.app_context():
        todos = {}
        for uid in [*ids, admin]:
            todo = Todo(user_id=uid, title="rehearsal todo")
            db.session.add(todo)
            db.session.flush()
            todos[uid] = todo.id
        db.session.commit()
        accounts = [SimpleNamespace(id=u.id, email=u.email, role=u.role, is_active=u.is_active)
                    for u in User.query.order_by(User.id)]
    # flagctl plan reads users from the default database; point it at the test one.
    monkeypatch.setattr(flagctl, "iter_users", lambda: accounts)
    clients = {uid: login_as(app.test_client(), uid) for uid in [*ids, admin]}
    return SimpleNamespace(clients=clients, users=set(ids), admin=admin, todos=todos)


def flagctl_cli(monkeypatch, *argv):
    """Run flagctl exactly as `python flagctl.py ...` would."""
    monkeypatch.setattr(sys, "argv", ["flagctl.py", *argv])
    flagctl.main()


def who_sees(team):
    """Ask the server: which users get the priority flag button on their list?"""
    seen = set()
    for uid, client in team.clients.items():
        response = client.get("/")
        assert response.status_code == 200, f"user {uid} got {response.status_code}"
        if 'data-testid="flag-button"' in response.get_data(as_text=True):
            seen.add(uid)
    return seen


def health(app):
    response = app.test_client().get("/healthz")
    assert response.status_code == 200
    return response.get_json()["flags"].get(FLAG)


def test_ramp_up_only_adds_users_and_matches_the_plan(team, app, monkeypatch):
    before = who_sees(team)
    assert before == {team.admin}, "at 0% only the admin (bypass_rollout) sees the feature"
    print(f"\n  rollout   0%: {len(before - {team.admin}):>2}/{USERS} users ON (+ admin)")

    for step in RAMP[1:]:
        preview = flagctl.rollout_preview(FLAG, step, flagctl.iter_users())
        planned = {user.id for user, _ in preview["added"]}
        assert preview["removed"] == [], "raising the rollout must not plan any removals"

        flagctl_cli(monkeypatch, "set", FLAG, "--rollout", str(step))
        after = who_sees(team)

        assert before <= after, "sticky rollout: nobody who had the feature may lose it"
        assert after - before == planned, "plan and the server disagree about who turns ON"
        assert health(app) == {"enabled": True, "rollout": step, "killed": False}
        print(f"  rollout {step:>3}%: {len(after - {team.admin}):>2}/{USERS} users ON "
              f"(+{len(planned)} as planned)")
        before = after

    assert before == team.users | {team.admin}, "at 100% every user has the feature"


def test_kill_switch_turns_everyone_off_and_restore_brings_back_the_same_users(
        team, app, monkeypatch):
    flagctl_cli(monkeypatch, "set", FLAG, "--rollout", "50")
    at_50 = who_sees(team)
    on_user = min(at_50 - {team.admin})

    flagctl_cli(monkeypatch, "kill", FLAG)

    assert who_sees(team) == set(), "kill switch: OFF for every user, admin included"
    denied = team.clients[on_user].post(f"/todos/{team.todos[on_user]}/flag")
    assert denied.status_code == 403, "a hidden button is not enough, the server must refuse"
    assert health(app) == {"enabled": False, "rollout": 50, "killed": False}

    flagctl_cli(monkeypatch, "set", FLAG, "--on")

    assert who_sees(team) == at_50, "turning it back on must restore exactly the same users"
    allowed = team.clients[on_user].post(f"/todos/{team.todos[on_user]}/flag")
    assert allowed.status_code == 302


def test_env_kill_switch_overrides_the_file_and_lifting_it_restores_users(
        team, app, flag_file, monkeypatch):
    flagctl_cli(monkeypatch, "set", FLAG, "--rollout", "50")
    at_50 = who_sees(team)
    file_before = flag_file.read_text()

    monkeypatch.setenv("FLAGS_KILL", FLAG)

    assert who_sees(team) == set()
    assert health(app) == {"enabled": False, "rollout": 50, "killed": True}
    assert flag_file.read_text() == file_before, "the env kill switch must not edit the file"

    monkeypatch.delenv("FLAGS_KILL")

    assert who_sees(team) == at_50
    assert health(app)["killed"] is False


def test_lowering_the_rollout_is_refused_and_nobody_loses_the_feature(
        team, flag_file, monkeypatch):
    flagctl_cli(monkeypatch, "set", FLAG, "--rollout", "50")
    at_50 = who_sees(team)
    file_before = flag_file.read_text()

    with pytest.raises(SystemExit) as refused:
        flagctl_cli(monkeypatch, "set", FLAG, "--rollout", "20")

    assert "refusing to lower" in str(refused.value)
    assert flag_file.read_text() == file_before
    assert who_sees(team) == at_50


@pytest.mark.parametrize("broken", ["{not json", "", "[]", '{"priority_flag": true}'],
                         ids=["bad-json", "empty", "list", "not-an-object"])
def test_a_broken_flags_file_fails_closed_and_recovers(team, app, flag_file, monkeypatch, broken):
    flagctl_cli(monkeypatch, "set", FLAG, "--rollout", "50")
    at_50 = who_sees(team)
    good = flag_file.read_text()

    flag_file.write_text(broken)

    assert who_sees(team) == set(), "fail closed: every page loads, nobody gets the feature"
    assert health(app) in (None, {"enabled": False, "rollout": 0, "killed": False})

    flag_file.write_text(good)

    assert who_sees(team) == at_50, "fixing the file restores the same users, no restart"


@pytest.mark.parametrize("raw, used", [(150, 100), (-5, 0), ("abc", 0), (None, 0), ("30", 30)])
def test_healthz_reports_the_rollout_the_server_really_uses(team, app, flag_file, raw, used):
    flag_file.write_text(json.dumps({FLAG: {"enabled": True, "rollout": raw}}))

    assert health(app)["rollout"] == used
    expected = {uid for uid in team.users if flags.bucket(FLAG, uid) < used}
    assert who_sees(team) == expected | {team.admin}
