# GhostShare v1.0.0

**The first major release.** GhostShare is a Windows desktop file-sharing app with QR-based receiving, local-network transfers, and an optional self-hosted HTTPS relay for transfers across networks.

## What's new in v1.0.0

- Select and share multiple files as one downloadable ZIP bundle.
- Select an entire folder; its folder structure is preserved inside the ZIP.
- Drag and drop files into the app.
- Live upload progress indicator.
- QR code and copy-link receiving flow.
- Local-network mode without an account.
- Optional self-hosted HTTPS relay for cross-network transfers.
- Relay share expiry with periodic cleanup (default 24 hours).
- Revoke active shares from the desktop app.
- 2 GB combined original upload limit in the desktop bundle flow.

## Windows quick start

1. Install Python 3.11+ and ensure the Python launcher (`py`) is available.
2. Extract the ZIP.
3. Run `start.bat`. It installs the Python dependencies and launches the desktop window.
4. Choose files, choose a folder, or drag files into the drop area.
5. Wait for the progress bar to finish, then click **Show QR**.
6. Scan the QR code with a phone camera.

For local mode, both devices must be on the same Wi-Fi/LAN. Allow Python through Windows Firewall on Private networks if prompted.

## Internet relay setup

Internet mode requires a public server/VPS with persistent disk and HTTPS. This repository does not include a hosted relay. Deploy `relay_server.py` using `relay-requirements.txt`, set `GHOSTSHARE_PUBLIC_URL` to your HTTPS domain and `GHOSTSHARE_RELAY_KEY` to a long random secret, then reverse-proxy HTTPS traffic to the app. On Windows, copy `relay_config.json.example` to `relay_config.json`, set the relay URL and same key, and restart GhostShare. Never commit or share `relay_config.json`.

Example Linux environment setup:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r relay-requirements.txt
export GHOSTSHARE_PUBLIC_URL="https://your-domain.example"
export GHOSTSHARE_RELAY_KEY="replace-with-a-long-random-secret"
export GHOSTSHARE_DATA_DIR="/var/lib/ghostshare"
export GHOSTSHARE_SHARE_TTL_SECONDS="86400"
uvicorn relay_server:app --host 127.0.0.1 --port 8000
```

Check `https://your-domain.example/health`. Configure the reverse proxy upload-body limit to at least the maximum transfer size.

## Privacy and security

- A share URL is a bearer link: anyone who obtains it can download until it expires or is revoked.
- HTTPS protects traffic to the relay, but the relay can read stored files. This release does **not** provide end-to-end encryption.
- Local mode uses HTTP on the LAN and is not encrypted. Use trusted networks only.
- Do not share sensitive files through a relay you do not control.
- Keep the relay API key private. It authenticates sender upload/revoke operations.
- The relay's share registry is in memory; a relay restart invalidates existing shares. The data files may remain on disk and should be cleaned according to your retention policy.
- The relay is a self-hosted starter service, not a managed production service. Add rate limiting, monitoring, abuse controls, persistent share metadata, and hardened deployment before opening it to broad public use.

## Project structure

```text
GhostShare/
├── main.py
├── relay_server.py
├── requirements.txt
├── relay-requirements.txt
├── relay_config.json.example
├── start.bat
├── README.md
├── LICENSE
└── static/
    └── index.html
```

MIT License.
