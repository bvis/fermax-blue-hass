"""Tests for the Fermax Blue integration entry point (__init__.py)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)

from custom_components.fermax_blue import (
    _async_options_updated,
    _generate_tts_audio,
    async_migrate_entry,
    async_remove_config_entry_device,
    async_remove_entry,
    async_setup,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.fermax_blue.api import FermaxAuthError
from custom_components.fermax_blue.const import (
    CONF_FERMAX_AUTH_BASIC,
    CONF_FERMAX_AUTH_URL,
    CONF_FERMAX_BASE_URL,
    CONF_FIREBASE_API_KEY,
    CONF_FIREBASE_APP_ID,
    CONF_FIREBASE_PACKAGE_NAME,
    CONF_FIREBASE_PROJECT_ID,
    CONF_FIREBASE_SENDER_ID,
    CONF_RECORDING_RETENTION,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FCM_WATCHDOG_INTERVAL,
    PLATFORMS,
    RECORDINGS_DIR,
    WEBRTC_TOKENS,
)

MODULE = "custom_components.fermax_blue"

DAY = 86400


@pytest.fixture
def mock_hass(tmp_path):
    """Return a lightweight fake HomeAssistant with real dict-based hass.data."""
    hass = MagicMock()
    hass.data = {}
    hass.config.config_dir = str(tmp_path)
    hass.config.media_dirs = {"local": str(tmp_path / "media")}
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_reload = AsyncMock()
    hass.config_entries.async_update_entry = MagicMock()
    hass.services.has_service = MagicMock(return_value=False)
    hass.services.async_register = MagicMock()
    hass.services.async_call = AsyncMock()
    hass.config_entries.async_schedule_reload = MagicMock()
    hass.config_entries.async_loaded_entries = MagicMock(return_value=[])
    hass.bus.async_listen_once = MagicMock(return_value=MagicMock())
    return hass


@pytest.fixture(autouse=True)
def issue_registry():
    """The repairs registry needs a real hass; record the calls instead."""
    with patch(f"{MODULE}.ir") as ir:
        yield ir


@pytest.fixture(autouse=True)
def auth_store():
    """The refresh token Store needs a real hass; keep it in memory."""
    store = MagicMock()
    store.async_load = AsyncMock(return_value=None)
    store.async_save = AsyncMock()
    store.async_remove = AsyncMock()
    with patch(f"{MODULE}.Store", return_value=store) as store_cls:
        store.cls = store_cls
        yield store


@pytest.fixture
def entry():
    """Return a fake config entry with full v2 data."""
    entry = MagicMock()
    entry.entry_id = "entry_1"
    entry.version = 2
    entry.data = {
        CONF_USERNAME: "user@example.com",
        CONF_PASSWORD: "secret",
        CONF_FERMAX_AUTH_URL: "https://oauth.example.com/oauth/token",
        CONF_FERMAX_BASE_URL: "https://api.example.com",
        CONF_FERMAX_AUTH_BASIC: "Basic abc",
        CONF_FIREBASE_API_KEY: "AIza-key",
        CONF_FIREBASE_SENDER_ID: "123456789012",
        CONF_FIREBASE_APP_ID: "1:123:android:abc",
        CONF_FIREBASE_PROJECT_ID: "proj",
        CONF_FIREBASE_PACKAGE_NAME: "com.fermax.blue.app",
    }
    entry.options = {}
    entry.async_on_unload = MagicMock()
    entry.add_update_listener = MagicMock(return_value=MagicMock())
    # Setup fires a one-off cleanup coroutine; close it to avoid warnings.
    entry.async_create_background_task = MagicMock(
        side_effect=lambda hass, coro, name, eager_start=True: coro.close()
    )
    return entry


def _make_coordinator():
    """Return a coordinator mock exposing what __init__.py relies on."""
    coordinator = MagicMock()
    coordinator.async_config_entry_first_refresh = AsyncMock()
    coordinator.setup_notifications = AsyncMock()
    coordinator.stop_notifications = AsyncMock()
    coordinator.stop_stream = AsyncMock()
    coordinator.ensure_notifications_running = AsyncMock()
    coordinator.api = AsyncMock()
    coordinator.stream_session = None
    coordinator.has_active_stream = False
    coordinator.update_interval = timedelta(minutes=DEFAULT_SCAN_INTERVAL)
    return coordinator


async def _run_setup(mock_hass, entry, api, coordinators):
    """Run async_setup_entry with the module boundaries patched out."""
    with (
        patch(f"{MODULE}.get_async_client", return_value=MagicMock()),
        patch(f"{MODULE}.FermaxBlueApi", return_value=api) as api_cls,
        patch(f"{MODULE}.FermaxBlueCoordinator", side_effect=list(coordinators)) as coord_cls,
        patch(f"{MODULE}.async_track_time_interval", return_value=MagicMock()) as track,
    ):
        result = await async_setup_entry(mock_hass, entry)
    return result, api_cls, coord_cls, track


def _tracked_callback(track, interval):
    """Return the periodic callback registered for the given interval."""
    for call in track.call_args_list:
        if call.args[2] == interval:
            return call.args[1]
    raise AssertionError(f"no periodic callback registered for {interval}")


def _service_call(**data):
    """Return a fake ServiceCall carrying the given data."""
    call = MagicMock()
    call.data = data
    return call


def _activate_stream(coordinator):
    """Give the coordinator an active stream session; return it."""
    session = MagicMock()
    session.is_active = True
    session.send_audio = AsyncMock()
    coordinator.stream_session = session
    coordinator.has_active_stream = True
    return session


async def _registered_service_handler(mock_hass, entry, mock_api, coordinator):
    """Load the entry and return the send_audio handler registered by async_setup."""
    await async_setup(mock_hass, {})
    await _run_setup(mock_hass, entry, mock_api, [coordinator])
    mock_hass.config_entries.async_loaded_entries.return_value = [entry]
    call = mock_hass.services.async_register.call_args
    assert call.args[0] == DOMAIN
    assert call.args[1] == "send_audio"
    handler = call.args[2]

    async def _call(service_call):
        service_call.hass = mock_hass
        return await handler(service_call)

    return _call


def _media_clip(mock_hass):
    """An audio file inside the configured media folder."""
    folder = Path(mock_hass.config.media_dirs["local"])
    folder.mkdir(parents=True, exist_ok=True)
    clip = folder / "clip.mp3"
    clip.write_bytes(b"audio")
    return clip


class TestMigration:
    """async_migrate_entry version handling."""

    async def test_v1_with_all_v2_fields_is_promoted(self, mock_hass, entry):
        entry.version = 1

        assert await async_migrate_entry(mock_hass, entry) is True
        mock_hass.config_entries.async_update_entry.assert_called_once_with(entry, version=2)

    async def test_v1_without_credentials_cannot_migrate(self, mock_hass, entry):
        entry.version = 1
        entry.data = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}

        assert await async_migrate_entry(mock_hass, entry) is False
        mock_hass.config_entries.async_update_entry.assert_not_called()

    async def test_current_version_is_untouched(self, mock_hass, entry):
        assert await async_migrate_entry(mock_hass, entry) is True
        mock_hass.config_entries.async_update_entry.assert_not_called()


class TestStreamingRequirements:
    """Live video comes from the manifest; setup installs nothing itself."""

    def test_manifest_pins_the_live_video_packages(self):
        manifest = json.loads(
            (
                Path(__file__).parent.parent / "custom_components/fermax_blue/manifest.json"
            ).read_text()
        )
        assert {"pymediasoup==1.5.0", "aiortc==1.16.0"} <= set(manifest["requirements"])

    async def test_nothing_is_installed_behind_home_assistant(self, mock_hass, entry, mock_api):
        entry.options = {"force_streaming_deps": True}  # left over from 0.22-0.24
        with patch("asyncio.create_subprocess_exec") as spawn:
            result, *_ = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        assert result is True
        spawn.assert_not_called()

    async def test_leftover_live_video_repair_is_cleared(
        self, mock_hass, entry, mock_api, issue_registry
    ):
        await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        issue_registry.async_delete_issue.assert_called_once_with(
            mock_hass, DOMAIN, "streaming_unavailable"
        )
        issue_registry.async_create_issue.assert_not_called()


class TestSetupEntry:
    """The happy path of async_setup_entry."""

    async def test_api_is_built_from_entry_data_and_probed(self, mock_hass, entry, mock_api):
        result, api_cls, _, _ = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        assert result is True
        args = api_cls.call_args
        assert args.args[0] == "user@example.com"
        assert args.args[1] == "secret"
        assert args.kwargs["auth_url"] == "https://oauth.example.com/oauth/token"
        assert args.kwargs["base_url"] == "https://api.example.com"
        assert args.kwargs["auth_basic"] == "Basic abc"
        mock_api.authenticate.assert_awaited_once()
        mock_api.get_pairings.assert_awaited_once()
        assert args.kwargs["refresh_token"] is None

    async def test_stored_refresh_token_is_handed_to_the_api(
        self, mock_hass, entry, mock_api, auth_store
    ):
        auth_store.async_load.return_value = {
            "username": "user@example.com",
            "refresh_token": "rt-1",
        }
        _, api_cls, _, _ = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        assert auth_store.cls.call_args.args == (mock_hass, 1, f"{DOMAIN}_auth_entry_1")
        assert api_cls.call_args.kwargs["refresh_token"] == "rt-1"

    async def test_refresh_token_of_another_account_is_ignored(
        self, mock_hass, entry, mock_api, auth_store
    ):
        auth_store.async_load.return_value = {"username": "old@example.com", "refresh_token": "rt"}
        _, api_cls, _, _ = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        assert api_cls.call_args.kwargs["refresh_token"] is None

    async def test_new_refresh_token_is_saved_with_the_account(
        self, mock_hass, entry, mock_api, auth_store
    ):
        _, api_cls, _, _ = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        await api_cls.call_args.kwargs["on_refresh_token"]("rt-2")
        auth_store.async_save.assert_awaited_once_with(
            {"username": "user@example.com", "refresh_token": "rt-2"}
        )

    async def test_removing_the_entry_deletes_its_refresh_token(self, mock_hass, entry, auth_store):
        with patch(f"{MODULE}.load_fcm_token", AsyncMock(return_value=None)):
            await async_remove_entry(mock_hass, entry)

        assert auth_store.cls.call_args.args == (mock_hass, 1, f"{DOMAIN}_auth_entry_1")
        auth_store.async_remove.assert_awaited_once()

    @pytest.mark.parametrize("error", [None, FermaxAuthError("invalid_grant")])
    async def test_removing_the_entry_deactivates_the_push_token(
        self, mock_hass, entry, mock_api, auth_store, error
    ):
        """Only removal turns the token off, and a refusal doesn't stop the removal."""
        auth_store.async_load.return_value = {"username": "user@example.com", "refresh_token": "rt"}
        mock_api.register_app_token.side_effect = error
        entry.data[CONF_FIREBASE_API_KEY] = ""  # cleared by a Reconfigure
        with (
            patch(f"{MODULE}.load_fcm_token", AsyncMock(return_value="fcm_tok")),
            patch(f"{MODULE}.get_async_client"),
            patch(f"{MODULE}.FermaxBlueApi", return_value=mock_api) as api_cls,
        ):
            await async_remove_entry(mock_hass, entry)

        assert api_cls.call_args.kwargs["refresh_token"] == "rt"
        mock_api.register_app_token.assert_awaited_once_with("fcm_tok", active=False)
        mock_api.close.assert_awaited_once()
        auth_store.async_remove.assert_awaited_once()

    async def test_coordinator_created_per_pairing_and_started(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        pairing = mock_api.get_pairings.return_value[0]

        _, _, coord_cls, _ = await _run_setup(mock_hass, entry, mock_api, [coordinator])

        args = coord_cls.call_args
        assert args.args[0] is mock_hass
        assert args.args[1] is mock_api
        assert args.args[2] is pairing
        assert args.args[3] == DEFAULT_SCAN_INTERVAL
        assert args.args[4] == ""
        assert args.args[5] == {
            "firebase_api_key": "AIza-key",
            "firebase_sender_id": "123456789012",
            "firebase_app_id": "1:123:android:abc",
            "firebase_project_id": "proj",
            "firebase_package_name": "com.fermax.blue.app",
        }
        coordinator.async_config_entry_first_refresh.assert_awaited_once()
        storage = Path(mock_hass.config.config_dir) / ".storage" / DOMAIN
        coordinator.setup_notifications.assert_awaited_once_with(storage)
        assert storage.is_dir()

    async def test_entry_without_firebase_credentials_gets_no_push_config(
        self, mock_hass, entry, mock_api
    ):
        """Doors and sensors only (#203): the five Firebase fields are stored empty."""
        for key in (
            CONF_FIREBASE_API_KEY,
            CONF_FIREBASE_SENDER_ID,
            CONF_FIREBASE_APP_ID,
            CONF_FIREBASE_PROJECT_ID,
            CONF_FIREBASE_PACKAGE_NAME,
        ):
            entry.data[key] = ""
        coordinator = _make_coordinator()

        _, _, coord_cls, _ = await _run_setup(mock_hass, entry, mock_api, [coordinator])

        assert coord_cls.call_args.args[5] is None

    async def test_coordinators_stored_and_platforms_forwarded(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()

        await _run_setup(mock_hass, entry, mock_api, [coordinator])

        assert entry.runtime_data == [coordinator]
        assert entry.entry_id not in mock_hass.data[DOMAIN]  # runtime_data only
        mock_hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
            entry, PLATFORMS
        )

    async def test_options_override_scan_interval_and_auto_response(
        self, mock_hass, entry, mock_api
    ):
        entry.options = {CONF_SCAN_INTERVAL: 15, "auto_response_file": "/media/hello.mp3"}

        _, _, coord_cls, _ = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        args = coord_cls.call_args
        assert args.args[3] == 15
        assert args.args[4] == "/media/hello.mp3"

    async def test_send_audio_is_registered_by_async_setup_not_per_entry(
        self, mock_hass, entry, mock_api
    ):
        await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])
        mock_hass.services.async_register.assert_not_called()

        assert await async_setup(mock_hass, {}) is True

        call = mock_hass.services.async_register.call_args
        assert call.args[0] == DOMAIN
        assert call.args[1] == "send_audio"

    async def test_listeners_and_timers_registered_for_unload(self, mock_hass, entry, mock_api):
        _, _, _, track = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        intervals = [call.args[2] for call in track.call_args_list]
        assert timedelta(hours=24) in intervals  # recording cleanup
        assert timedelta(seconds=FCM_WATCHDOG_INTERVAL) in intervals  # FCM watchdog
        assert mock_hass.bus.async_listen_once.call_args.args[0] == EVENT_HOMEASSISTANT_STOP
        entry.add_update_listener.assert_called_once_with(_async_options_updated)
        assert timedelta(hours=24) in intervals  # new pairings
        # cleanup timer + pairings timer + watchdog timer + stop listener + update listener
        assert entry.async_on_unload.call_count == 5
        entry.async_create_background_task.assert_called_once()  # startup cleanup pass


class TestSenderId:
    """The sender id is an opaque value: a mistyped one must not stop the doors."""

    async def test_not_a_number(self, mock_hass, entry, mock_api):
        entry.data["firebase_sender_id"] = "1:123:android:abc"

        result, *_ = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        assert result is True


class TestSetupEntryFailure:
    """async_setup_entry error paths."""

    async def test_auth_failure_raises_not_ready_and_closes_api(self, mock_hass, entry, mock_api):
        mock_api.authenticate.side_effect = OSError("network down")

        with (
            patch(f"{MODULE}.get_async_client", return_value=MagicMock()),
            patch(f"{MODULE}.FermaxBlueApi", return_value=mock_api),
            pytest.raises(ConfigEntryNotReady, match="Failed to connect"),
        ):
            await async_setup_entry(mock_hass, entry)

        mock_api.close.assert_awaited_once()
        assert DOMAIN not in mock_hass.data
        mock_hass.config_entries.async_forward_entry_setups.assert_not_awaited()

    async def test_rejected_password_starts_reauth(self, mock_hass, entry, mock_api):
        mock_api.authenticate.side_effect = FermaxAuthError("invalid_grant")

        with (
            patch(f"{MODULE}.get_async_client", return_value=MagicMock()),
            patch(f"{MODULE}.FermaxBlueApi", return_value=mock_api),
            pytest.raises(ConfigEntryAuthFailed),
        ):
            await async_setup_entry(mock_hass, entry)

        mock_api.close.assert_awaited_once()

    async def test_pairing_failure_raises_not_ready_and_closes_api(
        self, mock_hass, entry, mock_api
    ):
        mock_api.get_pairings.side_effect = RuntimeError("api 500")

        with (
            patch(f"{MODULE}.get_async_client", return_value=MagicMock()),
            patch(f"{MODULE}.FermaxBlueApi", return_value=mock_api),
            pytest.raises(ConfigEntryNotReady),
        ):
            await async_setup_entry(mock_hass, entry)

        mock_api.close.assert_awaited_once()


class TestSetupEntryPartialFailure:
    """A later intercom failing must not leave the first one's push listener behind."""

    async def test_started_listeners_are_stopped_when_a_later_intercom_fails(
        self, mock_hass, entry, mock_api
    ):
        mock_api.get_pairings.return_value = [MagicMock(), MagicMock()]
        first, second = _make_coordinator(), _make_coordinator()
        second.async_config_entry_first_refresh.side_effect = ConfigEntryNotReady("offline")

        with pytest.raises(ConfigEntryNotReady):
            await _run_setup(mock_hass, entry, mock_api, [first, second])

        # Home Assistant retries the setup: a listener left running would be
        # joined by a second one and every ring would arrive twice
        first.setup_notifications.assert_awaited_once()
        first.stop_notifications.assert_awaited_once()
        second.setup_notifications.assert_not_awaited()


class TestSendAudioService:
    """The send_audio service handler registered at setup."""

    async def test_valid_file_sent_to_active_stream(self, mock_hass, entry, mock_api, tmp_path):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)
        media_dir = tmp_path / "media"
        media_dir.mkdir(exist_ok=True)
        clip = media_dir / "clip.mp3"
        clip.write_bytes(b"audio")

        await handler(_service_call(audio_file=str(clip)))

        session.send_audio.assert_awaited_once_with(str(clip))
        assert clip.exists()  # user files are never deleted

    async def test_path_outside_media_dirs_rejected(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)

        with pytest.raises(ServiceValidationError):
            await handler(_service_call(audio_file="/etc/passwd"))

        session.send_audio.assert_not_awaited()

    async def test_unresolvable_path_rejected(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)

        # An embedded null byte makes Path.resolve() raise ValueError
        with pytest.raises(ServiceValidationError):
            await handler(_service_call(audio_file="bad\x00path.mp3"))

        session.send_audio.assert_not_awaited()

    async def test_requires_audio_file_or_message(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)

        with pytest.raises(ServiceValidationError):
            await handler(_service_call())

        session.send_audio.assert_not_awaited()

    async def test_no_active_stream_sends_nothing(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)
        session.is_active = False
        coordinator.has_active_stream = False

        with (
            patch(f"{MODULE}._generate_tts_audio", AsyncMock()) as generate,
            pytest.raises(ServiceValidationError),
        ):
            await handler(_service_call(message="anyone home?"))

        session.send_audio.assert_not_awaited()
        generate.assert_not_awaited()

    async def test_message_generates_tts_and_cleans_up(self, mock_hass, entry, mock_api, tmp_path):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)
        tts_file = tmp_path / "tts.mp3"
        tts_file.write_bytes(b"speech")

        with patch(
            f"{MODULE}._generate_tts_audio", AsyncMock(return_value=str(tts_file))
        ) as generate:
            await handler(_service_call(message="hello", language="en"))

        generate.assert_awaited_once_with("hello", "en")
        session.send_audio.assert_awaited_once_with(str(tts_file))
        assert not tts_file.exists()  # generated temp file is removed after use

    @pytest.mark.parametrize("outcome", [{"return_value": False}, {"side_effect": OSError}])
    async def test_audio_not_played_is_an_error_and_cleans_up(
        self, mock_hass, entry, mock_api, tmp_path, outcome
    ):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        _activate_stream(coordinator).send_audio = AsyncMock(**outcome)
        tts_file = tmp_path / "tts.mp3"
        tts_file.write_bytes(b"speech")

        with (
            patch(f"{MODULE}._generate_tts_audio", AsyncMock(return_value=str(tts_file))),
            pytest.raises((HomeAssistantError, OSError)) as raised,
        ):
            await handler(_service_call(message="hello"))

        if "return_value" in outcome:
            assert raised.value.translation_key == "send_audio_failed"
        assert not tts_file.exists()

    async def test_survives_a_reload(self, mock_hass, entry, mock_api):
        """The action reads the loaded entries at call time, not the first setup's."""
        stale = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, stale)
        fresh = _make_coordinator()
        entry.runtime_data = [fresh]  # what a reload leaves behind
        session = _activate_stream(fresh)

        await handler(_service_call(audio_file=str(_media_clip(mock_hass))))

        session.send_audio.assert_awaited_once()

    async def test_entity_id_picks_that_intercom(self, mock_hass, entry, mock_api):
        first, second = _make_coordinator(), _make_coordinator()
        first.pairing.device_id, second.pairing.device_id = "dev-a", "dev-b"
        mock_api.get_pairings.return_value = [MagicMock(), MagicMock()]
        await async_setup(mock_hass, {})
        await _run_setup(mock_hass, entry, mock_api, [first, second])
        mock_hass.config_entries.async_loaded_entries.return_value = [entry]
        handler = mock_hass.services.async_register.call_args.args[2]
        first_session, second_session = _activate_stream(first), _activate_stream(second)
        entity = MagicMock(platform=DOMAIN, device_id="device-b")
        device = MagicMock(identifiers={(DOMAIN, "dev-b")})
        call = _service_call(entity_id="camera.b", audio_file=str(_media_clip(mock_hass)))
        call.hass = mock_hass

        with (
            patch(f"{MODULE}.er.async_get") as entities,
            patch(f"{MODULE}.dr.async_get") as devices,
        ):
            entities.return_value.async_get.return_value = entity
            devices.return_value.async_get.return_value = device
            await handler(call)

        entities.return_value.async_get.assert_called_once_with("camera.b")
        second_session.send_audio.assert_awaited_once()
        first_session.send_audio.assert_not_awaited()

    async def test_foreign_entity_is_rejected(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)

        with (
            patch(f"{MODULE}.er.async_get") as entities,
            pytest.raises(ServiceValidationError) as err,
        ):
            entities.return_value.async_get.return_value = MagicMock(platform="other")
            await handler(
                _service_call(entity_id="camera.other", audio_file=str(_media_clip(mock_hass)))
            )

        assert err.value.translation_key == "unknown_entity"
        session.send_audio.assert_not_awaited()

    async def test_tts_failure_sends_nothing(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        handler = await _registered_service_handler(mock_hass, entry, mock_api, coordinator)
        session = _activate_stream(coordinator)

        with (
            patch(f"{MODULE}._generate_tts_audio", AsyncMock(return_value=None)),
            pytest.raises(HomeAssistantError),
        ):
            await handler(_service_call(message="hello"))

        session.send_audio.assert_not_awaited()


class TestRecordingCleanup:
    """The daily recording retention job."""

    async def _cleanup(self, mock_hass, entry, mock_api):
        _, _, _, track = await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])
        return _tracked_callback(track, timedelta(hours=24))

    async def test_deletes_only_expired_recordings(self, mock_hass, entry, mock_api, tmp_path):
        cleanup = await self._cleanup(mock_hass, entry, mock_api)
        recordings = tmp_path / "media" / RECORDINGS_DIR
        recordings.mkdir(parents=True)
        old = recordings / "old.mp4"
        fresh = recordings / "fresh.mp4"
        old.write_bytes(b"x")
        fresh.write_bytes(b"x")
        expired = time.time() - 11 * DAY  # default retention is 10 days
        os.utime(old, (expired, expired))
        subdir = recordings / "keep-dir"
        subdir.mkdir()

        await cleanup()

        assert not old.exists()
        assert fresh.exists()
        assert subdir.exists()  # directories are never touched

    async def test_honors_retention_option(self, mock_hass, entry, mock_api, tmp_path):
        entry.options = {CONF_RECORDING_RETENTION: 1}
        cleanup = await self._cleanup(mock_hass, entry, mock_api)
        recordings = tmp_path / "media" / RECORDINGS_DIR
        recordings.mkdir(parents=True)
        stale = recordings / "two-days.mp4"
        stale.write_bytes(b"x")
        two_days = time.time() - 2 * DAY
        os.utime(stale, (two_days, two_days))

        await cleanup()

        assert not stale.exists()

    async def test_missing_recordings_dir_is_noop(self, mock_hass, entry, mock_api, tmp_path):
        cleanup = await self._cleanup(mock_hass, entry, mock_api)

        await cleanup()  # must not raise

        assert not (tmp_path / "media" / RECORDINGS_DIR).exists()


class TestFcmWatchdog:
    """The periodic FCM listener revival job."""

    async def test_revives_all_listeners(self, mock_hass, entry, mock_api):
        coordinators = [_make_coordinator(), _make_coordinator()]
        mock_api.get_pairings.return_value = [MagicMock(), MagicMock()]

        _, _, _, track = await _run_setup(mock_hass, entry, mock_api, coordinators)
        watchdog = _tracked_callback(track, timedelta(seconds=FCM_WATCHDOG_INTERVAL))
        await watchdog()

        for coordinator in coordinators:
            coordinator.ensure_notifications_running.assert_awaited_once()

    async def test_one_failing_listener_does_not_break_others(self, mock_hass, entry, mock_api):
        coordinators = [_make_coordinator(), _make_coordinator()]
        coordinators[0].ensure_notifications_running.side_effect = RuntimeError("receiver died")
        mock_api.get_pairings.return_value = [MagicMock(), MagicMock()]

        _, _, _, track = await _run_setup(mock_hass, entry, mock_api, coordinators)
        watchdog = _tracked_callback(track, timedelta(seconds=FCM_WATCHDOG_INTERVAL))
        await watchdog()  # must not raise

        coordinators[1].ensure_notifications_running.assert_awaited_once()


class TestShutdownListener:
    """The EVENT_HOMEASSISTANT_STOP hook."""

    async def test_ha_stop_stops_notifications(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        await _run_setup(mock_hass, entry, mock_api, [coordinator])

        stop_handler = mock_hass.bus.async_listen_once.call_args.args[1]
        await stop_handler(MagicMock())

        coordinator.stop_notifications.assert_awaited_once()


class TestOptionsUpdated:
    """_async_options_updated hot-reload vs full reload."""

    async def test_auto_response_file_hot_reloads(self, mock_hass, entry):
        coordinator = _make_coordinator()
        coordinator.config_entry_data = dict(entry.data)
        entry.runtime_data = [coordinator]
        entry.options = {"auto_response_file": "/media/greeting.mp3"}

        await _async_options_updated(mock_hass, entry)

        assert coordinator._auto_response_file == "/media/greeting.mp3"
        mock_hass.config_entries.async_reload.assert_not_awaited()

    async def test_scan_interval_change_triggers_reload(self, mock_hass, entry):
        coordinator = _make_coordinator()  # currently at DEFAULT_SCAN_INTERVAL minutes
        coordinator.config_entry_data = dict(entry.data)
        entry.runtime_data = [coordinator]
        entry.options = {CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL + 5}

        await _async_options_updated(mock_hass, entry)

        mock_hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)

    async def test_no_update_interval_never_reloads(self, mock_hass, entry):
        coordinator = _make_coordinator()
        coordinator.update_interval = None
        coordinator.config_entry_data = dict(entry.data)
        entry.runtime_data = [coordinator]
        entry.options = {CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL + 5}

        await _async_options_updated(mock_hass, entry)

        mock_hass.config_entries.async_reload.assert_not_awaited()

    async def test_new_account_data_reloads_the_entry(self, mock_hass, entry):
        coordinator = _make_coordinator()
        coordinator.config_entry_data = {**entry.data, CONF_PASSWORD: "old-secret"}
        entry.runtime_data = [coordinator]
        entry.options = {"auto_response_file": "/media/greeting.mp3"}

        await _async_options_updated(mock_hass, entry)

        mock_hass.config_entries.async_schedule_reload.assert_called_once_with(entry.entry_id)
        mock_hass.config_entries.async_reload.assert_not_awaited()

    async def test_an_account_without_intercoms_reloads(self, mock_hass, entry):
        entry.runtime_data = []

        await _async_options_updated(mock_hass, entry)

        mock_hass.config_entries.async_schedule_reload.assert_called_once_with(entry.entry_id)

    async def test_options_alone_do_not_schedule_a_reload(self, mock_hass, entry):
        coordinator = _make_coordinator()
        coordinator.config_entry_data = dict(entry.data)
        entry.runtime_data = [coordinator]
        entry.options = {"auto_response_file": "/media/greeting.mp3"}

        await _async_options_updated(mock_hass, entry)

        mock_hass.config_entries.async_schedule_reload.assert_not_called()


class TestGenerateTtsAudio:
    """_generate_tts_audio: gTTS writes a temp MP3, off the event loop."""

    async def test_gtts_generates_a_file(self):
        tts_instance = MagicMock()
        tts_instance.save = MagicMock(side_effect=lambda name: Path(name).write_bytes(b"mp3"))
        gtts_module = MagicMock()
        gtts_module.gTTS = MagicMock(return_value=tts_instance)

        with patch.dict(sys.modules, {"gtts": gtts_module}):
            result = await _generate_tts_audio("hola", "es")

        gtts_module.gTTS.assert_called_once_with(text="hola", lang="es")
        assert result is not None
        assert result.endswith(".mp3")
        tts_instance.save.assert_called_once_with(result)
        # unlink raises FileNotFoundError if the file was not actually created
        os.unlink(result)

    async def test_returns_none_when_gtts_fails(self):
        gtts_module = MagicMock()
        gtts_module.gTTS = MagicMock(side_effect=ValueError("bad language"))

        with patch.dict(sys.modules, {"gtts": gtts_module}):
            assert await _generate_tts_audio("hello", "xx") is None

    async def test_file_is_written_in_a_worker_thread(self):
        loop_thread = threading.get_ident()
        save_threads: list[int] = []
        tts_instance = MagicMock()
        tts_instance.save = MagicMock(
            side_effect=lambda name: (save_threads.append(threading.get_ident()), os.unlink(name))
        )
        gtts_module = MagicMock()
        gtts_module.gTTS = MagicMock(return_value=tts_instance)

        with patch.dict(sys.modules, {"gtts": gtts_module}):
            await _generate_tts_audio("hola", "es")

        assert len(save_threads) == 1

        assert save_threads[0] != loop_thread


class TestUnloadEntry:
    """async_unload_entry teardown."""

    async def test_unload_stops_everything_and_clears_data(self, mock_hass, entry):
        coordinators = [_make_coordinator(), _make_coordinator()]
        entry.runtime_data = coordinators

        assert await async_unload_entry(mock_hass, entry) is True

        for coordinator in coordinators:
            coordinator.stop_stream.assert_awaited_once()  # no session outlives the entry
            coordinator.stop_notifications.assert_awaited_once()
            coordinator.api.close.assert_awaited_once()
        mock_hass.config_entries.async_unload_platforms.assert_awaited_once_with(entry, PLATFORMS)

    async def test_failed_platform_unload_leaves_push_and_api_up(self, mock_hass, entry):
        coordinator = _make_coordinator()
        entry.runtime_data = [coordinator]
        mock_hass.config_entries.async_unload_platforms.return_value = False

        assert await async_unload_entry(mock_hass, entry) is False

        # The entry stays loaded, so it must keep working
        coordinator.stop_notifications.assert_not_awaited()
        coordinator.api.close.assert_not_awaited()

    async def test_unload_without_coordinators_succeeds(self, mock_hass, entry):
        entry.runtime_data = []

        assert await async_unload_entry(mock_hass, entry) is True


class TestWebRtcEndpoint:
    """One signaling view for the integration, one token per intercom."""

    async def test_view_registered_once_with_tokens(self, mock_hass, entry, mock_api):
        first = _make_coordinator()
        first.webrtc_token = "tok-a"
        await _run_setup(mock_hass, entry, mock_api, [first])

        second_entry = MagicMock()
        second_entry.entry_id = "entry-2"
        second_entry.data = entry.data
        second_entry.options = {}
        second_entry.async_on_unload = MagicMock()
        second_entry.add_update_listener = MagicMock(return_value=MagicMock())
        second_entry.async_create_background_task = entry.async_create_background_task
        second = _make_coordinator()
        second.webrtc_token = "tok-b"
        await _run_setup(mock_hass, second_entry, mock_api, [second])

        mock_hass.http.register_view.assert_called_once()
        view = mock_hass.http.register_view.call_args.args[0]
        assert view._coordinators is mock_hass.data[DOMAIN][WEBRTC_TOKENS]
        assert mock_hass.data[DOMAIN][WEBRTC_TOKENS] == {"tok-a": first, "tok-b": second}

    async def test_unload_forgets_tokens(self, mock_hass, entry):
        coordinator = _make_coordinator()
        coordinator.webrtc_token = "tok-a"
        other = _make_coordinator()
        entry.runtime_data = [coordinator]
        mock_hass.data[DOMAIN] = {WEBRTC_TOKENS: {"tok-a": coordinator, "tok-z": other}}

        assert await async_unload_entry(mock_hass, entry) is True

        assert mock_hass.data[DOMAIN][WEBRTC_TOKENS] == {"tok-z": other}


class TestDevices:
    """Stale devices can be deleted; new intercoms show up without a manual reload."""

    async def test_only_devices_gone_from_the_account_can_be_deleted(self, mock_hass, entry):
        coordinator = _make_coordinator()
        coordinator.pairing.device_id = "dev-a"
        entry.runtime_data = [coordinator]

        assert not await async_remove_config_entry_device(
            mock_hass, entry, MagicMock(identifiers={(DOMAIN, "dev-a")})
        )
        assert await async_remove_config_entry_device(
            mock_hass, entry, MagicMock(identifiers={(DOMAIN, "dev-gone")})
        )

    async def _pairing_check(self, mock_hass, entry, mock_api, coordinator):
        _, _, _, track = await _run_setup(mock_hass, entry, mock_api, [coordinator])
        return [c.args[1] for c in track.call_args_list if c.args[2] == timedelta(hours=24)][1]

    async def test_a_new_pairing_reloads_the_entry(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        coordinator.pairing.device_id = "dev-a"
        check = await self._pairing_check(mock_hass, entry, mock_api, coordinator)
        mock_api.get_pairings.return_value = [
            MagicMock(device_id="dev-a"),
            MagicMock(device_id="dev-new"),
        ]

        await check()

        mock_hass.config_entries.async_schedule_reload.assert_called_once_with(entry.entry_id)

    async def test_same_or_fewer_pairings_do_nothing(self, mock_hass, entry, mock_api):
        coordinator = _make_coordinator()
        coordinator.pairing.device_id = "dev-a"
        check = await self._pairing_check(mock_hass, entry, mock_api, coordinator)

        mock_api.get_pairings.return_value = [MagicMock(device_id="dev-a")]
        await check()
        mock_api.get_pairings.return_value = []  # a bad answer must not touch devices
        await check()
        mock_api.get_pairings.side_effect = OSError("down")
        await check()

        mock_hass.config_entries.async_schedule_reload.assert_not_called()


class TestModulePreload:
    """Modules imported inside coroutines are loaded once at setup, off the loop."""

    async def test_preload_runs_in_a_worker_thread(self, mock_hass, entry, mock_api):
        loop_thread = threading.get_ident()
        calls: list[tuple[int, tuple[str, ...]]] = []
        with patch(
            f"{MODULE}._import_modules",
            side_effect=lambda names: calls.append((threading.get_ident(), names)),
        ):
            await _run_setup(mock_hass, entry, mock_api, [_make_coordinator()])

        assert len(calls) == 1
        thread, names = calls[0]
        assert thread != loop_thread
        assert {"PIL.Image", "aiortc", "pymediasoup"} <= set(names)

    def test_missing_modules_are_skipped(self):
        from custom_components.fermax_blue import _import_modules

        _import_modules(("json", "no_such_module_here"))  # must not raise
