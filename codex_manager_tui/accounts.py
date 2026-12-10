import base64
import json
import shutil
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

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


def label(account):
    return account.get("label") or account["id"]


def plain(value):
    return "".join(
        char if not unicodedata.category(char).startswith("C") else " "
        for char in str(value or "")
    )


def quota_windows(usage, plan=None):
    short = (usage.get("usedPercent"), usage.get("resetsAt"), usage.get("windowMinutes"))
    long = (
        usage.get("secondaryUsedPercent"),
        usage.get("secondaryResetsAt"),
        usage.get("secondaryWindowMinutes"),
    )
    free = (plan or "").casefold() == "free"
    if not any(value is not None for value in long) and (free or (short[2] or 0) > 1445):
        short, long = (None, None, None), short
    return short, long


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
    except (OSError, OverflowError, ValueError):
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

    def switch(self, account_id):
        return self.client.call("codexProfile/applyDirectAccount", {
            "accountId": account_id,
            "codexHome": str(self.service.codex_home),
        }, timeout=90)

    def restore_profile(self):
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
