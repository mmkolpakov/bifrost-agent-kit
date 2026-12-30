import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = REPO_ROOT / "extensions" / "openchamber-antigravity-quota"
EXT_MAIN = EXT_DIR / "service" / "main.js"
DOCTOR_PATH = REPO_ROOT / "scripts" / "doctor.py"


def _load_doctor():
    spec = importlib.util.spec_from_file_location("bifrost_doctor_mod", str(DOCTOR_PATH))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestAntigravityQuotaExtensionAndDoctor(unittest.TestCase):
    def test_extension_manifest_and_http_contract(self) -> None:
        pkg = json.loads((EXT_DIR / "package.json").read_text(encoding="utf-8"))
        oc = pkg["openchamber"]["contributes"]
        self.assertEqual(oc["panel"]["id"], "antigravity-quota")
        self.assertEqual(oc["service"]["provides"], ["quota"])
        self.assertEqual(oc["service"]["runtime"], "host")
        self.assertEqual(oc["quota"]["providers"], [])
        self.assertTrue(EXT_MAIN.is_file())

        with tempfile.TemporaryDirectory() as tmp:
            acct_path = Path(tmp) / "antigravity-accounts.json"
            acct_path.write_text(
                json.dumps(
                    {
                        "version": 4,
                        "activeIndex": 0,
                        "accounts": [
                            {
                                "email": "secret@example.com",
                                "refreshToken": "SUPER_SECRET_REFRESH_TOKEN",
                                "enabled": True,
                                "rateLimitResetTimes": {},
                                "cachedQuotaUpdatedAt": int(time.time() * 1000) - 60_000,
                                "cachedQuota": {
                                    "gemini-pro": {
                                        "remainingFraction": 0.87,
                                        "resetTime": "2026-12-30T16:51:44Z",
                                        "modelCount": 21,
                                    },
                                    "gemini-flash": {
                                        "remainingFraction": 0.50,
                                        "resetTime": "2026-12-30T16:51:44Z",
                                        "modelCount": 8,
                                    },
                                },
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            port = _free_port()
            token = "test-bearer-123"
            env = dict(os.environ)
            env.update(
                {
                    "OPENCHAMBER_SERVICE_PORT": str(port),
                    "OPENCHAMBER_SERVICE_TOKEN": token,
                    "AGY_ACCOUNTS_PATH": str(acct_path),
                }
            )
            node = shutil.which("node")
            if not node:
                self.skipTest("node executable not found on PATH (extension requires Node.js >= 22)")
            proc = subprocess.Popen(
                [node, str(EXT_MAIN)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                # Wait for /health
                ready = False
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline and proc.poll() is None:
                    try:
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port}/health",
                            headers={"Authorization": f"Bearer {token}"},
                        )
                        with opener.open(req, timeout=1) as resp:
                            if resp.status == 200:
                                ready = True
                                break
                    except Exception:
                        time.sleep(0.05)
                if not ready:
                    stderr = ""
                    if proc.poll() is not None:
                        _, stderr = proc.communicate(timeout=2)
                    self.fail(
                        "extension service did not become healthy "
                        f"(exit={proc.poll()}, stderr={stderr[-500:]!r})"
                    )

                # Unauthorized request must return 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(f"http://127.0.0.1:{port}/health", timeout=2)
                self.assertEqual(ctx.exception.code, 401)

                # Valid POST /quota
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/quota",
                    data=json.dumps({"v": 1, "requestId": "r1", "method": "usage.read", "provider": "ext-antigravity-quota", "input": {"credentials": {}}}).encode(),
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req, timeout=2) as resp:
                    self.assertEqual(resp.status, 200)
                    raw = resp.read().decode("utf-8")
                    self.assertNotIn("SUPER_SECRET_REFRESH_TOKEN", raw)
                    self.assertNotIn("secret@example.com", raw)
                    payload = json.loads(raw)

                self.assertTrue(payload["ok"])
                data = payload["data"]
                self.assertTrue(data["ok"])
                self.assertTrue(data["configured"])
                wins = data["usage"]["windows"]
                self.assertAlmostEqual(wins["gemini-pro"]["usedPercent"], 13.0, places=2)
                self.assertAlmostEqual(wins["gemini-flash"]["usedPercent"], 50.0, places=2)
                self.assertIsInstance(wins["gemini-pro"]["resetAt"], int)
                self.assertGreater(wins["gemini-pro"]["resetAt"], 0)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()

    def test_doctor_check_antigravity_quota(self) -> None:
        doctor = _load_doctor()
        with tempfile.TemporaryDirectory() as tmp:
            # Absent file -> returns empty list cleanly
            self.assertEqual(doctor.check_antigravity_quota(os.path.join(tmp, "missing.json"), emit=False), [])

            acct = Path(tmp) / "antigravity-accounts.json"
            acct.write_text(
                json.dumps(
                    {
                        "activeIndex": 0,
                        "accounts": [
                            {
                                "enabled": True,
                                "email": "private@example.com",
                                "refreshToken": "TOP_SECRET",
                                "rateLimitResetTimes": {},
                                "cachedQuotaUpdatedAt": int(time.time() * 1000) - 120_000,
                                "cachedQuota": {
                                    "gemini-pro": {"remainingFraction": 0.12, "resetTime": "2026-12-30T16:51:44Z", "modelCount": 21},
                                },
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            lines = doctor.check_antigravity_quota(str(acct), emit=False)
            joined = "\n".join(lines)
            self.assertIn("[WARN]", joined)
            self.assertIn("12.0%", joined)
            self.assertNotIn("TOP_SECRET", joined)
            self.assertNotIn("private@example.com", joined)


if __name__ == "__main__":
    unittest.main()
