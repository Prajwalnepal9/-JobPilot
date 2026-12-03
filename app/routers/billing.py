import json
from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from ..config import settings
from ..db import SessionLocal
from ..models import User
from ..services import billing
from ..web import csrf, current_user, flash, redirect, render

router = APIRouter()


@router.get("/billing")
def page(request: Request, user: User = Depends(current_user)):
    prices = {"pro": settings.PADDLE_PRICE_PRO, "premium": settings.PADDLE_PRICE_PREMIUM}
    ready = bool(settings.PADDLE_CLIENT_TOKEN and all(prices.values()))
    return render(request, "billing.html", user, prices=prices, ready=ready, ref=billing.checkout_ref(user))


@router.post("/billing/portal", dependencies=[Depends(csrf)])
def portal(request: Request, user: User = Depends(current_user)):
    url = billing.portal_url(user)
    if url:
        return redirect(url)
    flash(request, f"To change or cancel your plan, contact {settings.SUPPORT_EMAIL}.", "error")
    return redirect("/billing")


@router.post("/webhooks/paddle")
async def webhook(request: Request):
    body = await request.body()
    if not billing.verify_signature(body, request.headers.get("paddle-signature", ""),
                                    settings.PADDLE_WEBHOOK_SECRET):
        raise HTTPException(401, "Invalid signature")
    try:
        event = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Invalid body")

    def process():
        with SessionLocal() as db:
            return billing.handle_event(db, event)

    return {"result": await run_in_threadpool(process)}
