# Meshtastic TCP Mux · meshtastic-tcp-mux

Updated 2026-12-19 · Source baseline simple-ui @ f3a6738; multi-listener changes recorded in this revision

- Status — Multiple mux listener ports can be mapped to optional labels shown for active and recent dashboard sessions; changes are not deployed.
- Decision — Labels describe the listener port, not verified client identity. All listeners share the existing upstream, filters and client limit; the single-port default remains unchanged.
- Decision — Keep audit independent; identify each mux by service name and each client by connection session. Retain bounded history in memory.
- Workflow — Build every branch with a sanitized branch tag and no hash; the user accepts tag collisions. Only main also publishes `latest`.
- Security — Metrics default off and loopback-only. LAN access is explicitly unauthenticated and must be restricted to a trusted network.
- Tests — Python sources parsed without execution; the Compose template parsed with Ruby. Of 25 isolated tests, 23 passed and two protobuf-dependent tests were skipped. Fake sockets covered listener dispatch, cleanup on bind failure, health checks and per-client labels; framing, missing-protobuf fail-closed behavior, backpressure, reconnects, dashboard rendering and animation passed. Pylance signature checking found compatible Metrics.connect callers; git diff --check passed.
- Previous tests — Before this change, 25 isolated tests passed on Python 3.12 with protobuf, including installed protobuf category labels and admin filtering. Browser checks with mocked data verified the node-info label, peer tooltip and smaller legend; the new fade duration has not been browser-tested.
- Compose validation — Ruby YAML parsing verified the template with dashboard placeholders both disabled and enabled; Python sources parsed and `git diff --check` passed. Docker Compose CLI was unavailable.
- Workflow validation — YAML and shell syntax checked; seven synthetic branch-tag scenarios passed, including long names, invalid characters, expected collisions and the main-only `latest` policy. Publishing without the hash remains unverified on GitHub.
- Issues and blockers — Docker networking or another proxy may obscure original client addresses; the deployed network path has not been inspected. Meshtastic protobuf support is unavailable in the current Python environments, so synthetic protobuf tests were skipped.
- Next task — Review the multi-listener changes; test a live deployment only with separate approval.
- Deployment — No installation script, service change, device connection or live-radio traffic was run. Current deployed revision unknown.
