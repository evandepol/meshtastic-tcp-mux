"""Optional, in-memory metrics and read-only dashboard for the TCP mux."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Deque, Dict, Iterable, Literal, Mapping, Optional, Tuple, TypedDict


class ClientMetrics(TypedDict):
    id: int
    address: str
    port: int
    listen_port: int
    listen_label: str
    connected_at: float
    disconnected_at: Optional[float]
    reason: Optional[str]
    bytes_from_client: int
    bytes_to_client: int
    frames_from_client: Dict[str, int]
    frames_queued_to_client: Dict[str, int]
    frames_written_to_client: Dict[str, int]


def frame_category(metadata: Dict[str, object]) -> str:
    if metadata.get("decode_status") != "decoded":
        return "undecodable"
    fields = metadata.get("frame_fields")
    if not isinstance(fields, list):
        return "unknown"
    if "packet" in fields:
        application = metadata.get("application")
        return f"packet:{application}" if isinstance(application, str) else "packet:other"
    return "control:" + ",".join(str(item) for item in fields) if fields else "control:empty"


class Metrics:
    """Track bounded session and sample history independently of audit consumers."""

    def __init__(self, instance: str) -> None:
        self.instance = instance
        self.lock = threading.Lock()
        self.clients: Dict[int, ClientMetrics] = {}
        self.finished: Deque[ClientMetrics] = deque(maxlen=100)
        self.history: Deque[Dict[str, object]] = deque(maxlen=720)
        self.transitions: Deque[Dict[str, object]] = deque(maxlen=500)

    def connect(self, cid: int, address: Tuple[str, int], listen_port: int, listen_label: str) -> None:
        with self.lock:
            now = time.time()
            self.clients[cid] = {
                "id": cid, "address": address[0], "port": address[1],
                "listen_port": listen_port, "listen_label": listen_label,
                "connected_at": now, "disconnected_at": None, "reason": None,
                "bytes_from_client": 0, "bytes_to_client": 0,
                "frames_from_client": {}, "frames_queued_to_client": {},
                "frames_written_to_client": {},
            }
            self.transitions.append({"time": now, "event": "client_connected", "client_id": cid})

    def disconnect(self, cid: int, reason: str) -> None:
        with self.lock:
            client = self.clients.pop(cid, None)
            if client is not None:
                now = time.time()
                client["disconnected_at"] = now
                client["reason"] = reason
                self.finished.append(client)
                self.transitions.append({"time": now, "event": "client_disconnected", "client_id": cid})

    def transition(self, event: str) -> None:
        with self.lock:
            self.transitions.append({"time": time.time(), "event": event})

    def bytes(self, cid: int, field: Literal["bytes_from_client", "bytes_to_client"], amount: int) -> None:
        with self.lock:
            client = self._find_client(cid)
            if client is not None:
                client[field] += amount

    def frame(
        self, cid: int,
        field: Literal["frames_from_client", "frames_queued_to_client", "frames_written_to_client"],
        category: str,
    ) -> None:
        with self.lock:
            client = self._find_client(cid)
            if client is not None:
                counts = client[field]
                counts[category] = counts.get(category, 0) + 1

    def _find_client(self, cid: int) -> Optional[ClientMetrics]:
        client = self.clients.get(cid)
        if client is not None:
            return client
        return next((entry for entry in reversed(self.finished) if entry["id"] == cid), None)

    def sample(self, stats: Mapping[str, object], health: Mapping[str, object], outbound_queued: int) -> None:
        with self.lock:
            self.history.append({
                "time": time.time(), "stats": dict(stats), "health": dict(health),
                "outbound_queued": outbound_queued,
            })

    def snapshot(self) -> Dict[str, object]:
        with self.lock:
            def copy_clients(clients: Iterable[ClientMetrics]) -> list[ClientMetrics]:
                return [
                    {**client, "frames_from_client": dict(client["frames_from_client"]),
                     "frames_queued_to_client": dict(client["frames_queued_to_client"]),
                     "frames_written_to_client": dict(client["frames_written_to_client"])}
                    for client in clients
                ]
            return {
                "schema_version": 1,
                "instance": self.instance,
                "clients": copy_clients(self.clients.values()),
                "recent_clients": copy_clients(self.finished),
                "history": list(self.history),
                "transitions": list(self.transitions),
            }


_PAGE = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Mux metrics</title><style>
body{font:15px system-ui;margin:1em;padding:0;color:#20242a}
table{border-collapse:collapse;width:100%;margin-bottom:1em}th,td{text-align:left;padding:.4em;border-bottom:1px solid #ddd;white-space:nowrap}
th{background:#eee}small{color:#555}pre{white-space:pre-wrap}svg{width:100%;height:100px;border:1px solid #ddd}
.table-container{overflow-x:auto}abbr{cursor:help}#legend{font-size:.85em}#legend span{display:inline-block;margin:.2em 1em .2em 0}
@keyframes send-activity{from{background-color:rgb(110,190,130)}to{background-color:transparent}}
@keyframes recv-activity{from{background-color:rgb(120,180,220)}to{background-color:transparent}}
</style></head><body><h1>Mux metrics</h1>
<p id="status">Loading...</p><p><small>Send: client to mux (includes blocked frames; not proof of mesh transmission).
Recv: mux to client socket (not proof of receipt). Bytes are socket bytes. Green/blue cells show send/receive
activity detected on refresh and fade over 60 seconds. History resets on restart.</small></p>
<h2>Traffic rate</h2><p><small>Frames per second: radio to mux (blue), clients to mux (green).</small></p>
<svg id="traffic" viewBox="0 0 1000 100" preserveAspectRatio="none" aria-label="Traffic rate chart"></svg>
<h2>Connection activity</h2><p><small>Connections per second: upstream (blue), clients (green). Includes initial connections.</small></p>
<svg id="connections" viewBox="0 0 1000 100" preserveAspectRatio="none" aria-label="Connection activity chart"></svg>
<p><small>Scroll tables horizontally to see all categories.</small></p>
<h2>Connected clients</h2><div id="clients" class="table-container"></div>
<h2>Recent sessions</h2><div id="recent" class="table-container"></div>
<details open><summary>Category legend</summary><div id="legend"></div></details>
<h2>Recent connection events</h2><pre id="events"></pre>
<script>
const categoryNames = new Map([
 ['packet:UNKNOWN_APP',['UNKAPP','Unknown application packet']],
 ['packet:ADMIN_APP',['ADM','Administration packet']],
 ['packet:REMOTE_HARDWARE_APP',['HW','Remote hardware packet']],
 ['packet:POSITION_APP',['POS','Position packet']],
 ['packet:NODEINFO_APP',['NINFO','Node information packet']],
 ['packet:TELEMETRY_APP',['TEL','Telemetry packet']],
 ['packet:ROUTING_APP',['RTE','Routing packet']],
 ['packet:TEXT_MESSAGE_APP',['TXT','Text message packet']],
 ['packet:TEXT_MESSAGE_COMPRESSED_APP',['CTXT','Compressed text message packet']],
 ['packet:WAYPOINT_APP',['WAY','Waypoint packet']],
 ['packet:AUDIO_APP',['AUD','Audio packet']],
 ['packet:DETECTION_SENSOR_APP',['DETECT','Detection sensor packet']],
 ['packet:ALERT_APP',['ALERT','Alert packet']],
 ['packet:KEY_VERIFICATION_APP',['KEY','Key verification packet']],
 ['packet:REMOTE_SHELL_APP',['SHELL','Remote shell packet']],
 ['packet:REPLY_APP',['REPLY','Reply packet']],
 ['packet:IP_TUNNEL_APP',['IP','IP tunnel packet']],
 ['packet:PAXCOUNTER_APP',['PAX','Paxcounter packet']],
 ['packet:STORE_FORWARD_PLUSPLUS_APP',['SF++','Store and forward plus plus packet']],
 ['packet:NODE_STATUS_APP',['NSTAT','Node status packet']],
 ['packet:SERIAL_APP',['SER','Serial packet']],
 ['packet:STORE_FORWARD_APP',['S&F','Store and forward packet']],
 ['packet:RANGE_TEST_APP',['RANGE','Range test packet']],
 ['packet:ZPS_APP',['ZPS','ZPS packet']],
 ['packet:SIMULATOR_APP',['SIM','Simulator packet']],
 ['packet:TRACEROUTE_APP',['TRACE','Traceroute packet']],
 ['packet:NEIGHBORINFO_APP',['NBR','Neighbor information packet']],
 ['packet:ATAK_PLUGIN',['ATAK','ATAK plugin packet']],
 ['packet:MAP_REPORT_APP',['MAP','Map report packet']],
 ['packet:POWERSTRESS_APP',['PWR','Power stress packet']],
 ['packet:LORAWAN_BRIDGE',['LORA','LoRaWAN bridge packet']],
 ['packet:RETICULUM_TUNNEL_APP',['RETIC','Reticulum tunnel packet']],
 ['packet:CAYENNE_APP',['CAY','Cayenne packet']],
 ['packet:ATAK_PLUGIN_V2',['ATAK2','ATAK plugin v2 packet']],
 ['packet:GROUPALARM_APP',['GRP','Group alarm packet']],
 ['packet:PRIVATE_APP',['PRIV','Private application packet']],
 ['packet:ATAK_FORWARDER',['ATAKF','ATAK forwarder packet']],
 ['packet:MAX',['MAX','Maximum port number']],
 ['packet:other',['PKT','Other or unidentified packet']],
 ['control:id',['ID','Frame identifier']],
 ['control:want_config_id',['WCFG','Configuration request']],
 ['control:disconnect',['DISC','Disconnect request']],
 ['control:xmodemPacket',['XMDM','XMODEM packet']],
 ['control:mqttClientProxyMessage',['MQTT','MQTT client proxy message']],
 ['control:heartbeat',['HBT','Heartbeat']],
 ['control:my_info',['INFO','Local node information']],
 ['control:deviceuiConfig',['UI','Device UI configuration']],
 ['control:node_info',['NODE','Node information']],
 ['control:log_record',['LOG','Log record']],
 ['control:metadata',['META','Device metadata']],
 ['control:empty',['EMPTY','Control frame with no populated fields']],
 ['control:channel',['CHAN','Channel configuration']],
 ['control:config',['CFG','Device configuration']],
 ['control:moduleConfig',['MOD','Module configuration']],
 ['control:fileInfo',['FILE','File information']],
 ['control:config_complete_id',['DONE','Configuration completion']],
 ['control:queueStatus',['QUEUE','Radio queue status']],
 ['control:rebooted',['BOOT','Radio reboot notification']],
 ['control:clientNotification',['NOTICE','Client notification']],
 ['control:lockdown_status',['LOCK','Lockdown status']],
 ['undecodable',['ERR','Frame could not be decoded']],
 ['unknown',['UNK','Category unavailable']]
]);
let previousValues = null;
const activeSince = new Map();
const activityFadeMs = 60000;
let refreshing = false;
function categoryInfo(category){
 const known=categoryNames.get(category);
 if(known)return known;
 if(category.startsWith('control:') && category.includes(',')){
  const parts=category.slice(8).split(',').map(field=>categoryNames.get('control:'+field) || [field,field]);
  return [parts.map(part=>part[0]).join('+'),parts.map(part=>part[1]).join(' + ')];
 }
 return [category,category];
}
function legend(categories){
 const root=document.getElementById('legend');root.replaceChildren();
 if(!categories.length){root.textContent='No categories observed.';return}
 categories.forEach(category=>{
  const [label,description]=categoryInfo(category),entry=document.createElement('span');
  entry.textContent=label+' = '+description;entry.title=category;root.append(entry)
 })
}
function formatDuration(seconds){
 const total=Math.max(0,Math.floor(seconds)),days=Math.floor(total/86400),hours=Math.floor(total%86400/3600),minutes=Math.floor(total%3600/60),remaining=total%60;
 const pad=value=>String(value).padStart(2,'0');
 if(days)return days+'d '+hours+'h';
 if(hours)return hours+'h '+pad(minutes)+'m';
 if(minutes)return minutes+'m '+pad(remaining)+'s';
 return remaining+'s';
}
function table(id,rows,categories,now,nextValues) {
 const root=document.getElementById(id); root.replaceChildren();
 if(!rows.length){root.textContent='None';return}
 const t=document.createElement('table'),h=document.createElement('tr');
 ['Session','Listener','Duration','Status','Direction','Bytes'].forEach(x=>{let e=document.createElement('th');e.textContent=x;if(x==='Listener')e.title='Configured listener label and port; not verified client identity';if(x==='Duration')e.title='Elapsed time since this connection was established';h.append(e)});
 categories.forEach(category=>{let [label,description]=categoryInfo(category),th=document.createElement('th'),abbr=document.createElement('abbr');abbr.textContent=label;abbr.title=description+' ('+category+')';th.append(abbr);h.append(th)});
 t.append(h);
 rows.forEach(r=>{
  let send=document.createElement('tr'),recv=document.createElement('tr');
  function cell(row,value,span,title){let e=document.createElement('td');e.textContent=value;if(span)e.rowSpan=2;if(title)e.title=title;row.append(e);return e}
  function metric(row,value,direction,name){
   const e=cell(row,value),key=JSON.stringify([r.id,r.connected_at,direction,name]);
   const previous=previousValues === null ? undefined : previousValues.get(key);
   if(previousValues !== null && value > (previous ?? 0)) activeSince.set(key,now);
   else if(previous !== undefined && value < previous) activeSince.delete(key);
   nextValues.set(key,value);
   const started=activeSince.get(key);
   if(started !== undefined){
    const elapsed=now-started;
    if(elapsed < activityFadeMs) e.style.animation=direction+'-activity '+(activityFadeMs/1000)+'s linear -'+(elapsed/1000)+'s';
    else activeSince.delete(key);
   }
  }
  cell(send,r.id,true);
  cell(send,(r.listen_label ? r.listen_label+' ('+r.listen_port+')' : r.listen_port ?? '-'),true);
  cell(send,formatDuration(((r.disconnected_at ?? Date.now()/1000)-r.connected_at)),true);
  cell(send,r.disconnected_at?'Disconnected: '+r.reason:'Connected',true);
  cell(send,'Send',false,'Client to mux; includes blocked frames and does not prove mesh transmission');metric(send,r.bytes_from_client,'send','bytes');
  categories.forEach(category=>metric(send,r.frames_from_client[category] || 0,'send','category:'+category));
  cell(recv,'Recv',false,'Mux to client socket; does not prove receipt by the client');metric(recv,r.bytes_to_client,'recv','bytes');
  categories.forEach(category=>metric(recv,r.frames_written_to_client[category] || 0,'recv','category:'+category));
  t.append(send,recv)
 });root.append(t)
}
function chart(id,history,keys){
 const svg=document.getElementById(id);svg.replaceChildren();
 if(history.length<2)return;
 let lines=keys.map(k=>history.slice(1).map((s,i)=>Math.max(0,(s.stats[k]-history[i].stats[k])/Math.max(.001,s.time-history[i].time))));
 let max=Math.max(1,...lines.flat());
 lines.forEach((v,i)=>{let p=document.createElementNS('http://www.w3.org/2000/svg','polyline');p.setAttribute('points',v.map((n,j)=>(j*1000/Math.max(1,v.length-1))+','+(98-n*96/max)).join(' '));p.setAttribute('fill','none');p.setAttribute('stroke',i?'green':'blue');p.setAttribute('stroke-width','2');svg.append(p)})
}
async function update(){if(refreshing)return;refreshing=true;try{
 const response=await fetch('/api/metrics.json',{cache:'no-store'});if(!response.ok)throw Error('HTTP '+response.status);
 const m=await response.json(),s=m.history[m.history.length-1];
 document.getElementById('status').textContent=s?m.instance+' | Listener: '+(s.health.listener_alive&&s.health.listening?'healthy':'unavailable')+' | Upstream: '+s.health.upstream_state+' | Clients: '+s.health.client_count+' | Outbound queue: '+s.outbound_queued+' | Upstream connections: '+s.stats.upstream_connects+' | Client connections: '+s.stats.client_connects+' | Dropped: '+s.stats.frames_dropped+' | Blocked: '+s.stats.frames_blocked:'Waiting for first sample';
 const categories=[...new Set([...m.clients,...m.recent_clients].flatMap(r=>[...Object.keys(r.frames_from_client),...Object.keys(r.frames_written_to_client)]))].sort();
 const now=performance.now(),nextValues=new Map();
 table('clients',m.clients,categories,now,nextValues);table('recent',m.recent_clients.slice().reverse(),categories,now,nextValues);legend(categories);
 for(const key of activeSince.keys()) if(!nextValues.has(key)) activeSince.delete(key);
 previousValues=nextValues;
 chart('traffic',m.history,['frames_from_node','frames_from_clients']);chart('connections',m.history,['upstream_connects','client_connects']);
 document.getElementById('events').textContent=m.transitions.slice(-30).reverse().map(e=>new Date(e.time*1000).toLocaleString()+' '+e.event+(e.client_id?' #'+e.client_id:'')).join('\\n')||'None';
 }catch(e){document.getElementById('status').textContent='Metrics unavailable: '+e.message}finally{refreshing=false}}
 update();setInterval(update,5000);
</script></body></html>"""


class MetricsServer:
    def __init__(self, host: str, port: int, snapshot: Callable[[], Dict[str, object]]) -> None:
        self.host = host
        self.port = port
        self.snapshot = snapshot
        self.server: Optional[HTTPServer] = None
        self.thread: Optional[threading.Thread] = None

    def start(self) -> None:
        snapshot = self.snapshot

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/":
                    body, content_type = _PAGE, "text/html; charset=utf-8"
                elif self.path == "/api/metrics.json":
                    body = json.dumps(snapshot(), separators=(",", ":")).encode("utf-8")
                    content_type = "application/json"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosiff")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                logging.debug("metrics HTTP: " + format, *args)

        class Server(HTTPServer):
            def get_request(self) -> Tuple[socket.socket, Any]:
                sock, addr = super().get_request()
                sock.settimeout(2)
                return sock, addr

        self.server = Server((self.host, self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, name="metrics-http", daemon=True)
        self.thread.start()
        logging.warning("metrics dashboard has no authentication or TLS; listening on %s:%d", self.host, self.port)

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            if self.thread is not None:
                self.thread.join(timeout=3)
            self.server = None
