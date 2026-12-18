# Meshtastic TCP Mux · meshtastic-tcp-mux

Updated 2026-12-18 · Source baseline main @ 1d7d8eb; metrics changes uncommitted

- Status — Optional, separate metrics dashboard and JSON endpoint implemented; Compose contains disabled dashboard placeholders. Not deployed.
- Decision — Keep audit independent; identify each mux by service name and each client by connection session. Retain bounded history in memory.
- Security — Metrics default off and loopback-only. LAN access is explicitly unauthenticated and must be restricted to a trusted network.
- Tests — Python sources parsed without execution; 23 isolated tests passed on Python 3.12 with protobuf, including synthetic frames, filtering, backpressure, reconnects and mocked HTTP routes. Five tests passed and one protobuf-dependent test skipped on Python 3.15 without protobuf. JavaScript and installer syntax checks passed.
- Compose validation — Ruby YAML parsing verified the template with dashboard placeholders both disabled and enabled; Python sources parsed and `git diff --check` passed. Docker Compose CLI was unavailable.
- Issues and blockers — The default Python 3.15 cannot install the current Meshtastic dependency; Python 3.12 was used in a temporary environment. Dashboard appearance and live deployment remain unverified.
- Next task — Review the changes and, with separate deployment approval, test the dashboard in the intended environment.
- Deployment — No installation script, service change, device connection or live-radio traffic was run. Current deployed revision unknown.
