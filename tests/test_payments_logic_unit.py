"""Testes unitários dedicados às regras PCI-safe e idempotência de pagamentos."""

import json
import os
import sqlite3
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app import app
from pertoja.services import payments_logic


def _make_idempotency_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE payment_idempotency_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            scope TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            payment_id INTEGER,
            response_status INTEGER,
            response_body TEXT,
            UNIQUE(user_id, scope, idempotency_key)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE payment_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT UNIQUE NOT NULL,
            order_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            gateway TEXT NOT NULL,
            method TEXT NOT NULL,
            status TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            refunded_cents INTEGER DEFAULT 0,
            currency TEXT DEFAULT 'BRL',
            checkout_url TEXT,
            pix_qr_code TEXT,
            pix_qr_base64 TEXT,
            boleto_url TEXT,
            payment_method_id TEXT,
            escrow_synced INTEGER DEFAULT 0
        )
        """
    )
    return conn


def test_contains_forbidden_card_fields_nested_and_case_insensitive():
    assert payments_logic.contains_forbidden_card_fields({"method": "pix", "amount": 50}) is False
    assert payments_logic.contains_forbidden_card_fields({"CARD_NUMBER": "4111"}) is True
    assert payments_logic.contains_forbidden_card_fields({"meta": [{"cvv": "123"}]}) is True
    assert payments_logic.contains_forbidden_card_fields({" nested ": {"numero_cartao": "x"}}) is True
    assert payments_logic.contains_forbidden_card_fields({"codigo_seguranca": "999"}) is True
    assert payments_logic.contains_forbidden_card_fields([{"pan": "1234"}]) is True


def test_compute_request_hash_is_canonical_across_key_order():
    h1 = payments_logic.compute_request_hash({"b": 2, "a": "café", "nested": {"y": 1, "x": 0}})
    h2 = payments_logic.compute_request_hash({"nested": {"x": 0, "y": 1}, "a": "café", "b": 2})
    h3 = payments_logic.compute_request_hash({"b": 3, "a": "café", "nested": {"y": 1, "x": 0}})
    assert h1 == h2
    assert len(h1) == 64
    assert h1 != h3


def test_extract_idempotency_key_prefers_header_and_truncates():
    long_key = "k" * 200
    with app.test_request_context("/", headers={"Idempotency-Key": f"  {long_key}  "}):
        assert payments_logic.extract_idempotency_key({"idempotency_key": "body-key"}) == "k" * 128

    with app.test_request_context("/"):
        assert payments_logic.extract_idempotency_key({"idempotency_key": "  body-key  "}) == "body-key"
        assert payments_logic.extract_idempotency_key({"idempotency_key": "   "}) is None
        assert payments_logic.extract_idempotency_key(None) is None


def test_check_idempotency_miss_conflict_replay_and_invalid_json():
    conn = _make_idempotency_conn()
    try:
        assert payments_logic.check_idempotency(conn, 1, "charge", None, "hash-a") == ("miss", None)
        assert payments_logic.check_idempotency(conn, 1, "charge", "key-1", "hash-a") == ("miss", None)

        conn.execute(
            """
            INSERT INTO payment_idempotency_keys
                (user_id, scope, idempotency_key, request_hash, payment_id, response_status, response_body)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (1, "charge", "key-1", "hash-a", 10, 201, json.dumps({"payment_id": "pay_10"})),
        )
        assert payments_logic.check_idempotency(conn, 1, "charge", "key-1", "hash-b") == ("conflict", None)
        assert payments_logic.check_idempotency(conn, 1, "charge", "key-1", "hash-a") == (
            "replay",
            (201, {"payment_id": "pay_10"}),
        )

        # Corpo JSON corrompido cai em fallback {"status": "ok"}
        conn.execute(
            """
            INSERT INTO payment_idempotency_keys
                (user_id, scope, idempotency_key, request_hash, payment_id, response_status, response_body)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (1, "charge", "key-bad-json", "hash-c", 11, 200, "{broken"),
        )
        assert payments_logic.check_idempotency(conn, 1, "charge", "key-bad-json", "hash-c") == (
            "replay",
            (200, {"status": "ok"}),
        )

        # Registro pendente sem response_status/body gera conflict
        conn.execute(
            """
            INSERT INTO payment_idempotency_keys
                (user_id, scope, idempotency_key, request_hash, payment_id, response_status, response_body)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (1, "charge", "key-pending", "hash-p", 12, None, None),
        )
        assert payments_logic.check_idempotency(conn, 1, "charge", "key-pending", "hash-p") == ("conflict", None)
    finally:
        conn.close()


def test_save_idempotency_handles_insert_and_integrity_race_replay_or_conflict():
    conn = _make_idempotency_conn()
    try:
        assert payments_logic.save_idempotency(conn, 1, "pay", None, "h1", 5, 201, {"ok": True}) is None
        assert payments_logic.save_idempotency(conn, 1, "pay", "k1", "h1", 5, 201, {"id": 5}) is None
        conn.commit()

        # Simula corrida quando o driver levanta DBIntegrityError (ex.: PostgreSQL/psycopg2)
        class RaceConn:
            def __init__(self, inner):
                self._inner = inner
                self.rolled_back = False

            def execute(self, sql, params=()):
                if sql.lstrip().upper().startswith("INSERT"):
                    raise sqlite3.IntegrityError("duplicate key")
                return self._inner.execute(sql, params)

            def rollback(self):
                self.rolled_back = True

        race_conn = RaceConn(conn)
        replay = payments_logic.save_idempotency(race_conn, 1, "pay", "k1", "h1", 5, 201, {"id": 5})
        assert race_conn.rolled_back is True
        assert replay == ("replay", (201, {"id": 5}))

        conflict = payments_logic.save_idempotency(race_conn, 1, "pay", "k1", "hash-diff", 5, 201, {"id": 5})
        assert conflict == ("conflict", None)
    finally:
        conn.close()


def test_lookup_payment_tx_and_serialize_masks_provider_secrets():
    conn = _make_idempotency_conn()
    try:
        conn.execute(
            """
            INSERT INTO payment_transactions
                (public_id, order_id, user_id, gateway, method, status, amount_cents,
                 checkout_url, pix_qr_code, pix_qr_base64, boleto_url, payment_method_id, escrow_synced)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pay_abc123",
                99,
                7,
                "sandbox",
                "pix",
                "pending",
                15000,
                "https://checkout.example/1",
                "000201...",
                "base64qr",
                "https://boleto.example/1",
                "pm_secret",
                1,
            ),
        )
        assert payments_logic.lookup_payment_tx(conn, "") is None
        by_pub = payments_logic.lookup_payment_tx(conn, "pay_abc123")
        by_id = payments_logic.lookup_payment_tx(conn, str(by_pub["id"]))
        assert by_pub["public_id"] == by_id["public_id"]

        client_view = payments_logic.serialize_payment_tx(by_pub, is_provider=False)
        provider_view = payments_logic.serialize_payment_tx(by_pub, is_provider=True)
        assert client_view["checkout_url"] == "https://checkout.example/1"
        assert client_view["pix_qr_code"] == "000201..."
        assert client_view["escrow_synced"] is True
        assert provider_view["checkout_url"] is None
        assert provider_view["pix_qr_code"] is None
        assert provider_view["pix_qr_base64"] is None
        assert provider_view["boleto_url"] is None
        assert provider_view["payment_method_id"] is None
    finally:
        conn.close()
