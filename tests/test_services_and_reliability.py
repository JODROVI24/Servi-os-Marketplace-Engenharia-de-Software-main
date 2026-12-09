"""Testes de regressão para filtro radius=0, fechamento seguro de conexões DB, PIN e npm test."""

from __future__ import annotations

import json
import os
import sqlite3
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


class _FailingConn:
    """Conexão fake cujo execute() falha para verificar fechamento garantido via finally."""

    def __init__(self) -> None:
        self.closed = False

    def execute(self, *_args, **_kwargs):
        raise sqlite3.OperationalError("simulated query failure")

    def cursor(self):
        return self

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class TestServicesAndReliability(unittest.TestCase):
    """Valida radius=0, cleanup de conexões DB em exceções, PIN constante e script npm test."""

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
                    "nome": "Prestador Geo",
                    "email": "prestador.geo@example.com",
                    "senha": PASSWORD_VALID,
                    "tipo": "prestador",
                    "aceite_termos": True,
                },
            )
            assert resp.status_code == 201, resp.get_data(as_text=True)

            s_near = prov.post(
                "/api/services",
                json={
                    "titulo": "Serviço Ponto Exato",
                    "descricao": "No ponto de busca",
                    "categoria": "Limpeza",
                    "preco": 120.0,
                    "lat": -23.5653,
                    "lng": -46.6517,
                },
            )
            assert s_near.status_code == 201, s_near.get_data(as_text=True)
            cls.near_service_id = s_near.get_json()["id"]

            s_far = prov.post(
                "/api/services",
                json={
                    "titulo": "Serviço Distante",
                    "descricao": "Fora do raio zero",
                    "categoria": "Limpeza",
                    "preco": 140.0,
                    "lat": -23.5953,
                    "lng": -46.6817,
                },
            )
            assert s_far.status_code == 201, s_far.get_data(as_text=True)
            cls.far_service_id = s_far.get_json()["id"]

            cli = _make_client()
            c_resp = cli.post(
                "/api/auth/register",
                json={
                    "nome": "Cliente Geo",
                    "email": "cliente.geo@example.com",
                    "senha": PASSWORD_VALID,
                    "tipo": "cliente",
                    "aceite_termos": True,
                },
            )
            assert c_resp.status_code == 201, c_resp.get_data(as_text=True)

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
        app.config["SECRET_KEY"] = "test-services-reliability-secret"

    def test_list_services_radius_zero_filters_distant_services(self) -> None:
        client = _make_client()
        # Sem lat/lng: radius=0 preserva o contrato legado de "sem limite de raio"
        resp_all = client.get("/api/services?radius=0")
        self.assertEqual(resp_all.status_code, 200)
        all_ids = [item["id"] for item in resp_all.get_json()]
        self.assertIn(self.near_service_id, all_ids)
        self.assertIn(self.far_service_id, all_ids)

        # Com lat/lng explícitos: radius=0 filtra serviços fora do ponto especificado
        resp = client.get("/api/services?lat=-23.5653&lng=-46.6517&radius=0")
        self.assertEqual(resp.status_code, 200)
        ids = [item["id"] for item in resp.get_json()]
        self.assertIn(self.near_service_id, ids)
        self.assertNotIn(self.far_service_id, ids)

    def test_db_connection_closed_on_exception_across_blueprints(self) -> None:
        fake_services = _FailingConn()
        client = _make_client()
        with patch("pertoja.blueprints.services.compat_get_db_connection", return_value=fake_services):
            with self.assertRaises(sqlite3.OperationalError):
                client.get("/api/services")
        self.assertTrue(fake_services.closed)

        fake_health = _FailingConn()
        with patch("pertoja.blueprints.pages.compat_get_db_connection", return_value=fake_health):
            resp = client.get("/api/health")
        self.assertEqual(resp.status_code, 503)
        self.assertTrue(fake_health.closed)

        fake_auth = _FailingConn()
        with patch("pertoja.blueprints.auth.compat_get_db_connection", return_value=fake_auth):
            with self.assertRaises(sqlite3.OperationalError):
                client.post(
                    "/api/auth/login",
                    json={"email": "cliente.geo@example.com", "senha": PASSWORD_VALID},
                )
        self.assertTrue(fake_auth.closed)

        prov = _make_client()
        login_prov = prov.post(
            "/api/auth/login",
            json={"email": "prestador.geo@example.com", "senha": PASSWORD_VALID},
        )
        self.assertEqual(login_prov.status_code, 200)

        fake_providers = _FailingConn()
        with patch("pertoja.blueprints.providers.compat_get_db_connection", return_value=fake_providers):
            with self.assertRaises(sqlite3.OperationalError):
                prov.get("/api/my-services")
        self.assertTrue(fake_providers.closed)

        with patch(
            "pertoja.blueprints.profile_routes.compat_get_db_connection",
            side_effect=AssertionError("GET /api/profile não deve abrir conexão DB"),
        ):
            prof_resp = prov.get("/api/profile")
        self.assertEqual(prof_resp.status_code, 200)

        fake_delete = _FailingConn()
        with patch("pertoja.blueprints.services.compat_get_db_connection", return_value=fake_delete):
            with self.assertRaises(sqlite3.OperationalError):
                prov.delete(f"/api/services/{self.near_service_id}")
        self.assertTrue(fake_delete.closed)

    def test_pin_validation_constant_time_blocks_wrong_and_accepts_exact(self) -> None:
        cli = _make_client()
        self.assertEqual(
            cli.post("/api/auth/login", json={"email": "cliente.geo@example.com", "senha": PASSWORD_VALID}).status_code,
            200,
        )
        order_resp = cli.post(
            "/api/orders",
            json={
                "servico_id": self.near_service_id,
                "modalidade": "imediato",
                "aceite_termos": True,
            },
        )
        self.assertEqual(order_resp.status_code, 201)
        order_data = order_resp.get_json()
        order_id = order_data["order_id"]
        pin = order_data["codigo_confirmacao"]

        prov = _make_client()
        self.assertEqual(
            prov.post(
                "/api/auth/login", json={"email": "prestador.geo@example.com", "senha": PASSWORD_VALID}
            ).status_code,
            200,
        )
        self.assertEqual(prov.patch(f"/api/orders/{order_id}/status", json={"status": "confirmado"}).status_code, 200)
        self.assertEqual(prov.patch(f"/api/orders/{order_id}/status", json={"status": "em_transito"}).status_code, 200)

        wrong_pin = "0000" if pin != "0000" else "9999"
        bad_resp = prov.patch(
            f"/api/orders/{order_id}/status",
            json={"status": "em_execucao", "codigo_confirmacao": wrong_pin},
        )
        self.assertEqual(bad_resp.status_code, 400)
        self.assertEqual(bad_resp.get_json()["pin_tentativas"], 1)

        ok_resp = prov.patch(
            f"/api/orders/{order_id}/status",
            json={"status": "em_execucao", "codigo_confirmacao": pin},
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.get_json()["status"], "em_execucao")

    def test_package_json_has_test_script(self) -> None:
        pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertIn("test", pkg.get("scripts", {}))
        self.assertIn("lint:js", pkg["scripts"]["test"])
        self.assertIn("test:routing", pkg["scripts"]["test"])


if __name__ == "__main__":
    unittest.main()
