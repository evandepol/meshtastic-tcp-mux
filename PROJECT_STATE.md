# Meshtastic TCP Mux · meshtastic-tcp-mux

Updated 2026-12-18 · Source baseline simple-ui @ 97f95df; dashboard changes uncommitted

- Status — Dashboard abbreviates current protobuf categories, uses a smaller legend and identifies addresses as TCP peers; changes are not deployed.
- Decision — Keep audit independent; identify each mux by service name and each client by connection session. Retain bounded history in memory.
- Workflow — Build every branch with a sanitized branch tag and no hash; the user accepts tag collisions. Only main also publishes `latest`.
- Security — Metrics default off and loopback-only. LAN access is explicitly unauthenticated and must be restricted to a trusted network.
- Tests — Python sources parsed without execution; 25 isolated tests passed on Python 3.12 with protobuf, including all installed protobuf category labels, accepted peer addresses, filtering, backpressure, reconnects and dashboard rendering. Browser checks with mocked data verified the node-info label, peer tooltip and smaller legend.
- Compose validation — Ruby YAML parsing verified the template with dashboard placeholders both disabled and enabled; Python sources parsed and `git diff --check` passed. Docker Compose CLI was unavailable.
- Workflow validation — YAML and shell syntax checked; seven synthetic branch-tag scenarios passed, including long names, invalid characters, expected collisions and the main-only `latest` policy. Publishing without the hash remains unverified on GitHub.
- Issues and blockers — Docker networking or another proxy may obscure original client addresses; the deployed network path has not been inspected. The default Python 3.15 cannot install the current Meshtastic dependency; Python 3.12 was used in a temporary environment.
- Next task — Review the dashboard changes; test a live deployment only with separate approval.
- Deployment — No installation script, service change, device connection or live-radio traffic was run. Current deployed revision unknown.
