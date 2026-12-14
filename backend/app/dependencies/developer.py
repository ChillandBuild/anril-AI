from fastapi import Depends, HTTPException, status

from app.db.supabase import get_supabase
from app.dependencies.auth import get_current_user


def get_developer(user: dict = Depends(get_current_user)) -> dict:
    """Developer console only. Separate from system admins: neither opens the other's console."""
    db = get_supabase()
    result = (
        db.table("developers")
        .select("user_id")
        .eq("user_id", user["user_id"])
        .maybe_single()
        .execute()
    )
    if not result or not result.data:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Developer access required.",
        )
    return user
