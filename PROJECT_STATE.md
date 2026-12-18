# Meshtastic TCP Mux · meshtastic-tcp-mux

Updated 2026-12-18 · Source baseline simple-ui @ f0b0d3a; dashboard and workflow changes uncommitted

- Status — Dashboard now displays send/receive rows and category columns with a legend; changes are not deployed.
- Decision — Keep audit independent; identify each mux by service name and each client by connection session. Retain bounded history in memory.
- Workflow — Build every branch with a sanitized branch tag and no hash; the user accepts tag collisions. Only main also publishes `latest`.
- Security — Metrics default off and loopback-only. LAN access is explicitly unauthenticated and must be restricted to a trusted network.
- Tests — Python sources parsed without execution; 24 isolated tests passed on Python 3.12 with protobuf, including synthetic frames, filtering, backpressure, reconnects, mocked HTTP routes and dashboard rendering. Five tests passed and one protobuf-dependent test skipped on Python 3.15 without protobuf. A browser check with mocked metrics verified both directions, tooltips and horizontal scrolling.
- Compose validation — Ruby YAML parsing verified the template with dashboard placeholders both disabled and enabled; Python sources parsed and `git diff --check` passed. Docker Compose CLI was unavailable.
- Workflow validation — YAML and shell syntax checked; seven synthetic branch-tag scenarios passed, including long names, invalid characters, expected collisions and the main-only `latest` policy. Publishing without the hash remains unverified on GitHub.
- Issues and blockers — The default Python 3.15 cannot install the current Meshtastic dependency; Python 3.12 was used in a temporary environment. Live dashboard deployment remains unverified.
- Next task — Review the changes and verify a GitHub Actions run after push; test a live deployment only with separate approval.
- Deployment — No installation script, service change, device connection or live-radio traffic was run. Current deployed revision unknown.
