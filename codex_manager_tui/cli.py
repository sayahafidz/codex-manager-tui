import argparse
import json
import shutil
import sys

from .accounts import (
    Manager, format_quota, import_summary, label, local_time, login_in_terminal,
    match_account, plain, quota_windows, refresh_summary, window_label,
)
from .service import VERSION, ManagerError, Service


def parser():
    cli = argparse.ArgumentParser(
        prog="codex-manager",
        description="Manage Codex accounts from your terminal. Run without arguments to open the dashboard.",
    )
    cli.add_argument("--version", action="version", version=f"%(prog)s (service v{VERSION})")
    commands = cli.add_subparsers(dest="command")
    commands.add_parser("setup", help="Download and verify the Codex-Manager service")
    commands.add_parser("doctor", help="Check the service and the target Codex profile")
    commands.add_parser("add", help="Authorize an account with a device code")
    imported = commands.add_parser("import", help="Import a ChatGPT Codex auth or Codex-Manager JSON file")
    imported.add_argument("path", nargs="?", help="Defaults to auth.json under CODEX_HOME")
    for name, help_text in (("list", "List accounts and quota"), ("status", "Show the active Codex profile")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--json", action="store_true")
    switch = commands.add_parser("switch", help="Switch Codex CLI to a configured account")
    switch.add_argument("account", help="Account ID, label, or unique part of either")
    switch.add_argument("-y", "--yes", action="store_true", help="Confirm the profile change")
    switch.add_argument("--launch", action="store_true", help="Open Codex after verifying the switch")
    launch = commands.add_parser("launch", help="Open a new Codex session with the verified account")
    launch.add_argument("--resume", metavar="SESSION", help="Resume a Codex conversation by session ID")
    restore = commands.add_parser("restore-profile", help="Restore the Codex profile saved before switching")
    restore.add_argument("-y", "--yes", action="store_true", help="Confirm the profile change")
    refresh = commands.add_parser("refresh", help="Refresh quota for one account or all accounts")
    refresh.add_argument("account", nargs="?", help="Account ID, label, or unique part of either")
    service = commands.add_parser("service", help="Manage the local upstream service")
    service.add_argument("action", choices=("start", "stop", "status"))
    return cli


def confirm(message, yes):
    if yes:
        return True
    if not sys.stdin.isatty():
        raise ManagerError("Use --yes to confirm when running without an interactive terminal")
    return input(f"{plain(message)} [y/N] ").strip().casefold() in ("y", "yes")


def print_accounts(data, as_json):
    rows = []
    for account in data.accounts:
        windows = quota_windows(data.usage.get(account["id"], {}), account.get("planType"))
        rows.append({
            "id": account["id"],
            "label": label(account),
            "plan": account.get("planType"),
            "status": account.get("status"),
            "active": account["id"] == data.active,
            "quota": [
                {"window": window_label(window, default), "remaining": format_quota(window), "resetsAt": window[1]}
                for window, default in zip(windows, ("5h", "7d"))
            ],
        })
    if as_json:
        print(json.dumps(rows, ensure_ascii=True, indent=2))
    elif not rows:
        print("No accounts. Run codex-manager add or codex-manager import.")
    else:
        for row in rows:
            marker = "*" if row["active"] else " "
            quota = "  ".join(
                f"{item['window']} {item['remaining']} (reset {local_time(item['resetsAt'])})"
                for item in row["quota"]
            )
            print(plain(f"{marker} {row['label']} | {row['plan'] or '—'} | "
                        f"{row['status']} | {quota} | {row['id']}"))


def print_profile(data, as_json):
    account = data.account(data.active)
    result = {
        "codexHome": data.profile.get("codexHome"),
        "mode": data.profile["mode"],
        "activeAccount": label(account) if account else data.active,
        "activeAccountId": data.active,
        "hasBackup": data.profile.get("hasBackup", False),
        "serviceVersion": data.version,
    }
    if as_json:
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        print(plain(f"{result['activeAccount'] or '—'} | {result['mode']} | {result['codexHome']}"))
        if data.profile.get("error"):
            print(plain(data.profile["error"]))


def run(args):
    service = Service()
    command = args.command
    if command == "setup":
        print("Installing the verified Codex-Manager Linux service…", flush=True)
        print(service.install())
        service.start()
        print(f"Service ready at {service.url}. Run codex-manager to open the dashboard.")
        return 0
    if command == "service":
        if args.action == "stop":
            service.stop()
            print("Service stopped.")
            return 0
        client = service.start() if args.action == "start" else service.client()
        version = client.call("initialize").get("version")
        print(f"Service v{version} at {client.url}")
        return 0
    if command == "doctor":
        print(f"Codex CLI: {shutil.which('codex') or 'missing from PATH'}")
        print(f"Codex home: {service.codex_home}")
        print(f"Service: {service.url}")
        if not service.external_url:
            print(f"Binary: {service.binary} ({'installed' if service.binary.is_file() else 'missing'})")
            print(f"Service log: {service.log}")
        client = service.client()
        client.request("GET", "/health")
        info = client.call("initialize")
        profile = Manager(service, client).profile()
        print(plain(f"Service v{info.get('version')} / {info.get('platformOs')} · profile {profile['mode']}"))
        if profile.get("error"):
            raise ManagerError(profile["error"])
        return 0
    if command is None and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ManagerError("The dashboard needs an interactive terminal. Use --help for CLI commands")
    if (command == "launch" or (command == "switch" and args.launch)) and not (
        sys.stdin.isatty() and sys.stdout.isatty()
    ):
        raise ManagerError("Launching Codex requires an interactive terminal")

    manager = Manager(service, service.start())
    if command is None:
        from .tui import run_dashboard
        launch = run_dashboard(manager)
        if launch:
            return launch.run()
    elif command == "list":
        print_accounts(manager.dashboard(), args.json)
    elif command == "status":
        print_profile(manager.dashboard(), args.json)
    elif command == "add":
        login_in_terminal(manager)
    elif command == "import":
        result = manager.import_auth(args.path or service.codex_home / "auth.json")
        print(import_summary(result))
        return int(bool(result["failed"]))
    elif command == "refresh":
        account = match_account(manager.accounts(), args.account) if args.account else None
        print(refresh_summary(manager.refresh(account["id"] if account else None)))
    elif command == "switch":
        account = match_account(manager.accounts(), args.account)
        action = " and open Codex" if args.launch else ""
        if not confirm(f"Switch {service.codex_home} to {label(account)}{action}?", args.yes):
            return 1
        result = manager.switch(account["id"], launch=args.launch)
        if result.command:
            try:
                print(plain(f"Verified account: {label(account)}. Opening Codex…"), flush=True)
                return result.command.run()
            finally:
                result.command.close()
        print(plain(f"Verified account: {label(account)}. Run codex-manager launch to use it."))
    elif command == "launch":
        return manager.prepare_launch(args.resume).run()
    elif command == "restore-profile":
        if not manager.profile().get("hasBackup"):
            raise ManagerError("This Codex profile has no backup")
        if not confirm(f"Restore the saved profile in {service.codex_home}?", args.yes):
            return 1
        manager.restore_profile()
        print("Profile restored. Restart Codex CLI to load it.")
    return 0


def main(argv=None):
    try:
        return run(parser().parse_args(argv))
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (EOFError, OSError, ManagerError) as exc:
        print(f"codex-manager: {plain(exc)}", file=sys.stderr)
        return 1
