"""Local-only approval mailbox and public activation boundary."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from gpu_marketplace.api import local_demo_accounts
from gpu_marketplace.identity.principal import AuthenticatedPrincipal

REQUESTS = "/api/test-profile/account-requests"
USER_ID = UUID("00000000-0000-4000-8000-000000000001")
ADMIN = {"authorization": "Bearer admin"}
CLIENT = {"authorization": "Bearer client"}
REQUEST = {
    "login_name": "demo_request", "role": "CLIENT", "display_name": "Demo Client", "email": "Demo+test@Example.test",
}


def principal(authorization: str = Header(default="")) -> AuthenticatedPrincipal:
    if authorization == "Bearer admin":
        return AuthenticatedPrincipal(USER_ID, "ADMIN")
    if authorization == "Bearer client":
        return AuthenticatedPrincipal(USER_ID, "CLIENT")
    raise HTTPException(status_code=401)


def client_for(sessions, state_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(local_demo_accounts.create_local_demo_accounts_router(
        sessions=sessions, principal_provider=principal, state_path=str(state_path),
    ))
    return TestClient(app)


def invitation(client: TestClient, request_id: str) -> dict[str, str]:
    email = client.get(f"{REQUESTS}/{request_id}/email", headers=ADMIN)
    assert email.status_code == 200
    assert email.headers["cache-control"] == "no-store"
    parts = urlsplit(email.json()["activation_url"]).fragment.partition("?")[2]
    return {name: values[0] for name, values in parse_qs(parts).items()}


class LocalDemoAccountEmailTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "requests.json"
        self.sessions = Mock()
        self.client = client_for(self.sessions, self.state)

    def test_approval_creates_one_private_email_and_preserves_it_across_restarts(self):
        response = self.client.post(REQUESTS, json=REQUEST)
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("email", response.json())
        request_id = response.json()["id"]
        self.assertEqual(self.client.get(REQUESTS, headers=CLIENT).status_code, 403)
        self.assertEqual(self.client.get(f"{REQUESTS}/{request_id}/email", headers=ADMIN).status_code, 404)
        approve = f"{REQUESTS}/{request_id}/approve"
        with patch.object(local_demo_accounts, "_insert_invited_account") as insert:
            self.assertEqual(self.client.post(approve, headers=CLIENT).status_code, 403)
            for _ in range(2):
                response = self.client.post(approve, headers=ADMIN)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["email"], "Demo+test@example.test")
                self.assertEqual(response.json()["status"], "CREATED")
                self.assertNotIn("invitation", response.json())
            insert.assert_called_once()

        self.assertEqual(self.client.get(f"{REQUESTS}/{request_id}/email", headers=CLIENT).status_code, 403)
        original = invitation(self.client, request_id)
        self.assertEqual(original["user_id"], request_id)
        self.assertEqual(invitation(client_for(self.sessions, self.state), request_id), original)

    def test_validation_does_not_echo_password_or_link_token(self):
        invalid = {**REQUEST, "email": "user@example.test\r\nBcc:other@example.test"}
        self.assertEqual(self.client.post(REQUESTS, json=invalid).status_code, 422)
        response = self.client.post(f"{REQUESTS}/activate", json={"token": "private-token", "password": "test-password"})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("private-token", response.text)
        self.assertNotIn("test-password", response.text)


if __name__ == "__main__":
    unittest.main()