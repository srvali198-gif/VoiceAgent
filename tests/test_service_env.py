"""Offline configuration checks. No credentials or network required."""
import unittest
from unittest.mock import patch
import callwise
from scripts.service_env import FIELDS, project


class ServiceEnvTests(unittest.TestCase):
    def setUp(self):
        self.values = {key: key for keys in FIELDS.values() for key in keys}
        self.values.update(NEXT_PUBLIC_DEMO_LOGIN_PASSWORD="excluded", UNKNOWN="excluded")

    def test_projection(self):
        for svc in FIELDS:
            env = project(svc, self.values)
            self.assertEqual(len(env), len(FIELDS[svc]))
            self.assertEqual(env["PORT"], svc.upper().replace("-", "_") + "_PORT")
            self.assertNotIn("excluded", env.values())
            self.assertEqual("DATABASE_URL" in env, svc == "backend")
            self.assertEqual("INTERNAL_SERVICE_KEY" in env, svc != "dashboard")
        for svc in ("dashboard", "gateway"):
            self.assertEqual(project(svc, self.values)["BACKEND_INTERNAL_URL"],
                             svc.upper() + "_BACKEND_INTERNAL_URL")

    def test_dashboard_isolation_and_offline_mode(self):
        with patch.dict(callwise.os.environ, self.values), patch("callwise.subprocess.run") as run:
            with patch("callwise.local_values", return_value=self.values), patch("sys.argv", ["cw", "dashboard"]):
                callwise.main()
            env = run.call_args.kwargs["env"]
            self.assertEqual(env["PORT"], "DASHBOARD_PORT")
            self.assertIn("SUPABASE_PUBLISHABLE_KEY", env)
            for key in ("DATABASE_URL", "EXOTEL_API_TOKEN", "SARVAM_API_KEY", "INTERNAL_SERVICE_KEY",
                        "SUPABASE_SERVICE_ROLE_KEY", "NEXT_PUBLIC_DEMO_LOGIN_PASSWORD"):
                self.assertNotIn(key, env)
            with patch("callwise.local_values", side_effect=AssertionError), patch("sys.argv", ["cw", "engine"]):
                callwise.main()
            self.assertNotIn("SARVAM_API_KEY", run.call_args.kwargs["env"])
