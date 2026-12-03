"""Testes de validação de agendamento (agendado_para) na criação de pedidos."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402
from app import app  # noqa: E402
from pertoja.db import connection as db_conn  # noqa: E402
from tests._csrf_test_client import BrowserCSRFTestClient  # noqa: E402

PASSWORD_VALID = "SenhaForte@2026!"


def _make_client() -> BrowserCSRFTestClient:
    return BrowserCSRFTestClient(app, app.response_class, use_cookies=True)


class TestOrderSchedulingValidation(unittest.TestCase):
    """Garante que pedidos agendados exijam agendado_para em formato ISO-8601 válido."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._orig_db_path = database.DB_PATH
        cls._orig_conn_db_path = getattr(db_conn, "DB_PATH", database.DB_PATH)
        cls._orig_env_db = os.environ.get("MARKETPLACE_DB")

        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        cls._temp_db = tmp.name

        os.environ["MARKETPLACE_DB"] = cls._temp_db
        database.DB_PATH = cls._temp_db
        db_conn.DB_PATH = cls._temp_db

        saved = {k: os.environ.get(k) for k in ("ENABLE_DEMO_SEED", "VERCEL", "FLASK_ENV")}
        try:
            os.environ["ENABLE_DEMO_SEED"] = "0"
            os.environ.pop("VERCEL", None)
            os.environ.pop("FLASK_ENV", None)
            database.init_db()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        with patch("pertoja.services.passwords.is_password_pwned", return_value=False):
            prov = _make_client()
            resp = prov.post(
                "/api/auth/register",
                json={
                    "nome": "Prestador Agenda",
                    "email": "prestador.agenda@example.com",
                    "senha": PASSWORD_VALID,
                    "tipo": "prestador",
                    "aceite_termos": True,
                },
            )
            assert resp.status_code == 201, resp.get_data(as_text=True)

            svc_resp = prov.post(
                "/api/services",
                json={
                    "titulo": "Limpeza Agendada",
                    "descricao": "Limpeza residencial completa",
                    "categoria": "Limpeza",
                    "preco": 150.0,
                },
            )
            assert svc_resp.status_code == 201, svc_resp.get_data(as_text=True)
            cls.service_id = svc_resp.get_json()["id"]

            cli = _make_client()
            cli_resp = cli.post(
                "/api/auth/register",
                json={
                    "nome": "Cliente Agenda",
                    "email": "cliente.agenda@example.com",
                    "senha": PASSWORD_VALID,
                    "tipo": "cliente",
                    "aceite_termos": True,
                },
            )
            assert cli_resp.status_code == 201, cli_resp.get_data(as_text=True)

    @classmethod
    def tearDownClass(cls) -> None:
        database.DB_PATH = cls._orig_db_path
        db_conn.DB_PATH = cls._orig_conn_db_path
        if cls._orig_env_db is None:
            os.environ.pop("MARKETPLACE_DB", None)
        else:
            os.environ["MARKETPLACE_DB"] = cls._orig_env_db
        try:
            if os.path.exists(cls._temp_db):
                os.remove(cls._temp_db)
        except OSError:
            pass

    def setUp(self) -> None:
        app.config["TESTING"] = True
        app.config["SECRET_KEY"] = "test-scheduling-secret"
        self.client = _make_client()
        login_resp = self.client.post(
            "/api/auth/login",
            json={"email": "cliente.agenda@example.com", "senha": PASSWORD_VALID},
        )
        self.assertEqual(login_resp.status_code, 200)

    def test_scheduled_order_requires_agendado_para(self) -> None:
        resp = self.client.post(
            "/api/orders",
            json={
                "servico_id": self.service_id,
                "modalidade": "agendado",
                "aceite_termos": True,
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json().get("code"), "BAD_REQUEST")

    def test_scheduled_order_rejects_blank_agendado_para(self) -> None:
        resp = self.client.post(
            "/api/orders",
            json={
                "servico_id": self.service_id,
                "modalidade": "agendado",
                "agendado_para": "   ",
                "aceite_termos": True,
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json().get("code"), "BAD_REQUEST")

    def test_scheduled_order_rejects_invalid_iso_datetime(self) -> None:
        resp = self.client.post(
            "/api/orders",
            json={
                "servico_id": self.service_id,
                "modalidade": "agendado",
                "agendado_para": "amanha-de-tarde",
                "aceite_termos": True,
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json().get("code"), "BAD_REQUEST")

    def test_scheduled_order_accepts_valid_iso_datetime(self) -> None:
        resp = self.client.post(
            "/api/orders",
            json={
                "servico_id": self.service_id,
                "modalidade": "agendado",
                "agendado_para": "2026-12-10T15:30:00Z",
                "aceite_termos": True,
            },
        )
        self.assertEqual(resp.status_code, 201)
        data = resp.get_json()
        self.assertEqual(data["modalidade"], "agendado")

    def test_immediate_order_does_not_require_agendado_para(self) -> None:
        resp = self.client.post(
            "/api/orders",
            json={
                "servico_id": self.service_id,
                "modalidade": "imediato",
                "aceite_termos": True,
            },
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.get_json()["modalidade"], "imediato")


if __name__ == "__main__":
    unittest.main()
