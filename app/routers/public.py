from fastapi import APIRouter, Depends, HTTPException, Request
from ..web import optional_user, render

router = APIRouter()


@router.get("/")
def home(request: Request, user=Depends(optional_user)):
    return render(request, "landing.html", user)


@router.get("/legal/{page}")
def legal(page: str, request: Request, user=Depends(optional_user)):
    if page not in ("privacy", "terms", "refunds"):
        raise HTTPException(404, "Not found")
    return render(request, "legal.html", user, page=page)
