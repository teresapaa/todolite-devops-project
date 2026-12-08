"""Operator tool for the feature toggles.

  python flagctl.py status                         flags + which variant each user gets
  python flagctl.py plan priority_flag --rollout 70  who would flip; writes nothing
  python flagctl.py set priority_flag --on         turn a flag on (keeps its rollout)
  python flagctl.py set priority_flag --rollout 20 roll out to 20% of users
  python flagctl.py kill priority_flag             kill switch: OFF for everyone
  python flagctl.py report                         success + guardrail metrics per variant

The server re-reads flags.json on every request, so changes apply without a restart.
`set` refuses to lower a rollout unless --allow-shrink is passed: a lower percentage
turns users OFF, and a sticky rollout is only supposed to add users. Run `plan` first.
"""
import argparse
import json
import os
import sys
from datetime import timedelta
from statistics import median
from types import SimpleNamespace

import flags

SUCCESS_SECONDS = 60          # H1: first todo within 60 s
COMPLETE_WINDOW = timedelta(days=7)  # H2: completed within 7 days


def write_flags(data):
    tmp = flags.FLAGS_FILE.with_suffix(".json.tmp")
    lines = ",\n".join(f'  "{name}": {json.dumps(cfg)}' for name, cfg in data.items())
    tmp.write_text("{\n" + lines + "\n}\n")
    os.replace(tmp, flags.FLAGS_FILE)  # atomic: the server never reads a half-written file


def app_context():
    from app import create_app
    return create_app().app_context()


def cmd_status(_args):
    data, killed = flags.load_flags(), flags.killed_flags()
    print(f"flags file: {flags.FLAGS_FILE}")
    print(f"FLAGS_KILL: {', '.join(sorted(killed)) or '(none)'}\n")
    print(f"{'flag':<20}{'enabled':<10}{'rollout':<10}state")
    for name, cfg in data.items():
        # Show what the server uses, not the raw file: status is the tool you run when
        # something is wrong, so it must not crash on a hand-edited file.
        if not isinstance(cfg, dict):
            print(f"{name:<20}{'-':<10}{'-':<10}INVALID: not an object, the server treats it as OFF")
            continue
        state = "KILLED (env)" if name in killed else ("live" if cfg.get("enabled") is True else "off")
        rollout = flags.clamp_rollout(cfg)
        raw = cfg.get("rollout", 0)
        if type(raw) is not int or raw != rollout:
            state += f"  (file rollout {raw!r}, server uses {rollout}%)"
        print(f"{name:<20}{str(cfg.get('enabled')):<10}{str(rollout) + '%':<10}{state}")

    from models import User
    with app_context():
        users = User.query.order_by(User.id).all()
        if not users:
            return
        width = max(len(u.email) for u in users) + 2
        print(f"\n{'user':<{width}}{'role':<8}" + "".join(f"{n:<20}" for n in data))
        for user in users:
            cells = "".join(effective(n, user).ljust(20) for n in data)
            print(f"{user.email:<{width}}{user.role:<8}{cells}")
        print("\nb = sticky bucket 0-99; a user is ON when b < rollout. Admins bypass the rollout "
              "(feature:bypass_rollout),\nbut the kill switch turns the feature off for them too.")


def user_state(flag_name, user, enabled, rollout):
    """authz.feature_state(), the rule the server uses. Imported lazily so commands
    that never look at users (set, kill) do not import Flask."""
    from authz import feature_state
    return feature_state(flag_name, user, enabled, rollout)


def effective(name, user):
    """Same inputs and rule as authz.feature_enabled(), for a user outside a request."""
    state, bucket = user_state(name, user, flags.is_enabled(name), flags.rollout(name))
    label = f"(b={bucket:02d})"
    if state == "on":
        return f"ON {label}"
    if state == "admin":
        return "ON (admin)"
    if state == "off-role":
        return "OFF (role)"
    if state == "inactive":
        return f"OFF (inactive) {label}"
    return f"OFF {label}"


def iter_users():
    """Copies callers can use after the session closes. is_active included: a
    deactivated account is logged out on the server and must not show as ON."""
    from models import User
    with app_context():
        return [
            SimpleNamespace(id=user.id, email=user.email, role=user.role, is_active=user.is_active)
            for user in User.query.order_by(User.id).all()
        ]


def flag_config(flag_name):
    """(enabled, rollout) or None when the flag is missing or not a valid object."""
    cfg = flags.load_flags().get(flag_name)
    if not isinstance(cfg, dict):
        return None
    try:
        rollout = int(cfg.get("rollout", 0))
    except (TypeError, ValueError):
        return None
    if not 0 <= rollout <= 100:
        return None
    return cfg.get("enabled") is True, rollout


def rollout_preview(flag_name, new_rollout, users):
    """Who would change if the rollout moved to new_rollout. Does not write."""
    current = flag_config(flag_name)
    if current is None:
        return None
    enabled, old = current
    killed = flag_name in flags.killed_flags()
    live = enabled and not killed  # what the server sees: FLAGS_KILL overrides the file
    groups = {key: [] for key in (
        "added", "removed", "stay_on", "stay_off", "admins", "no_role", "inactive")}
    for user in users:
        before, bucket = user_state(flag_name, user, live, old)
        after, _ = user_state(flag_name, user, live, new_rollout)
        row = (user, bucket)
        if before == "inactive" or after == "inactive":
            groups["inactive"].append(row)
        elif before == "admin" or after == "admin":
            groups["admins"].append(row)
        elif before == "off-role" or after == "off-role":
            groups["no_role"].append(row)
        elif before != "on" and after == "on":
            groups["added"].append(row)
        elif before == "on" and after != "on":
            groups["removed"].append(row)
        elif after == "on":
            groups["stay_on"].append(row)
        else:
            groups["stay_off"].append(row)
    return {
        "enabled": enabled,
        "old": old,
        "killed": killed,
        **groups,
    }


def _print_group(title, rows):
    print(f"\n{title} ({len(rows)})")
    if not rows:
        print("  (none)")
        return
    for user, bucket in rows:
        print(f"  {user.email:<28} b={bucket:02d}  {user.role}")


def cmd_plan(args):
    if not 0 <= args.rollout <= 100:
        sys.exit("rollout must be 0-100")
    # Reject a bad flag name before opening the app. A typo must not need a database.
    if flag_config(args.flag) is None:
        sys.exit(f"no usable flag named {args.flag} in {flags.FLAGS_FILE}")
    preview = rollout_preview(args.flag, args.rollout, iter_users())
    print(f"{args.flag}: rollout {preview['old']}% -> {args.rollout}%  enabled={preview['enabled']}")
    if preview["killed"]:
        print("FLAGS_KILL lists this flag, so the server keeps it OFF for everyone.")
        print("You can still stage the number, but nobody changes until the kill is lifted.")
    elif not preview["enabled"]:
        print("The flag is disabled, so nobody sees it until you turn it on.")
    if args.rollout < preview["old"]:
        print(f"WARNING: lowering the rollout would turn {len(preview['removed'])} user(s) OFF.")
        print("Sticky rollout is meant to only add users. set refuses this without --allow-shrink.")
    _print_group("Would turn ON", preview["added"])
    _print_group("Would turn OFF", preview["removed"])
    _print_group("Stay ON", preview["stay_on"])
    _print_group("Stay OFF", preview["stay_off"])
    _print_group("Admins (bypass rollout)", preview["admins"])
    _print_group("Inactive (deactivated)", preview["inactive"])
    print("\nNo file was written.")
    print(f"Apply with: python flagctl.py set {args.flag} --rollout {args.rollout}")


def cmd_set(args):
    data = flags.load_flags()
    cfg = data.get(args.flag)
    if not isinstance(cfg, dict):
        if cfg is not None:
            sys.exit(f"{args.flag} in flags.json is not an object, refusing to edit it")
        cfg = {"enabled": False, "rollout": 0}
        data[args.flag] = cfg
    if args.on:
        cfg["enabled"] = True
    if args.off:
        cfg["enabled"] = False
    if args.rollout is not None:
        if not 0 <= args.rollout <= 100:
            sys.exit("rollout must be 0-100")
        # Only parse the stored rollout when we are changing it, so --on/--off and
        # the kill switch still work on a flag whose rollout was hand-edited badly.
        try:
            old = int(cfg.get("rollout", 0))
        except (TypeError, ValueError):
            sys.exit(f"{args.flag} rollout is not an integer, refusing to edit it")
        if args.rollout < old and not getattr(args, "allow_shrink", False):
            sys.exit(
                f"refusing to lower {args.flag} from {old}% to {args.rollout}%.\n"
                "A lower rollout turns users OFF. Preview first:\n"
                f"  python flagctl.py plan {args.flag} --rollout {args.rollout}\n"
                "Pass --allow-shrink only if you really mean to remove users."
            )
        cfg["rollout"] = args.rollout
    write_flags(data)
    print(f"{args.flag}: {json.dumps(cfg)}")


def cmd_kill(args):
    args.on, args.off, args.rollout, args.allow_shrink = False, True, None, False
    cmd_set(args)
    print("Kill switch active: the next request sees the feature OFF for every user.")


def pct(part, whole):
    return f"{100 * part / whole:5.1f}%" if whole else "   n/a"


def cmd_report(_args):
    from models import Event, Todo
    with app_context():
        def events(name, flag, var):
            return Event.query.filter_by(name=name, flag=flag, variant=var).all()

        print("H1  empty_state_nudge  (success: first todo within 60 s; "
              "guardrails: fast deletes, errors)")
        print(f"  {'variant':<8}{'users':>6}{'1st todo':>10}{'<=60s':>8}{'median s':>10}"
              f"{'created':>9}{'fast del':>10}{'errors':>8}")
        for var in ("off", "on"):
            users = {e.user_id for e in events("empty_list_view", "empty_state_nudge", var)}
            firsts = [e for e in events("first_todo", "empty_state_nudge", var) if e.value is not None]
            fast = [e for e in firsts if e.value <= SUCCESS_SECONDS]
            created = len(events("todo_created", "empty_state_nudge", var))
            deleted = len(events("todo_deleted_fast", "empty_state_nudge", var))
            errors = len(events("error", "empty_state_nudge", var))
            med = f"{median(e.value for e in firsts):.1f}" if firsts else "n/a"
            print(f"  {var:<8}{len(users):>6}{len(firsts):>10}{pct(len(fast), len(users)):>8}"
                  f"{med:>10}{created:>9}{pct(deleted, created):>10}{errors:>8}")

        print("\nH2  priority_flag  (success: flagged todos completed within 7 days more often; "
              "guardrails: overall completion, errors, server denials)")
        print(f"  {'variant':<8}{'users':>6}{'group':>12}{'todos':>7}{'done<=7d':>10}{'errors':>8}{'denied':>8}")
        for var in ("off", "on"):
            users = {e.user_id for e in events("exposure", "priority_flag", var)}
            todos = Todo.query.filter(Todo.user_id.in_(users)).all() if users else []
            groups = {"all": todos}
            if var == "on":
                groups["flagged"] = [t for t in todos if t.flagged]
                groups["unflagged"] = [t for t in todos if not t.flagged]
            errors = len(events("error", "priority_flag", var))
            denied = len(Event.query.filter_by(name="flag_denied", flag="priority_flag").all()) if var == "off" else 0
            for i, (group, items) in enumerate(groups.items()):
                done = [t for t in items if t.completed_at and t.completed_at - t.created_at <= COMPLETE_WINDOW]
                head = (f"  {var:<8}{len(users):>6}" if i == 0 else " " * 16)
                tail = f"{errors:>8}{denied:>8}" if i == 0 else ""
                print(f"{head}{group:>12}{len(items):>7}{pct(len(done), len(items)):>10}{tail}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status").set_defaults(func=cmd_status)
    p_set = sub.add_parser("set")
    p_set.add_argument("flag")
    group = p_set.add_mutually_exclusive_group()
    group.add_argument("--on", action="store_true")
    group.add_argument("--off", action="store_true")
    p_set.add_argument("--rollout", type=int)
    p_set.add_argument("--allow-shrink", action="store_true",
                       help="allow a lower rollout, which turns some users OFF")
    p_set.set_defaults(func=cmd_set)
    p_plan = sub.add_parser("plan", help="preview a rollout; does not write flags.json")
    p_plan.add_argument("flag")
    p_plan.add_argument("--rollout", type=int, required=True)
    p_plan.set_defaults(func=cmd_plan)
    p_kill = sub.add_parser("kill")
    p_kill.add_argument("flag")
    p_kill.set_defaults(func=cmd_kill)
    sub.add_parser("report").set_defaults(func=cmd_report)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
