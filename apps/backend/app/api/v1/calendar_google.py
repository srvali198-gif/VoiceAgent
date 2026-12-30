"""Google Calendar for workspace administrators. Persist only encrypted refresh tokens."""
import os, json, hashlib, base64, secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID
import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from app.dependencies.rbac import require_org_admin

router = APIRouter(prefix="/organizations/{organization_id}/calendar")
ROOT = Path("/var/lib/callwise-calendar")
REDIRECT = "https://callwise.in/dashboard/calendar"
IST = timezone(timedelta(hours=5, minutes=30))
SCOPES = "https://www.googleapis.com/auth/calendar.freebusy https://www.googleapis.com/auth/calendar.events.owned"
BASE = "https://www.googleapis.com/calendar/v3"
ADMIN = Depends(require_org_admin)


def credentials():
    return json.loads((ROOT / "client.json").read_text())


def cipher():
    return Fernet((ROOT / "fernet.key").read_bytes())


def store(org):
    return ROOT / (str(UUID(str(org))) + ".enc")


def save(org, refresh):
    path = store(org)
    tmp = path.with_suffix("." + secrets.token_hex(8))
    with tmp.open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(cipher().encrypt(json.dumps([str(org), refresh]).encode()))
    tmp.replace(path)


async def google(url, **kwargs):
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.post(url, **kwargs)
            if r.status_code in (400,401,403):
                raise HTTPException(409, "Google rejected the request. Check Calendar permissions and reconnect.")
            return r.raise_for_status().json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Google Calendar unavailable. Check your calendar before retrying.") from None


@router.get("")
async def status(organization_id: UUID, member=ADMIN):
    return {"connected":store(organization_id).exists(), "configured":(ROOT/"client.json").exists()}


@router.post("/connect")
async def connect(organization_id: UUID, member=ADMIN):
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(32)
    payload = [str(organization_id), str(member.user_id), state]
    (ROOT / (state+".pending")).write_bytes(cipher().encrypt(json.dumps(payload+[verifier]).encode()))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = urlencode(dict(client_id=credentials()["client_id"], redirect_uri=REDIRECT, state=state,
        code_challenge=challenge, code_challenge_method="S256", access_type="offline",
        prompt="select_account consent", response_type="code", scope=SCOPES))
    return {"url":"https://accounts.google.com/o/oauth2/v2/auth?"+query, "state":state}


class Callback(BaseModel):
    code: str = Field(min_length=1,max_length=4096)
    state: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


@router.post("/callback")
async def callback(organization_id: UUID, body: Callback, member=ADMIN):
    path = ROOT / (body.state+".pending")
    try:
        data = json.loads(cipher().decrypt(path.read_bytes(),ttl=600))
        if data[:3]!=[str(organization_id),str(member.user_id),body.state]:
            raise InvalidToken()
        path.unlink()
    except (FileNotFoundError,InvalidToken):
        raise HTTPException(409, "Connection expired or belongs to another workspace. Reconnect.") from None
    result = await google("https://oauth2.googleapis.com/token", data=dict(**credentials(),
        code=body.code, code_verifier=data[3], grant_type="authorization_code",redirect_uri=REDIRECT))
    if not result.get("refresh_token") or not set(SCOPES.split()) <= set(result.get("scope","").split()):
        raise HTTPException(409, "Approve both requested Calendar permissions and reconnect.")
    save(organization_id,result["refresh_token"])
    return {"connected":True}


@router.post("/disconnect")
async def disconnect(organization_id: UUID, member=ADMIN):
    store(organization_id).unlink(missing_ok=True)
    return {"connected":False}


class Slot(BaseModel):
    start: datetime
    minutes: int = Field(default=30,ge=5,le=240)


class Booking(Slot):
    title: str = Field(min_length=1,max_length=120)
    request_id: UUID


async def check(org, slot):
    if slot.start.tzinfo is None or slot.start <= datetime.now(IST):
        raise HTTPException(400,"Choose a future date and time.")
    try:
        saved_org,refresh=json.loads(cipher().decrypt(store(org).read_bytes()))
        if saved_org!=str(org):
            raise InvalidToken()
    except (FileNotFoundError,InvalidToken):
        raise HTTPException(409,"Reconnect this workspace's calendar.") from None
    access=await google("https://oauth2.googleapis.com/token",data=dict(**credentials(),
        grant_type="refresh_token",refresh_token=refresh))
    headers={"Authorization":"Bearer "+access["access_token"]}
    start=slot.start.astimezone(IST)
    end=start+timedelta(minutes=slot.minutes)
    result=await google(BASE+"/freeBusy",headers=headers,json={"timeMin":start.isoformat(),
        "timeMax":end.isoformat(),"items":[{"id":"primary"}]})
    cal=result.get("calendars",{}).get("primary",{})
    if cal.get("errors") or not isinstance(cal.get("busy"),list):
        raise HTTPException(502,"Google could not verify availability.")
    return not cal["busy"],headers,start,end


@router.post("/availability")
async def availability(organization_id: UUID, body: Slot, member=ADMIN):
    return {"available":(await check(organization_id,body))[0]}


@router.post("/book")
async def book(organization_id: UUID, body: Booking, member=ADMIN):
    if not body.title.strip():
        raise HTTPException(400,"Enter an appointment title.")
    free,headers,start,end=await check(organization_id,body)
    if not free:
        raise HTTPException(409,"That time is occupied. Choose another time.")
    event=await google(BASE+"/calendars/primary/events",headers=headers,json={
        "id":hashlib.sha256((str(organization_id)+body.request_id.hex).encode()).hexdigest(),
        "summary":body.title.strip(),"start":{"dateTime":start.isoformat()},"end":{"dateTime":end.isoformat()}})
    if not event.get("id") or event.get("status")!="confirmed":
        raise HTTPException(502,"No confirmation received. Check Google Calendar.")
    return {"booked": True}
