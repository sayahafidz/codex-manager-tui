import curses
import os
import time
import unicodedata

from .accounts import (
    label, local_time, plain, quota_reset_countdown, quota_sample_age, quota_windows, remaining, window_label,
)


# Colors from the terminal's 256-color palette. Shortcuts, status labels, and
# selection markers also carry meaning when the terminal is monochrome.
PALETTE = {
    "base": (252, 234), "panel": (255, 235), "muted": (248, 235),
    "line": (240, 235), "accent": (116, 235), "selected": (255, 24),
    "key": (117, 237), "good": (114, 235), "warn": (221, 235),
    "bad": (210, 235), "track": (241, 235),
}
STANDARD = {
    "accent": curses.COLOR_CYAN, "key": curses.COLOR_CYAN,
    "good": curses.COLOR_GREEN, "warn": curses.COLOR_YELLOW, "bad": curses.COLOR_RED,
}
HELP = (
    ("↑ ↓ / j k", "Select an account or request"),
    ("PgUp / PgDn", "Move one page"),
    ("Tab", "Switch between Accounts and Logs"),
    ("/", "Search accounts. Enter keeps the filter"),
    ("Enter", "Confirm Switch & Open or inspect the selected log"),
    ("y", "Switch only from the account confirmation"),
    ("l", "Open Codex with the verified active account"),
    ("d", "Show quota and resets for the selected account"),
    ("a / i", "Sign in with a device code / import JSON"),
    ("r / R", "Refresh selected / all account quotas"),
    ("b / u", "Restore saved profile / reload data"),
    ("Esc / q", "Dismiss or clear search / quit"),
)
PROFILE_MODES = {
    "direct_account": "Direct account", "direct_aggregate": "Direct API",
    "gateway": "Gateway", "unmanaged": "Codex sign-in",
    "missing": "Profile not created", "managed_unknown": "Managed profile",
}


def character_width(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def cells(value):
    return sum(map(character_width, value))


def clip(value, width, *, ellipsis=False):
    value = plain(value)
    if cells(value) <= width:
        return value
    if width <= 0:
        return ""
    suffix = "…" if ellipsis else ""
    end = 0
    for char in value:
        width -= character_width(char)
        if width < len(suffix):
            break
        end += 1
    return value[:end] + suffix


def input_text(text, cursor, width):
    prefix = plain(text[:cursor])
    tail = plain(text[cursor:])
    space = width - 1
    start = len(prefix)
    for char in reversed(prefix):
        char_width = character_width(char)
        if char_width > space:
            break
        space -= char_width
        start -= 1
    return prefix[start:] + "▏" + clip(tail, space)


def wrap_cells(text, width):
    text = plain(text)
    while cells(text) > width:
        chunk = clip(text, width)
        boundary = chunk.rfind(" ")
        if boundary >= len(chunk) // 2:
            chunk = chunk[:boundary]
        yield chunk
        text = text[len(chunk):].lstrip()
    yield text


def quota_tone(value):
    if value is None:
        return "muted"
    if value <= 10:
        return "bad"
    if value <= 30:
        return "warn"
    return "good"


class DashboardView:
    def __init__(self, window):
        self.window = window
        self.styles = {
            "base": 0, "panel": 0, "muted": curses.A_DIM, "line": curses.A_DIM,
            "accent": curses.A_BOLD, "selected": curses.A_REVERSE | curses.A_BOLD,
            "key": curses.A_BOLD, "good": curses.A_BOLD,
            "warn": curses.A_BOLD, "bad": curses.A_BOLD, "track": curses.A_DIM,
        }
        self.targets = []
        self.page_size = 1
        self.scroll_limit = 0
        if curses.has_colors() and not os.environ.get("NO_COLOR"):
            curses.start_color()
            try:
                curses.use_default_colors()
            except curses.error:
                pass
            if curses.COLORS >= 256 and curses.COLOR_PAIRS > len(PALETTE):
                for number, (name, (fg, bg)) in enumerate(PALETTE.items(), 1):
                    curses.init_pair(number, fg, bg)
                    self.styles[name] = curses.color_pair(number)
            else:
                for number, (name, fg) in enumerate(STANDARD.items(), 1):
                    if number >= curses.COLOR_PAIRS:
                        break
                    curses.init_pair(number, fg, curses.COLOR_BLACK)
                    self.styles[name] = curses.color_pair(number) | curses.A_BOLD

    def put(self, y, x, value, style="panel", *, width=None, bold=False, fill=False):
        height, cols = self.window.getmaxyx()
        if not (0 <= y < height and 0 <= x < cols - 1):
            return
        space = cols - 1 - x
        width = space if width is None else min(width, space)
        if width < 1:
            return
        value = clip(value, width, ellipsis=not fill)
        if fill:
            value += " " * (width - cells(value))
        try:
            self.window.addstr(y, x, value, self.styles[style] | (curses.A_BOLD if bold else 0))
        except curses.error:
            pass

    def box(self, y, x, width, height, title):
        self.put(y, x, "╭" + "─" * (width - 2) + "╮", "line")
        for row in range(y + 1, y + height - 1):
            self.put(row, x + 1, "", width=width - 2, fill=True)
            self.put(row, x, "│", "line")
            self.put(row, x + width - 1, "│", "line")
        self.put(y + height - 1, x, "╰" + "─" * (width - 2) + "╯", "line")
        self.put(y, x + 2, f" {title} ", "accent", width=width - 4, bold=True)

    def button(self, y, x, key, hint, action, limit, *, active=False):
        title = f" {key} " if key else ""
        width = cells(title) + cells(hint) + 2
        if x + width > limit:
            return x
        if title:
            self.put(y, x, title, "key", bold=True)
        self.put(y, x + cells(title), f" {hint} ", "selected" if active else "panel", bold=active)
        self.targets.append((y, x, x + width, action))
        return x + width + 1

    def actions(self, y, x, limit, buttons):
        for key, label_text, action in buttons:
            x = self.button(y, x, key, label_text, action, limit)

    def hit(self, y, x):
        return next((action for row, low, high, action in self.targets
                     if row == y and low <= x < high), None)

    def render(self, app):
        self.targets.clear()
        height, cols = self.window.getmaxyx()
        self.window.bkgdset(" ", self.styles["base"])
        self.window.erase()
        if height < 15 or cols < 47:
            self.put(0, 0, "Resize terminal to at least 47 × 15.")
            self.put(1, 0, "Esc Close dialog  ·  q Quit")
            self.window.refresh()
            return

        width = cols - 1
        self.header(app, width)
        top, bottom = 7, height - 3
        if app.tab == "Logs":
            self.logs(app, top, bottom, width)
        else:
            self.accounts(app, top, bottom, width)
        self.footer(app, width, height)

        dialog = app.dialog()
        if dialog:
            scrollable = app.overlay or app.switch_target or app.confirm_restore
            self.modal(width, height, *dialog, app.dialog_scroll if scrollable else 0)
        self.window.refresh()

    def header(self, app, width):
        self.put(0, 1, "", width=width - 2, fill=True)
        self.put(0, 2, "▌ CODEX MANAGER", "accent", bold=True)
        version = app.data.version if app.data else None
        service = f"● Service v{version}" if version else "○ Service"
        self.put(0, width - cells(service) - 2, service, "good" if version else "muted")

        x = 1
        for tab, key in (("Accounts", "1"), ("Logs", "2")):
            x = self.button(2, x, key, tab, ("tab", tab), width - 1, active=tab == app.tab)

        profile = app.data.profile if app.data else {}
        active_id = profile.get("selectedAccountId") if not profile.get("error") else None
        active = app.data.account(active_id) if active_id else None
        active_name = label(active) if active else active_id
        self.box(3, 1, width - 2, 4, "Active profile")
        status, tone = app.profile_status()
        if active_name:
            self.put(4, 3, active_name, width=width - 6, bold=True)
            self.put(5, 3, status, tone, width=width - 6)
        else:
            self.put(4, 3, status or PROFILE_MODES.get(profile.get("mode"), "No active account"), tone,
                     width=width - 6, bold=True)
            if profile.get("hasBackup"):
                self.put(5, 3, "b  Restore saved profile", "muted", width=width - 6)

    def accounts(self, app, top, bottom, width):
        query = app.text if app.input_mode == "search" else app.query
        items = app.filtered()
        search = input_text(query, app.cursor, width - 14) if app.input_mode == "search" else query
        self.put(top, 3, "/  ", "accent", bold=True)
        self.put(top, 6, search or "Search accounts", "panel" if search else "muted", width=width - 9)
        self.targets.append((top, 3, width - 1, "/"))
        top += 1
        if app.data is None:
            self.empty(top, bottom, width, "Loading accounts…" if app.busy else "Could not load accounts.",
                       "u  Retry" if not app.busy else "")
            return
        if not app.data.accounts:
            self.empty(top, bottom, width, "Connect your first account",
                       "Sign in with a device code or import account JSON.")
            return
        if not items:
            self.empty(top, bottom, width, "No matching accounts.", "Esc  Clear search")
            return

        side = width >= 90 and bottom - top >= 11
        detail_height = 6 if not side and bottom - top >= 11 else 0
        list_width = width * 61 // 100 if side else width - 2
        list_bottom = bottom - detail_height
        title = f"Accounts  {len(items)}/{len(app.data.accounts)}" if query else f"Accounts  {len(items)}"
        self.account_rows(app, items, top, list_bottom, list_width, title)

        selected = items[min(app.index, len(items) - 1)]
        usage = app.data.usage.get(selected["id"], {})
        now = time.time()
        if side:
            self.account_detail(app, selected, usage, top, list_width + 2, width - list_width - 3,
                                bottom - top, now)
        elif detail_height:
            self.compact_detail(selected, usage, list_bottom, width - 2, now)

    def empty(self, top, bottom, width, title, hint):
        self.box(top, 1, width - 2, bottom - top, "Accounts")
        if bottom - top >= 3:
            self.put(top + 1, 3, title, "panel", bold=True)
        if bottom - top >= 4:
            self.put(top + 2, 3, hint, "muted")

    def account_rows(self, app, items, top, bottom, width, title):
        self.box(top, 1, width, bottom - top, title)
        left = 3
        short, long = width - 16, width - 8
        plan = short - 9
        self.put(top + 1, left + 3, "Account", "muted")
        self.put(top + 1, plan, "Plan", "muted")
        self.put(top + 1, short, "Short", "muted")
        self.put(top + 1, long, "Long", "muted")
        self.page_size = max(1, bottom - top - 3)
        first = max(0, min(app.index - self.page_size // 2, len(items) - self.page_size))
        for i, account in enumerate(items[first:first + self.page_size], start=first):
            row = top + 2 + i - first
            active = account["id"] == app.data.active and not app.data.profile.get("error")
            focused = i == app.index
            style = "selected" if focused else "panel"
            self.put(row, 2, "", style, fill=True, width=width - 2)
            self.put(row, left, "›" if focused else " ", style, bold=True)
            if active:
                self.put(row, left + 1, "●", style if focused else "good")
            name_width = plan - left - 4
            if active and name_width >= 24:
                self.put(row, plan - 8, "ACTIVE", style if focused else "good", width=6, bold=True)
                name_width -= 8
            self.put(row, left + 3, label(account), style, width=name_width, bold=focused)
            account_plan = account.get("planType")
            self.put(row, plan, account_plan or "—", style if focused else "muted", width=8)
            windows = quota_windows(app.data.usage.get(account["id"], {}), account_plan)
            for x, window in zip((short, long), windows):
                value = remaining(window[0])
                self.put(row, x, quota_percent(value), style if focused else quota_tone(value), width=7)
            self.targets.append((row, 2, width, ("select", i)))

    def account_detail(self, app, account, usage, y, x, width, height, now):
        self.box(y, x, width, height, "Quota remaining")
        left, space = x + 2, width - 4
        self.put(y + 1, left, label(account), width=space, bold=True)
        active = account["id"] == app.data.active and not app.data.profile.get("error")
        state = "Active profile" if active else plain(account.get("status")).capitalize()
        self.put(y + 2, left, state, "muted", width=space)
        self.put(y + 3, left, quota_sample_age(usage.get("capturedAt"), now), "muted", width=space)
        windows = quota_windows(usage, account.get("planType"))
        for i, (window, fallback) in enumerate(zip(windows, ("5h", "7d"))):
            row = y + 4 + i * 3
            self.quota_meter(row, left, space, window, fallback, now, show_bar=True)

    def compact_detail(self, account, usage, y, width, now):
        self.box(y, 1, width, 6, "Quota remaining")
        self.put(y + 1, 3, label(account), width=width - 4, bold=True)
        self.put(y + 2, 3, quota_sample_age(usage.get("capturedAt"), now), "muted", width=width - 4)
        windows = quota_windows(usage, account.get("planType"))
        for i, (window, fallback) in enumerate(zip(windows, ("5h", "7d"))):
            self.quota_meter(y + 3 + i, 3, width - 4, window, fallback, now)

    def quota_meter(self, y, x, width, window, fallback, now, *, show_bar=False):
        used, resets, _minutes = window
        value = remaining(used)
        reset = quota_reset_countdown(resets, now)
        name = window_label(window, fallback)
        amount = quota_percent(value) if value is not None else "No data"
        self.put(y, x, name, "muted", width=5)
        self.put(y, x + 6, amount, quota_tone(value), width=8, bold=True)
        if show_bar:
            size = width - 16
            start = x + 15
            if value is not None:
                filled = round(size * value / 100)
                self.put(y, start, "━" * size, "track")
                if filled:
                    self.put(y, start, "━" * filled, quota_tone(value), bold=True)
            self.put(y + 1, x, reset, "muted", width=width)
        else:
            self.put(y, x + 14, reset, "muted", width=width - 14)

    def logs(self, app, top, bottom, width):
        self.box(top, 1, width - 2, bottom - top, f"Gateway logs  {len(app.logs)}")
        self.put(top + 1, 3, "Time       HTTP   Model / path", "muted")
        if not app.logs:
            self.put(top + 2, 3, "No gateway requests recorded.", bold=True)
            self.put(top + 3, 3, "Requests sent through the local gateway appear here.", "muted")
        self.page_size = max(1, bottom - top - 3)
        first = max(0, min(app.log_index - self.page_size // 2, len(app.logs) - self.page_size))
        for index, log in enumerate(app.logs[first:first + self.page_size], first):
            row = top + 2 + index - first
            focused = index == app.log_index
            style = "selected" if focused else "panel"
            code = log.get("statusCode")
            tone = "muted" if not code else "bad" if code >= 500 else "warn" if code >= 400 else "good"
            self.put(row, 2, "", style, width=width - 4, fill=True)
            self.put(row, 3, local_time(log.get("createdAt"), "%H:%M:%S"), style, width=9)
            self.put(row, 14, str(code) if code else "—", style if focused else tone, width=5, bold=True)
            self.put(row, 21, f"{log.get('model') or '—'}   {log.get('requestPath') or ''}",
                     style, width=width - 24)
            self.targets.append((row, 2, width - 2, ("select", index)))

    def footer(self, app, width, height):
        y = height - 3
        if app.busy or app.notice:
            tone = "warn" if app.busy else "bad" if app.is_error else "good"
            prefix = "◌ " if app.busy else "! " if app.is_error else "✓ "
            limit = width - 3
            if app.is_error and not app.busy:
                limit = width - 15
                self.button(y, width - 13, "!", "Details", "!", width)
            self.put(y, 2, prefix + (app.busy or app.notice), tone, width=limit)
        help_button = ("?", "Help", "?")
        account_tools = [("a", "Add", "a"), ("i", "Import", "i")]
        secondary = [("Tab", "Tabs", "\t"), ("q", "Quit", "q")]
        if app.tab == "Accounts":
            actions = account_tools
            if app.selected():
                launch_label = "Open Codex" if width >= 70 else "Open"
                actions = [("↵", "Switch & Open", "\n"), ("l", launch_label, "l"), ("r", "Quota", "r")]
                if width >= 70:
                    actions += account_tools
                    if height < 22:
                        actions.append(("d", "Details", "d"))
                else:
                    secondary = [*account_tools, ("d", "Details", "d"), ("q", "Quit", "q")]
        else:
            actions = [("↵", "Details", "\n"), ("u", "Reload", "u")]
        self.actions(y + 1, 1, width - 12, actions)
        self.actions(y + 1, width - 11, width, [help_button])
        self.actions(y + 2, 1, width, secondary)

    def modal(self, width, height, title, lines, buttons, scroll):
        self.targets.clear()
        panel = min(width - 6, 78)
        wrapped = [row for line in lines for row in wrap_cells(line, panel - 4)]
        rows = [[]]
        row_width = 0
        for button in buttons:
            key, hint, _action = button
            button_width = cells(key) + cells(hint) + 4
            if rows[-1] and row_width + button_width > panel - 3:
                rows.append([])
                row_width = 0
            rows[-1].append(button)
            row_width += button_width + 1
        capacity = height - len(rows) - 5
        self.scroll_limit = max(0, len(wrapped) - capacity)
        offset = min(scroll, self.scroll_limit)
        wrapped = wrapped[offset:offset + capacity]
        dialog_height = len(wrapped) + len(rows) + 3
        top = (height - dialog_height) // 2
        left = (width - panel) // 2
        self.box(top, left, panel, dialog_height, title)
        if self.scroll_limit:
            self.put(top, left + panel - 6, " ↑↓ ", "accent")
        for i, line in enumerate(wrapped, 1):
            self.put(top + i, left + 2, line, width=panel - 4)
        for offset, row in enumerate(rows):
            self.actions(top + len(wrapped) + 2 + offset, left + 2, left + panel - 1, row)


def quota_percent(value):
    return "—" if value is None else f"{value:.1f}".rstrip("0").rstrip(".") + "%"
