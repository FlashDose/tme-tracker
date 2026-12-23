"""The shell scripts of deploy/: with a fake gh, a fake ssh and a server on this machine."""
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from base import ROOT

TOKEN = "github_pat_SECRET$`'\"\\x"


class ScriptCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def fake(self, name, script):
        path = self.tmp / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/bash\n" + script)
        path.chmod(0o755)

    def bash(self, script, *args, cwd=ROOT, **env):
        env = {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "HOME": str(self.tmp), "LOG": str(self.tmp / "log"), **env}
        r = subprocess.run(["bash", str(script), *args], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        return r.returncode, r.stdout.decode()

    def log(self):
        path = self.tmp / "log"
        return path.read_text() if path.exists() else ""


class ReportTest(ScriptCase):
    def report(self, result="success", problems="", update="true", open_issue=""):
        (self.tmp / "log").unlink(missing_ok=True)
        self.fake("gh", f'if [ "$1 $2" = "issue list" ]; then echo "{open_issue}"; else echo "$@" >> "$LOG"; fi')
        code, out = self.bash(ROOT / "deploy" / "report.sh", RESULT=result, PROBLEMS=problems, UPDATE=update, RUN_URL="https://run/1")
        self.assertEqual(code, 0, out)
        return self.log()

    def test_opens_one_issue_then_adds_to_it(self):
        first = self.report(problems="SOURCE FAILED: crossref")
        self.assertIn("issue create", first)
        self.assertIn("SOURCE FAILED: crossref", first)
        self.assertIn("https://run/1", first)
        again = self.report(problems="SOURCE FAILED: crossref", open_issue="7")
        self.assertIn("issue comment 7", again)
        self.assertNotIn("issue create", again)

    def test_a_run_that_failed_or_ran_out_of_time_is_reported_without_details(self):
        for result in ("failure", "cancelled"):
            self.assertIn(f"The run ended with: {result}", self.report(result=result, update=""))

    def test_closes_only_after_an_update_without_problems(self):
        self.assertIn("issue close 7", self.report(open_issue="7"))
        self.assertEqual(self.report(open_issue="7", update="false"), "")  # a push proves nothing about fetching
        self.assertEqual(self.report(problems="\n"), "")


class TriggerTest(ScriptCase):
    def serve(self, *statuses):
        statuses, seen = list(statuses), []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.headers["Authorization"], json.loads(body)))
                self.send_response(statuses.pop(0))
                self.end_headers()

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/", seen

    def trigger(self, url):
        (self.tmp / "token").write_text("github_pat_SECRET123")
        real = subprocess.run(["bash", "-c", "command -v curl"], stdout=subprocess.PIPE).stdout.decode().strip()
        self.fake("curl", f'echo "$@" >> "$LOG"; exec {real} "$@"')  # records what a process list would show
        code, out = self.bash(ROOT / "deploy" / "tme-trigger", CREDENTIALS_DIRECTORY=str(self.tmp), TME_URL=url,
                              TME_WAITS="0 0 0", no_proxy="127.0.0.1")
        self.assertNotIn("SECRET", out + self.log())
        return code, out

    def test_retries_then_succeeds(self):
        url, seen = self.serve(502, 204)
        code, out = self.trigger(url)
        self.assertEqual((code, len(seen)), (0, 2), out)
        self.assertEqual(seen[1], ("Bearer github_pat_SECRET123", {"ref": "main"}))

    def test_a_refused_token_is_not_retried(self):
        url, seen = self.serve(401)
        self.assertEqual((self.trigger(url)[0], len(seen)), (1, 1))

    def test_gives_up_when_the_server_is_unreachable(self):
        code, out = self.trigger("http://127.0.0.1:9/")
        self.assertEqual((code, out.count("attempt failed")), (1, 3))


class InstallTest(ScriptCase):
    """install_timer.sh against a fake ssh that runs the remote part here, with fake sudo and systemctl."""

    def setUp(self):
        super().setUp()
        repo = self.tmp / "repo"
        (repo / "deploy").mkdir(parents=True)
        for name in ("install_timer.sh", "timer_remote.sh", "tme-trigger"):
            text = (ROOT / "deploy" / name).read_text()
            for path in ("/etc/tme-tracker", "/etc/systemd/system", "/usr/local/bin", "/var/lib/systemd"):
                text = text.replace(path, f"{self.tmp}/root{path}") if name == "timer_remote.sh" else text
            (repo / "deploy" / name).write_text(text)
        for path in ("etc/systemd/system", "usr/local/bin"):
            (self.tmp / "root" / path).mkdir(parents=True)
        self.repo = repo
        self.fake("ssh", 'echo "ssh $@" >> "$LOG"; host=$1; shift; exec bash -c "$*"')
        self.fake("sudo", 'echo "sudo $@" >> "$LOG"; exec "$@"')
        for name in ("systemctl", "systemd-analyze", "journalctl"):
            self.fake(name, f'echo "{name} $@" >> "$LOG"\n'
                            '[ "$1 $2" = "--system list-units" ] && echo "js-run.timer loaded active waiting x"\n'
                            '[ "$1 $2" = "--system show" ] && echo "Id=js-run.timer"\nexit 0')
        self.fake("stat", "echo '-rw------- root'")

    def install(self, *args, host="server", token=TOKEN):
        (self.repo / ".env").write_text(f"LLM_API_KEY=do-not-send\nTRIGGER_SSH_HOST={host}\nTRIGGER_TOKEN={token}\n")
        return self.bash(self.repo / "deploy" / "install_timer.sh", *args, cwd=self.tmp)

    def test_install_twice_then_uninstall(self):
        root = self.tmp / "root"
        for _ in range(2):
            code, out = self.install()
            self.assertEqual(code, 0, out)
        self.assertIn("js- timers: unchanged", out)
        token = root / "etc/tme-tracker/tme-token"
        self.assertEqual((token.read_text(), oct(token.stat().st_mode)[-3:]), (TOKEN, "600"))
        script = root / "usr/local/bin/tme-trigger"
        self.assertEqual((script.read_text(), oct(script.stat().st_mode)[-3:]), ((ROOT / "deploy/tme-trigger").read_text(), "755"))
        timer = (root / "etc/systemd/system/tme-trigger.timer").read_text()
        self.assertIn("OnCalendar=*-*-* 06:30:00 America/Toronto\nPersistent=true", timer)
        self.assertNotIn("SECRET", out + self.log())
        self.assertNotIn("do-not-send", out + self.log())
        code, out = self.install("uninstall")
        self.assertEqual(code, 0, out)
        left = [str(p) for p in root.rglob("*") if p.is_file()]
        self.assertEqual(left, [])
        changes = [line for line in self.log().splitlines() if "js-" in line and not any(w in line for w in ("list-units", " show "))]
        self.assertEqual(changes, [])

    def test_missing_settings_and_unknown_commands(self):
        self.assertEqual(self.install(host="")[0], 1)
        self.assertEqual(self.install(host="-oProxyCommand=x")[0], 1)
        self.assertEqual(self.install("nonsense")[0], 2)
        self.assertEqual(self.log(), "")  # ssh was never started


if __name__ == "__main__":
    unittest.main()
