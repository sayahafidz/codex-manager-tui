# Codex Manager TUI

Manage your Codex CLI accounts from the WSL terminal. See quota and reset times,
switch accounts with confirmation, and restore your previous Codex profile.
Run `codex-manager` for the keyboard-driven dashboard or use subcommands in
scripts and terminal status bars.

![Codex Manager dashboard with an active profile, an account list, and color-coded quota bars with reset times](docs/dashboard.png)

*Dashboard shown with sample accounts.*

## Quick start

Run these commands **inside WSL**. You need Codex CLI, Python 3.10+ with
`curses`, and an interactive terminal. Setup downloads the official Linux
backend for x86_64 or ARM64 and verifies its SHA-256 checksum.

```sh
git clone https://github.com/sayahafidz/codex-manager-tui.git
cd codex-manager-tui
./codex-manager setup
./codex-manager
```

In the dashboard, press **a** to add a ChatGPT account using a device code. Press
**o** to open the verification page in your browser. If you already signed in
to Codex CLI with ChatGPT, press **i** then **Enter** to import the current
profile's `auth.json`. You can also specify a Codex-Manager account JSON file.

To launch the dashboard from any directory, put a link in your local bin folder
and ensure `~/.local/bin` is on your `PATH`.

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/codex-manager" ~/.local/bin/codex-manager
```

## Dashboard keys

| Key | Action |
| --- | --- |
| ↑ / ↓ or `j` / `k` | Move through accounts or logs |
| Page Up / Page Down | Move one page through the list |
| `/` | Filter by name, ID, plan, group, or tag |
| `a` / `i` | Add an account with a device code / import account JSON |
| Enter | Open the switch confirmation. Press Enter again to switch and open Codex, or press `y` to switch only. In Logs, inspect the selected request. |
| `l` | Verify the saved account and open a new Codex session |
| `r` / `R` | Refresh quota for the selected account / all accounts |
| `d` | Show quota and reset times for the selected account |
| `b` | Restore your saved Codex profile after confirmation |
| Tab or `1` / `2` | Open Accounts or Logs |
| `u` | Reload saved data |
| `!` | Show details for the last error |
| `?` / `q` | Show keyboard shortcuts / quit the dashboard |

You can also click tabs, rows, and action buttons in terminals with mouse
support. The quota panel sits beside the account list on wide terminals and
uses a compact layout below the list in narrower windows. Press **d** for
quota details in short windows. Set `NO_COLOR=1` to use terminal styling
without the dashboard palette.

Quota details show the remaining percentage, reset countdown, and age of the
last saved sample. Press **d** for the exact local reset time. Accounts with a
weekly-only quota display it in the **Long** column.

## Switching accounts and opening Codex

**Switch & Open** verifies the selected account before starting Codex. To keep
working in the dashboard after switching, choose **Switch only**. Press **l**
when you want to verify the saved account and open Codex.

All sessions opened through the dashboard or CLI, including `launch --resume`,
use `--no-daemon --yolo`. The `--yolo` flag disables Codex's sandbox and
approval prompts. Verification and launch both read the profile's `auth.json`.

If the profile was saved but verification failed, the active-profile card
shows **Saved · not verified**. Press **!** for details and retry the switch.
Close the Codex session opened by Codex Manager before switching or restoring
the same profile. Set `CODEX_HOME` when starting Codex Manager to use a custom
profile.

## Command-line usage

```sh
codex-manager list --json
codex-manager status --json
codex-manager switch ACCOUNT
codex-manager switch ACCOUNT --launch
codex-manager launch
codex-manager launch --resume SESSION
codex-manager refresh ACCOUNT
codex-manager import /path/to/account.json
codex-manager restore-profile
codex-manager doctor
codex-manager service status
codex-manager service stop
```

Replace `ACCOUNT` with an account ID, label, or a unique part of either.
Use `switch ACCOUNT --launch` to switch and open Codex in an interactive
terminal. Use `launch` to start a new conversation with the saved account.
Codex can restrict resuming an existing conversation to its original account
and workspace.
Run `codex-manager refresh` without an account to refresh all accounts.
Run `codex-manager --help` for the full command list.

## Backend and local data

The Python TUI calls the [Codex-Manager](https://github.com/qxcnm/Codex-Manager)
service through local JSON-RPC. The service handles authentication, quota, and
Codex profile backups. The TUI needs no desktop app or Web UI. The Logs tab
shows requests that go through the Codex-Manager gateway.

The launcher starts the service on demand and keeps it running after you quit
the dashboard. Use `codex-manager service stop` to stop it. The launcher pins
[v0.7.6](https://github.com/qxcnm/Codex-Manager/releases/tag/v0.7.6).

| Setting | Where it applies |
| --- | --- |
| `CODEX_HOME` | Codex profile directory, defaults to `~/.codex` |
| `XDG_DATA_HOME` | Managed service data under `codex-manager-tui/`, defaults to `~/.local/share/codex-manager-tui/` |
| `CODEX_MANAGER_PORT` | Managed service port on loopback, defaults to `48760` |
| `CODEX_MANAGER_URL` | Attach to an existing HTTP service on loopback, such as `http://127.0.0.1:48760` |
| `CODEXMANAGER_RPC_TOKEN_FILE` | RPC token file for the existing service when using `CODEX_MANAGER_URL` |

When attaching to an existing service, use its own launcher to start and stop
it. Setup and dashboard behavior were verified on x86_64 WSL2.

## Credits

This project is a terminal client for
[qxcnm/Codex-Manager](https://github.com/qxcnm/Codex-Manager). See the
[upstream deployment guide](https://github.com/qxcnm/Codex-Manager/blob/main/docs/en/report/runtime-and-deployment-guide.md)
for backend, gateway, and Web edition configuration.

### Mulai cepat dalam Bahasa Indonesia

Jalankan `./codex-manager setup` lalu `./codex-manager` di WSL. Tekan **a**
untuk login lewat device code atau **i**, lalu **Enter**, untuk mengimpor akun
ChatGPT dari profil Codex saat ini. Pilih akun dengan tombol panah dan tekan
**Enter** untuk membuka konfirmasi. Tekan **Enter** lagi untuk pindah akun dan
membuka Codex setelah verifikasi, atau tekan **y** untuk pindah akun saja.
Tekan **l** untuk membuka Codex dengan akun yang tersimpan. Semua sesi yang
dibuka lewat Codex Manager memakai `--yolo`, sehingga Codex berjalan tanpa
sandbox dan tanpa prompt persetujuan. Jika verifikasi gagal, tekan **!** untuk
melihat detail. Tekan **?** untuk melihat semua pintasan.
