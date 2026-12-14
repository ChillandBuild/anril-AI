"""The Developer console (/developer). The check sits on the router, so a route added here later
cannot be left open. Who is a developer: dependencies/developer.py."""
from fastapi import APIRouter, Depends

from app.dependencies.developer import get_developer

router = APIRouter(dependencies=[Depends(get_developer)])


@router.get("/me")
def developer_me(user: dict = Depends(get_developer)):
    """Who is signed in. The console asks this before it shows anything."""
    return {"is_developer": True, "user_id": user["user_id"]}
