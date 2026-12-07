"""One definition of "needs you": the pending handovers of a client.

The Chats badge/tab and Home's waiting total both use this, so the two numbers
can't drift. Shared pool: every user of the client sees every pending handover
(one pending row per lead is guaranteed by the single insert path in ai_reply.py)."""


def pending_handover_count(db, tenant_id: str) -> int:
    result = (
        db.table("chat_handovers")
        .select("id", count="exact")
        .eq("tenant_id", tenant_id)
        .eq("status", "pending")
        .execute()
    )
    return result.count or 0
