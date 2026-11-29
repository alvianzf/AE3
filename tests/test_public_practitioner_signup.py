import unittest
import uuid

from fastapi.testclient import TestClient

from app import core_store
from app.main import app


class PublicPractitionerSignupTests(unittest.TestCase):
    """Found live, 2026-11-30: POST /api/practitioners never existed at
    all, even though web/src/routes/(public)/join/+page.svelte has always
    POSTed here — every real signup attempt 405'd, confirmed against
    production too. This locks in the fix."""

    def setUp(self):
        self.client = TestClient(app)
        self.email = f"signup_{uuid.uuid4().hex[:8]}@example.test"

    def test_signup_creates_a_pending_basic_practitioner(self):
        resp = self.client.post("/api/practitioners", data={
            "name": "New Applicant", "email": self.email, "password": "a-strong-password-1",
            "bio": "", "specialties": "[]", "languages": "[]",
            "years_experience": "0", "consultation_price_cents": "0",
        })
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["plan"], "basic")
        self.assertNotIn("password_hash", body)

        stored = core_store.get_practitioner_by_email(self.email)
        self.assertIsNotNone(stored)
        self.assertEqual(stored["status"], "pending")

    def test_signup_rejects_missing_required_fields(self):
        resp = self.client.post("/api/practitioners", data={"name": "", "email": "", "password": ""})
        self.assertEqual(resp.status_code, 400)

    def test_signup_rejects_duplicate_email(self):
        data = {"name": "First", "email": self.email, "password": "a-strong-password-1",
               "specialties": "[]", "languages": "[]"}
        first = self.client.post("/api/practitioners", data=data)
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post("/api/practitioners", data={**data, "name": "Second"})
        self.assertEqual(second.status_code, 409)


if __name__ == "__main__":
    unittest.main()
