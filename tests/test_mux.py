import importlib.util
import io
import json
import os
import selectors
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import metrics_ui


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mux", ROOT / "meshtastic_tcp_mux.py")
assert SPEC and SPEC.loader
mux = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mux
SPEC.loader.exec_module(mux)


class EnvironmentConfigurationTests(unittest.TestCase):
    def test_endpoint_and_instance_settings_can_be_overridden(self):
        env = os.environ.copy()
        env.pop("MESHTASTIC_MUX_LISTEN_LABELS", None)
        env.update(
            {
                "MESHTASTIC_MUX_REAL_NODE_HOST": "10.10.10.130",
                "MESHTASTIC_MUX_REAL_NODE_PORT": "4403",
                "MESHTASTIC_MUX_LISTEN_HOST": "127.0.0.1",
                "MESHTASTIC_MUX_LISTEN_PORT": "4407",
                "MESHTASTIC_MUX_SERVICE_NAME": "meshtastic-tcp-mux-lzg2",
                "MESHTASTIC_MUX_FILTER_CLIENT_ADMIN": "false",
                "MESHTASTIC_MUX_FILTER_CLIENT_CONFIG": "true",
                "MESHTASTIC_MUX_FILTER_CLIENT_MODULE_CONFIG": "true",
            }
        )
        result = subprocess.run(
            [sys.executable, str(ROOT / "meshtastic_tcp_mux.py"), "--check"],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertIn("SERVICE_NAME=meshtastic-tcp-mux-lzg2", result.stdout)
        self.assertIn("REAL_NODE_HOST=10.10.10.130", result.stdout)
        self.assertIn("REAL_NODE_PORT=4403", result.stdout)
        self.assertIn("LISTEN_HOST=127.0.0.1", result.stdout)
        self.assertIn("LISTEN_PORT=4407", result.stdout)
        self.assertIn("FILTER_CLIENT_ADMIN=False", result.stdout)
        self.assertIn("FILTER_CLIENT_CONFIG=True", result.stdout)
        self.assertIn("FILTER_CLIENT_MODULE_CONFIG=True", result.stdout)

    def test_multiple_listeners_are_reported_by_check(self):
        env = os.environ.copy()
        env["MESHTASTIC_MUX_LISTEN_PORT"] = "4403,4404"
        env["MESHTASTIC_MUX_LISTEN_LABELS"] = "Phone,Bot"
        result = subprocess.run(
            [sys.executable, str(ROOT / "meshtastic_tcp_mux.py"), "--check"],
            check=True, capture_output=True, text=True, env=env,
        )
        self.assertIn("LISTEN_PORT=4403,4404\n", result.stdout)
        self.assertIn("LISTEN_LABELS=Phone,Bot\n", result.stdout)

    def test_listener_configuration_validation(self):
        for ports, labels, expected in (
            ("4403", None, {4403: ""}),
            (" 4403, 4404 ", "Phone, Bot", {4403: "Phone", 4404: "Bot"}),
            ("4403,4404", None, {4403: "", 4404: ""}),
        ):
            with self.subTest(ports=ports, labels=labels), \
                 mock.patch.object(mux, "LISTEN_PORT", ports), mock.patch.object(mux, "LISTEN_LABELS", labels):
                self.assertEqual(mux.listener_config(), expected)
        for ports, labels in (
            ("", None), ("4403,", None), ("abc", None), ("0", None),
            ("65536", None), ("4403,4403", None), ("4403,4404", "Phone"),
            ("4403,4404", "Phone,"),
        ):
            with self.subTest(ports=ports, labels=labels), \
                 mock.patch.object(mux, "LISTEN_PORT", ports), mock.patch.object(mux, "LISTEN_LABELS", labels):
                with self.assertRaises(ValueError):
                    mux.listener_config()


class ListenerTests(unittest.TestCase):
    def test_multiple_listener_events_and_cleanup(self):
        with mock.patch.object(mux, "LISTEN_PORT", "4403,4404"), \
             mock.patch.object(mux, "LISTEN_LABELS", "Phone,Bot"):
            service = mux.MeshtasticTcpMux()
        servers = [mock.Mock(), mock.Mock()]
        selector = mock.Mock()
        selector.get_key.side_effect = KeyError

        def select_events(timeout):
            service.stop_event.set()
            return [(SimpleNamespace(data=call.kwargs["data"]), selectors.EVENT_READ)
                    for call in selector.register.call_args_list]

        selector.select.side_effect = select_events
        with mock.patch.object(mux.socket, "socket", side_effect=servers), \
             mock.patch.object(mux.selectors, "DefaultSelector", return_value=selector), \
             mock.patch.object(mux, "set_common_sockopts"), \
             mock.patch.object(service, "_accept_client") as accept:
            service._server_loop()
        servers[0].bind.assert_called_once_with((mux.LISTEN_HOST, 4403))
        servers[1].bind.assert_called_once_with((mux.LISTEN_HOST, 4404))
        self.assertEqual(accept.call_args_list, [
            mock.call(servers[0], selector, 4403, "Phone"),
            mock.call(servers[1], selector, 4404, "Bot"),
        ])
        for server in servers:
            server.close.assert_called_once()
        self.assertEqual(service._listen_socks, {})
        selector.close.assert_called_once()

    def test_failed_bind_closes_all_sockets(self):
        with mock.patch.object(mux, "LISTEN_PORT", "4403,4404"), \
             mock.patch.object(mux, "LISTEN_LABELS", None):
            service = mux.MeshtasticTcpMux()
        servers = [mock.Mock(), mock.Mock()]
        servers[1].bind.side_effect = OSError("address in use")
        selector = mock.Mock()
        selector.get_key.side_effect = KeyError
        with mock.patch.object(mux.socket, "socket", side_effect=servers), \
             mock.patch.object(mux.selectors, "DefaultSelector", return_value=selector), \
             mock.patch.object(mux, "set_common_sockopts"), self.assertRaises(OSError):
            service._server_loop()
        for server in servers:
            server.close.assert_called_once()
        self.assertFalse(service._listen_socket_bound())
        selector.close.assert_called_once()

    def test_health_requires_every_configured_listener(self):
        with mock.patch.object(mux, "LISTEN_PORT", "4403,4404"), \
             mock.patch.object(mux, "LISTEN_LABELS", None):
            service = mux.MeshtasticTcpMux()
        servers = [mock.Mock(), mock.Mock()]
        for port, server in zip((4403, 4404), servers):
            server.fileno.return_value = 10
            server.getsockname.return_value = (mux.LISTEN_HOST, port)
        service._listen_socks = dict(zip((4403, 4404), servers))
        self.assertTrue(service._listen_socket_bound())
        servers[1].fileno.return_value = -1
        self.assertFalse(service._listen_socket_bound())


class FrameParserTests(unittest.TestCase):
    def test_partial_and_corrupt_frames_resynchronize(self):
        parser = mux.FrameParser("test")
        buf = bytearray()
        raw = mux.pack_frame(b"hello")
        self.assertEqual(parser.feed(buf, b"junk" + raw[:3]), [])
        frames = parser.feed(buf, raw[3:])
        self.assertEqual([f.payload for f in frames], [b"hello"])

        corrupt = bytes((mux.START1, mux.START2, 0xFF, 0xFF))
        frames = parser.feed(buf, corrupt + mux.pack_frame(b"ok"))
        self.assertEqual([f.payload for f in frames], [b"ok"])


class PolicyTests(unittest.TestCase):
    def frame(self, payload):
        return mux.Frame(payload=payload, raw=mux.pack_frame(payload))

    def test_downstream_disconnect_is_never_forwarded(self):
        # ToRadio.disconnect = field 4, varint true.
        allowed, reason = mux.client_frame_allowed(self.frame(b"\x20\x01"))
        self.assertFalse(allowed)
        self.assertIn("disconnect", reason)

    @unittest.skipIf(mux.mesh_pb2 is None, "Meshtastic protobuf package unavailable")
    def test_admin_packet_filter_uses_decoded_portnum(self):
        msg = mux.mesh_pb2.ToRadio()
        msg.packet.decoded.portnum = mux.portnums_pb2.ADMIN_APP
        admin = mux.admin_pb2.AdminMessage()
        admin.set_config.lora.CopyFrom(admin.set_config.lora.__class__())
        msg.packet.decoded.payload = admin.SerializeToString()
        allowed, reason = mux.client_frame_allowed(self.frame(msg.SerializeToString()))
        self.assertFalse(allowed)
        self.assertIn("set_config", reason)

    def test_filter_fails_closed_without_protobuf(self):
        with mock.patch.object(mux, "mesh_pb2", None):
            allowed, reason = mux.client_frame_allowed(self.frame(b"\x0a\x00"))
        self.assertFalse(allowed)
        self.assertIn("protobuf unavailable", reason)


class BackpressureTests(unittest.TestCase):
    def test_queue_and_writer_serialize_bytearray_access(self):
        service = mux.MeshtasticTcpMux()
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        left.setblocking(False)
        right.setblocking(False)
        client = mux.Client(left, ("local", 1), 1)
        service.clients[1] = client
        selector = selectors.DefaultSelector()
        self.addCleanup(selector.close)
        selector.register(left, selectors.EVENT_READ, client)
        failures = []

        def producer():
            try:
                for _ in range(500):
                    service._queue_client_data(client, b"x", selector)
            except Exception as exc:
                failures.append(exc)

        thread = threading.Thread(target=producer)
        thread.start()
        while thread.is_alive():
            service._write_client(client, selector)
            try:
                right.recv(4096)
            except BlockingIOError:
                pass
        thread.join()
        self.assertEqual(failures, [])

    def test_slow_client_is_dropped_at_bounded_queue(self):
        service = mux.MeshtasticTcpMux()
        left, right = socket.socketpair()
        self.addCleanup(right.close)
        left.setblocking(False)
        client = mux.Client(left, ("local", 1), 1)
        service.clients[1] = client
        with mock.patch.object(mux, "CLIENT_SEND_QUEUE_MAX_BYTES", 8):
            self.assertFalse(service._queue_client_data(client, b"123456789", None))
        self.assertNotIn(1, service.clients)

    def test_cache_replay_is_byte_bounded_and_nonblocking(self):
        service = mux.MeshtasticTcpMux()
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        left.setblocking(False)
        client = mux.Client(left, ("local", 1), 1)
        service.clients[1] = client
        selector = selectors.DefaultSelector()
        self.addCleanup(selector.close)
        selector.register(left, selectors.EVENT_READ, client)
        now = time.time()
        service.cache.extend(
            mux.Frame(b"1234", mux.pack_frame(b"1234"), now) for _ in range(10)
        )
        with mock.patch.object(mux, "CACHE_REPLAY_MAX_BYTES", 20):
            service._replay_cache(client, selector)
        self.assertLessEqual(len(client.txbuf), 20)
        self.assertGreater(len(client.txbuf), 0)


class MetricsTests(unittest.TestCase):
    def test_closed_session_history_is_limited_to_100(self):
        metrics = metrics_ui.Metrics("test-instance")
        for cid in range(101):
            metrics.connect(cid, ("local", cid), 4403, "default")
            metrics.disconnect(cid, "closed")
        recent = metrics.snapshot()["recent_clients"]
        self.assertEqual(len(recent), 100)
        self.assertEqual([client["id"] for client in recent], list(range(1, 101)))

    def test_metrics_use_accepted_peer_address(self):
        service = mux.MeshtasticTcpMux()
        service.metrics = metrics_ui.Metrics("test-instance")
        connection = mock.Mock(spec=socket.socket)
        connection.getsockname.return_value = ("192.0.2.10", 4403)
        server = mock.Mock(spec=socket.socket)
        server.accept.return_value = (connection, ("198.51.100.27", 32123))
        selector = mock.Mock()
        selector.get_key.side_effect = KeyError
        with mock.patch.object(mux, "set_common_sockopts"):
            service._accept_client(server, selector, 4404, "Phone")
        record = service.metrics.snapshot()["clients"][0]
        self.assertEqual((record["address"], record["port"]), ("198.51.100.27", 32123))
        self.assertEqual((record["listen_port"], record["listen_label"]), (4404, "Phone"))
        service.metrics.disconnect(1, "closed")
        record = service.metrics.snapshot()["recent_clients"][0]
        self.assertEqual((record["listen_port"], record["listen_label"]), (4404, "Phone"))
        connection.getsockname.assert_not_called()

    def test_sessions_on_different_listeners_keep_independent_labels(self):
        service = mux.MeshtasticTcpMux()
        service.metrics = metrics_ui.Metrics("test-instance")
        selector = mock.Mock()
        selector.get_key.side_effect = KeyError
        server = mock.Mock()
        server.accept.side_effect = [
            (mock.Mock(), ("198.51.100.27", 32123)),
            (mock.Mock(), ("198.51.100.27", 32124)),
        ]
        with mock.patch.object(mux, "set_common_sockopts"):
            service._accept_client(server, selector, 4403, "Phone")
            service._accept_client(server, selector, 4404, "Bot")
        records = service.metrics.snapshot()["clients"]
        self.assertEqual([(r["listen_port"], r["listen_label"]) for r in records],
                         [(4403, "Phone"), (4404, "Bot")])
        service.metrics.bytes(1, "bytes_from_client", 4)
        self.assertEqual([r["bytes_from_client"] for r in service.metrics.snapshot()["clients"]], [4, 0])

    @unittest.skipIf(mux.mesh_pb2 is None, "Meshtastic protobuf package unavailable")
    def test_synthetic_protobuf_categories(self):
        outbound = mux.mesh_pb2.ToRadio()
        outbound.packet.decoded.portnum = mux.portnums_pb2.TEXT_MESSAGE_APP
        inbound = mux.mesh_pb2.FromRadio()
        inbound.my_info.my_node_num = 42
        self.assertEqual(
            metrics_ui.frame_category(mux.decode_frame("client_to_radio", outbound.SerializeToString())[0]),
            "packet:TEXT_MESSAGE_APP",
        )
        self.assertEqual(
            metrics_ui.frame_category(mux.decode_frame("radio_to_clients", inbound.SerializeToString())[0]),
            "control:my_info",
        )

    def test_partial_and_coalesced_writes_count_complete_frames_per_client(self):
        service = mux.MeshtasticTcpMux()
        service.metrics = metrics_ui.Metrics("test-instance")
        sockets = [mock.Mock(), mock.Mock()]
        clients = [mux.Client(sock, ("local", i), i) for i, sock in enumerate(sockets, 1)]
        for client in clients:
            service.metrics.connect(client.cid, client.addr, 4405, "")
            service.clients[client.cid] = client
        selector = mock.Mock()
        service._broadcast(b"abc", "packet:TEXT_MESSAGE_APP")
        service._broadcast(b"defgh", "control:my_info")
        sockets[0].send.side_effect = [2, 3, 3]
        service._write_client(clients[0], selector)
        first = service.metrics.snapshot()["clients"][0]
        self.assertEqual(first["frames_written_to_client"], {})
        service._write_client(clients[0], selector)
        service._write_client(clients[0], selector)
        records = service.metrics.snapshot()["clients"]
        self.assertEqual(records[0]["bytes_to_client"], 8)
        self.assertEqual(records[0]["frames_written_to_client"], {
            "packet:TEXT_MESSAGE_APP": 1, "control:my_info": 1,
        })
        self.assertEqual(records[1]["bytes_to_client"], 0)
        self.assertEqual(records[1]["frames_queued_to_client"], {
            "packet:TEXT_MESSAGE_APP": 1, "control:my_info": 1,
        })
        self.assertEqual(records[1]["frames_written_to_client"], {})

    def test_blocked_frame_and_disconnected_session_are_retained(self):
        service = mux.MeshtasticTcpMux()
        service.metrics = metrics_ui.Metrics("test-instance")
        client = mux.Client(mock.Mock(), ("local", 1), 1)
        service.clients[1] = client
        service.metrics.connect(1, client.addr, 4405, "")
        metadata = {"decode_status": "decoded", "frame_fields": ["packet"], "application": "ADMIN_APP"}
        frame = mux.Frame(b"x", mux.pack_frame(b"x"))
        with mock.patch.object(mux, "client_frame_allowed", return_value=(False, "blocked")), \
             mock.patch.object(mux, "decode_frame", return_value=(metadata, None)), \
             mock.patch.object(mux, "summarize_payload", return_value=""):
            service._handle_client_frame(client, mock.Mock(), frame)
        service._disconnect_client(client, None, "closed")
        snapshot = service.metrics.snapshot()
        self.assertEqual(snapshot["instance"], "test-instance")
        self.assertEqual(snapshot["recent_clients"][0]["frames_from_client"], {"packet:ADMIN_APP": 1})
        self.assertEqual([event["event"] for event in snapshot["transitions"]],
                         ["client_connected", "client_disconnected"])
        self.assertEqual(metrics_ui.frame_category({"decode_status": "protobuf_unavailable"}), "undecodable")

    def test_upstream_reconnect_events_are_recorded_without_audit(self):
        service = mux.MeshtasticTcpMux()
        service.metrics = metrics_ui.Metrics("test-instance")
        for event in ("upstream_connected", "upstream_disconnected", "upstream_connected"):
            service._audit(event)
        self.assertEqual(
            [entry["event"] for entry in service.metrics.snapshot()["transitions"]],
            ["upstream_connected", "upstream_disconnected", "upstream_connected"],
        )

    def test_dashboard_and_json_routes_use_same_snapshot(self):
        handlers = []

        def capture(_server, _address, handler):
            handlers.append(handler)

        class FakeSocket:
            def __init__(self, path):
                self.request = io.BytesIO(f"GET {path} HTTP/1.0\r\n\r\n".encode())
                self.response = bytearray()

            def makefile(self, _mode, _buffering):
                return self.request

            def sendall(self, data):
                self.response.extend(data)

        metrics = metrics_ui.Metrics("test-instance")
        server = metrics_ui.MetricsServer("127.0.0.1", 4407, metrics.snapshot)
        with mock.patch.object(metrics_ui.HTTPServer, "__init__", autospec=True, side_effect=capture), \
             mock.patch.object(metrics_ui.threading, "Thread"):
            server.start()
        for path in ("/", "/api/metrics.json", "/missing"):
            sock = FakeSocket(path)
            handlers[0](sock, ("local", 1), server.server)
            headers, body = bytes(sock.response).split(b"\r\n\r\n", 1)
            if path == "/":
                self.assertIn(b"200 OK", headers)
                self.assertIn(b"fetch('/api/metrics.json'", body)
            elif path.endswith(".json"):
                self.assertIn(b"Content-Type: application/json", headers)
                self.assertEqual(json.loads(body)["instance"], "test-instance")
            else:
                self.assertIn(b"404", headers)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_dashboard_renders_directional_category_columns(self):
        client = {
            "id": 3, "address": "192.0.2.1", "port": 1234,
            "listen_port": 4404, "listen_label": "Phone",
            "connected_at": 100,
            "bytes_from_client": 156, "bytes_to_client": 43022,
            "frames_from_client": {"packet:ADMIN_APP": 2, "control:heartbeat": 12},
            "frames_written_to_client": {
                "packet:POSITION_APP": 170, "packet:NEW_APP": 4,
                "packet:NODEINFO_APP": 9, "control:id,node_info": 55,
            },
            "disconnected_at": None, "reason": None,
        }
        recent = {
            **client, "id": 5, "disconnected_at": 130, "reason": "closed",
            "connected_at": 10,
            "frames_from_client": {"control:want_config_id": 1},
            "frames_written_to_client": {"control:node_info": 106},
        }
        data = {"instance": "test", "clients": [client], "recent_clients": [recent],
                "history": [], "transitions": []}
        known_categories = []
        if mux.mesh_pb2 is not None and mux.portnums_pb2 is not None:
            known_categories.extend("packet:" + name for name in mux.portnums_pb2.PortNum.keys())
            for message in (mux.mesh_pb2.ToRadio, mux.mesh_pb2.FromRadio):
                known_categories.extend(
                    "control:" + field.name
                    for field in message.DESCRIPTOR.fields if field.name != "packet"
                )
            known_categories.extend(
                "control:id," + field.name
                for field in mux.mesh_pb2.FromRadio.DESCRIPTOR.fields
                if field.name not in ("id", "packet")
            )
        data["known_categories"] = sorted(set(known_categories))
        setup = """
const assert = require('assert');
class Element {
  constructor() { this.children = []; this.text = ''; this.style = {}; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.text = ''; this.children = children; }
  setAttribute() {}
}
const elements = {};
global.document = {
  getElementById(id) { return elements[id] ||= new Element(); },
  createElement() { return new Element(); },
  createElementNS() { return new Element(); }
};
let clock = 0;
let wallClock = 160000;
global.performance = {now: () => clock};
global.Date.now = () => wallClock;
let sample = DATA;
global.fetch = async () => ({ok:true, json:async () => sample});
global.setInterval = () => {};
""".replace("DATA", json.dumps(data))
        page = metrics_ui._PAGE.decode()
        script = page.split("<script>", 1)[1].split("</script>", 1)[0]
        checks = """
setImmediate(async () => {
  const rows = elements.clients.children[0].children;
  const headers = rows[0].children.map(cell => cell.textContent);
  const index = name => headers.indexOf(name);
  assert.strictEqual(rows.length, 3);
  assert(!headers.includes('Peer address'));
  assert(!elements.clients.textContent.includes('192.0.2.1'));
  assert(!elements.recent.textContent.includes('192.0.2.1'));
  assert.strictEqual(rows[1].children[0].rowSpan, 2);
  assert.strictEqual(rows[1].children[1].textContent, 'Phone (4404)');
  assert.strictEqual(rows[1].children[2].textContent, '1m 00s');
  assert.strictEqual(rows[1].children[4].textContent, 'Send');
  assert.strictEqual(rows[2].children[0].textContent, 'Recv');
  assert.strictEqual(rows[1].children[index('ADM')].textContent, '2');
  assert.strictEqual(rows[1].children[index('POS')].textContent, '0');
  assert.strictEqual(rows[2].children[index('POS') - 4].textContent, '170');
  assert.strictEqual(rows[2].children[index('NINFO') - 4].textContent, '9');
  assert.strictEqual(rows[2].children[index('ID+NODE') - 4].textContent, '55');
  assert.strictEqual(rows[2].children[index('packet:NEW_APP') - 4].textContent, '4');
  assert.match(rows[0].children[index('POS')].children[0].title, /Position packet/);
  assert.match(rows[0].children[index('NINFO')].children[0].title, /Node information packet/);
  assert.match(rows[0].children[index('ID+NODE')].children[0].title, /Frame identifier \\+ Node information/);
  assert.match(rows[1].children[4].title, /includes blocked frames/);
  assert.match(elements.legend.textContent, /POS = Position packet/);
  const knownLabels = new Set();
  for (const key of sample.known_categories) {
    const [label, description] = categoryInfo(key);
    assert.notStrictEqual(label, key, key);
    assert.notStrictEqual(description, key, key);
    assert(!knownLabels.has(label), 'duplicate abbreviation: ' + label);
    knownLabels.add(label);
  }
  const recent = elements.recent.children[0].children;
  assert.strictEqual(recent[1].children[index('WCFG')].textContent, '1');
  assert.strictEqual(recent[1].children[2].textContent, '2m 00s');
  assert.strictEqual(recent[2].children[index('NODE') - 4].textContent, '106');
  wallClock = 165000;
  await update();
  assert.strictEqual(elements.clients.children[0].children[1].children[2].textContent, '1m 05s');

  function metric(direction, label, section = 'clients') {
    const table = elements[section].children[0].children;
    const columns = table[0].children.map(cell => cell.textContent);
    return table[direction === 'send' ? 1 : 2].children[columns.indexOf(label) - (direction === 'send' ? 0 : 4)];
  }
  assert.strictEqual(metric('send', 'ADM').style.animation, undefined);
  clock = 5000;
  sample.clients[0].bytes_from_client++;
  sample.clients[0].frames_from_client['packet:ADMIN_APP']++;
  sample.clients[0].frames_from_client['packet:NEW_APP'] = 1;
  sample.clients[0].frames_written_to_client['packet:POSITION_APP']++;
  await update();
  assert.strictEqual(metric('send', 'Bytes').style.animation, 'send-activity 60s linear -0s');
  assert.strictEqual(metric('send', 'ADM').style.animation, 'send-activity 60s linear -0s');
  assert.strictEqual(metric('send', 'packet:NEW_APP').style.animation, 'send-activity 60s linear -0s');
  assert.strictEqual(metric('recv', 'POS').style.animation, 'recv-activity 60s linear -0s');
  assert.strictEqual(metric('send', 'HBT').style.animation, undefined);
  assert.strictEqual(metric('recv', 'Bytes').style.animation, undefined);
  clock = 10000;
  await update();
  assert.strictEqual(metric('send', 'ADM').style.animation, 'send-activity 60s linear -5s');
  clock = 12000;
  sample.clients[0].frames_from_client['packet:ADMIN_APP']++;
  await update();
  assert.strictEqual(metric('send', 'ADM').style.animation, 'send-activity 60s linear -0s');
  assert.strictEqual(metric('recv', 'POS').style.animation, 'recv-activity 60s linear -7s');
  clock = 15000;
  await update();
  assert.strictEqual(metric('send', 'Bytes').style.animation, 'send-activity 60s linear -10s');
  assert.strictEqual(metric('recv', 'POS').style.animation, 'recv-activity 60s linear -10s');
  assert.strictEqual(metric('send', 'ADM').style.animation, 'send-activity 60s linear -3s');
  const moved = sample.clients.shift();
  moved.disconnected_at = 165;
  moved.reason = 'closed';
  sample.recent_clients.push(moved);
  clock = 16000;
  await update();
  assert.strictEqual(metric('send', 'ADM', 'recent').style.animation, 'send-activity 60s linear -4s');
  assert.strictEqual(elements.recent.children[0].children[1].children[1].textContent, 'Phone (4404)');
  moved.listen_label = '';
  moved.frames_from_client['packet:ADMIN_APP'] = 0;
  clock = 17000;
  await update();
  assert.strictEqual(elements.recent.children[0].children[1].children[1].textContent, '4404');
  assert.strictEqual(metric('send', 'ADM', 'recent').style.animation, undefined);
  clock = 35000;
  await update();
  assert.strictEqual(metric('send', 'Bytes', 'recent').style.animation, 'send-activity 60s linear -30s');
  clock = 64999;
  await update();
  assert.strictEqual(metric('recv', 'POS', 'recent').style.animation, 'recv-activity 60s linear -59.999s');
  clock = 65000;
  await update();
  assert.strictEqual(metric('send', 'Bytes', 'recent').style.animation, undefined);
  assert.strictEqual(metric('recv', 'POS', 'recent').style.animation, undefined);
});
"""
        node = shutil.which("node")
        assert node is not None
        result = subprocess.run(
            [node, "-e", setup + script + checks],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class UpstreamQueueTests(unittest.TestCase):
    def test_frame_waits_for_reconnect_instead_of_immediate_drop(self):
        service = mux.MeshtasticTcpMux()
        service.outbound.put(mux.OutboundItem(1, ("local", 1), mux.Frame(b"x", mux.pack_frame(b"x"))))
        sent = threading.Event()

        def fake_send(_item):
            sent.set()
            service.stop_event.set()

        service._send_to_upstream = fake_send
        thread = threading.Thread(target=service._outbound_loop)
        thread.start()
        time.sleep(0.05)
        self.assertFalse(sent.is_set())
        service._upstream_connected.set()
        thread.join(1)
        self.assertTrue(sent.is_set())


class UpstreamIdleWatchdogTests(unittest.TestCase):
    def test_stale_connected_socket_is_closed_for_reconnect(self):
        service = mux.MeshtasticTcpMux()
        left, right = socket.socketpair()
        self.addCleanup(right.close)
        with service._upstream_lock:
            service._upstream_sock = left
            service._upstream_state = "connected"
            service._upstream_last_rx_monotonic = time.monotonic() - 10

        with mock.patch.object(mux, "UPSTREAM_IDLE_TIMEOUT_SECONDS", 5):
            self.assertTrue(service._reconnect_idle_upstream())

        self.assertEqual(service._upstream_state, "idle-reconnecting")
        self.assertIsNone(service._upstream_last_rx_monotonic)
        self.assertEqual(service.stats.snapshot()["upstream_idle_reconnects"], 1)
        self.assertEqual(left.fileno(), -1)

    def test_recent_or_disabled_upstream_is_not_closed(self):
        service = mux.MeshtasticTcpMux()
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        with service._upstream_lock:
            service._upstream_sock = left
            service._upstream_last_rx_monotonic = time.monotonic()

        with mock.patch.object(mux, "UPSTREAM_IDLE_TIMEOUT_SECONDS", 5):
            self.assertFalse(service._reconnect_idle_upstream())
        with mock.patch.object(mux, "UPSTREAM_IDLE_TIMEOUT_SECONDS", 0):
            service._upstream_last_rx_monotonic = time.monotonic() - 100
            self.assertFalse(service._reconnect_idle_upstream())
        self.assertGreaterEqual(left.fileno(), 0)


class ServiceIntegrationTests(unittest.TestCase):
    def test_new_and_closing_client_does_not_reset_shared_upstream(self):
        radio_listener = socket.socket()
        radio_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        radio_listener.bind(("127.0.0.1", 0))
        radio_listener.listen()
        radio_listener.settimeout(0.2)
        listen_probe = socket.socket()
        listen_probe.bind(("127.0.0.1", 0))
        mux_port = listen_probe.getsockname()[1]
        listen_probe.close()
        received = []
        accepts = []
        radio_stop = threading.Event()

        def radio():
            conn = None
            parser = mux.FrameParser("fake-radio")
            buf = bytearray()
            try:
                while not radio_stop.is_set():
                    if conn is None:
                        try:
                            conn, _addr = radio_listener.accept()
                            conn.settimeout(0.1)
                            accepts.append(1)
                        except socket.timeout:
                            continue
                        except OSError:
                            break
                    try:
                        data = conn.recv(4096)
                        if not data:
                            conn.close()
                            conn = None
                            continue
                        received.extend(f.payload for f in parser.feed(buf, data))
                    except socket.timeout:
                        continue
            finally:
                if conn:
                    conn.close()

        radio_thread = threading.Thread(target=radio)
        radio_thread.start()
        old = (
            mux.REAL_NODE_HOST,
            mux.REAL_NODE_PORT,
            mux.LISTEN_HOST,
            mux.LISTEN_PORT,
            mux.FILTER_CLIENT_ADMIN,
        )
        mux.REAL_NODE_HOST = "127.0.0.1"
        mux.REAL_NODE_PORT = radio_listener.getsockname()[1]
        mux.LISTEN_HOST = "127.0.0.1"
        mux.LISTEN_PORT = mux_port
        mux.FILTER_CLIENT_ADMIN = False
        service = mux.MeshtasticTcpMux()
        service_thread = threading.Thread(target=service.run)
        service_thread.start()
        clients = []
        try:
            deadline = time.time() + 2
            while time.time() < deadline:
                try:
                    clients.append(socket.create_connection(("127.0.0.1", mux_port), timeout=0.1))
                    break
                except OSError:
                    time.sleep(0.02)
            self.assertTrue(clients)
            clients.append(socket.create_connection(("127.0.0.1", mux_port)))
            # heartbeat is a valid ToRadio message; disconnect is session-local.
            clients[0].sendall(mux.pack_frame(b"\x3a\x00"))
            clients[1].sendall(mux.pack_frame(b"\x20\x01"))
            clients[1].close()
            time.sleep(0.3)
            self.assertIn(b"\x3a\x00", received)
            self.assertNotIn(b"\x20\x01", received)
            self.assertEqual(len(accepts), 1)
        finally:
            for client in clients:
                try:
                    client.close()
                except OSError:
                    pass
            service.stop()
            service_thread.join(2)
            radio_stop.set()
            radio_listener.close()
            radio_thread.join(1)
            (
                mux.REAL_NODE_HOST,
                mux.REAL_NODE_PORT,
                mux.LISTEN_HOST,
                mux.LISTEN_PORT,
                mux.FILTER_CLIENT_ADMIN,
            ) = old


if __name__ == "__main__":
    unittest.main()
