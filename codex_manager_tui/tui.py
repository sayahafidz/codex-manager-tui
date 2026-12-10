import curses
import textwrap
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from .accounts import (
    format_quota, import_summary, label, local_time, open_verification_url, plain,
    quota_windows, refresh_summary, remaining, window_label,
)
from .service import ManagerError


HELP = (
    "↑ ↓ / j k    Move through accounts or request logs",
    "Tab          Switch Accounts / Logs",
    "/            Filter accounts by name, plan, or group",
    "Enter        Switch to the selected account",
    "a            Add a ChatGPT account (device code)",
    "i            Import an account JSON file",
    "r / R        Refresh selected / all account quota",
    "u            Reload saved data",
    "b            Restore the previous Codex profile",
    "Esc          Close a dialog or clear the filter",
    "q            Quit the dashboard",
)


def cell_width(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def fit(value, width):
    chars = []
    used = 0
    for char in plain(value):
        used += cell_width(char)
        if used > width:
            break
        chars.append(char)
    return "".join(chars)


def setup_colors():
    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        for index, color in enumerate(
            (curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED), 1,
        ):
            curses.init_pair(index, color, -1)


def color(index):
    return curses.color_pair(index) if curses.has_colors() else 0


class Screen:
    def __init__(self, window):
        self.window = window

    def put(self, row, col, value, style=0, limit=None):
        height, width = self.window.getmaxyx()
        if 0 <= row < height and 0 <= col < width - 1:
            space = width - col - 1
            message = fit(value, min(limit, space) if limit is not None else space)
            try:
                self.window.addstr(row, col, message, style)
            except curses.error:
                pass

    def modal(self, title, lines):
        height, width = self.window.getmaxyx()
        panel = min(width - 6, 76)
        lines = [
            row for line in lines
            for row in (textwrap.wrap(plain(line), panel - 4, replace_whitespace=False) or [""])
        ][:height - 6]
        top = max(1, (height - len(lines) - 4) // 2)
        left = (width - panel) // 2
        border = "─" * (panel - 2)
        self.put(top, left, "┌" + border + "┐", color(1))
        for i, line in enumerate((title, "", *lines), 1):
            self.put(top + i, left, "│" + " " * (panel - 2) + "│", color(1))
            self.put(top + i, left + 2, line, curses.A_BOLD if i == 1 else 0, panel - 4)
        self.put(top + len(lines) + 3, left, "└" + border + "┘", color(1))


class DashboardApp:
    def __init__(self, window, manager, worker):
        self.window = window
        self.screen = Screen(window)
        self.manager = manager
        self.worker = worker
        self.data = None
        self.logs = []
        self.tab = "Accounts"
        self.index = 0
        self.log_index = 0
        self.query = ""
        self.input_mode = None
        self.text = ""
        self.confirmation = None
        self.show_help = False
        self.login = None
        self.poll_at = 0
        self.future = None
        self.busy = ""
        self.notice = ""
        self.is_error = False

    def submit(self, text, work, on_success):
        if self.future:
            return
        self.busy = text
        self.future = (self.worker.submit(work), on_success)

    def poll(self):
        if self.future and self.future[0].done():
            task, completed = self.future
            self.future = None
            self.busy = ""
            try:
                completed(task.result())
            except (ManagerError, OSError) as exc:
                self.notify(str(exc), error=True)
                self.poll_at = time.monotonic() + 4
        if self.login and not self.future and time.monotonic() >= self.poll_at:
            self.submit("Checking authorization…", lambda: self.manager.login_status(self.login), self.login_status)

    def notify(self, message, error=False):
        self.notice, self.is_error = message, error

    def reload(self, message="Dashboard updated.", *, error=False):
        def loaded(data):
            account = self.selected()
            self.data = data
            items = self.filtered()
            target = (account or {}).get("id") or data.active
            self.index = next((i for i, item in enumerate(items) if item["id"] == target),
                              min(self.index, max(0, len(items) - 1)))
            self.notify(message, error=error)
        self.submit("Loading accounts…", self.manager.dashboard, loaded)

    def load_logs(self):
        def loaded(logs):
            self.logs = logs
            self.log_index = min(self.log_index, max(0, len(logs) - 1))
            self.notify("Gateway logs updated.")
        self.submit("Loading gateway logs…", self.manager.logs, loaded)

    def filtered(self):
        query = self.text if self.input_mode == "search" else self.query
        fields = ("label", "id", "groupName", "planType", "tags")
        return [
            account for account in (self.data.accounts if self.data else [])
            if any(query.casefold() in str(account.get(field) or "").casefold() for field in fields)
        ]

    def selected(self):
        items = self.filtered()
        return items[self.index] if self.index < len(items) else None

    def draw(self):
        self.window.erase()
        height, width = self.window.getmaxyx()
        put = self.screen.put
        if height < 16 or width < 50:
            put(0, 0, "Resize terminal to at least 50 × 16.  q Quit")
            self.window.refresh()
            return

        put(1, 2, "CODEX MANAGER", color(1) | curses.A_BOLD)
        if self.data:
            put(1, 17, f"● Service v{self.data.version}", color(2))
        for tab, x in (("Accounts", 2), ("Logs", 15)):
            style = curses.A_REVERSE | curses.A_BOLD if self.tab == tab else curses.A_DIM
            put(3, x, f" {tab} ", style)
        if self.data:
            mode = self.data.profile["mode"].replace("_", " ")
            active = self.data.account(self.data.active)
            status = label(active) if active else (self.data.active or mode)
            put(5, 2, f"Active profile  {status}", curses.A_BOLD)
            put(6, 2, self.data.profile["codexHome"], curses.A_DIM)

        if self.tab == "Logs":
            self.draw_logs(height, width)
            shortcuts = "Tab Accounts  u Reload  ? Help  q Quit"
        else:
            self.draw_accounts(height, width)
            shortcuts = "↑↓ Move  Enter Switch  a Add  i Import  r Quota  ? Help" if width >= 62 else "Enter Switch  a Add  r Quota  ? Help"
        status = self.busy or self.notice
        if status:
            put(height - 3, 2, status, color(4 if self.is_error and not self.busy else 3))
        put(height - 2, 2, shortcuts, color(1))

        if self.show_help:
            self.screen.modal("Keyboard shortcuts", (*HELP, "", "Esc / ?  Close"))
        elif self.confirmation:
            prompt, _work, _message = self.confirmation
            self.screen.modal("Confirm profile change", (prompt, str(self.manager.service.codex_home), "", "y Confirm    Esc Cancel"))
        elif self.input_mode == "import":
            self.screen.modal("Import account JSON", (
                "Enter a path. Leave blank to import auth.json from the active CODEX_HOME.",
                "", "> " + self.text[-(width - 16):] + "▌", "", "Enter Import    Esc Cancel",
            ))
        elif self.login:
            self.screen.modal("Add ChatGPT account", (
                "Open the verification page in your browser and enter the code.",
                self.login["verificationUrl"], "Device code  " + self.login["userCode"],
                "", self.busy or self.notice or "Waiting for authorization",
                "o Open browser    Esc Cancel",
            ))
        self.window.refresh()

    def draw_accounts(self, height, width):
        put = self.screen.put
        items = self.filtered()
        quota_col = width - 23
        put(8, 2, "ACCOUNT", curses.A_DIM)
        put(8, quota_col, "PLAN    SHORT  LONG", curses.A_DIM)
        capacity = max(1, height - 15)
        first = max(0, self.index - capacity + 1)
        if not items:
            if self.query or self.input_mode == "search":
                empty = "No matching accounts."
            else:
                empty = "No accounts. Press a to add or i to import." if self.data else "Press u to retry."
            put(9, 2, empty, curses.A_DIM)
        for row, account in enumerate(items[first:first + capacity], 9):
            i = row - 9 + first
            account_id = account["id"]
            style = curses.A_REVERSE if i == self.index else 0
            marker = "●" if account_id == self.data.active else ("›" if i == self.index else " ")
            plan = account.get("planType") or "—"
            windows = quota_windows(self.data.usage.get(account_id, {}), plan)
            put(row, 2, marker + " " + label(account), style, limit=quota_col - 3)
            put(row, quota_col, fit(plan, 7), style, limit=7)
            for col, window in zip((quota_col + 8, quota_col + 15), windows):
                value = remaining(window[0])
                tone = color(4 if value is not None and value <= 10 else 2) if value is not None else curses.A_DIM
                put(row, col, format_quota(window), style | tone, limit=6)

        if self.input_mode == "search" or self.query:
            suffix = "▌" if self.input_mode == "search" else ""
            put(3, 27, "/" + (self.text if suffix else self.query) + suffix, color(1))
        account = self.selected()
        if account:
            usage = self.data.usage.get(account["id"], {})
            windows = quota_windows(usage, account.get("planType"))
            put(height - 6, 2, f"{self.index + 1}/{len(items)}  {account['status']}"
                f"  ·  Quota checked {local_time(usage.get('capturedAt'))}", curses.A_DIM)
            for i, (window, default) in enumerate(zip(windows, ("5h", "7d"))):
                put(height - 5 + i, 2, f"{window_label(window, default)}  {format_quota(window)}"
                    f"  ·  Resets {local_time(window[1])}", curses.A_BOLD if window[0] is not None else curses.A_DIM)

    def draw_logs(self, height, width):
        put = self.screen.put
        put(8, 2, "TIME       HTTP    MODEL / ROUTE", curses.A_DIM)
        if not self.logs:
            put(9, 2, "No gateway requests recorded.", curses.A_DIM)
        capacity = height - 13
        first = max(0, self.log_index - capacity + 1)
        for row, log in enumerate(self.logs[first:first + capacity], 9):
            index = row - 9 + first
            style = curses.A_REVERSE if index == self.log_index else 0
            at = local_time(log.get("createdAt"), "%H:%M:%S")
            status = log.get("statusCode") or "—"
            model = log.get("model") or "—"
            route = log.get("requestPath") or ""
            put(row, 2, f"{at:8}   {str(status):4}    {model}  {route}", style)

    def login_started(self, login):
        self.login = login
        self.poll_at = time.monotonic() + 2
        self.notify("Waiting for authorization.")

    def login_status(self, result):
        state = result.get("status")
        if state == "success":
            self.login = None
            self.reload("Account added. Select it and press Enter to switch.")
        elif state in ("pending", "completing"):
            self.poll_at = time.monotonic() + 2
        else:
            self.login = None
            self.notify(result.get("error") or f"Login ended ({state}).", error=True)

    def cancel_login(self):
        def finished(result):
            self.login = None
            self.reload("Account added." if result.get("status") == "success" else "Login cancelled.")
        self.submit("Cancelling login…", lambda: self.manager.cancel_login(self.login), finished)

    def handle_input(self, key):
        mode = self.input_mode
        if key == "\x1b":
            self.input_mode = None
            self.index = 0
        elif key in ("\n", "\r", curses.KEY_ENTER):
            self.input_mode = None
            if mode == "search":
                self.query = self.text
            elif not self.future:
                path = self.text.strip() or self.manager.service.codex_home / "auth.json"
                self.submit("Importing accounts…", lambda: self.manager.import_auth(path),
                            lambda result: self.reload(import_summary(result), error=bool(result["failed"])))
        elif key in ("\b", "\x7f", curses.KEY_BACKSPACE):
            self.text = self.text[:-1]
            if mode == "search":
                self.index = 0
        elif isinstance(key, str) and key.isprintable() and len(self.text) < 4096:
            self.text += key
            if mode == "search":
                self.index = 0

    def handle(self, key):
        if self.show_help:
            if key in ("?", "\x1b", "q"):
                self.show_help = False
        elif self.confirmation:
            _, work, message = self.confirmation
            if key in ("y", "Y"):
                self.confirmation = None
                self.submit("Updating Codex profile…", work, lambda _: self.reload(message))
            elif key in ("n", "N", "\x1b"):
                self.confirmation = None
        elif self.login:
            if key == "o":
                try:
                    open_verification_url(self.login)
                except (OSError, ManagerError) as exc:
                    self.notify(str(exc), error=True)
            elif key == "\x1b":
                self.cancel_login()
        elif self.input_mode:
            self.handle_input(key)
        elif key == "q":
            if not self.future:
                return False
        elif key == "?":
            self.show_help = True
        elif key == "\t" and not self.future:
            self.tab = "Logs" if self.tab == "Accounts" else "Accounts"
            if self.tab == "Logs":
                self.load_logs()
        elif key in (curses.KEY_DOWN, "j", curses.KEY_UP, "k"):
            step = 1 if key in (curses.KEY_DOWN, "j") else -1
            if self.tab == "Logs":
                self.log_index = max(0, min(self.log_index + step, len(self.logs) - 1))
            else:
                self.index = max(0, min(self.index + step, len(self.filtered()) - 1))
        elif not self.future:
            if key == "u":
                self.load_logs() if self.tab == "Logs" else self.reload()
            elif self.tab == "Accounts" and self.data:
                self.account_action(key)
        return True

    def account_action(self, key):
        account = self.selected()
        if key == "/":
            self.input_mode, self.text = "search", self.query
        elif key == "\x1b":
            self.query, self.index = "", 0
        elif key == "a":
            self.submit("Requesting device code…", self.manager.start_login, self.login_started)
        elif key == "i":
            self.input_mode, self.text = "import", ""
        elif key == "b":
            if not self.data.profile.get("hasBackup"):
                self.notify("This Codex profile has no backup.")
            else:
                self.confirmation = ("Restore the saved Codex profile?", self.manager.restore_profile,
                                     "Profile restored. Restart Codex CLI to load it.")
        elif key in ("\n", "\r", curses.KEY_ENTER) and account:
            if account["id"] == self.data.active:
                self.notify("This account is already active.")
            else:
                self.confirmation = (
                    f"Switch to {label(account)}?", lambda: self.manager.switch(account["id"]),
                    f"Active account: {label(account)}. Restart Codex CLI to load it.",
                )
        elif key == "R" or (key == "r" and account):
            account_id = account["id"] if key == "r" else None
            self.submit("Refreshing quota…", lambda: self.manager.refresh(account_id),
                        lambda result: self.reload(refresh_summary(result)))

    def run(self):
        self.reload("a Add an account · i Import auth.json · ? Keyboard shortcuts")
        self.window.timeout(150)
        while True:
            self.poll()
            self.draw()
            try:
                key = self.window.get_wch()
            except curses.error:
                continue
            if not self.handle(key):
                break


def run_dashboard(manager):
    def main(window):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        setup_colors()
        curses.set_escdelay(35)
        with ThreadPoolExecutor(max_workers=1) as worker:
            DashboardApp(window, manager, worker).run()

    try:
        curses.wrapper(main)
    except curses.error:
        raise ManagerError("Cannot start curses. Check TERM and use an interactive terminal") from None
