"""Async client for the VRN Open Service (EFA rapidJSON, no auth)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import aiohttp

from .vrn import TZ

BASE_URL = "https://trias.vrn.de/vrn"
TIMEOUT_S = 15


class VrnApiError(Exception):
    """VRN API unreachable or response unusable."""


class VrnClient:
    def __init__(self, session: aiohttp.ClientSession, base_url: str = BASE_URL) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")

    async def _get(self, endpoint: str, params: dict) -> dict:
        url = f"{self._base_url}/{endpoint}"
        try:
            async with asyncio.timeout(TIMEOUT_S):
                async with self._session.get(url, params=params) as resp:
                    if resp.status >= 400:
                        raise VrnApiError(f"HTTP {resp.status} from VRN API")
                    text = await resp.text()
        except TimeoutError as err:
            raise VrnApiError(f"Timeout after {TIMEOUT_S} s") from err
        except aiohttp.ClientError as err:
            raise VrnApiError(f"Connection error: {err}") from err
        try:
            data = json.loads(text)
        except ValueError as err:
            raise VrnApiError("Response is not JSON") from err
        if not isinstance(data, dict):
            raise VrnApiError("Response is not a JSON object")
        return data

    async def stopfinder(self, query: str) -> dict:
        return await self._get(
            "XML_STOPFINDER_REQUEST", {"outputFormat": "rapidJSON", "type_sf": "any", "name_sf": query}
        )

    async def departures(self, stop_id: str, *, at: datetime | None = None, limit: int = 40) -> dict:
        """Departure monitor from now (or from `at`) incl. realtime."""
        return await self._dm(stop_id, at=at, limit=limit)

    async def arrivals(self, stop_id: str, *, at: datetime | None = None, limit: int = 40) -> dict:
        """Arrival monitor from now (or from `at`) incl. realtime; includes runs ending here."""
        return await self._dm(stop_id, at=at, limit=limit, extra={"itdDateTimeDepArr": "arr"})

    async def trip_stop_times(self, line_id: str, code: str, stop_id: str, planned: datetime) -> dict:
        """Stop list of one run (line id + tripCode, leaving `stop_id` at `planned`) with realtime and
        WGS84 coordinates; returns the leg."""
        local = planned.astimezone(TZ)
        params = {
            "outputFormat": "rapidJSON",
            "line": line_id,
            "tripCode": code,
            "stopID": stop_id,
            "date": local.strftime("%Y%m%d"),
            "time": local.strftime("%H%M"),
            "tStOTType": "ALL",
            "useRealtime": "1",
            "coordOutputFormat": "WGS84[dd.ddddd]",
        }
        leg = (await self._get("XML_TRIPSTOPTIMES_REQUEST", params)).get("leg")
        if not isinstance(leg, dict) or not leg.get("stopSequence"):
            raise VrnApiError("Response without stop sequence (run unknown?)")
        return leg

    async def _dm(self, stop_id: str, *, at: datetime | None, limit: int, extra: dict | None = None) -> dict:
        params = {
            "outputFormat": "rapidJSON",
            "name_dm": stop_id,
            "type_dm": "stop",
            "mode": "direct",
            "useRealtime": "1",
            "limit": str(limit),
        } | (extra or {})
        if at is not None:
            local = at.astimezone(TZ)
            params |= {"itdDate": local.strftime("%Y%m%d"), "itdTime": local.strftime("%H%M")}
        data = await self._get("XML_DM_REQUEST", params)
        if "stopEvents" not in data:
            msgs = "; ".join(str(m.get("text") or m) for m in data.get("systemMessages") or [])
            raise VrnApiError(f"Response without stopEvents (unknown stop?) {msgs}".strip())
        return data
