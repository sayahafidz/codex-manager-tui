import asyncio
import base64
import json
import os
import shutil
import subprocess
from dataclasses import dataclass

from .service import ManagerError


FILE_AUTH = 'cli_auth_credentials_store="file"'


def codex_environment(codex_home):
    return {**os.environ, "CODEX_HOME": str(codex_home)}


def codex_executable():
    executable = shutil.which("codex")
    if not executable:
        raise ManagerError("Codex CLI is missing from PATH")
    return executable


class CodexLaunch:
    def __init__(self, executable, codex_home, lock, resume=None):
        self.args = [executable, "--no-daemon", "--yolo", "-c", FILE_AUTH]
        if resume:
            self.args.extend(("resume", "--", resume))
        self.codex_home = codex_home
        # The duplicate keeps the flock after the verification scope closes its handle.
        self._profile_lock = os.fdopen(os.dup(lock.fileno()), "wb")

    def close(self):
        self._profile_lock.close()

    def run(self):
        try:
            return subprocess.call(
                self.args, env=codex_environment(self.codex_home),
                pass_fds=(self._profile_lock.fileno(),),
            )
        finally:
            self.close()


@dataclass(frozen=True)
class ProfileIdentity:
    email: str | None
    workspace: str
    user_id: str | None


def read_profile_identity(codex_home, account_id, account_label):
    try:
        auth = json.loads((codex_home / "auth.json").read_bytes())
        tokens = auth["tokens"]
        if not all(isinstance(tokens[key], str) and tokens[key] for key in (
            "account_id", "id_token", "access_token", "refresh_token",
        )):
            raise ValueError()
        payload = tokens["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        email = claims.get("email")
        profile_claims = claims.get("https://api.openai.com/profile")
        if not email and isinstance(profile_claims, dict):
            email = profile_claims.get("email")
        auth_claims = claims.get("https://api.openai.com/auth")
        user_id = auth_claims.get("chatgpt_user_id") if isinstance(auth_claims, dict) else None
    except (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise ManagerError("The selected Codex profile has no readable ChatGPT credentials") from None

    subject, separator, qualifiers = account_id.partition("::cgpt=")
    has_email_label = "@" in account_label and not any(char.isspace() for char in account_label)
    email_matches_label = isinstance(email, str) and email.casefold() == account_label.casefold()
    if separator:
        expected_workspace = qualifiers.split("|", 1)[0]
        if tokens["account_id"] != expected_workspace or claims.get("sub") != subject:
            raise ManagerError("The written Codex credentials do not match the selected account or workspace")
    elif account_id not in (tokens["account_id"], claims.get("sub")) and not email_matches_label:
        raise ManagerError("The written Codex credentials belong to a different account. Try switching again.")
    if has_email_label and not email_matches_label:
        raise ManagerError("The written Codex credentials belong to a different account. Try switching again.")
    return ProfileIdentity(
        email if isinstance(email, str) and email else None,
        tokens["account_id"],
        user_id if isinstance(user_id, str) and user_id else None,
    )


async def _read_account(executable, codex_home):
    process = await asyncio.create_subprocess_exec(
        executable, "app-server", "--listen", "stdio://", "-c", FILE_AUTH,
        env=codex_environment(codex_home),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )

    async def send(message):
        process.stdin.write(json.dumps(message).encode() + b"\n")
        await process.stdin.drain()

    async def reply(request_id, *, allow_unknown_method=False):
        while line := await process.stdout.readline():
            message = json.loads(line)
            if message.get("id") == request_id:
                result = message.get("result")
                if isinstance(result, dict):
                    return result
                error = message.get("error")
                if allow_unknown_method and isinstance(error, dict):
                    diagnostic = str(error.get("message", ""))
                    if error.get("code") == -32601 or (
                        "unknown variant" in diagnostic and "accountSession/list" in diagnostic
                    ):
                        return None
                break
        raise ManagerError("Codex app-server could not verify the active account")

    async def query():
        await send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "codex-manager-tui", "version": "1.0.0"},
            "capabilities": {"experimentalApi": True},
        }})
        await reply(1)
        await send({"method": "initialized"})
        # This local read can verify the workspace even when several logins share an email.
        await send({"id": 2, "method": "accountSession/list", "params": {"refreshWorkspaceMetadata": False}})
        sessions = await reply(2, allow_unknown_method=True)
        if sessions is not None:
            return sessions
        await send({"id": 3, "method": "account/read", "params": {"refreshToken": False}})
        return await reply(3)

    try:
        return await asyncio.wait_for(query(), timeout=12)
    finally:
        process.stdin.close()
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.communicate()


def verify_codex_account(executable, codex_home, expected):
    try:
        result = asyncio.run(_read_account(executable, codex_home))
    except (OSError, ValueError, AttributeError, asyncio.TimeoutError):
        raise ManagerError("A fresh Codex process could not verify the account. Check Codex CLI and try again.") from None
    if "sessions" in result:
        active_id = result.get("activeSessionId")
        sessions = result["sessions"]
        account = next((
            session for session in sessions
            if isinstance(session, dict) and session.get("sessionId") == active_id
        ), None) if active_id and isinstance(sessions, list) else None
        if not account or account.get("selectedWorkspaceAccountId") != expected.workspace:
            raise ManagerError("Codex loaded a different workspace. Check credential storage and login overrides.")
        actual_user = account.get("userId")
    else:
        account = result.get("account")
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            raise ManagerError("Codex is not using ChatGPT credentials. Check credential storage and login overrides.")
        if not expected.email:
            raise ManagerError("Codex could not verify the selected account because its credentials have no email")
        actual_user = None
    actual_email = account.get("email")
    user_matches = expected.user_id is not None and actual_user == expected.user_id
    email_matches = (
        expected.email is not None and isinstance(actual_email, str)
        and actual_email.casefold() == expected.email.casefold()
    )
    if (
        (expected.user_id is not None and actual_user is not None and not user_matches)
        or (expected.email is not None and actual_email is not None and not email_matches)
    ):
        raise ManagerError("Codex loaded a different account. Check credential storage and login overrides.")
    if not user_matches and not email_matches:
        raise ManagerError("Codex could not verify the selected account's email or user ID")
