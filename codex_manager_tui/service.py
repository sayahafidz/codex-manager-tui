import contextlib
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import platform
import secrets
import shutil
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit


VERSION = "0.7.6"
RELEASE = f"https://github.com/qxcnm/Codex-Manager/releases/download/v{VERSION}"
RELEASE_DIGESTS = {
    "x86_64": "73302b81f8583b564dd2acc6ea2a979e78ed7e94a1edb184cada9f3c0774fe33",
    "arm64": "cd74a36702c87f9381c5db82c6ebfcd6a97ca18542b9a07e77f524b7b2a6858d",
}


class ManagerError(Exception):
    pass


class ServiceUnavailable(ManagerError):
    pass


class RpcClient:
    def __init__(self, url, token):
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
            port = 80 if parsed.port is None else parsed.port
            is_loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except (ValueError, TypeError):
            is_loopback = False
        if (
            not is_loopback or not port or parsed.scheme != "http" or parsed.username is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
        ):
            raise ManagerError("Service URL must be a loopback HTTP address")
        self.host = host
        self.port = port
        self.url = url.rstrip("/")
        self.token = token

    def request(self, method, path, payload=None, timeout=5):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        headers = {"X-CodexManager-Rpc-Token": self.token}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body, headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise ManagerError(f"{path} returned HTTP {response.status} at {self.url}")
                return response.read()
        except ConnectionRefusedError:
            raise ServiceUnavailable(f"Service unavailable at {self.url}") from None
        except (OSError, http.client.HTTPException) as exc:
            raise ManagerError(f"Service request failed at {self.url} ({type(exc).__name__})") from None
        finally:
            conn.close()

    def call(self, method, params=None, *, timeout=8):
        try:
            reply = json.loads(self.request("POST", "/rpc", {
                "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
            }, timeout))
            result = reply.get("result")
            error = reply.get("error")
            if isinstance(result, dict) and (result.get("error") or result.get("ok") is False):
                # Some upstream reads expose an optional diagnostic alongside valid data.
                if method != "codexProfile/get":
                    error = result.get("error") or "operation failed"
            if error:
                message = error.get("message") if isinstance(error, dict) else error
                if isinstance(result, dict) and result.get("message") and not result.get("error"):
                    message = result["message"]
                raise ManagerError(f"{method}: {message or 'operation failed'}")
            if not isinstance(result, dict):
                raise ManagerError(f"Unexpected result for {method}")
            return result
        except (AttributeError, ValueError):
            raise ManagerError(f"Invalid RPC response for {method}") from None


class Service:
    def __init__(self):
        default_data = Path.home() / ".local" / "share"
        self.root = (Path(os.environ.get("XDG_DATA_HOME") or default_data) / "codex-manager-tui").resolve()
        self.binary = self.root / "bin" / "codexmanager-service"
        self.log = self.root / "service.log"
        self.token_path = self.root / "rpc-token"
        self.external_url = os.environ.get("CODEX_MANAGER_URL")
        try:
            self.port = int(os.environ.get("CODEX_MANAGER_PORT", "48760"))
            if not 1 <= self.port <= 65535:
                raise ValueError()
        except ValueError:
            raise ManagerError("CODEX_MANAGER_PORT must be between 1 and 65535") from None
        self.url = self.external_url or f"http://127.0.0.1:{self.port}"
        self.codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()

    @contextlib.contextmanager
    def locked(self):
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        with (self.root / "service.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @contextlib.contextmanager
    def profile_locked(self):
        self.codex_home.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = self.codex_home / ".codex-manager-tui.lock"
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ManagerError(
                    "This Codex profile is busy. Close the Codex session launched by Codex Manager "
                    "or wait for the other profile action, then try again."
                ) from None
            yield lock

    def install(self):
        if self.external_url:
            raise ManagerError("Unset CODEX_MANAGER_URL to install the managed service")
        arch = {"aarch64": "arm64", "x86_64": "x86_64"}.get(platform.machine())
        if platform.system() != "Linux" or not arch:
            raise ManagerError("Automatic setup requires Linux x86_64 or ARM64")
        with self.locked():
            if self.binary.is_file():
                return self.binary
            folder = f"CodexManager-service-linux-{arch}"
            self.binary.parent.mkdir(mode=0o700, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.root) as workdir:
                archive = Path(workdir) / "service.zip"
                digest = hashlib.sha256()
                try:
                    with urllib.request.urlopen(f"{RELEASE}/{folder}.zip", timeout=30) as response:
                        with archive.open("wb") as output:
                            while chunk := response.read(1024 * 1024):
                                digest.update(chunk)
                                output.write(chunk)
                except OSError as exc:
                    raise ManagerError(f"Service download failed ({type(exc).__name__})") from None
                if digest.hexdigest() != RELEASE_DIGESTS[arch]:
                    raise ManagerError("Downloaded service checksum did not match the release")
                binary = Path(workdir) / self.binary.name
                with zipfile.ZipFile(archive) as package:
                    with package.open(f"{folder}/{binary.name}") as source, binary.open("wb") as output:
                        shutil.copyfileobj(source, output)
                binary.chmod(0o700)
                binary.replace(self.binary)
        return self.binary

    def client(self):
        if self.external_url:
            token = os.environ.get("CODEXMANAGER_RPC_TOKEN")
            token_path = os.environ.get("CODEXMANAGER_RPC_TOKEN_FILE")
            if token is None and token_path:
                token = Path(token_path).expanduser().read_text().strip()
            if not token or not token.strip():
                raise ManagerError("Set CODEXMANAGER_RPC_TOKEN_FILE for the external service")
            return RpcClient(self.url, token.strip())
        if not self.token_path.is_file():
            raise ServiceUnavailable(f"Managed service is stopped at {self.url}")
        return RpcClient(self.url, self.token_path.read_text().strip())

    def start(self):
        if self.external_url:
            client = self.client()
            client.call("initialize")
            return client
        with self.locked():
            if not self.token_path.exists():
                fd = os.open(self.token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as output:
                    output.write(secrets.token_hex(32))
            client = self.client()
            try:
                client.call("initialize")
                return client
            except ServiceUnavailable:
                pass
            if not self.binary.is_file():
                raise ManagerError("Run codex-manager setup to install the service")
            env = {key: value for key, value in os.environ.items() if not key.startswith("CODEXMANAGER_")}
            env.update(
                CODEXMANAGER_SERVICE_ADDR=f"127.0.0.1:{self.port}",
                CODEXMANAGER_DB_PATH=str(self.root / "codexmanager.db"),
                CODEXMANAGER_RPC_TOKEN=client.token,
                CODEX_HOME=str(self.codex_home),
            )
            fd = os.open(self.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "ab") as log:
                proc = subprocess.Popen(
                    [self.binary], env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=log, start_new_session=True,
                )
            try:
                for _ in range(100):
                    if proc.poll() is not None:
                        raise ManagerError(f"Service exited ({proc.returncode}). See {self.log}")
                    try:
                        client.call("initialize", timeout=1)
                        return client
                    except ServiceUnavailable:
                        time.sleep(0.1)
                raise ManagerError(f"Service did not become ready. See {self.log}")
            except (Exception, KeyboardInterrupt):
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=5)
                raise

    def stop(self):
        if self.external_url:
            raise ManagerError("Stop the external service with its own launcher")
        with self.locked():
            try:
                client = self.client()
                client.request("GET", "/__shutdown")
            except ServiceUnavailable:
                return
            for _ in range(100):
                try:
                    client.call("initialize", timeout=1)
                except ServiceUnavailable:
                    return
                except ManagerError:
                    # The listener can reject new work while existing requests drain.
                    pass
                time.sleep(0.1)
            raise ManagerError(f"Service is still draining requests at {self.url}")
