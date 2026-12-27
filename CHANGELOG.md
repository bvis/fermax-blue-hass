# Changelog

## [1.4.1] - unreleased

**No rush:** after a ring, the visitor photo is the one from that call. Install it whenever it suits you.

### Fixed
- **The visitor photo was the previous visitor's** — it was looked up once, right after the ring, when Fermax still listed the previous call as the last one. The integration now keeps looking for up to about two minutes until the photo of that ring is there. `sensor.<name>_last_call` has a new `photo_loaded` attribute, so an automation can wait for it before sending the picture. Thanks @rafeca for finding it and writing the fix.
- **Recent calls no longer drop to zero** when Fermax fails to answer once: the last known list stays.
- **The last call now has its `call_id` and `answered`** — in `sensor.<name>_last_call` the first was always empty and the second always `false`. `answered` turns true when you take the call from Home Assistant; one taken on the monitor still shows up in `event.<name>_call`.

## [1.4.0] - 2026-12-27

**No rush:** Home Assistant's own cards get a talk button, the camera preview works on WiFi monitors that list a street panel among their doors, and live views, door openings and failed actions behave better. Install it whenever it suits you.

### Added
- **Talk from Home Assistant's own cards** — from Home Assistant 2026.11 on, with **Two-way audio** turned on in **Settings → System → Labs**, the live video gets a talk button, so the WebRTC card is no longer needed to answer. Pressing it answers the call; watching alone never does. Home Assistant still has this in preview.

### Fixed
- **Recordings survive a dropped connection** — if the video stopped without the intercom hanging up, the recording was lost and the connection stayed open. The session now closes properly and the video is saved.
- **Live views that fail to start, or are stopped while starting, no longer stay half open** — they kept a connection to Fermax alive in the background. If the intercom never answered, the next person to open the camera now wakes it again instead of waiting for nothing.
- **Auto-respond and calls that arrive during another live view** — the reply was lost when the doorbell rang while the camera was already showing; it now waits for the call itself. When two calls come in together, the last one is the one you see.
- **Notifications stay off when you turn them off or reload** — if Home Assistant was still registering with Google at that moment, the listener came back by itself.
- **Camera preview on WiFi monitors that list a street panel as a door (#221)** — the preview was asked through the street panel, which refused it, so the live view never started. It now goes to the monitor itself, as on any other WiFi monitor; monitors without WiFi keep going through the panel. Thanks @davidalvarezpulido for tracking it down and testing the fix.
- **Actions that fail now say so** — a door, camera, F1 or guard call that couldn't reach Fermax shows a clear message instead of a technical error, `fermax_blue.send_audio` reports audio that didn't play, and the mute and visitor photo switches go back to their real position. A slow camera switch no longer holds up a door button.
- **Steadier connection to Fermax** — slow answers get 10 seconds instead of 5, a session Fermax closes early is renewed and the action repeated, and a push registration Fermax refuses is tried again. On Home Assistant 2026.12 an outage is logged once as unavailable, not as an error.
- **The first ring after installing was missed** — the doorbell blueprints ignored it. Import them again to get the fix; a restart still doesn't count as a ring.
- **Setup keeps what you typed** — a wrong password takes you back to that field without emptying the rest. Reconfigure also works on an account that had no intercoms, and an unusual Firebase sender ID no longer stops the doors from loading.
- **"Enviar a pantalla" on the dashboard card** — the button sent an address the screen couldn't open. Copy the card again, or change that button. The call event and photo on ring switch also get their icons.
- **Opening one panel's door while the camera shows another** — with two street panels, the door that opened was the one on screen, not the one you pressed. Each door now opens its own panel.

## [1.3.0] - 2026-12-18

**No rush:** the doorbell ring says which call it belongs to, so two panels that both report `UNSUPPORTED` can still be told apart. Install it whenever it suits you.

### Added
- **The doorbell ring carries the call's `room_id` (#215)** — `event.<name>_doorbell` now has a `room_id` attribute on a ring when Fermax sends one, the same value the call's later `call_attended` / `call_ended` events carry. On an installation where both street panels ring as `door: UNSUPPORTED`, it can tell them apart while the call is still ringing. Treat it as an opaque value: Fermax doesn't document its format. `door` is unchanged. Requested by @mattplate.
- **Marketplace filters** — the integration now says it connects through the cloud and lists its categories, so it shows up when you filter the Marketplace by them.

## [1.2.0] - 2026-12-03

**No rush:** Home Assistant now hears when a doorbell call is answered on the monitor or the app, Switch camera works on installations with two street panels, and the app warns of a new login far less often. Install it whenever it suits you.

### Added
- **Set up without Firebase credentials (#203)** — the five Firebase fields of the setup form are now optional. Leave them all empty and the integration loads with doors and sensors only: doorbell rings, call events, photo on ring and live video need push, so they stay off. Add the values later with Reconfigure to turn them on. Requested by @patrikulus.
- **Calls answered on the monitor or the app (#197)** — a new `event.<name>_call` fires `call_attended` when a doorbell call is answered in the DuoxMe app, and `call_ended` when Fermax reports the call over, with the call's `room_id` when Fermax sends it. A call taken on the monitor arrives as `call_ended` with `reason: answered_on_monitor`; one nobody answered has `reason: missed`. The doorbell event still fires only on rings, so existing automations are unaffected. An automation that keeps your phone ringing can stop as soon as someone else picks up. When that happens to the call that's ringing, the ringing state ends right away instead of after its 30 seconds. Thanks to @alvaropike for the log that showed what Fermax sends.
- **The credentials script reads the login values from the app package (#202)** — `scripts/extract_credentials.py` now finds all eight values in the Fermax Blue APK (or an `.xapk` bundle) on app 4.3.4 and later, including `fermax_auth_basic`, which used to need the app sources directory. App 4.3.0 and earlier still need that directory. Thanks to @ClipxPT for the question.

### Fixed
- **Fewer "new device login" alerts in the Fermax Blue app (#207)** — the app warned the account owner of a login from a new Android device every two days and on every Home Assistant restart. The integration now keeps its session going instead of logging in with the password again. It also stops turning its push registration off and back on at every restart or reload; only removing the integration turns it off. Thanks to @dnih82 for the report and the pointer to the cause.
- **The Do Not Disturb switch did nothing (#200)** — turning it on had no effect and it went back to off by itself a few minutes later. It works now, and it is renamed to "Mute calls in Home Assistant", which is what it does: Home Assistant stops getting the calls, like Do Not Disturb in the app does for one phone. The monitor and the other phones keep ringing; the monitor's own Do Not Disturb can only be set on the monitor. The entity id stays the same. If you have an automation that turns it on at night, Home Assistant will now miss the rings during those hours. Thanks to @azugaza for the report.
- **Switch camera on installations with two street panels (#185)** — the intercom refused the change during a live view. Switch camera now ends the current view and starts a new one on the other panel, so the picture pauses for a few seconds while it changes. If the intercom is still closing the previous view, it keeps trying for up to about 30 seconds; if it still can't, the camera stays off and the log says so. A doorbell call is never cut off by it. Installations with one panel work as before. Thanks to @dragners for finding the way and for the fix (#194).

## [1.1.1] - 2026-11-22

### Fixed
- **Monitors without WiFi that Fermax reports as disconnected keep working** — on some VEO monitors paired without WiFi the cloud answers "disconnected" although opening the door and the camera preview work. Every entity then showed as unavailable. They now stay available when the monitor is activated; the connection sensor still shows what Fermax reports. Thanks to @dragners (#189).

## [1.1.0] - 2026-11-22

### Added
- **Photo on ring** — a new per-device `switch.<name>_ring_photo` takes one picture of the visitor when the doorbell rings and leaves the call as soon as it has it, usually within a second or two, instead of staying for the whole ring like the ring preview does. The call is never answered. The picture becomes the last visitor photo and is saved to the media folder; no video is recorded. Off by default, only has an effect in `notify_only` mode, and the ring preview wins when both are on.

### Fixed
- **Photo on ring no longer hangs up a call someone is on** — if you opened the camera or answered in the second or two before the picture arrived, the call ended when the photo was saved. The photo is still saved, and the call now runs its normal length.
- **Switch camera, F1 and opening the door during a live view on installations whose doors belong to the street panel (#185)** — while the camera was showing, these went out addressed to the home unit and the intercom refused them ("Switch camera" always failed). They now go to whoever the live session named, the street panel in those installations. Nothing changes where the monitor has its own connection.

## [1.0.0] - 2026-11-11

First 1.0 release. Nothing breaks or needs changing when you update from 0.26: the number only says what has been true for a while, that entities, services and options are stable. From here a breaking change means a 2.0.

### Fixed
- **A new password entered after a failed start is used straight away** — in 0.26.0, when Fermax rejected the password while Home Assistant was starting, entering the new one said it was saved but the integration stayed in error until you reloaded it by hand or restarted. Reconfigure had the same problem on an integration that had not started. Both now reload it.
- **Re-authentication no longer leaves the integration stuck until a restart** — when the password was rejected while the integration was running, entering the new one could end in "failed to unload", which only a Home Assistant restart cleared. The same happened when reloading it or changing its options with no connection to Fermax.
- **A Fermax server error at login no longer asks for the password again** — only a rejected login does; anything else is retried like any other connection problem.
- **The auto-response audio file can be cleared** — emptying the field in the options put the previous file back, so the only way to turn it off was to point it at another file.
- **Debug logs no longer include the push token or the account e-mail** — some failed requests were logged with their full address, which carries both. They now log the error code only, so a debug log is safe to attach to an issue.
- **With several intercoms on one account, a ring goes to the intercom that was called** — every intercom heard the rings of the others, so the wrong doorbell could fire. A ring that doesn't name an intercom set up in Home Assistant still rings, as before. Tested on simulated rings only: it needs an account with two intercoms.
- **No double rings after a slow start with several intercoms** — when one intercom failed to load at startup, the push listener already started for another stayed on, and the retry added a second one.

## [0.26.0] - 2026-11-11

### Added
- **Switch the Fermax account from Reconfigure** (#173, thanks @mixtoism) — you can move the integration to another Fermax account, for example one invited from the Fermax Blue app just for Home Assistant, without removing it. The new account needs access to the same devices; entities keep their IDs, history and automations. Switching to an account that's already set up is refused.

### Changed
- **Reconfigure no longer asks for the password** unless you change the email: leave it empty to keep the current one.

### Fixed
- **Reconfigure and re-authentication keep reloading the integration on Home Assistant 2026.12** — saving them used a reload that Home Assistant 2026.12 stops allowing for integrations that also have options, so a new password or account could be saved without being used until the next restart. The integration now reloads itself when the account data changes. Saving Reconfigure without changing anything no longer reloads it.

## [0.25.3] - 2026-11-08

### Fixed
- **Camera preview on NOWIFI pairings** (#165) — on a home unit without WiFi, *Camera preview* never got an answer, because the request went to the home unit instead of the street panel. It now goes to the street panel on the unit's behalf, as the Fermax app does, the same way panel doors are opened. No extra requests to Fermax.

## [0.25.2] - 2026-11-07

### Fixed
- **Reopening the camera after a failed wake-up works again** — when the intercom woke up but the video didn't connect, opening the camera again in the next minute and a half didn't wake it a second time: it waited 40 seconds and gave up. Now it wakes the intercom again straight away.

## [0.25.1] - 2026-11-07

### Changed
- **Live video uses the official `aiortc` 1.16.0 and `pymediasoup` 1.5.0 again** — `aiortc` 1.16.0 accepts the `av 19` that Home Assistant 2026.10 and later ship, so the temporary `aiortc-fermax` and `pymediasoup-fermax` packages from 0.25.0 are no longer needed. Nothing changes in how live video works.

### Fixed
- **No burst of `failed to decode H264 frame` warnings when a call starts** — `aiortc` 1.16.0 logs the frames that arrive before the first keyframe from a different place, so the integration now quiets that one too, as it did before.

## [0.25.0] - 2026-10-21

### Changed
- **Live video works on Home Assistant 2026.10 out of the box** (#157) — Home Assistant now installs the live video libraries with the integration, from `aiortc-fermax` and `pymediasoup-fermax` (`aiortc` 1.15.0 and `pymediasoup` 1.5.0 republished to accept `av 19`). They are a stopgap until `aiortc` 1.16.0 is out. The *Live video is off* repair from earlier versions is cleared at startup.

### Removed
- **The *Install live video libraries without the av check* option** (#157) — the integration no longer installs packages itself; Home Assistant installs everything from the manifest. A leftover setting is ignored.

## [0.24.0] - 2026-10-20

### Added
- **Re-authenticate instead of retrying for ever** (#156) — when Fermax rejects the stored password (you changed it in the app), Home Assistant now shows a *Re-authenticate* prompt for the integration instead of retrying the setup in the background. **Reconfigure** in the integration menu changes the API and Firebase credentials without removing it.
- **A repair when live video can't be installed** (#156) — on Home Assistant versions where the live video libraries don't install (2026.10, see the README), *Settings → Repairs* says so and points to the option, instead of only a log line. It goes away by itself once live video installs.
- **New intercoms on the account show up by themselves** (#156) — the integration checks the account's pairings once a day and reloads when a new intercom appears. An intercom removed from the account can be deleted from its device page.
- **`quality_scale.yaml`** (#156) and README sections on known limitations, removal and how data is updated.

### Changed
- **Settings and diagnostics are grouped on the device page** (#156) — the notifications, photo caller and ring preview switches, the call mode and the stream duration are configuration entities; WiFi signal, status and connection are diagnostic entities. Entity ids don't change.
- **The *Open door* buttons are translated** — they were always "Open <door>" in English; they now follow Home Assistant's language. Entity ids don't change.
- **`send_audio` takes the intercom from `entity_id`** (#156) — with several intercoms the audio goes to the one you pick; without `entity_id` it goes to the intercom with a live session, as before. Its name and fields are translated.
- **The auto-response file must be inside the media folders** (#156) — the options dialog now checks it the same way `send_audio` does, and the field starts empty (auto-response off) instead of a placeholder path.

### Fixed
- **`send_audio` no longer fails after a reload** (#156) — the action kept the intercoms of the first setup, so after changing an option or reloading it always answered that no session was running.
- **Entities go unavailable when the Fermax cloud stops answering** (#156) — they kept showing the last values as current. The *Connection* sensor now reads *off* while the intercom is disconnected instead of going unavailable itself.
- **Less work on Home Assistant's event loop** (#156) — the snapshot badge, the wake-up progress picture (MJPEG and WebRTC), the audio mix of a recording and the clean-up of a failed recording run in worker threads, and the imaging and video libraries are loaded once at setup in a worker thread.
- **Reloading the integration no longer leaves things running** (#156) — background tasks belong to the entry and stop with it, a live session is closed on unload, the shared HTTP client is used instead of a new one per setup, and push and the API stay up when Home Assistant refuses to unload the platforms. Cancelling an MJPEG stream now stops it properly.
- **Diagnostics redact the remaining Firebase identifiers and the pairing name** (#156), which is often a home address.
- **Sending audio no longer stalls Home Assistant** (#154) — `fermax_blue.send_audio` and the auto-response decoded the whole audio file on Home Assistant's event loop, so a long file or a slow disk (SD card, network share) froze everything else while it ran. Decoding now runs in a worker thread, and so does creating the recordings folder when a session starts.
- **The integration loads even when Google refuses the push registration** (#150) — a `PHONE_REGISTRATION_ERROR` from Google during setup left the whole integration unloaded, although doors, camera and sensors work without push. It now loads with doorbell notifications off and tries the registration again every 15 minutes; turning the *Notifications* switch on tries it at once and says so if it still fails.

### Removed
- **The Home Assistant TTS fallback of `send_audio`** (#154) — when the built-in text-to-speech failed, `send_audio` tried `tts.google_translate_say` on a placeholder player and picked the newest file in `/config/tts/`, which never produced the message. A failed text message now raises the usual error straight away.

## [0.23.0] - 2026-10-12

### Added
- **The camera shows the intercom waking up** (#144) — while the intercom wakes, the waiting snapshot carries a progress bar with a percentage instead of sitting frozen with no sign of activity. It's drawn on the picture, so it shows in any camera card, the companion apps and a cast MJPEG stream. The bar turns red for a few seconds if the intercom can't be woken.
- **Send the camera to one screen or to all of them** (#146) — label your Cast screens (Nest Hub, Chromecast, a TV with Chromecast built-in) and the doorbell blueprint shows rings on every labelled screen, alongside the single display it already had. A new script blueprint sends the camera to the labelled screens from a dashboard button, waking the intercom first, and an optional dropdown picks one screen; another blueprint keeps that dropdown filled from the label. See the README, *Show the camera on a TV or a Nest Hub*.

### Fixed
- **A slow cloud no longer leaves the camera waiting on a still** (#143) — when the auto-on request took more than 10 s to answer, it was sent again; the first one had already woken the intercom, so the retry got a 409 and the viewer gave up while the session was starting. Commands that may already have reached the server are no longer repeated, and a slow auto-on keeps waiting for the intercom.
- **A screen that is off no longer holds back the doorbell announcement** (#146) — the doorbell blueprint cast first and announced afterwards, so a screen Cast couldn't reach delayed the announcement by about 30 s or stopped it. Casting, the announcement and the auto-response now run side by side, and the announcement uses the blueprint's language instead of always Spanish.

## [0.23.0-beta.1] - 2026-10-12

### Added
- **The camera shows the intercom waking up** (#144) — while the intercom wakes, the waiting snapshot carries a progress bar with a percentage instead of sitting frozen with no sign of activity. It's drawn on the picture, so it shows in any camera card, the companion apps and a cast MJPEG stream. The bar turns red for a few seconds if the intercom can't be woken.

### Fixed
- **A slow cloud no longer leaves the camera waiting on a still** (#143) — when the auto-on request took more than 10 s to answer, it was sent again; the first one had already woken the intercom, so the retry got a 409 and the viewer gave up while the session was starting. Commands that may already have reached the server are no longer repeated, and a slow auto-on keeps waiting for the intercom.

## [0.22.0] - 2026-10-09

### Added
- **Live video on Home Assistant 2026.10, opt-in** (#140) — a new option, *Install live video libraries without the av check*, installs the tested `aiortc` 1.15.0 and `pymediasoup` 1.5.0 without checking them against the `av 19` that 2026.10 ships. It runs again on every start where the normal install fails, so it comes back by itself after a Home Assistant update. Off by default; untick it once a compatible `aiortc` release is out. The setup warning and the camera error point to it.

### Fixed
- **Turning the camera on no longer says a restart installs live video when it can't** (#137) — on Home Assistant versions where the streaming libraries don't install (2026.10, see the README), the error told users to restart, which never helped. It now says a restart won't help, that everything else keeps working, and points to the option above.

## [0.21.2] - 2026-10-08

### Fixed
- **Turning the Notifications switch off sticks** (#132) — the listener watchdog took it for a crash and turned notifications back on about five minutes later.
- **Turning the Notifications switch on while it is on no longer opens a second push connection** (#132) — the previous one stayed connected in the background.
- **The push connection closes cleanly when Home Assistant stops** (#132) — it no longer outlives the shutdown with `Task could not be canceled ... FcmPushClient._listen()`, and the shutdown no longer logs `FCM listener is not running; restart scheduled`.
- **The Notifications switch shows `on` as soon as it is turned on** (#134) — it wrote its state while the push connection was still being set up and stayed `off` until the next poll. It also follows a connection that drops or comes back on its own without waiting for a poll.

## [0.21.1] - 2026-10-08

### Fixed
- **The camera reports `streaming` as soon as a call or preview starts** (#115) — it only changed on the next poll, so the camera usually stayed `idle` for the whole session and automations waiting for `streaming` timed out.

## [0.21.0] - 2026-10-07

### Added
- **The doorbell event says which panel rang** (#115) — every ring now carries a `door` attribute with the door key from the call push, unchanged (`GENERAL`, `ZERO`, `UNSUPPORTED`...). Installations with several panels on one monitor can run a different automation per panel. Rings without a key fire as before, without the attribute.

### Fixed
- **The integration loads on Home Assistant 2026.10** (#125) — 2026.10 ships `av 19`, and the latest `aiortc` (1.15.0) only accepts up to `av 17`. With `aiortc`/`pymediasoup` in the manifest their requirements could not be resolved and the whole integration failed to set up. They are now installed when the integration starts: if that fails, a warning says live video is unavailable and everything else (rings, doors, photos, F1, DND, call log) keeps working. Up to 2026.9 nothing changes. Live video returns after a restart, without updating the integration, once an `aiortc` release accepts `av 19`.

## [0.20.7] - 2026-10-06

### Changed
- **Push decryption no longer shared with other integrations** — the integration used to patch the push library's decrypt for the whole Home Assistant process, so another integration doing the same (Aegis for Ajax does) logged Fermax's push errors under its own name, and each one wrapped the other's patch. Fermax now decrypts its own pushes on its own push client and leaves the library untouched.

## [0.20.6] - 2026-10-06

### Fixed
- **Doorbell rings and the camera preview work again** (#117, #116) — the Fermax cloud now signs its push notifications, so their `crypto-key` header carries a second parameter (`dh=<key>; p256ecdsa=<key>`). The push library decoded both as one key and every push failed with `Invalid EC key`: no ring event, no call data, and the camera preview woke the intercom but never got the room to join. Only the `dh` parameter is used now, in whichever order the header lists them.

### Changed
- `httpx` and `Pillow` are no longer listed in the manifest requirements: Home Assistant ships both, and hassfest now rejects custom integrations that list them.

## [0.20.5] - 2026-09-27

### Fixed
- **WebRTC live view works when Home Assistant serves HTTPS itself** (#100) — go2rtc was pointed at `wss://127.0.0.1`, and a TLS certificate names Home Assistant's hostname, never the loopback address, so go2rtc aborted the handshake (`x509: cannot validate certificate for 127.0.0.1`) and the card stayed blank while the intercom woke up. With TLS on, the signaling address now uses the hostname from Home Assistant's network settings (internal URL first, then external; never the cloud URL). Installations without TLS, or with TLS but no hostname configured, keep `127.0.0.1`.
- **Talk-back from the WebRTC card no longer stalls on a black screen** (#98) — two viewers opening the camera together (a card with the microphone, a card retrying) each woke the intercom. The second wake-up was refused (`autoOn failed: 409`) or announced a second room that replaced the session still being set up, so the first one failed while answering (`Cannot handle answer in signaling state "closed"`) and could drop the reference to the new one: the card kept loading until a later retry. The intercom is now woken once for all viewers, a replaced session no longer undoes its successor, and an answer interrupted by the end of the session is not logged as an error.
- **The live view no longer freezes, or stays on *Loading*, once a call ends** (#98) — when the intercom hung up, the viewer switched from the panel's own video to a snapshot re-encoded by the integration. Those frames did not decode on the other side of go2rtc, and their timestamps went back to where the snapshot had stopped before the call, which a player reads as a jump of several hours ahead. The open card froze, and a card opened afterwards (a dashboard reload) received no picture at all until Home Assistant restarted. After a call the viewer now keeps showing the panel's last keyframe, on a timeline that only moves forward.
- **A card left open shows the next session live** (#98) — once a call ended, an open card stayed on the last picture for good: a ring or the camera preview button started a new session it never joined. It now switches to the next session on its own, without waking the intercom. That session is watched and listened to only: an open microphone never answers a call nobody chose to take; reopen the card with the microphone to talk.
- **No more endless `Error from stream worker` for the camera** (#100) — Home Assistant advertises HLS for every camera that goes through go2rtc, so opening the more-info dialog or a `camera_view: live` card could hand the `webrtc:` source to ffmpeg, which cannot open it and retried with growing backoff for the life of the instance (`Protocol not found`). The camera now declines to create an HLS stream; go2rtc reads the source directly, so the WebRTC view is unaffected.
- **The WebRTC card examples set `mode: webrtc`** (#100) — the card's default MSE mode cannot carry the intercom's OPUS audio and spun for ever without an error. The README example and the answer-from-your-phone dashboard now force WebRTC, which talk-back needs anyway.
- **The *Last opening* sensor shows the latest opening** (#106) — the opening registry was requested by device only, and the cloud answers that with an empty list for an account that shares an installation rather than owning it. The request now names the signed-in user, and for a shared installation also filters by that user's email, as the official app does. On a shared installation the sensor reports that account's own openings, which is what the app lists for it.
- ***Last opening* and *Last call* show your local time** (#106) — both sensors published the cloud's timestamp as plain text, so Home Assistant displayed the opening in UTC: two hours behind the app in Spain in summer. They are now timestamp sensors, which Home Assistant shows in your time zone (and as "x minutes ago" on dashboards). Templates that read the state get an ISO timestamp in UTC, as before for *Last opening*.

## [0.20.4] - 2026-09-24

### Fixed
- **Doorbell rings reach panel-linked pairings** (#97) — the ring event and the camera only listened for rings addressed to one of the pairing's door names, and the doors that 0.20.3 started reading from `panelAccessDoors` are named after the panel, not after the door key the intercom puts in the ring notification. On those installations the call arrived (the *Last call* sensor updated) but the doorbell event never fired, so ring automations and blueprints did nothing. Rings are now delivered per device, whatever door key they carry.

## [0.20.3] - 2026-09-23

### Fixed
- **Recordings play in browsers and on iOS** — since 0.20.0 the MP4 header described the stream of an encoder the muxer opened by itself (H264 level 3.0, different picture parameters) instead of the intercom's own video (level 5.1). FFmpeg-based players read the parameters repeated inside the video and played the files anyway, while browsers, the Home Assistant media browser and Apple devices decode from the header and showed a broken or empty video. The header now carries the intercom's parameters, and the last frame of a recording is no longer dropped. Recordings made with 0.20.0 to 0.20.2 keep the fault.
- **Doors of panel-linked pairings are found and open** (#97, #46) — some installations, typically a monitor paired without its own Wi-Fi subscription (`NOWIFI`), list their doors under `panelAccessDoors` instead of `accessDoorMap`. The integration only read the latter, so those accounts got no lock or open-door button and the CLI reported "No visible doors found!". Those doors are now discovered, and opening one is addressed to the panel on behalf of the paired unit (`directed-opendoor?unitId=…`), as the official app does. Pairings with `accessDoorMap` are unchanged.

## [0.20.2] - 2026-09-20

### Fixed
- **Live viewers get real-time video timestamps** — the intercom stamps its H264 frames on a 1 kHz clock while the codec advertises 90 kHz, and those stamps were forwarded as they came to go2rtc and the WebRTC cards, so a viewer saw frames marked 0.4 ms apart and audio/video sync was left to chance. The clock is now detected from the first frame gap of a session and rebased to 90 kHz for every consumer (viewers and the recording alike); a real 90 kHz panel is left untouched.
- **Old installs lose the stale `sensor.<name>_status`** — installs from before 2026-04-15 kept a status sensor that `_device_status` superseded, permanently unavailable and impossible to remove from the integration. It is now dropped from the entity registry at setup.

## [0.20.1] - 2026-09-20

### Fixed
- **Recordings play their video at real time** — the intercom stamps its H264 frames on a 1 kHz clock although the codec advertises 90 kHz, and the MP4 written since 0.20.0 trusted the advertised rate, so the video of a 90 s call played in one second and froze while the audio carried on. The frame timestamps are now scaled to the time the frames actually took to arrive, keeping the intercom's own spacing; a 30 s preview yields a 30 s video again. Recordings made with 0.20.0 keep the fault.

## [0.20.0] - 2026-09-20

### Added
- **Live view with sound and talk-back over WebRTC** (#80) — the camera now advertises a WebRTC stream served through Home Assistant's bundled go2rtc, so the standard camera cards and the companion apps play the live video together with the intercom's audio instead of the silent MJPEG. Opening the card while the intercom is idle wakes it, showing the last snapshot until the live picture arrives (a cold panel can take up to half a minute). A card that captures the microphone — for example the [WebRTC card](https://github.com/AlexxIT/WebRTC) with `media: video,audio,microphone` — sends the voice to the panel: the first microphone packet answers the call, exactly like the attend button in the app, and the session then lasts the conversation time the server allows (90 s by default) instead of the preview limit. The stock Home Assistant card plays video and audio only until core adds microphone support. Browsers and the companion apps only grant the microphone over HTTPS. The MJPEG stream, snapshots, recordings and the `send_audio` service are unchanged.
- **Switch camera button, and in-call routing for it and F1** (#74) — installations whose panel exposes more than one camera can now step through them from Home Assistant with the new `button.<name>_video_source`. The underlying call existed since the first release but no entity ever reached it. Both this action and the existing F1 button now follow the stream: while a live session is up they are addressed to that session (`/device/incall/changevideosource`, `/device/incall/f1`), exactly like door opening already did, and fall back to the standard endpoint if the in-call attempt fails. Translated into the ten supported languages.
- **Answer-from-your-phone dashboard and blueprint** — `blueprints/fermax_answer_dashboard.yaml` is a complete dashboard for the companion app (clock, live video with sound and a microphone button that answers the call, open door / F1 / switch camera, status), to paste into a new dashboard's raw configuration editor. `blueprints/fermax_doorbell_answer.yaml` sends a high-priority notification with the visitor's photo that opens that view when tapped and offers an *Open door* action that works without opening the app. The README explains the requirements: HTTPS and the WebRTC card from HACS with its own go2rtc.

### Changed
- **Live media keeps real-time pace on small boards** — the media sockets now use a 4 MB receive buffer and are read in bulk on every event-loop wake-up, and the JPEG encoding behind the MJPEG stream runs off the event loop. On a Raspberry Pi 4 with a WebRTC viewer connected, the intercom's audio used to arrive at about three quarters of real time and packets were dropped by the kernel under load; it now keeps pace with no drops.
- **WebRTC viewers get the intercom's own H264** — the video the panel sends is forwarded to go2rtc as it arrives instead of being decoded and encoded again. Delivery starts at the first keyframe, and the re-encoding path remains as a fallback.
- **Recordings keep the intercom's own video** — the MP4 is now written from the H264 the panel sends, with the call audio encoded alongside, instead of re-encoding a JPEG copy of every frame with `ffmpeg` when the call ends. Recordings are sharper (no JPEG generation in between), their duration matches the real call (frame timestamps are kept instead of assuming 25 fps), the audio starts where it started in the call, and saving is instant instead of a burst of encoding on a small board. `ffmpeg` is no longer used; the JPEG path only serves as a fallback when the encoded video cannot be captured.
- **Only keyframes are decoded unless someone is watching the MJPEG** — the still image, the visitor snapshot and the persisted preview only need a picture every keyframe, so the decoder and the JPEG encoder now skip the frames in between. Every frame is decoded again, from the next keyframe on, while an MJPEG client (`/api/camera_proxy_stream`, a card with `camera_view: live` on a Home Assistant version without WebRTC) is connected. On a Raspberry Pi 4 a live session now costs about a third of a core instead of 1.2 (measured with the panel's keyframe every ~2 s); a WebRTC viewer with microphone adds about 0.7 of a core, an MJPEG viewer about 0.4.
- **A WebRTC viewer no longer keeps the intercom awake** — when the session ends (the configured stream duration, or the 90 s conversation once answered) the card now keeps the last snapshot instead of hanging up, which made go2rtc redial and wake the intercom again for as long as the card stayed open. The call ends on its own, like in the app; close and reopen the card, or press the camera preview button, to watch again.
- **Failed actions now reach the user instead of only the log** — every button, the lock, the camera's live view and the `fermax_blue.send_audio` service used to swallow failures behind an `ERROR` line nobody sees: the press looked successful and nothing happened. They now raise, with messages translated into the ten supported languages. Preconditions the user can fix (switching camera or sending audio with no live session, `send_audio` without a file or message, a path outside the allowed media folders) raise `ServiceValidationError`; failures coming from the intercom or the API raise `HomeAssistantError`. Automations calling these actions now fail loudly instead of silently doing nothing — add `continue_on_error: true` to keep the previous behaviour.

### Fixed
- **Switching camera keeps the video** (#74) — the panel answers a source change by tearing the current room down and announcing a new one over push, but only `Autoon` and `Call` notifications started a stream, so the camera went idle a second after switching and the new view never appeared. `ChangeVideoSource` pushes now start a session for the room they carry, like auto-on does.
- **Talking from a WebRTC viewer keeps the call for the conversation time** — a session woken by opening the card is answered from the start, and the stop timer was only extended to the 90 s conversation time when a listen-only session got answered later, so a viewer who opened the microphone was still cut off at the configured stream duration (30 s by default). The timer now follows the conversation time whenever the microphone connects.
- **A call that ends is saved once** — the local stop timer and the server's hang-up arrive within a second of each other at the end of an answered call, and both stopped the session, so the recording was written twice and the log repeated the shutdown. Stopping is now idempotent.
- **Credential extraction picks the right file** (#71) — the app sources can contain several files with the same name (library modules ship their own), and `scripts/extract_credentials.py` read whichever one the directory walk happened to yield first. When that was not the Fermax one, the run ended with `fermax_auth_basic` empty even though the credentials were right there. The script now selects the file that holds the OAuth client, and falls back to one carrying URLs so the environment endpoints are still detected.
- **An unverified `Basic` literal is no longer reported as a credential** (#71) — run against a bare `.apk`, the script fell back to a generic string scan, found some `Basic` literal in the binary and reported `8/8 credentials found` / `All credentials found`, writing it to `credentials.json` behind a warning that was easy to miss. Verified against app 4.4.0: that header is not the OAuth client, and the login endpoint answers `401 invalid_client` for it while the one read from the app sources is accepted. The scan result is now named and explained but never counted as found nor saved, so the run reports `fermax_auth_basic` as missing and points at the sources route.
- **A failed OAuth extraction now says what it found** — instead of a bare `Not found or decryption failed`, the script reports which of the files it needs were found in the sources directory and which were not. This distinguishes a new app layout from the much more common case of running the script against the app package instead of the sources directory.

## [0.19.1] - 2026-08-20

### Fixed
- **Declared minimum Home Assistant version corrected to 2025.12** (#63) — the integration's video stack (`aiortc>=1.15.0`) needs `av>=14`, but Home Assistant Core pins `av==13.1.0` up to 2025.11, so on those versions the dependencies cannot resolve and adding the integration fails with a 500 error. `hacs.json` declared 2025.2.0 as the minimum, letting HACS install the integration on cores where it cannot work; it now declares 2025.12.0 (the first release shipping `av==16.0.1`), so HACS reports the incompatibility upfront instead. No runtime changes.

## [0.19.0] - 2026-08-07

### Added
- **Still previews are stamped with a SNAPSHOT badge** (#51) — after a stream ends, and when a doorbell ring fetches the visitor photo, the camera keeps showing a static frame; that preview now carries a `SNAPSHOT HH:MM:SS` badge so it is not mistaken for live video. Only the preview is stamped: the copies saved to `/media` and the frame persisted for restarts stay clean, so a preview restored after a Home Assistant restart never shows a stale timestamp from a previous session. Contributed by @RazorMeister.
- **Credential extraction supports app 4.3.4+** (#52) — newer app builds store the OAuth credentials as plain text instead of the encrypted values of 4.3.0, so `scripts/extract_credentials.py` fell through to a generic scan that could pick up a telemetry header instead (the failure mode behind #33). The script now reads the plain-text values directly and skips `Basic` headers that belong to tracing/monitoring.

### Fixed
- **LIVE badge no longer shows a placeholder box** (#51) — the recording indicator dot (`●`) has no glyph in the only font available inside the Home Assistant container, so the live overlay rendered a tofu box (`□`). The dot is now drawn as a shape, and the badge background is sized to its text instead of a fixed width. Contributed by @RazorMeister.

## [0.18.0] - 2026-07-31

### Added
- **Live preview on ring, without answering the call** (#45) — a new per-device `switch.<name>_ring_preview` starts a receive-only video stream when the doorbell rings, so the camera shows the current visitor within a few seconds while the panel keeps ringing. The call is never answered and no audio is sent or received, mirroring the preview screen the official app shows before attending. Until now live video on ring required `record` or `auto_respond` call mode, both of which answer the call. The switch is **off by default** (no behavior change unless enabled) and only has an effect in `notify_only` mode. The stream stops after the configured stream duration, capped by the server-side preview limit carried in the push payload (~29 s) — a longer `stream_duration` would otherwise leave the entities reporting a live stream after the server had already torn it down. Note that, like any stream session, the preview is recorded to the media folder (subject to the retention setting) and updates the last visitor photo, so every ring leaves a snapshot without answering. Contributed by @kiosion.

### Changed
- **Stream duration and call mode now survive a restart** (#45) — both entities reset to their defaults on every Home Assistant restart; they now restore their last value via `RestoreEntity`, like the new ring preview switch.

### Fixed
- **Opening a door during an active stream falls back to the standard endpoint** (#45) — if the in-call endpoint (`POST /device/incall/opendoor`) fails, the open-door command now retries the regular endpoint instead of reporting a failure, which matters on panel variants that behave differently during an unattended preview.

## [0.17.1] - 2026-07-18

### Fixed
- **Email addresses no longer stored in clear text by the recorder** (#42) — the `last_opening` sensor exposed the opener's full email (`user`) and `guest_email` in its entity attributes, so full addresses were persisted in the recorder database and shown in logbook, dashboards, and exports. Both attributes are now partially redacted (`john.doe@example.com` → `j***e@e***.com`); non-email display names pass through unchanged. **Note:** automations or template sensors comparing the full email in these attributes need updating to the redacted format.

## [0.17.0] - 2026-07-18

### Changed
- **Live video restored on Home Assistant 2026.7+** (#38) — `aiortc` 1.15.0 supports `av>=14,<18`, compatible with the `av==17.0.1` shipped by HA 2026.7+, so the live-video dependencies are hard requirements again: `pymediasoup>=1.5.0` and `aiortc>=1.15.0` are back in the manifest and installed automatically — no manual `pip install` needed on any supported HA version. The v0.16.8 availability guards remain as defense in depth: installs that upgraded while the deps were optional keep working (a restart lets HA install the requirements), and everything except live video continues to work if they are ever missing (#39).

## [0.16.8] - 2026-07-07

### Fixed
- **Integration loads again on Home Assistant 2026.7+** (#34) — HA 2026.7 ships `av>=17`, and no release of `aiortc` (a `pymediasoup` dependency) supports it yet, so the required `pymediasoup` package became uninstallable and the whole integration failed to set up. The live-video dependencies are now optional: they are no longer listed in the manifest requirements, and every stream entry point checks their availability first — `start_camera_preview()` skips the auto-on request entirely (the physical intercom is never woken up for a stream that cannot start), FCM-triggered stream starts are ignored with a WARNING, and turning the camera on logs a clear per-entity message. Everything except live video/audio keeps working: doorbell detection, door opening, visitor photo, F1, call guard, DND, photo caller, and call history. On HA ≤ 2026.6 live video can be restored by installing `pymediasoup` manually (see README); the hard requirement will return once `aiortc` supports `av>=17`. Contributed by @kikorr (#35).

## [0.16.7] - 2026-06-19

### Fixed
- **FCM listener no longer dies in a reconnect loop on an undecryptable push** (#25) — after the #21 padding fix, a malformed `crypto-key` (`dh=`) value that decodes to an invalid P-256 point made `http_ece` raise `ValueError: Invalid EC key`, which (like any decrypt error) propagated to the upstream `_listen` catch-all and shut the client down. Because the crash happened before the message was acknowledged, MCS redelivered the same poisoned message on every reconnect — an endless crash/restart loop with no notifications. The per-message decrypt is now isolated: any decode/decrypt failure is logged and that single message is skipped (empty payload) so the upstream handler acks it and the listener stays alive to process the next push.

## [0.16.6] - 2026-06-18

### Fixed
- **FCM client no longer shuts down on a malformed push** (#21) — some Fermax FCM data messages carry a `crypto-key`/`encryption` header whose base64 value is not a multiple of 4. Upstream `firebase-messaging` pads the stored key material before decoding but not these per-message headers, so `urlsafe_b64decode` raised `binascii.Error: Incorrect padding` inside the `_listen` loop; the library's catch-all then shut the whole `FcmPushClient` down, taking push notifications offline until the watchdog restarted it (and re-killing it if the message was redelivered). The integration now right-pads both headers before the upstream decrypt runs, so the affected messages decrypt normally instead of crashing the listener.

## [0.16.5] - 2026-06-15

### Fixed
- **Signaling URL domain validation** — the `SocketUrl` delivered in FCM push notifications was used directly to open the WebSocket signaling connection. A compromised or spoofed push could redirect the connection to an attacker-controlled signaling server, exposing OAuth and FCM tokens. Signaling URLs are now validated against `*.fermax.io` (covers all known Fermax environments: pro, devel, staging, SIS); untrusted URLs are logged and replaced with the default signaling URL. Contributed by @aitoraznar (#18).
- **FCM watchdog observability** (#16) — follow-up to the reconnect-storm hardening in 0.16.4, no behavior changes to the restart state machine:
  - The "FCM listener is not running; restart scheduled" message is now logged at INFO instead of WARNING. `is_started()` is also False during seconds-long transient states (socket resets, initial connection), so a watchdog tick landing inside one produced a recurring, alarming WARNING that the next healthy tick silently cleared. WARNING is now reserved for the restart actually firing.
  - `ensure_running()` catches all exceptions around the restart (not just connection errors) and logs them with traceback. Previously, errors raised by the `register()` path (e.g. HTTP or validation errors) escaped the catch and were silently discarded by the watchdog's `return_exceptions=True` gather — a failed restart attempt left no log line at all.
  - `ensure_running()` now returns the success of the start call instead of `is_started` (which is usually still False while the freshly restarted client is connecting), matching its documented contract.
  - The traceback rate-limit filter no longer consumes throttle budget on records carrying `exc_info=(None, None, None)` (produced by `exc_info=True` outside an `except` block) — such records have no traceback to strip and now pass through untouched.

### Added
- **Dependabot** — weekly automated dependency update PRs for the Python dev toolchain and GitHub Actions (#18).

## [0.16.4] - 2026-06-11

### Fixed
- **Config flow could not render on recent Home Assistant versions** (#8, #9, #10, #11) — the credentials form schema used a custom callable HTTPS validator that `voluptuous_serialize` cannot convert (`ValueError: Unable to convert schema: <function _https_url ...>`), blocking login entirely. URL fields are now plain strings in the form schema and HTTPS validation runs after submit, returning a translated `invalid_url` error (all 10 languages). Contributed by @pespinel (#7).
- **Phantom doorbell ring on Home Assistant restart** — event entities (doorbell ring, door opened, camera on) inherited their availability from the device `connection_state`. A transient intercom disconnect, or the brief window during an HA restart, flapped them to `unavailable` and back; on recovery the `EventEntity` restores its last event (e.g. `ring`) and HA fires state triggers, so automations watching the doorbell ran with no FCM message involved. Event availability is now decoupled from connectivity (events are momentary historical markers), eliminating the flap. Real events still fire normally.
- **Hardened the FCM push client against firebase-messaging reconnect storms** (#12) — a poisoned `StreamReader` in the upstream `_listen` loop re-raises the same exception object every iteration, growing its traceback while `logging.exception` formats it inside the HA event loop; on Python 3.14 this is quadratic and pegs the core until the Supervisor watchdog kills HA.
  - A `logging.Filter` on the `firebase_messaging.fcmpushclient` logger now strips `exc_info` after 3 tracebacks per 5-minute window (records are kept as one-liners), defusing the CPU bomb even while the upstream loop spins.
  - `FcmPushClientConfig.abort_on_sequential_error_count` is back to a bounded value (3) so the client gives up instead of spinning; the watchdog restarts it with a delayed, doubling backoff (5 → 15 min cap) that resets once the listener is healthy again. A persistent server-side failure now means "push down for a while" instead of a crash loop.
- **OAuth authentication diagnostics** — non-JSON responses, HTTP errors, OAuth error payloads, and missing `access_token` are now handled explicitly with safe, redacted log messages; `invalid_client` errors point to the OAuth Basic header instead of the user's email/password (#7).
- **Credential extraction** — `scripts/extract_credentials.py` ignores unrelated `Basic` headers from tracing/telemetry and generates the OAuth header from the app's OAuth client id and secret, detecting the production environment; extracted secrets are redacted in console output (#7).

## [0.16.3] - 2026-05-04

### Fixed
- **FCM listener no longer reconnects after 3 sequential transport errors** — the upstream `firebase_messaging` client used to abort its receiver and never reconnect, leaving the doorbell camera black: `auto_on` answered `call_starting` but the push carrying the signaling payload never arrived (#3).
  - `FcmPushClient` now uses `FcmPushClientConfig(abort_on_sequential_error_count=None)` so the library keeps retrying with its own backoff.
  - A 60s watchdog (`async_track_time_interval`) revives the listener if `is_started` flips to False; `ensure_running()` is serialised by an `asyncio.Lock` so overlapping ticks cannot spawn parallel `FcmPushClient` instances.
  - The notification grace period is intentionally not re-armed on revival — the existing `_processed_notifications` dedup deque already filters re-deliveries, and re-arming the blackout could drop a real doorbell ring landing during the window.

## [0.16.2] - 2026-04-23

### Fixed
- **Signaling URL security** — default URL upgraded to HTTPS; insecure `http://`/`ws://` URLs from push notifications are auto-upgraded to `https://`/`wss://`
- **send_audio path validation** — audio file paths are now validated against HA media directories, preventing arbitrary file reads
- **Config flow URL validation** — API and auth URLs now enforce HTTPS scheme via `vol.Url()` + scheme check
- **TTS event loop blocking** — `gTTS.save()` and fallback glob operations moved to `asyncio.to_thread()` to avoid freezing the HA event loop
- **Notification dedup** — replaced unordered `set` with `deque(maxlen=100)` to preserve insertion order and reliably evict oldest entries
- **ConfigEntryNotReady** — transient auth/network failures during setup now raise `ConfigEntryNotReady` instead of crashing, enabling automatic retry
- **Blocking I/O in async context** — `storage_path.mkdir()`, `recordings_dir.mkdir()`, and `media_source.async_resolve_media()` file checks moved to executor
- **Deprecated asyncio API** — replaced `asyncio.get_event_loop()` with `asyncio.get_running_loop()` in socket.io handler
- **Hardcoded `/media/` paths** — coordinator and streaming now use `hass.config.media_dirs` consistently
- **TTS temp file leak** — generated TTS files are cleaned up after use
- **Recording cleanup** — no longer blocks HA startup, runs as background task
- **dispatcher_send → async_dispatcher_send** — all signal dispatches use the async variant

### Changed
- **pymediasoup patch deferred** — heavy `pymediasoup`/`aiortc` imports now happen on first stream start, not at module load time
- **Sensor icons via icons.json** — removed redundant `_attr_icon` from sensor descriptors, icons.json is now the single source of truth
- **Camera icon** — added `mdi:doorbell-video` for the camera entity in `icons.json`
- **subprocess.run** — explicit `shell=False` for ffmpeg recording calls

## [0.16.1] - 2026-04-16

### Added
- **MediaSource** — doorbell photos and video recordings browsable in HA media browser, sorted newest-first with path traversal protection

## [0.16.0] - 2026-04-15

### Added
- **Descriptor-based entities** — sensors and binary sensors use `SensorTypeInfo`/`BinarySensorTypeInfo` frozen dataclasses for cleaner, data-driven entity creation
- **Optimistic state** for DnD and PhotoCaller switches — UI updates instantly before API confirmation
- **`icons.json`** — state-aware icons for all entity types (switches change icon on/off, lock changes locked/unlocked, etc.)
- **Vulture dead code analysis** in CI and `make deadcode` target
- **Coverage threshold** (`--cov-fail-under=40`) enforced in CI
- **GitHub issue templates** — structured bug report (with FCM status, diagnostics fields) and feature request

### Changed
- **Ruff rules expanded** — added isort (I), naming (N), pyupgrade (UP), bugbear (B), builtins-shadow (A), simplification (SIM), type-checking (TCH)
- **API models frozen** — all 6 dataclasses in `api.py` use `@dataclass(frozen=True)` for immutability
- **Diagnostics rewritten** with `async_redact_data()`, operational data (listener status, stream state, FCM token redacted)
- **Coordinator** uses `dataclasses.replace()` instead of manual `DeviceInfo` reconstruction

## [0.15.4] - 2026-04-15

### Fixed
- **FCM credentials** now stored via HA Store API (`.storage/`) instead of plaintext files, with non-blocking async save from sync callbacks
- **Password field** masked in config flow UI using `TextSelectorType.PASSWORD`
- **Token access** — new public `get_access_token()` method with auto-reauthentication replaces direct `_access_token` access
- **Log redaction** — recursive `_redact_notification()` masks sensitive tokens (`FermaxToken`, `fermaxOauthToken`, etc.) at all nesting levels in logs
- **Recording cleanup** uses `hass.config.media_dirs` for portable media path and runs filesystem ops off the event loop via `asyncio.to_thread()`
- **Config migration v1→v2** — auto-promotes entries that already have all required fields; shows clear error for entries that genuinely need re-setup
- **Phantom doorbell ring on reload** — 10-second grace period after FCM listener startup ignores re-delivered notifications; start time set before listener to prevent race condition
- **Temp file security** — `tempfile.mkstemp()` with atomic write+close via fd, eliminating TOCTOU race in recording mux
- **CI workflow permissions** — added `permissions: contents: read` to GitHub Actions workflow

### Fixed (scripts)
- `extract_credentials.py` — regex end-anchor fix captures PRO environment arrays after `NoWhenBranch` throw; local Byte variable resolution replaces hardcoded heuristics; Android `strings.xml` parsing for app sources directories; `base_url` derivation from `auth_url`

## [0.15.0] - 2026-04-09

### Added
- **Call photo persistence** — visitor photos from the Fermax API are now saved to `/media/fermax_recordings/` as JPEG files alongside video recordings. Photos follow the same retention policy and auto-cleanup as MP4 recordings

## [0.14.2] - 2026-04-08

### Fixed
- DND switch showing "unknown" — now fetches DND status from API on each poll
- Camera image appearing blank after page reload — force state update on entity registration so HA knows image is available immediately

## [0.14.1] - 2026-04-08

### Fixed
- Last camera frame not persisted after stream auto-stop — frame was lost because the session was cleared before saving

## [0.14.0] - 2026-04-07

### Added
- **Stream duration control** — new slider entity on the device (10s–120s, default 30s). Stream auto-stops after the configured duration
- Translations for the stream duration entity in all 10 languages

## [0.13.0] - 2026-04-07

### Added
- **Call mode selector** — new select entity on the device with three modes:
  - **Notify only** — doorbell ring triggers events and notifications, no video or recording
  - **Record** — automatically starts video stream and records with audio when someone rings
  - **Auto-respond** — records + sends pre-configured audio file through the intercom speaker
- Translations for the call mode entity in all 10 supported languages

### Changed
- Auto-response toggle removed from integration options (replaced by the device-level call mode selector)
- Dashboard card template updated with record button and cast-to-display button

## [0.12.1] - 2026-04-06

### Fixed
- Camera preview (Autoon) was blocked when auto-response was disabled — now always starts the stream for camera preview regardless of auto-response setting

## [0.12.0] - 2026-04-06

### Changed
- **User-provided credentials** — all API and Firebase credentials must now be provided during setup. No credentials are shipped in the integration code
- Config flow now has two steps: login (email/password) + credentials (API URLs, Firebase keys)
- Removed all obfuscated/hardcoded credential constants from `const.py`

### Added
- `scripts/extract_credentials.py` — extracts Firebase credentials from the app package and reads the OAuth credentials from the app sources
- `credentials.example.json` template for reference
- `make extract-credentials APK=<path>` Makefile target
- Comprehensive documentation on how to obtain credentials, including community sources for the OAuth client
- Acknowledgments section crediting the open-source Fermax community
- Translations for the credentials step in all 10 supported languages

## [0.11.0] - 2026-04-06

### Changed
- **Auto-responder as gate** — when auto-response is disabled, doorbell rings only trigger notifications without starting video stream or interacting with the intercom
- **Hot-reload options** — toggling auto-response no longer causes a full integration reload, preventing false doorbell notifications
- Duplicate FCM notification filtering on reconnect

### Fixed
- False doorbell notifications triggered when changing integration options (entity re-creation during reload fired automation triggers)

## [0.10.0] - 2026-04-06

### Added
- **Mixed audio recording** — Recordings now include both received audio (intercom/street) and sent audio (your voice/TTS) mixed into a single track

### Changed
- `send_audio()` rewritten with direct PyAV decoding + resampling (replaces MediaPlayer), feeds 960-sample chunks to switchable track
- Sent audio PCM captured directly from numpy arrays for reliable recording mix
- Sent audio (48kHz) downsampled to match received audio sample rate before mixing

## [0.9.0] - 2026-04-06

### Added
- **Call recording** — Every video stream session is automatically recorded to MP4 (video + intercom audio) in `/config/media/fermax_recordings/`
- **Auto-cleanup** — Recordings older than the retention period are automatically deleted (default: 10 days, configurable in options)
- **Auto-response on doorbell** — Configurable in options: when enabled, plays a pre-recorded audio file through the intercom speaker when someone rings
- **`fermax_blue.send_audio` service** — Send audio file (WAV/MP3) or TTS text to the intercom during an active stream
- **Cast doorbell blueprint** — Show camera on Google Nest Hub + announce on speakers when doorbell rings (`blueprints/fermax_cast_doorbell.yaml`)
- **Options flow expanded** — Recording retention (days), auto-response toggle, audio file path
- Two-way audio via mediasoup sendTransport (PCMA codec, patched pymediasoup channels bug)
- Intercom audio consumer for recording the visitor's voice
- New dependency: `gTTS>=2.5.0` for text-to-speech

### Fixed
- pymediasoup `canProduce("audio")=False` bug: `channels=None` vs `channels=1` normalization patch
- Options flow: removed manual config_entry assignment (HA sets it automatically)
- Blueprint: robust null/empty checks for optional inputs
- Blueprint: use `tts.google_translate_say` with correct field names

### Changed
- Dashboard card updated: audio send button, events row, recordings link
- Separate event entities for doorbell, door opened, camera on

## [0.8.0] - 2026-04-06

### Added
- **Two-way audio** — Send audio to the intercom speaker during an active video stream
  - Service `fermax_blue.send_audio` accepts an audio file (WAV/MP3/OGG) or a text message
  - Text messages are converted to speech via Google TTS (`gTTS`)
  - Useful for automations: "when doorbell rings, say 'I'll be right down'"
- SendTransport and audio producer via mediasoup for real-time audio delivery
- New dependency: `gTTS>=2.5.0` for text-to-speech

## [0.7.0] - 2026-04-06

### Added
- **Separate event entities** — Doorbell, door opened, and camera preview are now 3 independent event entities with distinct icons and history, instead of a single entity with mixed event types
- Door opened event fires when door is successfully opened
- Camera preview event fires when live stream starts

### Changed
- Event history now clearly shows each event type separately

## [0.6.1] - 2026-04-06

### Fixed
- Remove dead code: unused OAUTH_TIMEOUT, _pairings cache, _last_divert_response, mock_pairing fixture
- Verified with vulture (dead code detector) — no remaining dead code at 80% confidence

## [0.6.0] - 2026-04-06

### Added
- **Open door during active stream** — Door can now be opened while viewing the camera. Uses the in-call API endpoint (`/device/incall/opendoor`) automatically when a stream session is active, falling back to the standard endpoint otherwise
- **LIVE indicator overlay** — Red `● LIVE HH:MM:SS` badge on stream frames so you can always distinguish live video from a static preview
- 84 unit tests (up from 82)

## [0.5.0] - 2026-04-05

### Added
- **Call history sensor** — `sensor.last_call` shows timestamp of last doorbell ring/call with attributes: call_id, answered, photo_id, recent_calls count
- **Dashboard card template** — Ready-to-use Lovelace card in `blueprints/fermax_dashboard_card.yaml`
- **Doorbell notification blueprint** — Automation blueprint with optional camera snapshot in `blueprints/fermax_doorbell_notification.yaml`
- Call log fetched on every coordinator poll (reuses existing API endpoint)
- **10 language translations** — English, Spanish, French, Italian, Portuguese, German, Polish, Turkish, Dutch, Arabic (covering all Fermax markets)

### Changed
- 82 unit tests (up from 79)
- README rewritten: dashboard card section, blueprint docs, updated entity table, fixed How It Works section

## [0.4.3] - 2026-04-05

### Fixed
- **Camera preview after restart** — Last stream frame is persisted to disk and loaded on HA startup, so the camera card always shows the most recent image
- **Camera 503 error** — HA requires `is_on=True` to serve images; now returns True whenever a saved frame exists
- **Live stream in card** — Dynamic `is_streaming` property auto-switches the card between static preview and live MJPEG when stream starts/stops
- **Video streaming not starting** — FCM notification data nested under `data` key, use `FermaxToken` from push for signaling auth
- **Door entities** — Create buttons/locks for all doors regardless of `visible` flag (unreliable on some installations)
- **Opening history** — Correct API response field (`openDoorRegistry` not `entries`), fetch during polling
- **H264 decode warnings** — Suppressed expected warnings before first keyframe
- **ICE transport teardown** — Clean shutdown avoids `RTCIceTransport is closed` errors

### Changed
- Camera entity created for all devices (no longer requires `photocaller=True`)
- Opening history fetched on every coordinator poll (1 API call)

## [0.4.2] - 2026-04-05

### Fixed
- **Video streaming not starting** — FCM notification data is nested under `data` key; coordinator now extracts `RoomId`, `SocketUrl`, `FermaxToken` correctly
- **FermaxToken for signaling** — Use device JWT from push notification instead of user OAuth token for Socket.IO authentication
- **Door buttons/locks missing** — Create entities for all doors regardless of `visible` flag from API (flag is unreliable on some installations)
- **AccessDoorKey field name** — Handle both `AccessDoorKey` and `accessDoorKey` in notification data

## [0.4.1] - 2026-04-05

### Fixed
- **SSL blocking call warning** — Use HA's `create_async_httpx_client` / `get_async_client` helpers instead of creating `httpx.AsyncClient` directly, which triggered `Detected blocking call to load_verify_locations` on the event loop
- **`av==13.1.0` dependency conflict** — Removed pinned `av` version from requirements; it's a transitive dependency of pymediasoup/aiortc and conflicts with HA's bundled version on Python 3.14

### Added
- **Hassfest validation** in CI — Official HA integration validator now runs on every push/PR
- API client now accepts an injected `httpx.AsyncClient` for proper HA integration; falls back to creating its own for standalone usage (CLI, tests)

## [0.4.0] - 2026-04-05

### Added
- **Live video streaming** — Real-time MJPEG video from the intercom camera via mediasoup/WebRTC
  - Camera entity now serves live frames when preview is active (~720x480, ~10fps)
  - Full pipeline: auto-on → FCM push → Socket.IO signaling → mediasoup consume → JPEG frames
  - Camera `turn_on` starts live stream, `turn_off` stops it
  - Automatic stream teardown on call end or timeout
- **E2E streaming test script** — `scripts/test_streaming.py` for local validation

### Fixed
- FCM push notifications not received: missing `bundle_id` (`com.fermax.blue.app`) in Firebase config
- FCM token type: use FCM v2 registration token instead of legacy GCM token
- Signaling protocol: correct field names (`fermaxOauthToken`, `appToken`, `protocolVersion`)
- Token registration: use the v1 endpoint, as the app does, and handle 409 conflict
- DND status API: handle bare boolean response (not always dict)
- mediasoup consume: parse RTP capabilities from JSON string to dict for Socket.IO
- Stale push notification filtering based on RoomId timestamp

### Changed
- `notification.py`: prefer FCM v2 registration token over legacy GCM token
- `streaming.py`: full rewrite integrating pymediasoup + aiortc for actual video frame capture
- `camera.py`: `async_camera_image` returns live frames when streaming, MJPEG stream support
- `coordinator.py`: automatic stream session management on push notification with RoomId
- New dependencies: `pymediasoup>=1.1.0`, `Pillow>=10.0.0`, `av==13.1.0`

## [0.3.1] - 2026-04-05

### Fixed
- Resolve mypy `no-any-return` errors in API client (`_api_request`, `get_dnd_status`)
- Fix `RuntimeError: Frame helper not set up` in coordinator tests on Python 3.13

### Added
- Pre-push git hook replicating full CI pipeline locally (`make pre-push`)
- Interactive CLI tester for local API testing (`make cli`)

## [0.3.0] - 2026-04-05

### Added
- **Do Not Disturb switch** — Toggle DND mode per device via `/notification/api/v1/mutedevice/me`
- **Photo caller switch** — Enable/disable automatic photo capture on doorbell ring via `/deviceaction/api/v1/{id}/photocaller`
- **F1 auxiliary button** — Trigger the F1 function on the intercom panel
- **Call guard button** — Call the building's guard/janitor from HA
- **Doorbell event entity** — Semantic `event.doorbell` replaces the binary_sensor doorbell for richer automations
- **Last door opening sensor** — Shows timestamp of last opening with extra attributes (user, door, guest)
- **Notification acknowledgement** — Automatically ACK call and info push notifications for improved reliability
- **Opening history API** — Fetch door opening registry from `/rexistro/api/v1/opendoorregistry`
- **Diagnostics support** — Config entry diagnostics with redacted credentials for troubleshooting
- **Options flow** — Configure polling interval (1–30 minutes) from the integration settings
- **Entity availability** — All entities become unavailable when the intercom is disconnected
- **API retry logic** — Exponential backoff (1s/2s/4s) on transient errors (5xx, connection, timeout)
- **Interactive CLI tester** — `make cli` to test all API features locally in Docker without HA
- 79 unit tests across API, coordinator, entity, and diagnostics layers

### Changed
- Doorbell detection migrated from `binary_sensor` to `event` platform (more semantic, better automations)
- API client now uses unified `_api_request` with retry for GET/POST/PUT
- Coordinator accepts configurable `scan_interval` from options flow
- Makefile fixed: Docker commands now work correctly with proper quoting

### Removed
- `binary_sensor.doorbell` — replaced by `event.doorbell` (see migration note below)

### Migration from v0.2.0
- The `binary_sensor.<name>_doorbell` entity is removed. Use the new `event.<name>_doorbell` entity instead.
- Automations using `binary_sensor.doorbell` state changes should be updated to use event triggers:
  ```yaml
  trigger:
    - platform: state
      entity_id: event.fermax_your_home_doorbell
      attribute: event_type
  ```

## [0.2.0] - 2026-04-05

### Added
- Camera preview (auto-on): view intercom camera on demand without a doorbell ring
- Camera preview button entity (`button.camera_preview`)
- Camera entity supports `turn_on` to trigger auto-on
- Video source change API support
- Docker-based development tooling (`make check/lint/format/typecheck/test`)
- Comprehensive ruff linting (16 rule categories) and mypy type checking in CI
- 36 unit tests across 8 test classes

### Fixed
- Critical: `@callback` on async shutdown handler prevented cleanup on HA stop
- API client leak on setup failure and config flow validation
- Use `async_call_later` for all timed tasks (doorbell reset, auto-lock, camera timeout) instead of untracked background coroutines
- Proper error handling with `UpdateFailed` in coordinator
- Log exceptions instead of silently swallowing them
- WiFi signal sensor: removed invalid device_class for "bars" unit

### Changed
- Optimize API calls: call log/photos only fetched after doorbell ring (was every 5 min)
- Camera auto-deactivates after 90 seconds (matching app behavior)
- Door auto-locks after 5 seconds using cancellable timer
- Removed duplicate CONF constants from const.py

## [0.1.1] - 2026-04-04

### Fixed
- Resolve blocking I/O warnings in HA event loop (SSL cert loading, file reads)
- Use persistent HTTP client instead of creating one per request
- Use `asyncio.to_thread` for credential file I/O operations
- Properly close HTTP client on integration unload

### Changed
- Switch to Fermax notification API v2 for push token registration
- Add dedicated user setup guide for doorbell notifications

## [0.1.0] - 2026-04-03

### Added
- Initial release
- Fermax Blue API client with OAuth authentication
- Firebase Cloud Messaging for real-time doorbell notifications
- Door opening via lock entity and button
- Visitor camera (last photo from photocaller)
- Connection status binary sensor
- Doorbell ring binary sensor (auto-resets after 30s)
- WiFi signal strength sensor
- Device status sensor
- Notification enable/disable switch
- Config flow for UI-based setup
- English translations
- HACS compatibility
