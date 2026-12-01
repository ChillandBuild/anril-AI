"""What the AI can do mid-call. Each method calls Anril (or the phone line) and returns a small dict that is
handed straight back to the model. No Pipecat in here: tests use a fake Anril client and a fake call control.

Example: Ravi says "I want to talk to someone" -> the model calls hand_to_person() -> Anril claims Lakshmi ->
we ring Lakshmi (warm: Ravi stays on with the AI while it rings) -> when she picks up, Anril is told "completed"."""
from __future__ import annotations

import asyncio
import logging

from anril import AnrilError, CallOver

logger = logging.getLogger("voice-agent.tools")
OVER = {"ok": False, "error": "The call is over. Say nothing more."}


class CallTools:
    def __init__(self, anril, control, session: dict, meter, sleep=asyncio.sleep, on_over=None):
        self.anril, self.control, self.session, self.meter = anril, control, session, meter
        self._sleep, self._on_over = sleep, on_over
        self.row = session["row"]
        self.over = False                 # Anril said 404: stop everything
        self.transfer_id: str | None = None   # a transfer we started and have not told Anril the result of
        self.transfer_reported = False

    async def _post(self, path: str, body: dict | None = None):
        """(data, "ok") | (None, "over") | (None, "error"). A 404 marks the whole call over."""
        try:
            return await self.anril.post(path, self.row, body), "ok"
        except CallOver:
            self.over = True
            if self._on_over:
                await self._on_over()
            return None, "over"
        except AnrilError as exc:
            logger.warning("anril %s failed: %s", path, exc)
            return None, "error"

    async def ask_business(self, question: str = "") -> dict:
        """Example: "is the report in Tamil?" -> {"facts": "Reports come in Tamil and English ..."}."""
        data, st = await self._post("ask", {"question": str(question)[:1000]})
        if st == "over":
            return OVER
        if st == "error" or not data.get("facts"):
            return {"facts": "Could not look that up. Say someone from the team will call back, and use note_for_team."}
        return {"facts": data["facts"]}

    async def note_for_team(self, note: str = "") -> dict:
        data, st = await self._post("note", {"text": str(note)[:2000]})
        if st == "over":
            return OVER
        if st == "ok" and data.get("ok"):
            return {"ok": True}
        return {"ok": False, "instruction": "The note was not saved. Do not promise anything; say the team will call back."}

    async def stop_calling(self) -> dict:
        """Do-not-call. If Anril says ok:false (a database blip) we try once more after 1 second."""
        for attempt in (1, 2):
            data, st = await self._post("stop")
            if st == "over":
                return OVER
            if st == "ok" and data.get("ok"):
                return {"ok": True}
            if attempt == 1:
                await self._sleep(1)
        return {"ok": False, "instruction": "Apologise and say the team will make sure they are not called again."}

    async def set_result(self, interested: bool = False, reason: str = "") -> dict:
        """Example: (True, "wants it for his son") -> meter keeps "Interested: wants it for his son"."""
        reason = " ".join(str(reason or "").split())[:300]
        data, st = await self._post("result", {"interested": bool(interested), "reason": reason})
        if st == "over":
            return OVER
        self.meter.verdict = ("Interested" if interested else "Not interested") + (f": {reason}" if reason else "")
        return {"ok": st == "ok"}

    async def end_call(self) -> dict:
        """Hang up, after the goodbye has finished playing (waits up to ~9 s for the AI's voice to stop)."""
        await self._sleep(1)
        for _ in range(40):
            if not self.meter.ai_speaking:
                break
            await self._sleep(0.2)
        try:
            await self.control.hangup(reason="agent_ended")
        except Exception as exc:  # the line may already be gone
            logger.info("hangup: %s", type(exc).__name__)
        return {"ok": True}

    async def hand_to_person(self) -> dict:
        data, st = await self._post("handover")
        if st == "over":
            return OVER
        if st == "error" or not data.get("ok"):
            return {"ok": False, "instruction": "Nobody is free to talk right now. Tell the person politely that "
                    "the team will call back, and use note_for_team to write what they want."}
        mode = data.get("handover") or self.session.get("handover") or "warm"
        number = data["to_number"]
        caller_id = data.get("caller_id") or self.session.get("transfer_caller_id")
        who = self.session.get("person_name") or "a customer"
        summary = f"AI call with {who}. {self.meter.summary()} Wants to talk to a person."[:300]
        try:
            if mode == "blind":
                res = await self.control.blind_transfer(to_number=number, caller_id=caller_id)
            else:
                res = await self.control.warm_transfer(to_number=number, caller_id=caller_id, transfer_summary=summary)
        except Exception as exc:
            logger.warning("transfer refused: %s", type(exc).__name__)
            await self.report_handover(False)
            return {"ok": False, "instruction": "The transfer did not go through. Apologise, stay on the call, "
                    "and use note_for_team so the team calls back."}
        self.transfer_id = getattr(res, "request_id", None)
        if mode == "blind":
            return {"ok": True, "instruction": "The person is being handed over now. Say nothing more."}
        return {"ok": True, "instruction": "The telecaller's phone is ringing. Keep the person company with one "
                "short line; do not start a new topic. You will be told if nobody answers."}

    async def report_handover(self, completed: bool) -> None:
        """Tell Anril how the transfer ended. Only the first answer is sent (the room message and the
        end-of-call check can both arrive)."""
        if self.transfer_reported:
            return
        self.transfer_reported = True
        await self._post("handover-done", {"completed": completed})

    async def on_transfer_status(self, status: str) -> None:
        """Room message from Piopiy: "completed" or "failed" (a failed warm transfer leaves the AI on the line)."""
        if status in ("completed", "failed"):
            await self.report_handover(status == "completed")

    async def settle_transfer(self) -> None:
        """Call when the conversation ends: a transfer still unreported gets one last status check (up to 3 s).
        Still unsettled -> we say NOTHING: the AI has left the line (a blind transfer always, a warm one once
        joined), so "not completed" would be a guess. Anril's call report then settles it from Piopiy's own
        "bridged" flag (voice_campaign_results), so Ravi who did talk to Lakshmi gets no needless call-back."""
        if not self.transfer_id or self.transfer_reported:
            return
        try:
            res = await self.control.wait_for_transfer(self.transfer_id, poll_sec=1.0, timeout_sec=3.0)
            status = getattr(res, "status", "")
        except Exception:
            status = ""
        if status in ("completed", "failed"):
            await self.report_handover(status == "completed")
        else:
            logger.info("row %s: transfer outcome unknown at the end; the call report decides", self.row)
