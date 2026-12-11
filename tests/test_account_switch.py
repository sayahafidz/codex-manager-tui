import base64
import json
import os
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from codex_manager_tui.accounts import Dashboard, Manager, SwitchError, SwitchResult
from codex_manager_tui.cli import parser, run
from codex_manager_tui.codex import ProfileIdentity, verify_codex_account
from codex_manager_tui.service import ManagerError, Service
from codex_manager_tui.tui import DashboardApp


class ImmediateWorker:
    def submit(self, work):
        result = Future()
        try:
            result.set_result(work())
        except Exception as error:
            result.set_exception(error)
        return result


class AccountSwitchTests(TestCase):
    first = {"id": "user-first::cgpt=shared", "label": "first@example.test"}
    target = {"id": "user-target::cgpt=shared", "label": "target@example.test"}

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "profile"
        self.home.mkdir()
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root), "CODEX_HOME": str(self.home)}):
            self.service = Service()
        self.client = Mock()
        self.client.call.side_effect = self.rpc
        self.manager = Manager(self.service, self.client)
        self.active_id = self.first["id"]
        self.profile_available = True
        self.write_credentials(self.first)
        self.apply = self.activate

    def write_credentials(self, account, workspace="shared", *, home=None):
        subject = account["id"].partition("::")[0]
        claims = {"email": account["label"], "sub": subject}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        ((home or self.home) / "auth.json").write_text(json.dumps({"tokens": {
            "id_token": f"e30.{payload}.fixture", "access_token": "fixture",
            "refresh_token": "fixture", "account_id": workspace,
        }}))

    def activate(self):
        self.active_id = self.target["id"]
        self.write_credentials(self.target)

    def independent_manager(self, data_home, profile_home):
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home), "CODEX_HOME": str(profile_home)}):
            service = Service()

        def rpc(method, params=None, **kwargs):
            if method == "codexProfile/applyDirectAccount":
                self.assertEqual(params["codexHome"], str(profile_home))
                self.assertEqual(params["accountId"], self.first["id"])
                self.write_credentials(self.first, home=profile_home)
                return {"ok": True}
            if method == "codexProfile/get":
                return {"mode": "direct_account", "selectedAccountId": self.first["id"]}
            if method == "account/list":
                return {"items": [self.first]}
            if method == "codexProfile/restore":
                self.write_credentials(self.first, home=profile_home)
                return {"mode": "direct_account"}
            raise AssertionError(method)

        client = Mock()
        client.call.side_effect = rpc
        return Manager(service, client)

    def dashboard(self):
        app = DashboardApp(Mock(), self.manager, ImmediateWorker())
        app.data = Dashboard([self.target, self.first], {}, self.manager.profile(), "0.7.6")
        return app

    def assert_launch_args(self, argv, *, resume=None):
        self.assertEqual(argv[0], "/bin/codex")
        self.assertIn("--no-daemon", argv)
        self.assertIn("--yolo", argv)
        config = argv.index("-c")
        self.assertEqual(argv[config + 1], 'cli_auth_credentials_store="file"')
        if resume:
            self.assertEqual(argv[-3:], ["resume", "--", resume])
        else:
            self.assertNotIn("resume", argv)

    def active_probe_session(self, *, email, user_id, workspace="shared"):
        return {
            "activeSessionId": "target-session",
            "sessions": [{
                "sessionId": "target-session",
                "email": email,
                "userId": user_id,
                "selectedWorkspaceAccountId": workspace,
            }],
        }

    def rpc(self, method, params=None, **kwargs):
        if method == "codexProfile/applyDirectAccount":
            self.assertEqual(params["codexHome"], str(self.home))
            self.assertEqual(params["accountId"], self.target["id"])
            self.assertIs(params["reloadAfterSwitch"], False)
            self.apply()
            return {"ok": True}
        if method == "codexProfile/get":
            if not self.profile_available:
                raise ManagerError("Profile unavailable")
            return {"mode": "direct_account", "selectedAccountId": self.active_id}
        if method == "account/list":
            return {"items": [self.first, self.target]}
        raise AssertionError(method)

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_switch_and_launch_with_the_verified_profile(self, read_account, _):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        result = self.manager.switch(self.target["id"])
        self.assertEqual(result.profile["selectedAccountId"], self.target["id"])
        self.assertIsNone(result.command)
        for resume in (None, "session"):
            command = self.manager.prepare_launch(resume)
            try:
                self.assert_launch_args(command.args, resume=resume)
            finally:
                command.close()
        read_account.assert_called_with("/bin/codex", self.home)

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_combined_switch_verifies_once_and_returns_a_new_session_command(self, read_account, _):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        result = self.manager.switch(self.target["id"], launch=True)
        self.addCleanup(result.command.close)
        self.assertEqual(result.profile["selectedAccountId"], self.target["id"])
        self.assert_launch_args(result.command.args)
        read_account.assert_called_once_with("/bin/codex", self.home)

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    @patch("codex_manager_tui.codex.subprocess.call")
    def test_managed_launch_excludes_another_manager_from_the_same_profile(self, spawn, read_account, _):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        other = self.independent_manager(self.root / "other-data", self.home)
        self.assertNotEqual(other.service.root, self.service.root)

        result = self.manager.switch(self.target["id"], launch=True)
        self.addCleanup(result.command.close)

        def assert_profile_is_busy():
            with self.assertRaises(ManagerError):
                other.switch(self.first["id"])
            with self.assertRaises(ManagerError):
                other.restore_profile()
            other.client.call.assert_not_called()

        assert_profile_is_busy()
        different_home = self.root / "different-profile"
        different_home.mkdir()
        independent = self.independent_manager(self.root, different_home)
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.first["label"]}}
        self.assertEqual(independent.switch(self.first["id"]).profile["selectedAccountId"], self.first["id"])

        def running_child(argv, *, env, pass_fds):
            self.assert_launch_args(argv)
            self.assertEqual(env["CODEX_HOME"], str(self.home))
            self.assertEqual(len(pass_fds), 1)
            os.fstat(pass_fds[0])
            assert_profile_is_busy()
            return 9

        spawn.side_effect = running_child
        self.assertEqual(result.command.run(), 9)
        self.assertEqual(other.switch(self.first["id"]).profile["selectedAccountId"], self.first["id"])

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    @patch("codex_manager_tui.codex.subprocess.call", side_effect=FileNotFoundError("missing Codex"))
    def test_managed_launch_releases_the_profile_if_spawn_fails(self, _spawn, read_account, _):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        result = self.manager.switch(self.target["id"], launch=True)
        self.addCleanup(result.command.close)

        with self.assertRaisesRegex(FileNotFoundError, "missing Codex"):
            result.command.run()

        other = self.independent_manager(self.root / "other-data", self.home)
        self.assertEqual(other.restore_profile(), {"mode": "direct_account"})

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_apply_timeout_reconciles_the_profile_if_the_service_already_saved_it(self, read_account, _):
        def activate_then_fail():
            self.activate()
            raise ManagerError("Fake RPC timeout")

        self.apply = activate_then_fail
        with self.assertRaises(SwitchError) as context:
            self.manager.switch(self.target["id"], launch=True)
        self.assertEqual(context.exception.profile["selectedAccountId"], self.target["id"])
        read_account.assert_not_called()

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_rpc_success_cannot_hide_an_unapplied_switch(self, read_account, _):
        self.apply = lambda: None
        with self.assertRaisesRegex(ManagerError, "profile still points to a different account"):
            self.manager.switch(self.target["id"])
        read_account.assert_not_called()

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_marker_cannot_hide_wrong_credentials_for_a_shared_workspace(self, read_account, _):
        def change_only_marker():
            self.active_id = self.target["id"]

        self.apply = change_only_marker
        with self.assertRaisesRegex(ManagerError, "do not match the selected account or workspace"):
            self.manager.switch(self.target["id"])
        read_account.assert_not_called()

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_matching_email_cannot_hide_credentials_for_a_different_workspace(self, read_account, _):
        def write_wrong_workspace():
            self.active_id = self.target["id"]
            self.write_credentials(self.target, workspace="different")

        self.apply = write_wrong_workspace
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        with self.assertRaisesRegex(SwitchError, "do not match the selected account or workspace"):
            self.manager.switch(self.target["id"], launch=True)
        read_account.assert_not_called()

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_codex_probe_rejects_matching_email_in_a_different_workspace(self, read_account, _):
        read_account.return_value = self.active_probe_session(
            email=self.target["label"], user_id="user-target", workspace="different",
        )
        with self.assertRaisesRegex(SwitchError, "Codex loaded a different workspace"):
            self.manager.switch(self.target["id"], launch=True)

    @patch("codex_manager_tui.codex._read_account")
    def test_codex_probe_rejects_a_workspace_without_a_matching_identity(self, read_account):
        expected = ProfileIdentity(email=None, workspace="shared", user_id="user-target")
        for email in (None, self.first["label"]):
            with self.subTest(email=email):
                read_account.return_value = self.active_probe_session(email=email, user_id=None)
                with self.assertRaisesRegex(ManagerError, "could not verify the selected account's email or user ID"):
                    verify_codex_account("/bin/codex", self.home, expected)

    @patch("codex_manager_tui.codex._read_account")
    def test_codex_probe_accepts_the_matching_user_id_without_an_email(self, read_account):
        expected = ProfileIdentity(email=None, workspace="shared", user_id="user-target")
        read_account.return_value = self.active_probe_session(email=None, user_id="user-target")
        verify_codex_account("/bin/codex", self.home, expected)
        read_account.assert_awaited_once_with("/bin/codex", self.home)

    @patch("codex_manager_tui.codex._read_account")
    def test_codex_probe_rejects_a_different_user_id_even_if_email_matches(self, read_account):
        expected = ProfileIdentity(email=self.target["label"], workspace="shared", user_id="user-target")
        read_account.return_value = self.active_probe_session(email=self.target["label"], user_id="user-first")
        with self.assertRaisesRegex(ManagerError, "Codex loaded a different account"):
            verify_codex_account("/bin/codex", self.home, expected)

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex.asyncio.create_subprocess_exec")
    def test_probe_pins_the_file_store_and_verifies_the_active_workspace(self, start_probe, _):
        session = self.active_probe_session(email=self.target["label"], user_id="user-target")
        replies = [json.dumps({"id": request_id, "result": result}).encode() + b"\n"
                   for request_id, result in ((1, {}), (2, session))]
        process = Mock(returncode=0, communicate=AsyncMock())
        process.stdin.drain = AsyncMock()
        process.stdout.readline = AsyncMock(side_effect=replies)
        start_probe.return_value = process

        result = self.manager.switch(self.target["id"], launch=True)
        self.addCleanup(result.command.close)
        self.assertEqual(result.profile["selectedAccountId"], self.target["id"])
        start_probe.assert_awaited_once()
        args, kwargs = start_probe.await_args
        self.assertEqual(args[0], "/bin/codex")
        self.assertIn("app-server", args)
        self.assertEqual(args[args.index("-c") + 1], 'cli_auth_credentials_store="file"')
        self.assertEqual(kwargs["env"]["CODEX_HOME"], str(self.home))
        methods = [json.loads(call.args[0])["method"] for call in process.stdin.write.call_args_list]
        self.assertEqual(methods, ["initialize", "initialized", "accountSession/list"])

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_switch_fails_if_codex_reads_a_different_credential_source(self, read_account, _):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.first["label"]}}
        with self.assertRaisesRegex(ManagerError, "Codex loaded a different account"):
            self.manager.switch(self.target["id"])
        with self.assertRaisesRegex(ManagerError, "Codex loaded a different account"):
            self.manager.prepare_launch()

    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_launch_rejects_a_profile_changed_after_dashboard_load(self, read_account, _):
        self.activate()
        with self.assertRaisesRegex(ManagerError, "profile still points to a different account"):
            self.manager.prepare_launch(expected_account_id=self.first["id"])
        read_account.assert_not_called()

    @patch("codex_manager_tui.tui.DashboardView")
    def test_dashboard_can_reapply_the_active_account_and_passes_it_to_launch(self, _):
        manager = Mock()
        app = DashboardApp(Mock(), manager, ImmediateWorker())
        app.data = Dashboard([self.target], {}, {"selectedAccountId": self.target["id"]}, "0.7.6")
        manager.dashboard.return_value = app.data
        manager.switch.return_value = SwitchResult(profile=app.data.profile, command=None)
        command = manager.prepare_launch.return_value
        app.handle("\n")
        app.handle("y")
        app.poll()
        app.poll()
        manager.switch.assert_called_once()
        args, kwargs = manager.switch.call_args
        self.assertEqual(args, (self.target["id"],))
        self.assertFalse(kwargs.get("launch", False))
        self.assertIn("Verified", app.notice)
        app.handle("l")
        app.poll()
        manager.prepare_launch.assert_called_once_with(expected_account_id=self.target["id"])
        self.assertIs(app.launch_command, command)

    @patch("codex_manager_tui.tui.DashboardView")
    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_dashboard_enter_twice_switches_and_opens_without_a_second_verification(self, read_account, _codex, _view):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        app = self.dashboard()
        app.handle("\n")
        self.assertEqual(self.active_id, self.first["id"])
        self.assertIsNone(app.launch_command)
        app.handle("\n")
        app.poll()
        self.assertEqual(app.data.active, self.target["id"])
        self.assertEqual(app.profile_status(), ("Verified for new sessions", "good"))
        self.addCleanup(app.launch_command.close)
        self.assert_launch_args(app.launch_command.args)
        read_account.assert_called_once_with("/bin/codex", self.home)

    @patch("codex_manager_tui.tui.DashboardView")
    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_dashboard_switch_failure_shows_saved_profile_and_allows_retry(self, read_account, _codex, _view):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.first["label"]}}
        app = self.dashboard()
        app.handle("\n")
        app.handle("\n")
        app.poll()
        self.assertEqual(app.data.active, self.target["id"])
        self.assertEqual(app.profile_status(), ("Saved · not verified", "warn"))
        self.assertTrue(app.is_error)
        self.assertIsNone(app.launch_command)
        read_account.assert_called_once_with("/bin/codex", self.home)

        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        app.handle("\n")
        app.handle("\n")
        app.poll()
        self.addCleanup(app.launch_command.close)
        self.assertEqual(app.profile_status(), ("Verified for new sessions", "good"))
        self.assert_launch_args(app.launch_command.args)
        self.assertEqual(read_account.call_count, 2)

    @patch("codex_manager_tui.tui.DashboardView")
    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    def test_dashboard_clears_previous_identity_if_post_failure_profile_is_unavailable(self, _codex, _view):
        def lose_profile_after_writing():
            self.activate()
            self.profile_available = False
            raise ManagerError("Fake RPC timeout")

        app = self.dashboard()
        self.apply = lose_profile_after_writing
        app.handle("\n")
        app.handle("\n")
        app.poll()
        self.assertTrue(app.is_error)
        self.assertIsNone(app.data.active)
        self.assertEqual(app.profile_status(), ("Profile status unknown", "warn"))
        self.assertIsNone(app.launch_command)

    @patch("codex_manager_tui.tui.DashboardView")
    def test_dashboard_escape_from_switch_confirmation_never_changes_profile(self, _):
        app = self.dashboard()
        before = self.client.call.call_count
        app.handle("\n")
        app.handle("\x1b")
        app.poll()
        self.assertEqual(self.client.call.call_count, before)
        self.assertEqual(app.data.active, self.first["id"])
        self.assertIsNone(app.launch_command)

    @patch("codex_manager_tui.tui.DashboardView")
    def test_dashboard_restore_clears_the_verified_badge_even_if_quota_reload_fails(self, _):
        saved = {"mode": "direct_account", "selectedAccountId": self.target["id"], "hasBackup": True}
        restored = {"mode": "direct_account", "selectedAccountId": self.first["id"]}
        manager = Mock()
        manager.switch.return_value = SwitchResult(profile=saved)
        manager.restore_profile.return_value = restored
        manager.dashboard.side_effect = ManagerError("Fake quota error")
        app = DashboardApp(Mock(), manager, ImmediateWorker())
        app.data = Dashboard([self.target, self.first], {}, saved, "0.7.6")
        app.handle("\n")
        app.handle("y")
        app.poll()
        self.assertEqual(app.profile_status(), ("Verified for new sessions", "good"))
        app.handle("b")
        app.handle("y")
        app.poll()
        self.assertEqual(app.data.active, self.first["id"])
        self.assertEqual(app.profile_status(), ("Saved · not verified", "warn"))
        app.handle("u")
        app.poll()
        self.assertTrue(app.is_error)
        self.assertEqual(app.data.active, self.first["id"])
        self.assertEqual(app.profile_status(), ("Saved · not verified", "warn"))

    @patch("codex_manager_tui.tui.DashboardView")
    def test_dashboard_reload_invalidates_verification_for_a_reapplied_profile(self, _):
        saved = {"mode": "direct_account", "selectedAccountId": self.target["id"], "lastAppliedAt": 1000}
        reapplied = {**saved, "lastAppliedAt": 1001}
        manager = Mock()
        manager.switch.return_value = SwitchResult(profile=saved)
        manager.dashboard.return_value = Dashboard([self.target], {}, reapplied, "0.7.6")
        app = DashboardApp(Mock(), manager, ImmediateWorker())
        app.data = Dashboard([self.target], {}, saved, "0.7.6")
        app.handle("\n")
        app.handle("y")
        app.poll()
        self.assertEqual(app.profile_status(), ("Verified for new sessions", "good"))
        app.handle("u")
        app.poll()
        self.assertEqual(app.data.active, self.target["id"])
        self.assertEqual(app.profile_status(), ("Saved · not verified", "warn"))

    @patch("codex_manager_tui.codex.subprocess.call", return_value=0)
    @patch("codex_manager_tui.cli.sys.stdout.isatty", return_value=True)
    @patch("codex_manager_tui.cli.sys.stdin.isatty", return_value=True)
    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_cli_launch_uses_the_same_codex_home(self, read_account, _codex, _stdin, _stdout, launch):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.first["label"]}}
        with patch("codex_manager_tui.cli.Service", return_value=self.service), \
                patch.object(self.service, "start", return_value=self.client):
            self.assertEqual(run(parser().parse_args(["launch"])), 0)
        args, kwargs = launch.call_args
        self.assert_launch_args(args[0])
        self.assertEqual(kwargs["env"]["CODEX_HOME"], str(self.home))

    def test_cli_switch_launch_requires_a_terminal_even_when_preconfirmed(self):
        args = parser().parse_args(["switch", self.target["id"], "--yes", "--launch"])
        for stdin, stdout in ((False, True), (True, False)):
            with self.subTest(stdin=stdin, stdout=stdout), \
                    patch("codex_manager_tui.cli.sys.stdin.isatty", return_value=stdin), \
                    patch("codex_manager_tui.cli.sys.stdout.isatty", return_value=stdout), \
                    patch("codex_manager_tui.cli.Service", return_value=self.service), \
                    patch.object(self.service, "start", return_value=self.client) as start:
                with self.assertRaisesRegex(ManagerError, "interactive terminal"):
                    run(args)
                start.assert_not_called()
        self.client.call.assert_not_called()
        self.assertEqual(self.active_id, self.first["id"])

    @patch("codex_manager_tui.codex.subprocess.call", return_value=9)
    @patch("codex_manager_tui.cli.sys.stdout.isatty", return_value=True)
    @patch("codex_manager_tui.cli.sys.stdin.isatty", return_value=True)
    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_cli_combined_switch_forwards_codex_exit_code(self, read_account, _codex, _stdin, _stdout, launch):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.target["label"]}}
        with patch("codex_manager_tui.cli.Service", return_value=self.service), \
                patch.object(self.service, "start", return_value=self.client):
            result = run(parser().parse_args(["switch", self.target["id"], "--yes", "--launch"]))
        self.assertEqual(result, 9)
        launch.assert_called_once()
        args, kwargs = launch.call_args
        self.assert_launch_args(args[0])
        self.assertEqual(kwargs["env"]["CODEX_HOME"], str(self.home))
        read_account.assert_called_once_with("/bin/codex", self.home)

    @patch("codex_manager_tui.codex.subprocess.call")
    @patch("codex_manager_tui.cli.sys.stdout.isatty", return_value=True)
    @patch("codex_manager_tui.cli.sys.stdin.isatty", return_value=True)
    @patch("codex_manager_tui.accounts.codex_executable", return_value="/bin/codex")
    @patch("codex_manager_tui.codex._read_account")
    def test_cli_combined_switch_never_launches_if_codex_reports_a_mismatch(self, read_account, _codex, _stdin, _stdout, launch):
        read_account.return_value = {"account": {"type": "chatgpt", "email": self.first["label"]}}
        with patch("codex_manager_tui.cli.Service", return_value=self.service), \
                patch.object(self.service, "start", return_value=self.client):
            with self.assertRaisesRegex(SwitchError, "Codex loaded a different account"):
                run(parser().parse_args(["switch", self.target["id"], "--yes", "--launch"]))
        launch.assert_not_called()
