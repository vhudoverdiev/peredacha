import tempfile
import unittest
from functools import partial
from urllib.parse import urlsplit
from unittest.mock import patch

from flask import Flask

from app import create_app
from config import Config


HOST = "https://lk.example.test"
DEMO_PATH = "/" + "a" * 32


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "main-crm-test-secret"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    DEMO_ORIGIN = HOST + DEMO_PATH
    SESSION_COOKIE_SECURE = True


class DemoPathTests(unittest.TestCase):
    def test_mobile_demo_keeps_its_session_roles_and_writes_on_its_own_path(self):
        with tempfile.TemporaryDirectory() as instance, patch("app.Flask", partial(Flask, instance_path=instance)):
            app = create_app(TestConfig)
            client = app.test_client()
            client.environ_base["HTTP_USER_AGENT"] = (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) Safari/604.1"
            )
            with client.session_transaction(base_url=HOST) as session:
                session["normal_crm_session"] = True

            entry = client.get("/landing-demo", base_url=HOST)
            self.assertEqual(entry.location, HOST + DEMO_PATH)
            demo = client.get(DEMO_PATH, base_url=HOST, follow_redirects=True)
            self.assertEqual(demo.status_code, 200)
            self.assertEqual(demo.request.path, DEMO_PATH + "/objects")
            self.assertIn(b'data-mobile="1"', demo.data)
            self.assertIn(b'data-pages=\'[["main.dashboard",', demo.data)
            self.assertNotIn(b'["main.task_recognition",', demo.data)
            self.assertIn(f"form-action {HOST}{DEMO_PATH}/", demo.headers["Content-Security-Policy"])
            self.assertNotIn("X-CRM-Account", demo.headers)
            for name in ("peredacha_demo_session", "peredacha_demo_workspace"):
                self.assertIsNotNone(client.get_cookie(name, domain="lk.example.test", path=DEMO_PATH))
                self.assertIsNone(client.get_cookie(name, domain="lk.example.test"))

            csrf = client.get(DEMO_PATH + "/csrf-token", base_url=HOST).json["csrf_token"]
            role = client.post(DEMO_PATH + "/demo-session/roles", base_url=HOST,
                               data={"role": "painter", "csrf_token": csrf})
            self.assertEqual(urlsplit(role.location).path, DEMO_PATH + "/my-tasks")
            worker = client.get(role.location, base_url=HOST)
            self.assertIn(b'data-pages=\'[["main.my_tasks",', worker.data)
            self.assertIn(b'["main.my_inspections",', worker.data)
            self.assertNotIn(b'["main.assignments",', worker.data)
            csrf = client.get(DEMO_PATH + "/csrf-token", base_url=HOST).json["csrf_token"]
            rejected = client.post(DEMO_PATH + "/objects/order", base_url=HOST,
                                   headers={"X-CSRFToken": csrf}, json={})
            self.assertEqual(rejected.status_code, 403)
            self.assertEqual(client.get("/login", base_url=HOST).status_code, 200)
            with client.session_transaction(base_url=HOST) as session:
                self.assertTrue(session["normal_crm_session"])
