"""Staff Attendance pages that staff open from WhatsApp, without an Anril login: /api/v1/public/attendance/...

What lets someone in is the random token in the link (staff_attendance/links.py), good for one person, a few minutes and
one use. "My attendance" trades its token once for a session (staffview.py) that the browser sends back in X-Staff-Session.
The office screen has a long-lived link per office, replaced from the Offices page."""
import asyncio
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app.routes.auto_messages import _client_ip, _SlidingWindow
from app.staff_attendance import checkin, db, officeqr, pg, staffview

router = APIRouter()

MAX_PAGE, MAX_FORM = 2_200_000, 10_000  # a check-in carries a selfie
NO_STORE = {"Cache-Control": "no-store"}
WRONG = "Something went wrong. Send Hi on WhatsApp and try again."
# A whole office shares one internet address and arrives at the same minute, so this is roomy; it only stops a flood.
_visits = _SlidingWindow(3000, 60)


def _visit(request: Request) -> None:
    if not pg.configured():
        raise HTTPException(status_code=404, detail="Not found")
    if not _visits.allow(_client_ip(request)):
        raise HTTPException(status_code=429, detail="Too many people at once. Please try again in a minute.")


def _shown(answer) -> JSONResponse:
    return JSONResponse(answer, headers=NO_STORE)


async def _run(fn, *args) -> JSONResponse:
    def work():
        with db.scope():
            return fn(*args)
    return _shown(await asyncio.to_thread(work))


async def _body(request: Request, most: int) -> dict:
    """The JSON object sent. Read piece by piece: an endless body is cut off."""
    raw = bytearray()
    async for piece in request.stream():
        raw += piece
        if len(raw) > most:
            raise HTTPException(status_code=413, detail=WRONG)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail=WRONG)
    return body


# ---------- check-in, check-out, surprise check ----------

@router.get("/check/{token}", dependencies=[Depends(_visit)])
async def check_page(token: str, request: Request):
    return await _run(checkin.page, token, _client_ip(request))


@router.post("/check/{token}/place", dependencies=[Depends(_visit)])
async def check_place(token: str, request: Request):
    """Is this point inside the office? Nothing is saved and the link stays unused."""
    return await _run(checkin.place_check, token, await _body(request, MAX_FORM))


def _known(token: str, kinds: tuple[str, ...] | None = None) -> bool:
    with db.scope():
        return bool(checkin.valid_link(token, *([kinds] if kinds else [])))


@router.post("/check/{token}", dependencies=[Depends(_visit)])
async def check_send(token: str, request: Request):
    """A made-up or used link is answered before its body (a photo, up to 2 MB) is read."""
    if not await asyncio.to_thread(_known, token):
        return await _run(checkin.submit, token, {}, _client_ip(request))
    return await _run(checkin.submit, token, await _body(request, MAX_PAGE), _client_ip(request))


# ---------- the leave form ----------

@router.get("/leave/{token}", dependencies=[Depends(_visit)])
async def leave_page(token: str):
    return await _run(checkin.leave_page, token)


@router.post("/leave/{token}", dependencies=[Depends(_visit)])
async def leave_send(token: str, request: Request):
    if not await asyncio.to_thread(_known, token, ("leave",)):
        return await _run(checkin.leave_submit, token, {})
    return await _run(checkin.leave_submit, token, await _body(request, MAX_FORM))


# ---------- "My attendance" ----------

@router.get("/me/open/{token}", dependencies=[Depends(_visit)])
async def my_link(token: str):
    """The button's texts. The link is used up only when the button is pressed (a link preview must not do that)."""
    return await _run(staffview.link_page, token)


@router.post("/me/open/{token}", dependencies=[Depends(_visit)])
async def my_open(token: str):
    return await _run(lambda: {"session": staffview.open_session(token)})


def _mine(request: Request, x_staff_session: str | None = Header(None)) -> dict:
    _visit(request)
    with db.scope():
        me = staffview.from_session(x_staff_session)
    if me is None:
        raise HTTPException(status_code=401, detail="ended")
    return me


@router.get("/me")
def my_page(month: str = "", day: str = "", me: dict = Depends(_mine)):
    with db.scope():
        return _shown(staffview.home(me, month, day))


@router.post("/me/leave")
def my_leave_form(me: dict = Depends(_mine)):
    if me["company"]["leave_on"] == 0:
        raise HTTPException(status_code=403, detail=me["tr"]("feat.off"))
    return _shown({"url": staffview.leave_link(me)})


@router.post("/me/leave/{leave_id}/cancel")
def my_leave_cancel(leave_id: int, me: dict = Depends(_mine)):
    return _shown({"message": staffview.cancel_leave(me, leave_id)})


@router.post("/me/request/{request_id}/cancel")
def my_request_cancel(request_id: int, me: dict = Depends(_mine)):
    return _shown({"message": staffview.cancel_request(me, request_id)})


@router.get("/me/selfie/{mark_id}")
def my_selfie(mark_id: int, me: dict = Depends(_mine)):
    photo = staffview.selfie(me, mark_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Not found")
    return Response(photo, media_type="image/jpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


# ---------- the office screen ----------

@router.get("/screen/{token}", dependencies=[Depends(_visit)])
async def screen(token: str):
    """token: "<office id>-<key>". Asked again every few seconds by the screen."""
    def now():
        office_id, _, key = token.partition("-")
        found = officeqr.by_screen(office_id, key)
        if not found:
            return {"state": "old"}
        names = {"company": found["company"]["name"], "office": found["branch"]["name"]}
        return {"state": "on", **names, **officeqr.screen_now(found["company"], found["branch"])} if found["branch"]["qr_on"] else {"state": "off", **names}
    return await _run(now)
