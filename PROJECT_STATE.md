# Meshtastic TCP Mux · meshtastic-tcp-mux

Updated 2026-12-20 · Source baseline simple-ui @ f76dca7; dashboard duration update uncommitted

- Status — Dashboard omits peer addresses and shows live duration for active sessions and total duration for closed sessions. Recent-session history remains capped at 100. Changes not deployed.
- Decision — Labels describe the listener port, not verified client identity. All listeners share the existing upstream, filters and client limit; the single-port default remains unchanged.
- Decision — Keep audit independent; identify each mux by service name and each client by connection session. Retain bounded history in memory.
- Workflow — Build every branch with a sanitized branch tag and no hash; the user accepts tag collisions. Only main also publishes `latest`.
- Security — Metrics default off and loopback-only. LAN access is explicitly unauthenticated and must be restricted to a trusted network.
- Tests — Python sources parsed without execution. Six focused dashboard, retention, listener and metrics tests passed; assertions verify peer address absence, active and closed durations, listener labels, and the 100-session cap. Pylance reported no diagnostics for metrics_ui.py; `git diff --check` passed.
- Previous tests — Before this change, 25 isolated tests passed on Python 3.12 with protobuf, including installed protobuf category labels and admin filtering. Browser checks with mocked data verified the node-info label, peer tooltip and smaller legend; the new fade duration has not been browser-tested.
- Compose validation — Ruby YAML parsing verified the template with dashboard placeholders both disabled and enabled; Python sources parsed and `git diff --check` passed. Docker Compose CLI was unavailable.
- Workflow validation — YAML and shell syntax checked; seven synthetic branch-tag scenarios passed, including long names, invalid characters, expected collisions and the main-only `latest` policy. Publishing without the hash remains unverified on GitHub.
- Issues and blockers — Docker networking or another proxy may obscure original client addresses; the deployed network path has not been inspected. Meshtastic protobuf support is unavailable in the current Python environments, so synthetic protobuf tests were skipped.
- Next task — Review the duration display; test a live deployment only with separate approval.
- Deployment — No installation script, service change, device connection or live-radio traffic was run. Current deployed revision unknown.
