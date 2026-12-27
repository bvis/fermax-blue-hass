"""Fermax Blue API client."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from ._compat import httpx
from .const import APP_HEADERS

_LOGGER = logging.getLogger(__name__)


API_TIMEOUT = 10.0
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 1.0
RENEWAL_PAUSE = 3600.0  # seconds without a login after a new token is refused too
AUTH_RESPONSE_LOG_BODY_LIMIT = 500


def _redact_sensitive_text(text: str, extra_values: tuple[str | None, ...] = ()) -> str:
    """Redact known credential/token patterns from diagnostic text."""
    redacted = text
    for value in extra_values:
        if value:
            redacted = redacted.replace(value, "[redacted]")

    redacted = re.sub(
        r"(?i)\b(Basic|Bearer)\s+[A-Za-z0-9._~+/=-]+",
        r"\1 [redacted]",
        redacted,
    )
    redacted = re.sub(
        r"(?i)\bAuthorization\s*[:=]\s*(?:Basic|Bearer)?\s*[A-Za-z0-9._~+/=-]+",
        "[redacted]",
        redacted,
    )
    return re.sub(
        r'(?i)"?(?:access_token|refresh_token|id_token|password|username|email)"?\s*[:=]\s*"?[^",\s&}]+',
        "[redacted]",
        redacted,
    )


def redact_email(value: str | None) -> str | None:
    """Partially redact an email for exposure in entity attributes.

    ``basilio.vera@gmail.com`` -> ``b***a@g***.com``. Local parts of one or
    two characters are fully masked; strings without ``@`` (display names)
    pass through unchanged, as do ``None`` and ``""``.
    """
    if not value or "@" not in value:
        return value
    local, domain = value.rsplit("@", 1)
    local_masked = f"{local[0]}***{local[-1]}" if len(local) > 2 else "***"
    if not domain:
        domain_masked = "***"
    elif "." in domain:
        domain_masked = f"{domain[0]}***.{domain.rsplit('.', 1)[1]}"
    else:
        domain_masked = f"{domain[0]}***"
    return f"{local_masked}@{domain_masked}"


def _truncate_for_log(text: str, limit: int = AUTH_RESPONSE_LOG_BODY_LIMIT) -> str:
    """Return a bounded string suitable for logs."""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}..."


@dataclass(frozen=True)
class AccessDoor:
    """Represents a door that can be opened."""

    name: str
    title: str
    access_id: dict[str, Any]
    visible: bool
    # Doors listed under panelAccessDoors are opened on the panel itself
    panel_id: str | None = None


@dataclass(frozen=True)
class DeviceInfo:
    """Device information from Fermax."""

    device_id: str
    connection_state: str
    status: str
    family: str
    device_type: str
    subtype: str
    unit_number: int
    photocaller: bool
    streaming_mode: str
    is_monitor: bool
    wireless_signal: int


@dataclass(frozen=True)
class Pairing:
    """Represents a paired device."""

    device_id: str
    tag: str
    installation_id: str
    access_doors: dict[str, AccessDoor] = field(default_factory=dict)
    # The owner's pairing; a guest's opening history must be filtered by its email
    master: bool = False


@dataclass(frozen=True)
class CallLogEntry:
    """A call log entry with optional photo."""

    call_id: str
    device_id: str
    call_date: datetime
    photo_id: str | None = None
    answered: bool = False


@dataclass(frozen=True)
class DivertResponse:
    """Response from autoOn/changeVideoSource calls."""

    reason: str
    divert_service: str
    code: float
    description: str
    directed_to: str
    local_address: str = ""
    remote_address: str = ""


@dataclass(frozen=True)
class OpeningRecord:
    """A door opening history entry."""

    timestamp: str
    user: str
    door: str
    guest_email: str | None = None


def _may_have_landed(exc: Exception) -> bool:
    """Return True if a timed-out request may have reached the server anyway."""
    return isinstance(exc, httpx.TimeoutException) and not isinstance(
        exc, httpx.ConnectTimeout | httpx.PoolTimeout
    )


def _is_retryable(exc: Exception, method: str) -> bool:
    """Return True if the exception is transient and worth retrying."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    # A command the server may already have run must not be repeated: a
    # retried auto-on answers 409 while the first one is waking the intercom
    return method == "get" or isinstance(
        exc, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout
    )


def describe_error(exc: BaseException) -> str:
    """Describe a failed request for the log without its URL.

    httpx puts the full URL in the message, and ours carry the push token and
    the account e-mail as query parameters.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return type(exc).__name__
    return f"{type(exc).__name__}: {exc}"


class FermaxAuthError(Exception):
    """Fermax rejected the account's credentials."""


class FermaxApiError(Exception):
    """Generic API error."""


# Everything a call to the cloud can raise
API_ERRORS = (httpx.HTTPError, FermaxApiError, FermaxAuthError)


class FermaxBlueApi:
    """Client for the Fermax Blue API."""

    def __init__(
        self,
        username: str,
        password: str,
        client: httpx.AsyncClient | None = None,
        *,
        auth_url: str,
        base_url: str,
        auth_basic: str,
        refresh_token: str | None = None,
        on_refresh_token: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._username = username
        self._password = password
        self._access_token: str | None = None
        # Renewing with it, not the password, keeps Fermax from alerting the
        # account owner of a new device login on every renewal (#207)
        self._refresh_token = refresh_token
        self._on_refresh_token = on_refresh_token
        self._token_expires_at: float = 0
        # One renewal at a time: two at once would mean two logins (two alerts)
        # and could clear the refresh token while the other still uses it
        self._auth_lock = asyncio.Lock()
        self._no_renewal_until = 0.0
        self._auth_url = auth_url
        self._base_url = base_url
        self._auth_basic = auth_basic

        self._client = client
        self._owns_client = client is None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create a persistent HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=API_TIMEOUT)
            self._owns_client = True
        return self._client

    async def close(self) -> None:
        """Close the HTTP client if we own it."""
        if self._owns_client and self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    @property
    def is_authenticated(self) -> bool:
        """Return True if we have a valid token."""
        return self._access_token is not None and time.time() < self._token_expires_at

    def _safe_auth_response_body(self, response: httpx.Response) -> str:
        """Return a safe, bounded auth response body for diagnostics."""
        return _truncate_for_log(
            _redact_sensitive_text(
                response.text,
                (self._username, self._password, self._auth_basic, self._refresh_token),
            )
        )

    def _format_oauth_error(self, data: dict[str, Any]) -> str:
        """Build a safe, useful OAuth error message."""
        error = str(data.get("error", "unknown_error"))
        description = _redact_sensitive_text(
            str(data.get("error_description") or ""),
            (self._username, self._password, self._auth_basic, self._refresh_token),
        )

        if error == "invalid_client":
            return (
                "OAuth client authentication failed (invalid_client). Check the Fermax "
                "Auth Basic header/OAuth client credentials taken from the app."
            )

        if description and description != error:
            return f"OAuth authentication failed ({error}): {description}"
        return f"OAuth authentication failed: {error}"

    def _get_auth_headers(self) -> dict[str, str]:
        """Get headers for authenticated API requests."""
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
            **APP_HEADERS,
        }

    async def authenticate(self) -> str:
        """Get a new access token: refresh grant first, the password if Fermax refuses it."""
        async with self._auth_lock:
            return await self._authenticate()

    async def _authenticate(self) -> str:
        if self._refresh_token:
            try:
                return await self._request_token(
                    f"grant_type=refresh_token&refresh_token={quote(self._refresh_token)}",
                    refresh=True,
                )
            except FermaxAuthError as err:
                _LOGGER.debug("%s, logging in with the password", err)
                self._refresh_token = None
        username = quote(self._username)
        password = quote(self._password)
        return await self._request_token(
            f"grant_type=password&password={password}&username={username}", refresh=False
        )

    async def _request_token(self, payload: str, *, refresh: bool) -> str:
        """Post one grant to the OAuth endpoint and keep the tokens it returns."""
        headers = {
            "Authorization": self._auth_basic,
            "Content-Type": "application/x-www-form-urlencoded",
            **APP_HEADERS,
        }

        client = await self._get_client()
        response = await client.post(
            self._auth_url, headers=headers, content=payload, timeout=API_TIMEOUT
        )
        # Fermax refusing a refresh token, with or without an OAuth error body:
        # the caller falls back to the password. A server failure does not.
        if refresh and response.status_code in (400, 401):
            raise FermaxAuthError(f"Refresh token rejected (HTTP {response.status_code})")

        content_type = response.headers.get("content-type", "unknown")
        try:
            data = response.json()
        except ValueError as exc:
            _LOGGER.warning(
                "Fermax OAuth endpoint returned a non-JSON response: status=%s "
                "content_type=%s auth_url=%s body=%r",
                response.status_code,
                content_type,
                self._auth_url,
                self._safe_auth_response_body(response),
            )
            raise FermaxApiError(
                f"Fermax authentication returned a non-JSON response (HTTP {response.status_code})"
            ) from exc

        if not isinstance(data, dict):
            _LOGGER.warning(
                "Fermax OAuth endpoint returned unexpected JSON: status=%s "
                "content_type=%s auth_url=%s json_type=%s",
                response.status_code,
                content_type,
                self._auth_url,
                type(data).__name__,
            )
            raise FermaxApiError("Fermax authentication returned unexpected JSON")

        if "error" in data:
            message = self._format_oauth_error(data)
            _LOGGER.warning(
                "Fermax OAuth authentication failed (HTTP %s): %s", response.status_code, message
            )
            # Only a 400/401 is Fermax rejecting the credentials; an error body
            # from a failing server must not ask the user for the password again
            if response.status_code in (400, 401):
                raise FermaxAuthError(message)
            raise FermaxApiError(f"{message} (HTTP {response.status_code})")

        if response.status_code >= 400:
            _LOGGER.warning(
                "Fermax OAuth endpoint returned HTTP %s without an OAuth error: "
                "content_type=%s auth_url=%s json_keys=%s",
                response.status_code,
                content_type,
                self._auth_url,
                sorted(data),
            )
            raise FermaxApiError(f"Fermax authentication failed with HTTP {response.status_code}")

        if "access_token" not in data:
            _LOGGER.warning(
                "Fermax OAuth response did not include access_token: status=%s "
                "content_type=%s auth_url=%s json_keys=%s",
                response.status_code,
                content_type,
                self._auth_url,
                sorted(data),
            )
            raise FermaxApiError("Fermax authentication response did not include access_token")

        token: str = data["access_token"]
        self._access_token = token
        self._token_expires_at = time.time() + data.get("expires_in", 3600) - 60
        new_refresh = data.get("refresh_token")
        if new_refresh and new_refresh != self._refresh_token:
            self._refresh_token = new_refresh
            if self._on_refresh_token:
                await self._on_refresh_token(new_refresh)
        _LOGGER.debug("Authenticated with Fermax Blue")
        return token

    async def _ensure_authenticated(self) -> None:
        """Ensure we have a valid token."""
        if self.is_authenticated:
            return
        async with self._auth_lock:
            # Another caller may have renewed it while this one waited
            if not self.is_authenticated:
                await self._authenticate()

    async def _replace_rejected_token(self, rejected: str | None) -> None:
        """Log in again, unless another call already replaced the rejected token."""
        async with self._auth_lock:
            if self._access_token == rejected:
                await self._authenticate()

    async def get_access_token(self) -> str:
        """Return a fresh access token, re-authenticating if needed."""
        await self._ensure_authenticated()
        return self._access_token or ""

    async def _api_request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Make an authenticated request with retry on transient errors."""
        await self._ensure_authenticated()
        client = await self._get_client()
        url = f"{self._base_url}{path}"
        last_exc: Exception | None = None
        renewed = False

        for attempt in range(MAX_RETRIES + 1):
            token = self._access_token
            try:
                response: httpx.Response = await getattr(client, method)(
                    url, headers=self._get_auth_headers(), timeout=API_TIMEOUT, **kwargs
                )
                response.raise_for_status()
                return response
            except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                last_exc = exc
                # Fermax can revoke a token early. A 401 means nothing ran, so
                # any call can be repeated, door openings included
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 401:
                    if token != self._access_token and attempt < MAX_RETRIES:
                        continue  # another call already logged in again: use its token
                    if renewed:
                        # The token is not the problem: don't log in on every call
                        if time.monotonic() >= self._no_renewal_until:
                            _LOGGER.warning(
                                "Fermax answered 401 again after a new login: not logging "
                                "in again because of a 401 for %d minutes",
                                RENEWAL_PAUSE // 60,
                            )
                        self._no_renewal_until = time.monotonic() + RENEWAL_PAUSE
                    elif time.monotonic() >= self._no_renewal_until and attempt < MAX_RETRIES:
                        renewed = True
                        await self._replace_rejected_token(token)
                        continue
                if not _is_retryable(exc, method) or attempt >= MAX_RETRIES:
                    raise
                delay = RETRY_BACKOFF_BASE * (2**attempt)
                _LOGGER.debug(
                    "Retryable error on %s %s (attempt %d/%d), retrying in %.1fs: %s",
                    method.upper(),
                    path,
                    attempt + 1,
                    MAX_RETRIES,
                    delay,
                    describe_error(exc),
                )
                await asyncio.sleep(delay)

        # Should not reach here, but satisfy type checker
        raise last_exc  # type: ignore[misc]

    async def _api_get(self, path: str, **kwargs: Any) -> httpx.Response:
        """Make an authenticated GET request with retry."""
        return await self._api_request("get", path, **kwargs)

    async def _api_post(self, path: str, **kwargs: Any) -> httpx.Response:
        """Make an authenticated POST request with retry."""
        return await self._api_request("post", path, **kwargs)

    async def _api_put(self, path: str, **kwargs: Any) -> httpx.Response:
        """Make an authenticated PUT request with retry."""
        return await self._api_request("put", path, **kwargs)

    async def get_pairings(self) -> list[Pairing]:
        """Get all paired devices."""
        response = await self._api_get("/pairing/api/v4/pairings/me")
        pairings = []

        for item in response.json():
            access_doors = {}
            for door_name, door_data in item.get("accessDoorMap", {}).items():
                access_doors[door_name] = AccessDoor(
                    name=door_name,
                    title=door_data.get("title", door_name),
                    access_id=door_data["accessId"],
                    visible=door_data.get("visible", False),
                )
            for door_data in item.get("panelAccessDoors") or []:
                panel_id = door_data["deviceId"]
                door_id = door_data["doorId"]
                door_name = (
                    f"{panel_id}_{door_id['block']}_{door_id['subblock']}_{door_id['number']}"
                )
                access_doors[door_name] = AccessDoor(
                    name=door_name,
                    title=door_data.get("title") or door_name,
                    access_id=door_id,
                    visible=door_data.get("isVisible", False),
                    panel_id=panel_id,
                )

            pairings.append(
                Pairing(
                    device_id=item["deviceId"],
                    tag=item.get("tag", ""),
                    installation_id=item.get("installationId", ""),
                    access_doors=access_doors,
                    master=bool(item.get("master", False)),
                )
            )

        return pairings

    async def get_device_info(self, device_id: str) -> DeviceInfo:
        """Get device information."""
        response = await self._api_get(f"/deviceaction/api/v1/device/{device_id}")
        data = response.json()

        return DeviceInfo(
            device_id=data["deviceId"],
            connection_state=data.get("connectionState", "Unknown"),
            status=data.get("status", "Unknown"),
            family=data.get("family", "Unknown"),
            device_type=data.get("type", "Unknown"),
            subtype=data.get("subtype", ""),
            unit_number=data.get("unitNumber", 0),
            photocaller=data.get("photocaller", False),
            streaming_mode=data.get("streamingMode", ""),
            is_monitor=data.get("isMonitor", False),
            wireless_signal=data.get("wirelessSignal", 0),
        )

    async def open_door(
        self, device_id: str, access_id: dict[str, Any], panel_id: str | None = None
    ) -> bool:
        """Open a door; a panel door is addressed to the panel on behalf of the unit."""
        target, params = (panel_id, {"unitId": device_id}) if panel_id else (device_id, None)
        try:
            await self._api_post(
                f"/deviceaction/api/v1/device/{target}/directed-opendoor",
                content=json.dumps(access_id),
                params=params,
            )
            return True
        except httpx.HTTPStatusError:
            return False

    @staticmethod
    def _incall_payload(
        device_id: str,
        room_id: str | None,
        fcm_token: str | None,
        call_as: str | None,
    ) -> dict[str, str | None]:
        """Build the session context every in-call action is addressed with."""
        return {
            "deviceId": device_id,
            "roomId": room_id,
            "appTokenId": fcm_token,
            "unitId": call_as,
        }

    async def open_door_incall(
        self,
        device_id: str,
        room_id: str | None = None,
        fcm_token: str | None = None,
        call_as: str | None = None,
    ) -> bool:
        """Open a door during an active call/stream session."""
        try:
            await self._api_post(
                "/deviceaction/api/v1/device/incall/opendoor",
                json=self._incall_payload(device_id, room_id, fcm_token, call_as),
            )
            return True
        except httpx.HTTPStatusError:
            return False

    async def press_f1_incall(
        self,
        device_id: str,
        room_id: str | None = None,
        fcm_token: str | None = None,
        call_as: str | None = None,
    ) -> bool:
        """Press F1 during an active call/stream session."""
        try:
            await self._api_post(
                "/deviceaction/api/v1/device/incall/f1",
                json=self._incall_payload(device_id, room_id, fcm_token, call_as),
            )
            return True
        except httpx.HTTPStatusError:
            return False

    async def change_video_source_incall(
        self,
        device_id: str,
        room_id: str | None = None,
        fcm_token: str | None = None,
        call_as: str | None = None,
    ) -> DivertResponse | None:
        """Switch to the next video source during an active call/stream session."""
        try:
            response = await self._api_post(
                "/deviceaction/api/v1/device/incall/changevideosource",
                json=self._incall_payload(device_id, room_id, fcm_token, call_as),
            )
        except httpx.HTTPStatusError:
            return None

        return self._parse_divert_response(response.json())

    async def get_call_log(self, fcm_token: str) -> list[CallLogEntry]:
        """Get call log entries."""
        try:
            response = await self._api_get(
                "/callmanager/api/v1/callregistry/participant",
                params={"appToken": fcm_token, "callRegistryType": "all"},
            )
        except httpx.HTTPStatusError:
            return []

        entries = []
        for item in response.json():
            # registerCall says how the call ended; its codes are still unconfirmed,
            # so they are only logged until `answered` can be read from them
            _LOGGER.debug(
                "Call of %s: registerCall=%s isAutoon=%s fields=%s",
                item.get("callDate"),
                item.get("registerCall"),
                item.get("isAutoon"),
                sorted(item),
            )
            entries.append(
                CallLogEntry(
                    call_id=item.get("registryId", ""),
                    device_id=item.get("deviceId", ""),
                    call_date=datetime.fromisoformat(
                        item.get("callDate", datetime.now(UTC).isoformat())
                    ),
                    photo_id=item.get("photoId"),
                    answered=item.get("answered", False),
                )
            )
        return entries

    async def get_call_photo(self, photo_id: str) -> bytes | None:
        """Get a photo from a call."""
        try:
            response = await self._api_get(
                "/callmanager/api/v1/photocall",
                params={"photoId": photo_id},
            )
        except httpx.HTTPStatusError:
            return None

        try:
            data = response.json()
            image_data = data.get("image", {}).get("data")
            if image_data:
                return base64.b64decode(image_data)
        except Exception:
            _LOGGER.debug("Failed to decode call photo", exc_info=True)
        return None

    async def auto_on(
        self,
        device_id: str,
        fcm_token: str,
        call_as: str | None = None,
        *,
        raise_on_conflict: bool = False,
    ) -> DivertResponse | None:
        """Start camera preview (auto-on) without a doorbell ring.

        This triggers the intercom to start streaming video to the app/client.
        The signaling server URL and room ID will arrive via push notification.
        On a NOWIFI pairing ``device_id`` is the street panel and ``call_as``
        the pairing's own device, as for panel doors.
        """
        payload = {
            "directedToBluestream": fcm_token,
            "directedToSippo": None,
            "callAs": call_as,
        }

        try:
            response = await self._api_post(
                f"/deviceaction/api/v2/device/{device_id}/autoon",
                json=payload,
            )
        except httpx.HTTPStatusError as exc:
            if raise_on_conflict and exc.response.status_code == 409:
                raise
            _LOGGER.error("autoOn failed: %s", exc)
            return None
        except httpx.TimeoutException as exc:
            if not _may_have_landed(exc):
                raise
            # The cloud is slow, not deaf: the intercom usually wakes up and
            # its push arrives, so callers keep waiting for it
            _LOGGER.warning("autoOn got no answer in time; waiting for the intercom")
            return DivertResponse(
                reason="timeout",
                divert_service="",
                code=0,
                description="no answer from the server",
                directed_to="",
            )

        data = response.json()
        additional = data.get("additional_info", {})
        local_info = additional.get("local", {})
        remote_info = additional.get("remote", {})

        return DivertResponse(
            reason=data.get("reason", ""),
            divert_service=data.get("divertService", ""),
            code=data.get("code", 0),
            description=data.get("description", ""),
            directed_to=data.get("directedTo", ""),
            local_address=local_info.get("address", ""),
            remote_address=remote_info.get("address", ""),
        )

    async def change_video_source(self, device_id: str, fcm_token: str) -> DivertResponse | None:
        """Request a video source change on the intercom."""
        payload = {
            "directedToBluestream": fcm_token,
            "directedToSippo": None,
            "callAs": None,
        }

        try:
            response = await self._api_post(
                f"/deviceaction/api/v2/device/{device_id}/changevideosource",
                json=payload,
            )
        except httpx.HTTPStatusError:
            return None

        return self._parse_divert_response(response.json())

    @staticmethod
    def _parse_divert_response(data: dict[str, Any]) -> DivertResponse:
        """Build a DivertResponse from a divert-style payload."""
        return DivertResponse(
            reason=data.get("reason", ""),
            divert_service=data.get("divertService", ""),
            code=data.get("code", 0),
            description=data.get("description", ""),
            directed_to=data.get("directedTo", ""),
        )

    async def register_app_token(self, fcm_token: str, active: bool = True) -> bool:
        """Register FCM token with Fermax for push notifications."""
        payload = {
            "active": active,
            "token": fcm_token,
            "appVersion": "4.3.0",
            "locale": "en_US",
            "os": "Android",
            "osVersion": "14.0",
            "appBuild": "721",
            "phoneMobile": "HA-Integration",
        }

        try:
            await self._api_post("/notification/api/v1/apptoken", json=payload)
            return True
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                _LOGGER.debug("Token conflict, updating existing token")
                try:
                    await self._api_post("/notification/api/v1/apptoken", json=payload)
                    return True
                except httpx.HTTPStatusError:
                    pass
            return False

    async def get_dnd_status(self, device_id: str, fcm_token: str) -> bool:
        """Get Do Not Disturb status for a device."""
        response = await self._api_get(
            "/notification/api/v1/mutedevice/me",
            params={"deviceId": device_id, "token": fcm_token},
        )
        data = response.json()
        # API returns bare bool or dict with "muted" key
        if isinstance(data, bool):
            return data
        return bool(data.get("muted", False)) if isinstance(data, dict) else bool(data)

    async def set_dnd(self, device_id: str, fcm_token: str, *, enabled: bool) -> None:
        """Set Do Not Disturb status for a device."""
        await self._api_post(
            "/notification/api/v1/mutedevice/me",
            json={"deviceId": device_id, "token": fcm_token, "muteOn": enabled},
        )

    async def press_f1(self, device_id: str) -> None:
        """Press the F1 button on the intercom."""
        await self._api_post(
            f"/deviceaction/api/v1/device/{device_id}/f1",
        )

    async def call_guard(self, device_id: str) -> None:
        """Call the guard/concierge."""
        await self._api_post(
            f"/deviceaction/api/v1/device/{device_id}/callguard",
        )

    async def ack_notification(self, message_id: str, *, is_call: bool) -> None:
        """Acknowledge a notification (call or info)."""
        path = "/callmanager/api/v1/message/ack" if is_call else "/notification/api/v1/message/ack"
        body = {"attended": True, "fcmMessageId": message_id}
        try:
            await self._api_post(path, json=body)
        except httpx.HTTPStatusError:
            _LOGGER.debug("Failed to ack notification %s", message_id)

    async def set_photo_caller(self, device_id: str, *, enabled: bool) -> None:
        """Enable or disable photo caller on a device."""
        await self._api_put(
            f"/deviceaction/api/v1/{device_id}/photocaller",
            params={"value": "true" if enabled else "false"},
        )

    async def get_opening_history(self, device_id: str, *, master: bool) -> list[OpeningRecord]:
        """Get door opening history, newest first.

        A guest pairing gets an empty registry unless it names itself in
        guestEmail, as the app does; the owner sees everyone's openings.
        """
        params = {"deviceId": device_id, "userId": self._username}
        if not master:
            params["guestEmail"] = self._username
        try:
            response = await self._api_get("/rexistro/api/v1/opendoorregistry", params=params)
        except Exception as err:
            _LOGGER.debug("Failed to get opening history (%s)", describe_error(err))
            return []

        data = response.json()
        entries = data.get("openDoorRegistry", [])
        return [
            OpeningRecord(
                timestamp=entry.get("instant", ""),
                user=entry.get("email", ""),
                door=entry.get("accessName", entry.get("accessType", "")),
                guest_email=entry.get("guestEmail"),
            )
            for entry in entries
        ]
