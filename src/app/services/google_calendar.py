"""Google Calendar REST client authenticated as a service account (no OAuth consent screen needed).

Each agent shares their calendar with the service account's email ("Hacer cambios en los eventos")."""
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import httpx
import jwt

from ..core.config import settings

API = "https://www.googleapis.com/calendar/v3"
SCOPE = "https://www.googleapis.com/auth/calendar"


class CalendarError(Exception):
    pass


@dataclass(frozen=True)
class CalendarEvent:
    id: str
    link: str


class GoogleCalendarClient:
    def __init__(self, credentials: dict, http: httpx.AsyncClient | None = None):
        self.email, self.private_key = credentials["client_email"], credentials["private_key"]
        self.token_uri = credentials.get("token_uri", "https://oauth2.googleapis.com/token")
        self.http = http or httpx.AsyncClient(timeout=15)
        self._token, self._token_expires = "", 0.0

    @classmethod
    def from_settings(cls) -> "GoogleCalendarClient | None":
        path = settings.google_calendar_credentials_file
        if not path or not Path(path).is_file():
            return None
        return cls(json.loads(Path(path).read_text()))

    async def _access_token(self) -> str:
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        now = int(time.time())
        assertion = jwt.encode({"iss": self.email, "scope": SCOPE, "aud": self.token_uri, "iat": now, "exp": now + 3600},
                               self.private_key, algorithm="RS256")
        response = await self.http.post(self.token_uri, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
        if response.status_code != 200:
            raise CalendarError(f"token {response.status_code}: {response.text[:200]}")
        body = response.json()
        self._token, self._token_expires = body["access_token"], time.time() + body.get("expires_in", 3600)
        return self._token

    async def _request(self, method: str, path: str, payload: dict) -> dict:
        headers = {"Authorization": f"Bearer {await self._access_token()}"}
        response = await self.http.request(method, f"{API}{path}", json=payload, headers=headers)
        if response.status_code >= 400:
            raise CalendarError(f"{path} {response.status_code}: {response.text[:300]}")
        return response.json()

    async def busy(self, calendar_id: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        body = await self._request("POST", "/freeBusy", {
            "timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": calendar_id}]})
        calendar = body.get("calendars", {}).get(calendar_id, {})
        if calendar.get("errors"):
            # Typically {"reason": "notFound"}: the agent has not shared the calendar with the service account.
            raise CalendarError(f"calendar {calendar_id} not accessible: {calendar['errors']}")
        return [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in calendar.get("busy", [])]

    async def create_event(self, calendar_id: str, *, summary: str, description: str, start: datetime, end: datetime,
                           timezone: str) -> CalendarEvent:
        body = await self._request("POST", f"/calendars/{quote(calendar_id, safe='')}/events", {
            "summary": summary, "description": description, "status": "tentative",
            "start": {"dateTime": start.isoformat(), "timeZone": timezone},
            "end": {"dateTime": end.isoformat(), "timeZone": timezone},
        })
        return CalendarEvent(body["id"], body.get("htmlLink", ""))

    async def move_event(self, calendar_id: str, event_id: str, *, start: datetime, end: datetime, timezone: str) -> None:
        await self._request("PATCH", f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
                            {"start": {"dateTime": start.isoformat(), "timeZone": timezone},
                             "end": {"dateTime": end.isoformat(), "timeZone": timezone}})

    async def delete_event(self, calendar_id: str, event_id: str) -> bool:
        """True if deleted now, False if it was already gone (deleted by hand)."""
        response = await self.http.delete(
            f"{API}/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
            headers={"Authorization": f"Bearer {await self._access_token()}"})
        if response.status_code in (404, 410):
            return False
        if response.status_code >= 400:
            raise CalendarError(f"delete {response.status_code}: {response.text[:200]}")
        return True

    async def confirm_event(self, calendar_id: str, event_id: str, summary: str) -> None:
        await self._request("PATCH", f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
                            {"summary": summary, "status": "confirmed"})
