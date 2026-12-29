"""Native local demo invite tests. Run only on the isolated loopback test database."""

import os
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.identity.passwords import ScryptPasswordHasher
from test_local_demo_account_email import ADMIN, REQUEST, REQUESTS, client_for, invitation


@unittest.skipUnless(
    os.environ.get("GPU_MARKETPLACE_DATABASE_URL") == "postgresql+psycopg://postgres@127.0.0.1:5432/local_activation_test",
    "Requires the dedicated disposable activation test database",
)
class NativeLocalAccountActivationTest(unittest.TestCase):
    def setUp(self):
        url = make_url(os.environ["GPU_MARKETPLACE_DATABASE_URL"])
        if url.host != "127.0.0.1" or url.database != "local_activation_test":
            self.fail("The activation regression requires its isolated disposable database")
        self.engine = create_engine(url)
        self.addCleanup(self.engine.dispose)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "requests.json"
        self.sessions = sessionmaker(self.engine)
        self.client = client_for(self.sessions, self.state)

    def register(self, name, role="CLIENT"):
        response = self.client.post(REQUESTS, json={**REQUEST, "login_name": name, "role": role})
        self.assertEqual(response.status_code, 201)
        request_id = response.json()["id"]
        response = self.client.post(f"{REQUESTS}/{request_id}/approve", headers=ADMIN)
        self.assertEqual(response.status_code, 200)
        return request_id

    def identity(self, login):
        with self.engine.connect() as conn:
            return conn.execute(text(
                "SELECT u.status, u.password_hash, r.role_code FROM users u JOIN user_roles r ON u.id = r.user_id "
                "WHERE u.login_name = :login"
            ), {"login": login}).one()

    def test_only_exact_nonexpired_invite_activates_once_with_the_chosen_password(self):
        target_id = self.register("native_activation_target", "WORKER")
        other_id = self.register("native_activation_other")
        self.assertEqual(self.identity("native_activation_target").status, "DISABLED")
        self.assertEqual(self.identity("native_activation_other").status, "DISABLED")

        after_restart = client_for(self.sessions, self.state)
        link = invitation(after_restart, target_id)
        password = "native-demo-password-221"
        activate = f"{REQUESTS}/activate"
        self.assertEqual(after_restart.post(activate, json={**link, "user_id": other_id, "password": password}).status_code, 410)
        response = after_restart.post(activate, json={**link, "password": password})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.text, "")
        self.assertEqual(after_restart.post(activate, json={**link, "password": "different-password-220"}).status_code, 410)
        identity = self.identity("native_activation_target")
        self.assertEqual((identity.status, identity.role_code), ("ACTIVE", "WORKER"))
        self.assertTrue(ScryptPasswordHasher().verify_password(password, identity.password_hash))
        self.assertEqual(self.identity("native_activation_other").status, "DISABLED")

    def test_expired_link_leaves_account_disabled(self):
        request_id = self.register("native_activation_expired")
        link = invitation(self.client, request_id)
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE users SET created_at = now() - interval '25 hours' WHERE id = :id"), {"id": request_id})
        response = self.client.post(f"{REQUESTS}/activate", json={**link, "password": "native-expired-password"})
        self.assertEqual(response.status_code, 410)
        self.assertEqual(self.identity("native_activation_expired").status, "DISABLED")


if __name__ == "__main__":
    unittest.main()