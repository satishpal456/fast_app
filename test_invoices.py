import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from database import Base, enable_foreign_keys, get_db

with patch.object(Base.metadata, "create_all"):
    from main import app


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        event.listen(engine, "connect", enable_foreign_keys)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)

        def test_db():
            with Session(engine) as db:
                yield db

        app.dependency_overrides[get_db] = test_db
        self.addCleanup(app.dependency_overrides.pop, get_db)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.client.post("/products", json={"name": "Bike", "price": 10.25}).raise_for_status()
        self.client.post("/orders", json={"product_id": 1, "quantity": 2}).raise_for_status()

    def test_strategies(self):
        cases: list[tuple[str, dict[str, object], str]] = [
            ("rental", {"days": 3}, "61.50"),
            ("reserve", {"amount": "5.50"}, "5.50"),
            ("credit", {"amount": 2}, "-2.00"),
            ("debit", {"amount": 2}, "2.00"),
        ]
        for kind, fields, expected in cases:
            response = self.client.post("/invoices", json={
                "order_id": 1, "invoice_type": kind, **fields
            })
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()["total"], expected)
        self.assertEqual(len(self.client.get("/invoices?order_id=1").json()), 4)
        self.assertEqual(self.client.get("/invoices?order_id=2").json(), [])
        self.client.put("/orders/1", json={"quantity": 5}).raise_for_status()
        invoice = self.client.get("/invoices/1").json()
        self.assertEqual(invoice["quantity"], 2)
        self.assertEqual(invoice["total"], "61.50")
        self.assertEqual(self.client.delete("/orders/1").status_code, 409)

    def test_invalid_requests(self):
        cases: list[tuple[str, dict[str, object]]] = [
            ("rental", {"days": 0}), ("reserve", {"amount": -1}),
            ("credit", {"amount": "1.001"}), ("debit", {"amount": 2, "days": 1}),
            ("unknown", {}), ("rental", {}),
        ]
        for kind, fields in cases:
            response = self.client.post("/invoices", json={
                "order_id": 1, "invoice_type": kind, **fields
            })
            self.assertEqual(response.status_code, 422, response.text)
        response = self.client.post("/invoices", json={
            "order_id": 9, "invoice_type": "rental", "days": 1
        })
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get("/invoices/9").status_code, 404)
        self.assertEqual(self.client.get("/invoices").json(), [])
        self.assertEqual(self.client.get("/openapi.json").status_code, 200)
