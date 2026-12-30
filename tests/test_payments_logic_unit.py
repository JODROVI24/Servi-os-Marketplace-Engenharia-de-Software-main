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


def _make_escrow_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            status TEXT NOT NULL,
            pago INTEGER DEFAULT 0,
            escrow_status TEXT,
            confirmado_cliente INTEGER DEFAULT 0,
            metodo_pagamento TEXT,
            preco_total REAL DEFAULT 0,
            released_at TEXT,
            atualizado_em TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE payment_transactions (
            id INTEGER PRIMARY KEY,
            status TEXT NOT NULL,
            escrow_synced INTEGER DEFAULT 0,
            paid_at TEXT,
            atualizado_em TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE escrow_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            tipo_evento TEXT NOT NULL,
            valor REAL NOT NULL,
            status_escrow TEXT,
            observacao TEXT
        )
        """
    )
    return conn


def test_settle_payment_rejects_cancelled_and_disputed_orders():
    conn = _make_escrow_conn()
    try:
        for bad_status in ("cancelado", "em_disputa"):
            ok, msg = payments_logic.settle_payment_and_sync_escrow(
                conn,
                {"id": 1, "method": "pix"},
                {"id": 1, "status": bad_status, "preco_total": 100.0},
            )
            assert ok is False
            assert bad_status in msg
    finally:
        conn.close()


def test_settle_payment_finalized_order_releases_escrow_and_rolls_back_double_sync():
    conn = _make_escrow_conn()
    try:
        conn.execute("INSERT INTO orders (id, status, pago, preco_total) VALUES (1, 'finalizado', 0, 120.5)")
        conn.execute("INSERT INTO payment_transactions (id, status, escrow_synced) VALUES (10, 'pending', 0)")
        conn.commit()

        ok, res = payments_logic.settle_payment_and_sync_escrow(
            conn,
            {"id": 10, "method": "pix"},
            {"id": 1, "status": "finalizado", "preco_total": 120.5},
        )
        conn.commit()
        assert ok is True
        assert res == {"status": "released", "escrow_status": "liberado"}

        order_row = conn.execute(
            "SELECT pago, escrow_status, confirmado_cliente, metodo_pagamento FROM orders WHERE id = 1"
        ).fetchone()
        assert dict(order_row) == {
            "pago": 1,
            "escrow_status": "liberado",
            "confirmado_cliente": 1,
            "metodo_pagamento": "pix",
        }
        tx_row = conn.execute("SELECT status, escrow_synced FROM payment_transactions WHERE id = 10").fetchone()
        assert dict(tx_row) == {"status": "released", "escrow_synced": 1}
        ledger_row = conn.execute(
            "SELECT tipo_evento, valor, status_escrow FROM escrow_ledger WHERE order_id = 1"
        ).fetchone()
        assert dict(ledger_row) == {"tipo_evento": "escrow_release", "valor": 120.5, "status_escrow": "liberado"}

        # Double-sync on a fresh unpaid order with an already-synced payment rolls back the order update
        conn.execute("INSERT INTO orders (id, status, pago, preco_total) VALUES (2, 'finalizado', 0, 50.0)")
        conn.commit()
        ok_dup, msg_dup = payments_logic.settle_payment_and_sync_escrow(
            conn,
            {"id": 10, "method": "pix"},
            {"id": 2, "status": "finalizado", "preco_total": 50.0},
        )
        assert ok_dup is False
        assert "sincronizado" in msg_dup
        assert conn.execute("SELECT pago FROM orders WHERE id = 2").fetchone()["pago"] == 0

        # Already-paid order fails cleanly
        ok_paid, msg_paid = payments_logic.settle_payment_and_sync_escrow(
            conn,
            {"id": 10, "method": "pix"},
            {"id": 1, "status": "finalizado", "preco_total": 120.5},
        )
        assert ok_paid is False
        assert "pago" in msg_paid
    finally:
        conn.close()


def test_settle_payment_in_progress_holds_escrow_and_rolls_back_conflicts():
    conn = _make_escrow_conn()
    try:
        conn.execute("INSERT INTO orders (id, status, pago, preco_total) VALUES (3, 'aceito', 0, 80.0)")
        conn.execute("INSERT INTO payment_transactions (id, status, escrow_synced) VALUES (20, 'pending', 0)")
        conn.commit()

        ok, res = payments_logic.settle_payment_and_sync_escrow(
            conn,
            {"id": 20, "method": "cartao"},
            {"id": 3, "status": "aceito", "preco_total": 80.0},
        )
        conn.commit()
        assert ok is True
        assert res == {"status": "escrow_held", "escrow_status": "retido"}

        order_row = conn.execute("SELECT pago, escrow_status, metodo_pagamento FROM orders WHERE id = 3").fetchone()
        assert dict(order_row) == {"pago": 1, "escrow_status": "retido", "metodo_pagamento": "cartao"}
        tx_row = conn.execute("SELECT status, escrow_synced FROM payment_transactions WHERE id = 20").fetchone()
        assert dict(tx_row) == {"status": "escrow_held", "escrow_synced": 1}
        ledger_row = conn.execute(
            "SELECT tipo_evento, valor, status_escrow FROM escrow_ledger WHERE order_id = 3"
        ).fetchone()
        assert dict(ledger_row) == {"tipo_evento": "escrow_hold", "valor": 80.0, "status_escrow": "retido"}

        # Already-paid order fails
        ok_paid, _ = payments_logic.settle_payment_and_sync_escrow(
            conn,
            {"id": 20, "method": "cartao"},
            {"id": 3, "status": "aceito", "preco_total": 80.0},
        )
        assert ok_paid is False

        # Double-sync rolls back unpaid order
        conn.execute("INSERT INTO orders (id, status, pago, preco_total) VALUES (4, 'aceito', 0, 60.0)")
        conn.commit()
        ok_dup, msg_dup = payments_logic.settle_payment_and_sync_escrow(
            conn,
            {"id": 20, "method": "cartao"},
            {"id": 4, "status": "aceito", "preco_total": 60.0},
        )
        assert ok_dup is False
        assert "sincronizado" in msg_dup
        assert conn.execute("SELECT pago FROM orders WHERE id = 4").fetchone()["pago"] == 0
    finally:
        conn.close()
