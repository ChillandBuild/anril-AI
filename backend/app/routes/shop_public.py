"""The customer's personal shop (no sign-in). The token is the only credential: tenant and
customer come from it, never from the request body or query."""
from fastapi import APIRouter, HTTPException
from typing import Literal

from pydantic import BaseModel, Field

from app.db.supabase import get_supabase
from app.services import orders, shop_cart, shop_catalog, shop_links, shop_orders, shop_pincode
from app.services.business_details import get_business_details
from app.services.shop_pricing import delivery_line
from app.services.shop_settings import ShopError, get_shop_settings

public_router = APIRouter()


def _open(token: str) -> tuple:
    db = get_supabase()
    ctx = shop_links.resolve(db, token)
    if not ctx:
        raise HTTPException(status_code=404, detail="This link has expired")
    settings = get_shop_settings(ctx["tenant_id"])
    if not settings.get("enabled"):
        raise HTTPException(status_code=410, detail="The shop is closed right now")
    return db, ctx, settings


def _conflict(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=409, detail=str(exc))


class WaitlistBody(BaseModel):
    item_id: str
    variant_id: str | None = None


class LineBody(BaseModel):
    item_id: str
    variant_id: str | None = None
    qty: int


class QuoteBody(BaseModel):
    payment: str = "online"
    code: str | None = Field(None, max_length=30)   # a coupon code (Offers)


class OrderBody(BaseModel):
    client_ref: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    payment: Literal["online", "cod"]
    address: dict
    code: str | None = Field(None, max_length=30)


@public_router.get("/{token}")
def shop_header(token: str):
    from app.routes.inbound_leads import _primary_whatsapp_number
    db, ctx, settings = _open(token)
    tenant_id = ctx["tenant_id"]
    business = get_business_details(tenant_id, db)
    number = "".join(ch for ch in str(_primary_whatsapp_number(db, tenant_id) or "") if ch.isdigit())
    return {
        "shop_name": business.get("legal_name") or "", "banner_url": settings.get("banner_url") or None,
        "categories": settings.get("categories") or [], "return_policy": settings.get("return_policy"),
        "delivery_line": delivery_line(settings),
        "trust": {"city": business.get("city") or "",
                  "customer_first_name": (str(ctx.get("name") or "").split() or [""])[0]},
        "whatsapp": number or None,
    }


@public_router.get("/{token}/products")
def products(token: str, q: str = "", category: str | None = None, offset: int = 0):
    db, ctx, _ = _open(token)
    return shop_catalog.list_products(db, ctx["tenant_id"], q=q, category=category, offset=offset)


@public_router.get("/{token}/products/{item_id}")
def product(token: str, item_id: str):
    db, ctx, _ = _open(token)
    detail = shop_catalog.product_detail(db, ctx["tenant_id"], item_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Not found")
    return detail


@public_router.post("/{token}/waitlist")
def waitlist(token: str, body: WaitlistBody):
    db, ctx, _ = _open(token)
    if not shop_catalog.ready_item(db, ctx["tenant_id"], body.item_id):
        raise HTTPException(status_code=404, detail="Not found")
    try:
        orders.add_waitlist(db, ctx["tenant_id"], item_id=body.item_id, variant_id=body.variant_id,
                            phone=ctx.get("phone"), name=ctx.get("name"), user_id=None)
    except ValueError as exc:  # OrderError
        raise _conflict(exc)
    return {"ok": True}


@public_router.get("/{token}/cart")
def cart(token: str):
    db, ctx, settings = _open(token)
    try:
        return shop_cart.view(db, ctx["tenant_id"], ctx["lead_id"], settings)
    except ShopError as exc:
        raise _conflict(exc)


@public_router.put("/{token}/cart/lines")
def cart_line(token: str, body: LineBody):
    db, ctx, settings = _open(token)
    try:
        shop_cart.set_line(db, ctx["tenant_id"], ctx["lead_id"], body.item_id, body.variant_id, body.qty)
        return shop_cart.view(db, ctx["tenant_id"], ctx["lead_id"], settings)
    except ShopError as exc:
        raise _conflict(exc)


@public_router.get("/{token}/addresses")
def addresses(token: str):
    db, ctx, _ = _open(token)
    return {"addresses": shop_cart.saved_addresses(db, ctx["tenant_id"], ctx["lead_id"])}


@public_router.get("/{token}/pincode/{pin}")
def pincode(token: str, pin: str):
    _open(token)
    return shop_pincode.lookup(pin) or {"city": None, "state": None}


@public_router.post("/{token}/quote")
def quote_cart(token: str, body: QuoteBody):
    db, ctx, settings = _open(token)
    try:
        out = shop_cart.view(db, ctx["tenant_id"], ctx["lead_id"], settings, body.payment)
        # The total exactly as the bill will charge it (GST added on top when prices exclude it).
        out.update(shop_orders.payable(db, ctx["tenant_id"], ctx["lead_id"], settings, body.payment, body.code))
        return out
    except ShopError as exc:
        raise _conflict(exc)


@public_router.post("/{token}/orders")
async def place_order(token: str, body: OrderBody):
    db, ctx, _settings = _open(token)
    try:
        return await shop_orders.place(db, ctx["tenant_id"], ctx, token, body.model_dump())
    except ShopError as exc:
        raise _conflict(exc)


@public_router.post("/{token}/orders/{bill_token}/pay-online")
async def pay_online(token: str, bill_token: str):
    """A cash on delivery customer chooses to pay online before it ships (the COD charge comes off)."""
    db, ctx, _settings = _open(token)
    try:
        return await shop_orders.pay_online(db, ctx["tenant_id"], ctx, token, bill_token)
    except ShopError as exc:
        raise _conflict(exc)


@public_router.get("/{token}/orders/{bill_token}")
def order_status(token: str, bill_token: str):
    db, ctx, _settings = _open(token)
    out = shop_orders.status(db, ctx["tenant_id"], ctx["lead_id"], bill_token)
    if not out:
        raise HTTPException(status_code=404, detail="Order not found")
    return out
