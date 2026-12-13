from abc import ABC, abstractmethod
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from models import Invoice, Order

router = APIRouter(prefix="/invoices", tags=["Invoices"])
Amount = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=2)]


class InvoiceStrategy(BaseModel, ABC):
    model_config = ConfigDict(extra="forbid")
    order_id: int = Field(gt=0, le=2**63 - 1)

    @abstractmethod
    def calculate(self, order: Order) -> Decimal:
        """Return the signed amount for this invoice."""


class RentalStrategy(InvoiceStrategy):
    invoice_type: Literal["rental"]
    days: int = Field(gt=0, le=2**63 - 1)

    def calculate(self, order: Order) -> Decimal:
        return Decimal(str(order.unit_price)) * order.quantity * self.days


class ReserveStrategy(InvoiceStrategy):
    invoice_type: Literal["reserve"]
    amount: Amount = Field(description="Fixed reservation deposit")

    def calculate(self, order: Order) -> Decimal:
        return self.amount


class CreditStrategy(InvoiceStrategy):
    invoice_type: Literal["credit"]
    amount: Amount

    def calculate(self, order: Order) -> Decimal:
        return -self.amount


class DebitStrategy(InvoiceStrategy):
    invoice_type: Literal["debit"]
    amount: Amount

    def calculate(self, order: Order) -> Decimal:
        return self.amount


InvoiceCreate = Annotated[
    RentalStrategy | ReserveStrategy | CreditStrategy | DebitStrategy,
    Body(discriminator="invoice_type"),
]


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    invoice_type: str
    product_id: int
    quantity: int
    unit_price: float
    days: int | None
    total: Decimal
    created_at: datetime


@router.post("", response_model=InvoiceResponse, status_code=201)
def create_invoice(strategy: InvoiceCreate, db: Session = Depends(get_db)):
    order = db.get(Order, strategy.order_id)
    if order is None:
        raise HTTPException(404, "Order not found")

    cents = (strategy.calculate(order) * 100).to_integral_value(rounding=ROUND_HALF_UP)
    if not cents.is_finite() or not 0 < abs(cents) < 2**63:
        raise HTTPException(422, "Invoice total must fit in cents and be nonzero")

    invoice = Invoice(
        order_id=order.id,
        invoice_type=strategy.invoice_type,
        product_id=order.product_id,
        quantity=order.quantity,
        unit_price=order.unit_price,
        days=getattr(strategy, "days", None),
        total_cents=int(cents),
    )
    db.add(invoice)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Invoice conflicts with existing data") from exc
    db.refresh(invoice)
    return invoice


@router.get("", response_model=list[InvoiceResponse])
def list_invoices(
    order_id: int | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, gt=0),
    db: Session = Depends(get_db),
):
    query = db.query(Invoice)
    if order_id is not None:
        query = query.filter(Invoice.order_id == order_id)
    return query.order_by(Invoice.id).offset(skip).limit(limit).all()


@router.get("/{invoice_id}", response_model=InvoiceResponse)
def get_invoice(invoice_id: int, db: Session = Depends(get_db)):
    invoice = db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(404, "Invoice not found")
    return invoice
