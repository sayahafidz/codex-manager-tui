import curses
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from .accounts import (
    SwitchError, format_quota, import_summary, label, local_time, open_verification_url,
    quota_reset_countdown, quota_sample_age, quota_windows, refresh_summary, window_label,
)
from .dashboard_view import HELP, DashboardView, input_text
from .service import ManagerError


ESC = "\x1b"
ENTER = ("\n", "\r", curses.KEY_ENTER)


def profile_identity(profile):
    return tuple(profile.get(key) for key in ("codexHome", "mode", "selectedAccountId", "lastAppliedAt"))


class DashboardApp:
    def __init__(self, window, manager, worker):
        self.window = window
        self.view = DashboardView(window)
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
        self.cursor = 0
        self.search_start_index = 0
        self.confirm_restore = False
        self.switch_target = None
        self.verified_profile = None
        self.overlay = None
        self.dialog_scroll = 0
        self.login = None
        self.login_cancel_requested = False
        self.poll_at = 0
        self.future = None
        self.busy = ""
        self.notice = ""
        self.is_error = False
        self.launch_command = None

    def submit(self, text, work, on_success):
        if self.future:
            return
        self.busy = text
        self.future = (self.worker.submit(work), on_success)

    def poll(self):
        updated = False
        if self.future and self.future[0].done():
            task, completed = self.future
            self.future = None
            self.busy = ""
            updated = True
            try:
                completed(task.result())
            except SwitchError as exc:
                self.set_profile(exc.profile)
                self.notify(str(exc), error=True)
            except (ManagerError, OSError) as exc:
                self.notify(str(exc), error=True)
                self.poll_at = time.monotonic() + 4
        if self.login and not self.future:
            if self.login_cancel_requested:
                self.cancel_login()
                updated = True
            elif time.monotonic() >= self.poll_at:
                login = self.login
                self.submit("Checking authorization…", lambda: self.manager.login_status(login), self.login_status)
                updated = True
        return updated

    def notify(self, message, error=False):
        self.notice, self.is_error = message, error

    def set_profile(self, profile, *, verified=False):
        self.verified_profile = profile_identity(profile) if verified else None
        if self.data:
            self.data = replace(self.data, profile=profile or {})

    def profile_status(self):
        if self.data is None:
            return ("Loading profile", "muted") if self.busy else ("Profile status unknown", "warn")
        profile = self.data.profile
        if not profile or profile.get("error"):
            return "Profile status unknown", "warn"
        if self.data.active:
            if self.verified_profile == profile_identity(profile):
                return "Verified for new sessions", "good"
            return "Saved · not verified", "warn"
        return None, "muted"

    def reload(self, message="Accounts updated.", *, error=False):
        def loaded(data):
            account = self.selected()
            self.data = data
            if data.profile.get("error") or self.verified_profile != profile_identity(data.profile):
                self.verified_profile = None
            items = self.filtered()
            target = account["id"] if account else data.active
            fallback = min(self.index, max(0, len(items) - 1))
            self.index = next((i for i, item in enumerate(items) if item["id"] == target), fallback)
            self.notify(message, error=error)
        self.submit("Loading accounts…", self.manager.dashboard, loaded)

    def load_logs(self):
        def loaded(logs):
            self.logs = logs
            self.log_index = min(self.log_index, max(0, len(logs) - 1))
            self.notify("")
        self.submit("Loading gateway logs…", self.manager.logs, loaded)

    def filtered(self):
        query = self.text if self.input_mode == "search" else self.query
        if not self.data or not query:
            return self.data.accounts if self.data else []
        query = query.casefold()
        fields = ("label", "id", "groupName", "planType", "tags")
        return [
            account for account in self.data.accounts
            if any(query in str(account.get(field) or "").casefold() for field in fields)
        ]

    def selected(self):
        items = self.filtered()
        return items[self.index] if self.index < len(items) else None

    def dialog(self):
        close = [("Esc", "Close", ESC)]
        if self.overlay == "help":
            return "Keyboard shortcuts", [f"{key:<12} {hint}" for key, hint in HELP], close
        if self.overlay == "error":
            return "Action failed", [self.notice], close
        if self.overlay == "quota" and self.selected():
            account = self.selected()
            usage = self.data.usage.get(account["id"], {})
            now = time.time()
            lines = [label(account), quota_sample_age(usage.get("capturedAt"), now)]
            for window, fallback in zip(quota_windows(usage, account.get("planType")), ("5h", "7d")):
                amount = format_quota(window) + " remaining" if window[0] is not None else "No quota data"
                reset_at = local_time(window[1])
                reset = quota_reset_countdown(window[1], now)
                lines.append(f"{window_label(window, fallback)}  {amount}  ·  {reset}"
                             + (f"  ({reset_at})" if reset_at != "—" else ""))
            return "Account quota", lines, close
        if self.overlay == "log" and self.logs:
            log = self.logs[self.log_index]
            duration = log.get("durationMs")
            return "Gateway request", [
                f"{log.get('method') or 'HTTP'} {log.get('requestPath') or '—'}",
                f"Status  {log.get('statusCode') or '—'}",
                f"Model   {log.get('model') or '—'}",
                f"Time    {local_time(log.get('createdAt'), '%d %b %H:%M:%S')}",
                f"Latency {f'{duration} ms' if duration is not None else '—'}",
                f"Trace   {log.get('traceId') or '—'}",
            ], close
        if self.switch_target:
            return "Confirm account switch", [
                f"Switch to {label(self.switch_target)}?",
                f"Profile  {self.manager.service.codex_home}",
                "Codex opens after the account is verified.",
                "Existing sessions can keep the previous account.",
            ], [("↵", "Switch & Open", "\n"), ("y", "Switch only", "y"), ("Esc", "Cancel", ESC)]
        if self.confirm_restore:
            return "Confirm profile change", [
                "Restore the saved Codex profile?",
                f"Profile  {self.manager.service.codex_home}",
                "Existing Codex sessions can keep the previous account.",
            ], [("y", "Confirm", "y"), ("Esc", "Cancel", ESC)]
        if self.input_mode == "import":
            _, width = self.window.getmaxyx()
            field_width = max(10, min(width - 13, 71))
            return "Import account JSON", [
                "Enter a file path or leave it blank to import auth.json from your Codex profile.",
                "",
                "› " + input_text(self.text, self.cursor, field_width),
            ], [("↵", "Import", "\n"), ("Esc", "Cancel", ESC)]
        if self.login:
            state = "Cancelling login…" if self.login_cancel_requested else (self.busy or self.notice)
            return "Add ChatGPT account", [
                "Open the verification page in your browser.",
                self.login["verificationUrl"],
                "",
                "Device code  " + self.login["userCode"],
                state or "Waiting for authorization.",
            ], [("o", "Open browser", "o"), ("Esc", "Cancel", ESC)]
        return None

    def login_started(self, login):
        self.login = login
        self.login_cancel_requested = False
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
        login = self.login
        self.login_cancel_requested = False
        self.submit("Cancelling login…", lambda: self.manager.cancel_login(login), finished)

    def start_input(self, mode, value=""):
        self.input_mode, self.text, self.cursor = mode, value, len(value)
        self.search_start_index = self.index

    def handle_input(self, key):
        mode = self.input_mode
        if key == ESC:
            self.input_mode = None
            if mode == "search":
                self.index = self.search_start_index
        elif key in ENTER:
            self.input_mode = None
            if mode == "search":
                self.query = self.text
            elif not self.future:
                path = self.text.strip() or self.manager.service.codex_home / "auth.json"
                self.submit("Importing accounts…", lambda: self.manager.import_auth(path),
                            lambda result: self.reload(import_summary(result), error=bool(result["failed"])))
        elif key == curses.KEY_LEFT:
            self.cursor = max(0, self.cursor - 1)
        elif key == curses.KEY_RIGHT:
            self.cursor = min(len(self.text), self.cursor + 1)
        elif key == curses.KEY_HOME:
            self.cursor = 0
        elif key == curses.KEY_END:
            self.cursor = len(self.text)
        elif mode == "search" and key in (curses.KEY_UP, curses.KEY_DOWN):
            self.move(-1 if key == curses.KEY_UP else 1)
        else:
            before = self.text
            if key in ("\b", "\x7f", curses.KEY_BACKSPACE) and self.cursor:
                self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
                self.cursor -= 1
            elif key == curses.KEY_DC:
                self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]
            elif key == "\x15":  # Ctrl+U
                self.text, self.cursor = "", 0
            elif isinstance(key, str) and key.isprintable() and len(self.text) < 4096:
                self.text = self.text[:self.cursor] + key + self.text[self.cursor:]
                self.cursor += 1
            if mode == "search" and before != self.text:
                self.index = 0

    def set_tab(self, tab):
        if not self.future and tab != self.tab:
            self.tab = tab
            self.notice = ""
            self.is_error = False
            if tab == "Logs":
                self.load_logs()

    def move(self, amount):
        if self.tab == "Logs":
            self.log_index = max(0, min(self.log_index + amount, len(self.logs) - 1))
        else:
            self.index = max(0, min(self.index + amount, len(self.filtered()) - 1))

    def mouse(self):
        try:
            _, x, y, _, state = curses.getmouse()
        except curses.error:
            return None
        if state & getattr(curses, "BUTTON4_PRESSED", 0):
            return curses.KEY_UP
        if state & getattr(curses, "BUTTON5_PRESSED", 0):
            return curses.KEY_DOWN
        if not state & curses.BUTTON1_CLICKED:
            return None
        action = self.view.hit(y, x)
        if isinstance(action, tuple):
            target, value = action
            if target == "select":
                if self.tab == "Logs":
                    self.log_index = value
                else:
                    self.index = value
            elif target == "tab" and not self.input_mode:
                self.set_tab(value)
            return None
        if action == "/" and self.input_mode == "search":
            return None
        return action

    def handle(self, key):
        if key == curses.KEY_MOUSE:
            key = self.mouse()
        if (self.overlay or self.switch_target or self.confirm_restore) and key in (curses.KEY_UP, curses.KEY_DOWN):
            step = -1 if key == curses.KEY_UP else 1
            self.dialog_scroll = max(0, min(self.dialog_scroll + step, self.view.scroll_limit))
        elif self.overlay:
            if key in (ESC, "?", "q"):
                self.overlay = None
        elif self.switch_target:
            if key in (*ENTER, "y", "Y"):
                account, self.switch_target = self.switch_target, None
                self.switch(account, launch=key in ENTER)
            elif key in ("n", "N", ESC):
                self.switch_target = None
        elif self.confirm_restore:
            if key in ("y", "Y"):
                self.confirm_restore = False
                self.restore_profile()
            elif key in ("n", "N", ESC):
                self.confirm_restore = False
        elif self.login:
            if key == "o":
                try:
                    open_verification_url(self.login)
                except (OSError, ManagerError) as exc:
                    self.notify(str(exc), error=True)
            elif key == ESC:
                self.login_cancel_requested = True
        elif self.input_mode:
            self.handle_input(key)
        elif key == "q" and not self.future:
            return False
        elif key in ("?", curses.KEY_F1):
            self.overlay, self.dialog_scroll = "help", 0
        elif key == "!" and self.is_error and not self.busy:
            self.overlay, self.dialog_scroll = "error", 0
        elif key in ("\t", curses.KEY_BTAB, "1", "2"):
            tab = {"1": "Accounts", "2": "Logs"}.get(key)
            self.set_tab(tab or ("Logs" if self.tab == "Accounts" else "Accounts"))
        elif key in (curses.KEY_DOWN, "j", curses.KEY_UP, "k", curses.KEY_NPAGE, curses.KEY_PPAGE):
            steps = {curses.KEY_UP: -1, "k": -1, curses.KEY_NPAGE: self.view.page_size,
                     curses.KEY_PPAGE: -self.view.page_size}
            self.move(steps.get(key, 1))
        elif not self.future:
            if key == "u":
                self.load_logs() if self.tab == "Logs" else self.reload()
            elif self.tab == "Logs" and self.logs and key in ENTER:
                self.overlay, self.dialog_scroll = "log", 0
            elif self.tab == "Accounts" and self.data:
                self.account_action(key)
        return True

    def account_action(self, key):
        account = self.selected()
        if key == "/":
            self.start_input("search", self.query)
        elif key == ESC:
            self.query, self.index = "", 0
        elif key == "a":
            self.submit("Requesting device code…", self.manager.start_login, self.login_started)
        elif key == "i":
            self.start_input("import")
        elif key == "d" and account:
            self.overlay, self.dialog_scroll = "quota", 0
        elif key == "b":
            if not self.data.profile.get("hasBackup"):
                self.notify("No saved profile to restore.", error=True)
            else:
                self.confirm_restore, self.dialog_scroll = True, 0
        elif key in ENTER and account:
            self.switch_target, self.dialog_scroll = account, 0
        elif key == "l":
            active_id = self.data.active
            self.verified_profile = None
            self.submit("Verifying Codex account…",
                        lambda: self.prepare_launch(active_id),
                        self.set_launch_command)
        elif key == "R" or (key == "r" and account):
            account_id = account["id"] if key == "r" else None
            self.submit("Refreshing quota…", lambda: self.manager.refresh(account_id),
                        lambda result: self.reload(refresh_summary(result)))

    def switch(self, account, *, launch):
        def applied(result):
            self.set_profile(result.profile, verified=True)
            self.notify(f"Verified: {label(account)}.")
            if result.command:
                self.set_launch_command(result.command)

        self.verified_profile = None
        self.submit("Switching and verifying Codex account…",
                    lambda: self.manager.switch(account["id"], launch=launch), applied)

    def restore_profile(self):
        def restore():
            try:
                profile = self.manager.restore_profile()
            except (ManagerError, OSError) as exc:
                raise SwitchError(str(exc), self.read_profile()) from None
            if profile.get("mode") and not profile.get("error"):
                return profile
            return self.read_profile()

        def restored(profile):
            self.set_profile(profile)
            self.notify("Profile restored. Restart Codex CLI to load it.")

        self.verified_profile = None
        self.submit("Restoring Codex profile…", restore, restored)

    def read_profile(self):
        try:
            profile = self.manager.profile()
        except (ManagerError, OSError):
            return None
        return None if profile.get("error") else profile

    def prepare_launch(self, account_id):
        try:
            return self.manager.prepare_launch(expected_account_id=account_id)
        except (ManagerError, OSError) as exc:
            raise SwitchError(str(exc), self.read_profile()) from None

    def set_launch_command(self, command):
        self.launch_command = command

    def run(self):
        self.reload("")
        self.window.timeout(125)
        redraw = True
        next_quota_render = 0
        while not self.launch_command:
            updated = self.poll()
            if self.launch_command:
                break
            now = time.monotonic()
            quota_due = self.tab == "Accounts" and self.data and now >= next_quota_render
            if redraw or updated or quota_due:
                self.view.render(self)
                next_quota_render = now + 5
            try:
                key = self.window.get_wch()
            except curses.error:
                redraw = False
                continue
            if not self.handle(key):
                break
            redraw = True
        return self.launch_command


def run_dashboard(manager):
    def main(window):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        curses.set_escdelay(35)
        curses.mousemask(curses.BUTTON1_CLICKED | getattr(curses, "BUTTON4_PRESSED", 0)
                         | getattr(curses, "BUTTON5_PRESSED", 0))
        with ThreadPoolExecutor(max_workers=1) as worker:
            return DashboardApp(window, manager, worker).run()

    try:
        return curses.wrapper(main)
    except curses.error:
        raise ManagerError("Cannot start curses. Check TERM and use an interactive terminal") from None
