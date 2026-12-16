"""Testes de regressão para paginação opcional (limit/offset + X-Total-Count) em /api/services e /api/orders."""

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


class TestApiPagination(unittest.TestCase):
    """Garante paginação compatível em GET /api/services e GET /api/orders."""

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

        app.config["TESTING"] = True
        app.config["SECRET_KEY"] = "test-pagination-secret"

        with patch("pertoja.services.passwords.is_password_pwned", return_value=False):
            cls.provider_client = _make_client()
            resp = cls.provider_client.post(
                "/api/auth/register",
                json={
                    "nome": "Prestador Paginação",
                    "email": "prestador.page@example.com",
                    "senha": PASSWORD_VALID,
                    "tipo": "prestador",
                    "aceite_termos": True,
                },
            )
            assert resp.status_code == 201, resp.get_data(as_text=True)

            cls.service_ids: list[int] = []
            for idx in range(5):
                s_resp = cls.provider_client.post(
                    "/api/services",
                    json={
                        "titulo": f"Serviço Paginado {idx + 1}",
                        "descricao": "Descrição detalhada para paginação",
                        "categoria": "Limpeza",
                        "preco": 100.0 + idx * 10,
                        "lat": -23.5653 + idx * 0.002,
                        "lng": -46.6517 + idx * 0.002,
                    },
                )
                assert s_resp.status_code == 201, s_resp.get_data(as_text=True)
                cls.service_ids.append(s_resp.get_json()["id"])

            cls.customer_client = _make_client()
            c_resp = cls.customer_client.post(
                "/api/auth/register",
                json={
                    "nome": "Cliente Paginação",
                    "email": "cliente.page@example.com",
                    "senha": PASSWORD_VALID,
                    "tipo": "cliente",
                    "aceite_termos": True,
                },
            )
            assert c_resp.status_code == 201, c_resp.get_data(as_text=True)

            cls.order_ids: list[int] = []
            for idx in range(4):
                o_resp = cls.customer_client.post(
                    "/api/orders",
                    json={
                        "servico_id": cls.service_ids[0],
                        "observacoes": f"Pedido paginado {idx + 1}",
                    },
                )
                assert o_resp.status_code == 201, o_resp.get_data(as_text=True)
                cls.order_ids.append(o_resp.get_json()["order_id"])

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
        app.config["SECRET_KEY"] = "test-pagination-secret"

    def test_services_pagination_and_validation(self) -> None:
        anon = _make_client()
        full_resp = anon.get("/api/services?radius=0")
        self.assertEqual(full_resp.status_code, 200)
        full_items = full_resp.get_json()
        self.assertEqual(len(full_items), 5)
        self.assertEqual(full_resp.headers.get("X-Total-Count"), "5")
        self.assertIsNone(full_resp.headers.get("X-Limit"))

        page1 = anon.get("/api/services?radius=0&limit=2&offset=0")
        self.assertEqual(page1.status_code, 200)
        self.assertEqual(page1.headers.get("X-Total-Count"), "5")
        self.assertEqual(page1.headers.get("X-Limit"), "2")
        self.assertEqual(page1.headers.get("X-Offset"), "0")
        self.assertEqual([s["id"] for s in page1.get_json()], [s["id"] for s in full_items[:2]])

        page2 = anon.get("/api/services?radius=0&limit=2&offset=2")
        self.assertEqual(page2.status_code, 200)
        self.assertEqual([s["id"] for s in page2.get_json()], [s["id"] for s in full_items[2:4]])

        tail = anon.get("/api/services?radius=0&offset=4")
        self.assertEqual(tail.status_code, 200)
        self.assertEqual(tail.headers.get("X-Total-Count"), "5")
        self.assertEqual(tail.headers.get("X-Offset"), "4")
        self.assertEqual(len(tail.get_json()), 1)

        empty_past_end = anon.get("/api/services?radius=0&limit=5&offset=10")
        self.assertEqual(empty_past_end.status_code, 200)
        self.assertEqual(empty_past_end.get_json(), [])
        self.assertEqual(empty_past_end.headers.get("X-Total-Count"), "5")

        for bad_qs in ("limit=0", "limit=201", "limit=abc", "offset=-1", "offset=xyz"):
            bad_resp = anon.get(f"/api/services?{bad_qs}")
            self.assertEqual(bad_resp.status_code, 400, f"Expected 400 for {bad_qs}")

    def test_orders_pagination_for_customer_and_provider(self) -> None:
        all_cust = self.customer_client.get("/api/orders")
        self.assertEqual(all_cust.status_code, 200)
        all_cust_ids = [o["order_id"] for o in all_cust.get_json()]
        self.assertEqual(len(all_cust_ids), 4)
        self.assertEqual(all_cust.headers.get("X-Total-Count"), "4")

        cust_page = self.customer_client.get("/api/orders?limit=2&offset=1")
        self.assertEqual(cust_page.status_code, 200)
        self.assertEqual(cust_page.headers.get("X-Total-Count"), "4")
        self.assertEqual(cust_page.headers.get("X-Limit"), "2")
        self.assertEqual(cust_page.headers.get("X-Offset"), "1")
        self.assertEqual([o["order_id"] for o in cust_page.get_json()], all_cust_ids[1:3])

        prov_page = self.provider_client.get("/api/orders?limit=2&offset=2")
        self.assertEqual(prov_page.status_code, 200)
        self.assertEqual(prov_page.headers.get("X-Total-Count"), "4")
        self.assertEqual(len(prov_page.get_json()), 2)

        for bad_qs in ("limit=0", "limit=500", "offset=-2"):
            bad_resp = self.customer_client.get(f"/api/orders?{bad_qs}")
            self.assertEqual(bad_resp.status_code, 400, f"Expected 400 for {bad_qs}")


if __name__ == "__main__":
    unittest.main()
