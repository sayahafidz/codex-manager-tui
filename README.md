# Codex Manager TUI

Manage your Codex CLI accounts from the WSL terminal. See quota and reset times,
switch accounts with confirmation, and restore your previous Codex profile.
Run `codex-manager` for the keyboard-driven dashboard or use subcommands in
scripts and terminal status bars.

![Codex Manager dashboard showing the active account, two sample accounts, and their quota windows](docs/dashboard.png)

*Dashboard captured in WSL with sample accounts.*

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
| `/` | Filter by name, ID, plan, group, or tag |
| `a` / `i` | Add an account with a device code / import account JSON |
| Enter | Switch to the selected account after confirmation |
| `r` / `R` | Refresh quota for the selected account / all accounts |
| `b` | Restore your saved Codex profile after confirmation |
| Tab / `u` | Switch between Accounts and Logs / reload saved data |
| `?` / `q` | Show keyboard shortcuts / quit the dashboard |

Quota shows the remaining percentage and local reset time for each window.
Accounts with a weekly-only quota display it in the **Long** column. After
switching accounts or restoring a profile, restart Codex CLI to load the
change. If you use a custom profile, set the same `CODEX_HOME` in both tools.

## Command-line usage

```sh
codex-manager list --json
codex-manager status --json
codex-manager switch ACCOUNT
codex-manager refresh ACCOUNT
codex-manager import /path/to/account.json
codex-manager restore-profile
codex-manager doctor
codex-manager service status
codex-manager service stop
```

Replace `ACCOUNT` with an account ID, label, or a unique part of either.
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
**Enter** untuk pindah setelah konfirmasi. Tekan **?** untuk melihat semua
pintasan.
