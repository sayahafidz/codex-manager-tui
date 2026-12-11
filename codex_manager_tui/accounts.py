import base64
import json
import math
import shutil
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .codex import CodexLaunch, codex_executable, read_profile_identity, verify_codex_account
from .service import ManagerError


@dataclass(frozen=True)
class Dashboard:
    accounts: list
    usage: dict
    profile: dict
    version: str

    @property
    def active(self):
        return self.profile.get("selectedAccountId")

    def account(self, account_id):
        return next((account for account in self.accounts if account["id"] == account_id), None)


@dataclass(frozen=True)
class SwitchResult:
    profile: dict
    command: CodexLaunch | None = None


class SwitchError(ManagerError):
    def __init__(self, message, profile):
        super().__init__(message)
        self.profile = profile


def label(account):
    return account.get("label") or account["id"]


def plain(value):
    return "".join(
        char if not unicodedata.category(char).startswith("C") else " "
        for char in str(value or "")
    )


def _window_minutes(value):
    if type(value) is int and value > 0:
        return value
    if isinstance(value, float) and value > 0 and value.is_integer():
        return int(value)
    return None


def quota_windows(usage, plan=None):
    minutes = _window_minutes(usage.get("windowMinutes"))
    short = (usage.get("usedPercent"), usage.get("resetsAt"), minutes)
    long = (
        usage.get("secondaryUsedPercent"),
        usage.get("secondaryResetsAt"),
        _window_minutes(usage.get("secondaryWindowMinutes")),
    )
    free = (plan or "").casefold() == "free"
    weekly = minutes > 1445 if minutes is not None else free
    if weekly and not any(value is not None for value in long):
        short, long = (None, None, None), short
    return short, long


def _quota_timestamp(value):
    if type(value) not in (int, float) or value <= 0:
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _quota_duration(seconds):
    minutes = int(seconds) // 60
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m"


def quota_reset_countdown(timestamp, now):
    timestamp = _quota_timestamp(timestamp)
    if timestamp is None:
        return "Reset time unavailable"
    if timestamp <= now:
        return "Reset due · refresh quota"
    seconds = timestamp - now
    duration = "<1m" if seconds < 60 else _quota_duration(seconds)
    return f"Reset in {duration}"


def quota_sample_age(timestamp, now):
    timestamp = _quota_timestamp(timestamp)
    if timestamp is None or timestamp > now:
        return "Quota age unavailable"
    seconds = now - timestamp
    if seconds < 60:
        return "Updated just now"
    return f"Updated {_quota_duration(seconds)} ago"


def remaining(used):
    return None if used is None else max(0, min(100, 100 - used))


def format_quota(window):
    value = remaining(window[0])
    return "—" if value is None else f"{value:g}%"


def window_label(window, default):
    minutes = window[2]
    if not minutes:
        return default
    for unit, period in (("d", 1440), ("h", 60)):
        if minutes % period == 0:
            return f"{minutes // period}{unit}"
    return f"{minutes}m"


def local_time(timestamp, fmt="%d %b %H:%M"):
    if not timestamp:
        return "—"
    try:
        return datetime.fromtimestamp(timestamp).strftime(fmt)
    except (OSError, OverflowError, TypeError, ValueError):
        return "—"


def match_account(accounts, query):
    folded = query.casefold()
    for account in accounts:
        if account["id"] == query:
            return account
    exact = [account for account in accounts if label(account).casefold() == folded]
    matches = exact or [
        account for account in accounts
        if any(folded in value.casefold() for value in (account["id"], label(account)))
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ManagerError("Several accounts match. Use the full account ID from codex-manager list")
    raise ManagerError("Account not found")


class Manager:
    def __init__(self, service, client):
        self.client = client
        self.service = service

    def accounts(self):
        return self.client.call("account/list")["items"]

    def profile(self):
        return self.client.call("codexProfile/get", {"codexHome": str(self.service.codex_home)})

    def dashboard(self):
        info = self.client.call("initialize")
        usage = self.client.call("account/usage/list")["items"]
        return Dashboard(
            self.accounts(),
            {item["accountId"]: item for item in usage if item.get("accountId")},
            self.profile(),
            info.get("version", "?"),
        )

    def switch(self, account_id, *, launch=False):
        executable = codex_executable()
        with self.service.profile_locked() as lock, self.service.locked():
            try:
                self.client.call("codexProfile/applyDirectAccount", {
                    "accountId": account_id,
                    "codexHome": str(self.service.codex_home),
                    "reloadAfterSwitch": False,
                }, timeout=90)
                profile = self.verify_profile(executable, account_id)
            except (ManagerError, OSError) as exc:
                try:
                    profile = self.profile()
                except (ManagerError, OSError):
                    profile = None
                if profile is None or profile.get("error"):
                    profile = None
                    status = "Saved profile state is unknown."
                elif profile.get("mode") == "direct_account" and profile.get("selectedAccountId") == account_id:
                    status = "Profile saved, account unverified."
                else:
                    status = "Could not confirm the account switch."
                raise SwitchError(f"{status} {exc}", profile) from None
            command = CodexLaunch(executable, self.service.codex_home, lock) if launch else None
            return SwitchResult(profile, command)

    def verify_profile(self, executable, expected_account_id=None):
        profile = self.profile()
        active = profile.get("selectedAccountId")
        if profile.get("error") or profile.get("mode") != "direct_account" or not active:
            raise ManagerError("Select a ChatGPT account in Codex Manager first")
        if expected_account_id is not None and active != expected_account_id:
            raise ManagerError("The profile still points to a different account. Try switching again.")
        account = next((item for item in self.accounts() if item["id"] == active), None)
        if account is None:
            raise ManagerError("The account selected in this profile is missing from Codex Manager")
        identity = read_profile_identity(self.service.codex_home, active, label(account))
        verify_codex_account(executable, self.service.codex_home, identity)
        return profile

    def prepare_launch(self, resume=None, *, expected_account_id=None):
        executable = codex_executable()
        with self.service.profile_locked() as lock, self.service.locked():
            self.verify_profile(executable, expected_account_id)
            return CodexLaunch(executable, self.service.codex_home, lock, resume)

    def restore_profile(self):
        with self.service.profile_locked(), self.service.locked():
            return self.client.call(
                "codexProfile/restore", {"codexHome": str(self.service.codex_home)}, timeout=90,
            )

    def refresh(self, account_id=None):
        params = {"accountId": account_id} if account_id else {}
        return self.client.call("account/usage/refresh", params, timeout=90)

    def logs(self):
        return self.client.call("requestlog/list", {"page": 1, "pageSize": 50})["items"]

    def import_auth(self, path):
        path = Path(path).expanduser()
        if not path.is_file():
            raise ManagerError("Select a local account JSON file")
        with path.open("rb") as source:
            data = source.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise ManagerError("Account JSON exceeds 4 MiB")
        try:
            content = data.decode("utf-8-sig")
            json.loads(content)
        except (UnicodeError, ValueError):
            raise ManagerError("File does not contain valid UTF-8 JSON") from None
        return self.client.call("account/import", {"contents": [content]}, timeout=90)

    def start_login(self):
        return self.client.call("account/login/start", {
            "type": "chatgptDeviceCode", "openBrowser": False,
        }, timeout=75)

    def login_status(self, login):
        return self.client.call("account/login/status", {"loginId": login["loginId"]})

    def cancel_login(self, login):
        return self.client.call("account/login/cancel", {"loginId": login["loginId"]})


def import_summary(result):
    return f"Import: {result['created']} added, {result['updated']} updated, {result['failed']} failed."


def refresh_summary(result):
    return f"Quota refresh: {result['processed']} of {result['total']} accounts processed."


def open_verification_url(login):
    url = login["verificationUrl"]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ("auth.openai.com", "chatgpt.com"):
        raise ManagerError("Open the verification URL manually")
    if shutil.which("wslview"):
        command = ["wslview", url]
    elif shutil.which("powershell.exe"):
        quoted = url.replace("'", "''")
        script = base64.b64encode(f"Start-Process -FilePath '{quoted}'".encode("utf-16-le"))
        command = ["powershell.exe", "-NoProfile", "-EncodedCommand", script.decode("ascii")]
    elif shutil.which("xdg-open"):
        command = ["xdg-open", url]
    else:
        raise ManagerError("Open the verification URL manually")
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def login_in_terminal(manager):
    login = manager.start_login()
    print(f"Open {plain(login['verificationUrl'])}\nDevice code: {plain(login['userCode'])}", flush=True)
    try:
        while True:
            status = manager.login_status(login)
            state = status.get("status")
            if state == "success":
                print("Account added.")
                return
            if state not in ("pending", "completing"):
                raise ManagerError(status.get("error") or f"Login ended with status {state}")
            time.sleep(2)
    except KeyboardInterrupt:
        manager.cancel_login(login)
        raise
