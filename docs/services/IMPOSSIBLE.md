# IMPOSSIBLE.md

Empirical log of ambitious tasks tried and blocked under real verification. Re-run entries as sessions, hardware, checks, or provider contracts change. Review/kill date for parked entries: `2027-01-05`.

---

## [2026-12-19] Stan HD/UHD entitlement for NAS-minted sessions (all capped `ent=sd`)

- **Status:** `OPEN`
- **Diagnosis:** `impossible` — root cause identified 2026-12-19: Stan Android TV 5.25.0's `login` and `renewSession` calls carry `playIntegrityNonce` + `playIntegrityToken` (genuine Google Play Integrity tokens minted on-device; `RetrofitLoginService`, `PlayIntegrityCredentialsResolver`). Integrity-less renewals succeed but are stamped `ent=sd` server-side. Play Integrity tokens are Google-signed per device and app instance and cannot be minted on the Linux NAS.
- **Goal:** Restore Stan 1080p (last achieved 2026-12-15 16:53 AEDT, `Drag Race Down Under S04E06` 1080p HEVC) after every NAS-minted session began returning 360p/540p.
- **Context:** Live NAS `downstream` container; `downstream/services/STAN/`; account token claims `streams: hd`, `priceName: standardv6`, `status: active`; the same account plays/downloads 4K/1080p in the real Stan app on Apple TV from the same home IP.
- **Failing check:** Every session minted from the NAS — Android TV pairing (generic and Sony BRAVIA UHD-capable device specs), Samsung TV pairing, Apple TV pairing, web-cookie exchange, and SHIELD double-exchange (attached vinetrimmer reference flow) — returns `media.quality="low"`, `maxQuality=low`, DRM `sessionId` entitlement `"ent": "sd"` from both `POST /concurrency/v1/streams` and the legacy programme stream URLs. Eliminated live: quality/screenSize/features/DRM-system/CDM (local L1/L3 WVDs, remote PlayReady SL3000 and Widevine L3), manifest proxy, TLS fingerprint (Chrome/Safari/OkHttp JA3), app version, integrity form fields at guest mint, and device-capability (`uhd`/`hdr` deviceCap still SD). Entitlement follows the token's mint provenance, unchanged by any request field.
- **Also measured:** Renewal with the adapter's device payload returns `Streamco.Login.InvalidLogin` even for brand-new tokens, while a SHIELD-shaped renewal payload (fixed 16-hex client/device ids, full Android codec-name lists, no `sdk` field; from a supplied reference client) succeeds — for guest-paired and bare-activation tokens alike — yet the renewed tokens still return `ent=sd`, as does the reference client's full bare-activation → renew → `/streams` sequence in all four of its video profiles. Login-service reads cannot distinguish live from revoked tokens, while a bogus-programme `/streams` probe can (404 `VideoNotFound` vs 403 `InvalidMPXToken`). Adopting the SHIELD renewal/device shape in the adapter is a separate, still-unbisected fix.
- **Next time, try:** Done 2026-12-19 — 5.25.0 decompiled (APKMirror via browser download); the mined 5.24.0 contract's session shapes are unchanged except the Play Integrity fields above, cached at startup (`cacheIntegrityCredentials`) and sent on login and every renewal. Re-open only if a legitimate integrity-capable Android TV runtime becomes available to mint sessions (e.g. a real device proxied as a session minter), or Stan relaxes the gate. Tight red loop: streams `sessionId` entitlement decode (`ent=sd` today). Review/kill date `2027-01-05` with the parked entries below.

---

## [2026-12-06] Stan UHD and HDR10/Dolby Vision live profile comparison (#609)

- **Status:** `OPEN`
- **Diagnosis:** `missing-check`
- **Goal:** Compare Stan's current 1080p SDR `/streams` request against 2160p SDR, HDR10, and Dolby Vision capability payloads on an entitled title (`Breaking Bad` Pilot, `id=333294`, `uhd: true`), confirm Widevine licence exchange and `ffprobe` stream metadata, and implement opt-in selection if supported.
- **Context:** `threadalus/DownStream` `origin/main` `d73143a`, live NAS `downstream` container (paired Stan session file), `downstream/services/STAN/__init__.py`.
- **Failing check:** `POST /concurrency/v1/streams` returned HTTP 403 `{"errors":[{"code":"Streamco.Concurrency.InvalidMPXToken"}]}` on every profile including baseline `1920x1080` `h264` `sdr` (while catalogue/search succeeded).
- **Next time, try:** Re-pair Stan once on the NAS (`stan.com.au/activate`) to refresh the paired session. Before changing the adapter, compare all four profiles read-only, inspect each stream with `ffprobe` and call `StreamLease.close()` immediately after each probe.

---

## [2026-12-06] Netflix 2160p PlayReady hardware SL3000 licensing (#530 remainder)

- **Status:** `OPEN`
- **Diagnosis:** `missing-check`
- **Goal:** License and decrypt 2160p HEVC Netflix AU streams over PlayReady without revoked certificates (1080p web HD was already restored in PR #548 using a genuine Windows SL2000 identity).
- **Context:** `threadalus/DownStream` `origin/main` `d73143a`, `downstream/services/NF/__init__.py`, `docs/services/netflix-4k.md`.
- **Failing check:** Public/shared `.prd` certificates are capped at 540p + `playapi-1044`; genuine SL3000 hardware keys (Intel PAVP / TEE) are non-exportable and cannot be loaded as a local `.prd` file on the Linux NAS container.
- **Next time, try:** Stand up a small Windows remote-CDM licence-acquisition service on a PlayReady SL3000-capable PC (accepting PSSH, returning challenge/licence) and verify end-to-end 2160p download + `ffprobe`. Review/kill date: `2027-01-05`.

---

## [2026-12-06] Netflix TV device pairing (#266)

- **Status:** `OPEN`
- **Diagnosis:** `missing-check`
- **Goal:** Implement provider-supported Netflix TV device pairing persisted via the shared private-session helper.
- **Context:** `threadalus/DownStream` `origin/main` `d73143a`, `downstream/services/NF/__init__.py`.
- **Failing check:** No legitimate Netflix-issued TV device identity / ESN provisioning path is available to this runtime; cookies + Android/MSL credentials remain the working two-method contract.
- **Next time, try:** Re-open only if a legitimate provider-issued TV identity becomes available, or close on `2027-01-05` and accept the two-method adapter.

---

## [2026-12-06] Apple TV+ QR device pairing (#254)

- **Status:** `OPEN`
- **Diagnosis:** `missing-check`
- **Goal:** Implement Apple TV+ QR device pairing on the Linux NAS runtime with cookies retained as fallback.
- **Context:** `threadalus/DownStream` `origin/main` `d73143a`, `downstream/services/ATVP/__init__.py`.
- **Failing check:** The Linux runtime has no reviewed Fire TV Anisette v1.5 + SAP device-proof implementation or compatible official client runtime to mint Apple QR pairing sessions.
- **Next time, try:** Re-test once a verified Linux-compatible Anisette v1.5 / SAP proof exists, or close on `2027-01-05` and keep the retry condition in #186.

---

## [2026-12-06] Netflix per-manifest playback-stop MSL events (#531 — watch item)

- **Status:** `OPEN`
- **Diagnosis:** `underspecified`
- **Goal:** Send Netflix `playapi/cadmium/event/1` playback-stop MSL events after manifest/licence acquisition if Netflix begins blocking downloads for simultaneous-stream limits.
- **Context:** `threadalus/DownStream` `origin/main` `d73143a`, `downstream/services/NF/__init__.py`.
- **Failing check:** Trigger condition has not occurred (zero simultaneous-stream refusals observed on DownStream Netflix runs); implementing preemptively adds unverified MSL event traffic with no observed user benefit.
- **Next time, try:** Keep parked until a real DownStream run hits a Netflix simultaneous-stream limit; close on `2027-01-05` if still untriggered.
