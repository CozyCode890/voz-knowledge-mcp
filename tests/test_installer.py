import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "install-connector.ps1"
# Faking the task commands is not enough: PowerShell loads the real ones over the fakes. So the tests run only the part
# of the script before this line, and nothing can be registered.
REGISTER = "$null = Register-ScheduledTask"


@unittest.skipUnless(sys.platform == "win32", "the installer is for Windows")
class InstallerTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        checks, found, _ = SCRIPT.read_text(encoding="utf-8").partition(REGISTER)
        self.assertTrue(found)
        for file in ("scripts/checks.ps1", ".venv/Scripts/pythonw.exe", ".voz-mcp/password.json"):
            (self.home / file).parent.mkdir(parents=True, exist_ok=True)
            (self.home / file).touch()
        (self.home / "scripts" / "checks.ps1").write_text(checks + "'CHECKS PASSED'", encoding="utf-8")

    def install(self, port: int, before: str = "", **variables: str) -> str:
        script = self.home / "scripts" / "checks.ps1"
        command = f"{before}function Start-Sleep {{}}; & '{script}' -PublicUrl https://voz.test -Port {port} -TaskName VozMCP-Test-{os.getpid()}"
        env = {key: value for key, value in os.environ.items() if key != "VOZ_DATA_DIR"} | {"USERPROFILE": str(self.home)} | variables
        shell = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command]
        # cwd: without a real user profile, PowerShell writes its module cache to the current folder.
        done = subprocess.run(shell, cwd=self.home, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
        return " ".join((done.stdout + done.stderr).split())

    def test_a_port_in_use_is_not_mistaken_for_success(self):
        with socket.create_server(("127.0.0.1", 0)) as other:
            output = self.install(other.getsockname()[1])
        self.assertIn("is used by another program", output)
        self.assertNotIn("CHECKS PASSED", output)

    def test_a_data_folder_the_task_would_not_see_is_refused(self):
        with socket.create_server(("127.0.0.1", 0)) as other:
            free = other.getsockname()[1]
        output = self.install(free, VOZ_DATA_DIR=str(self.home / ".voz-mcp"))
        self.assertIn("is set only in this window", output)
        self.assertNotIn("CHECKS PASSED", output)
        self.assertIn("CHECKS PASSED", self.install(free))  # Without the variable the same set-up is accepted.

    def test_moving_the_connector_must_not_leave_the_archive_behind(self):
        old = self.home / "old"
        for folder in (old, self.home):
            (folder / "archive").mkdir(parents=True)
        (old / "archive" / "voz_archive.sqlite").touch()
        # Loading the module first lets the fake replace its command.
        fake = f"@{{ Actions = @(@{{ WorkingDirectory = '{old}' }}) }}"
        before = f"Import-Module ScheduledTasks; function Get-ScheduledTask {{ {fake} }}; function Stop-ScheduledTask {{}}; "
        with socket.create_server(("127.0.0.1", 0)) as other:
            free = other.getsockname()[1]
        unset = {"VOZ_ARCHIVE_DIR": "", "VOZ_ARCHIVE_DB": ""}
        self.assertIn("keeps its archive there", self.install(free, before, **unset))
        (self.home / "archive" / "voz_archive.sqlite").touch()
        self.assertIn("CHECKS PASSED", self.install(free, before, **unset))


if __name__ == "__main__":
    unittest.main()
