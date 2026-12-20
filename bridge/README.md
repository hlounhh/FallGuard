# FallGuard Imou Bridge

Python service for a Pterodactyl Python allocation. Customers do not need a PC or another device at home. The camera must already be online; remote transport still depends on the camera's Imou/Dahua P2P infrastructure and firmware compatibility.

This service forwards encoded RTSP or authenticated HTTPS/XAV video. XAV is remuxed to MPEG-TS without re-encoding and shared by native playback, GPU ingestion and website viewers. Browser JPEG fallback is decoded on the host; repeated camera timestamps are replaced with a monotonic encoder sequence. AI inference remains on the GPU. The pinned `imageio-ffmpeg` wheel supplies the media binary. Version 0.8.2 replaces the Linux build that crashes when reading MPEG-TS ([upstream issue](https://github.com/imageio/imageio-ffmpeg/issues/126)).

## Start

Upload the Python files in this directory and `requirements.txt` alongside the Pterodactyl entry point `main.py`. Upload private configuration into `state/`. Set the startup command to `python main.py` and the allocation to TCP 8206, supplied by the panel as `SERVER_PORT`. The P2P engine also needs outbound UDP and responses on its outbound sockets; allowing an inbound UDP allocation alone does not establish compatibility.

`main.py` installs the pinned wheels into `.packages` when missing. State survives restarts:

- `state/config.json`: `{"identity_url":"https://YOUR_PROJECT.supabase.co/functions/v1/fallguard-identity","max_tunnels":8}`.
- `state/server.crt`, `state/server.key`: TLS server leaf certificate and private key. The deployed leaf has serverAuth usage and IP/DNS SANs, signed by the root in `bridge-ca.pem`. Keep the root signing key offline; never upload it to the host or commit it.
- `state/vault.key`, `state/cameras.sqlite3*`: encrypted camera credentials and account-scoped inventory. Back these up together.

Never upload SFTP credentials, `.env` from the desktop project, Supabase service-role keys or OAuth project secrets. The bridge calls the existing identity service with the user's opaque `FGS_` session. It does not need a Supabase privileged key. Public clients must trust the deployment's supplied certificate; do not disable certificate verification.

The development deployment uses a private certificate pinned by its client, rather than sending sessions or camera passwords over public HTTP. This endpoint is for FallGuard backends/clients; browser calls with an Origin header are rejected. A normal browser frontend must call its authenticated backend. A publicly trusted certificate/domain can be configured later without changing the API.

## API

Camera and native-agent calls require `Authorization: Bearer FGS_...`. Account scope is resolved by the identity service; callers cannot set an account ID. GPU reverse-relay requests require the separate relay token registered by that authenticated native agent. A different account or token cannot use its relay.

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Public service health; does not test camera playback |
| `GET /v1/diagnostics` | Test an actual UDP exchange with the provider's discovery endpoint |
| `GET /v1/cameras` | List this account's cameras without passwords |
| `POST /v1/cameras` | Verify device credentials through P2P + RTSP DESCRIBE, then save |
| `PATCH /v1/cameras/{id}` | Rename only this account's camera, preserving encrypted credentials |
| `DELETE /v1/cameras/{id}` | Remove only this account's camera |
| `GET /v1/cameras/{id}/connection` | Private client connection metadata, including device credentials; never expose in public catalogs/logs |
| `GET /v1/cameras/{id}/tunnel` | Authenticated binary WebSocket transporting the RTSP TCP connection |
| `GET /v1/native-agent` | Native app's authenticated outbound control socket |
| `GET /v1/native-channels/{id}` | A single authenticated reverse-relay channel |
| `/v1/native/{account}/…` | GPU access to a narrow allowlist of local relay routes, using that agent's relay token |

Add input: `{"serial":"CAMERA_SERIAL","password":"DEVICE_PASSWORD","name":"Camera","auth_type":0,"mode":"auto"}`. Username is always `admin`. Registration tries legacy and device-auth RTSP, then HTTPS/XAV. An explicit password rejection stops the attempt; no alternative passwords are tried. XAV credential requests pin the device certificate obtained through its serial-addressed P2P channel. A Safety Code is only usable if the device accepts it as its current password.

`verified:true` means authenticated video SDP or a DHAV packet was received, not that AI has been validated. Up to five add attempts per account per ten minutes, one simultaneous add per account, three native connections per camera and eight resident P2P tunnels by default. XAV consumers share one upstream, retain a bounded keyframe bootstrap and isolate slow consumers with a 512 KiB byte budget. Active streams revalidate sessions and camera ownership every ten seconds.

The native GPU relay can use an outbound connection to this Bridge instead of requesting a Quick Tunnel. `connect.py` establishes it with the existing Windows session, passes its private CA to the GPU and uses the same GPU protocol for original encoded camera bytes and video jobs. Public endpoint paths are allowlisted; forwarding arbitrary URLs or other local services is rejected.

## Client

The Windows app includes a native Rust TLS WebSocket/loopback RTSP adapter. Its authenticated backend serves the web UI too. Both dialogs use QR identification followed by one device-password field; neither calls the retired Imou OAuth flow. Inventory, rename and delete use the same account-scoped Bridge. Auto mode tries relay first on this shared host, then direct P2P if necessary.

For the optional Python diagnostic client, install `requirements.txt` on the client machine. Set `FG_SESSION` in the process environment using the existing FallGuard session (not the Access Key); never put it in a URL or command argument. Examples, with the deployment certificate saved as `bridge-ca.pem`:

```powershell
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem health
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem diagnostics
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem add --serial CAMERA_SERIAL --name Camera
python bridge/client.py --server https://127.0.0.1:18206 --ca bridge/bridge-ca.pem tunnel --id CAMERA_UUID
```

The add command prompts for the camera password. The local RTSP adapter listens only on loopback (default 18554); use the camera's normal RTSP credentials and TCP transport. The server is a transport service, not the full FallGuard dashboard or a browser video player.

## Research dependency

The loader retrieves two files from [home-assistant-plugins/imou-life](https://github.com/home-assistant-plugins/imou-life), commit `2e5617002637671b478ff6df82f7d615c58f6a40`, into private state. Both SHA-256 hashes are pinned and checked before import. Existing cached files are checked again at startup; a hash mismatch fails closed. No moving-branch code is executed. The upstream repository had no explicit license detected during review; its source is not vendored into this repository. Confirm reuse terms before publishing a redistributed product based on it.

### P2P lifecycle recovery

`/health` includes `transport_revision: "p2p-lifecycle-2"` after loading the
recovery fix. A failed or unexpectedly ended PTCP reader/heartbeat immediately
retires its tunnel, observes both task results, closes active RTSP writers and
cancels client handlers. Waiting for the server to finish happens afterward,
with a bounded timeout. This ordering matters because [Python 3.12 and newer
wait for active connections in `Server.wait_closed()`](https://docs.python.org/3.13/library/asyncio-eventloop.html#asyncio.Server.wait_closed).

The app/GPU receives a closed stream and can reconnect through a fresh P2P
handshake without restarting the host. Cleanup survives cancellation of a
single request. A late waiter from a failed generation cannot overwrite its
replacement. Tests cover simultaneous reader/heartbeat errors, twenty repeated
failures, active client closure, other-account isolation and WebSocket recovery.
These fault-injection tests do not establish uninterrupted multi-day uptime or
prevent upstream camera/provider outages.
