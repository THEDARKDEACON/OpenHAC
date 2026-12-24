"""Watch pcbroute route a board, live, in a browser page on 127.0.0.1.

pcbroute ``--dump-board`` gives the parsed board (outline, pads, pours, keepouts, in µm, DSN
orientation) and ``--events`` streams JSON lines while it routes: ``begin``, ``pass``,
``progress``, one ``net`` line with a net's whole copper each time that net is committed (a later
line for the same net replaces it, so rip-up and reroute show), and ``end``. Event coordinates are
in DSN units: µm × ``resolution_um`` from ``begin``.

The page polls ``/events?from=<byte offset>`` and draws on a canvas; no CDN, nothing leaves the
machine. It shows what the router has committed, not a DRC: the routed board still goes through
KiCad's DRC afterwards.
"""

from __future__ import annotations

import html as html_lib
import logging
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger("openhac.route_live")

_MAX_CHUNK = 4 << 20  # bytes of events per poll


def read_event_chunk(path: Path, offset: int, limit: int = _MAX_CHUNK) -> tuple[bytes, int]:
    """Complete lines of *path* from *offset* (at most *limit* bytes), and the next offset.

    A line pcbroute is still writing is left for the next poll, so the page never parses half a
    JSON object.
    """
    try:
        with open(path, "rb") as f:
            f.seek(max(0, int(offset)))
            data = f.read(limit)
    except OSError:
        return b"", offset
    cut = data.rfind(b"\n")
    if cut < 0:
        return b"", offset
    return data[:cut + 1], offset + cut + 1


class _Handler(BaseHTTPRequestHandler):
    server: Any

    def log_message(self, fmt: str, *args: object) -> None:
        logger.debug("%s - " + fmt, self.address_string(), *args)

    def _send(self, code: int, ctype: str, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        live: RouteLiveServer = self.server.live
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", _page(live.title).encode("utf-8"))
        elif u.path == "/board.json":
            try:
                self._send(200, "application/json", live.board_json.read_bytes())
            except OSError:
                self.send_error(404, "board not dumped")
        elif u.path == "/events":
            try:
                offset = int((parse_qs(u.query).get("from") or ["0"])[0])
            except ValueError:
                offset = 0
            data, nxt = read_event_chunk(live.events, offset)
            self._send(200, "application/x-ndjson", data, {"X-Next-Offset": str(nxt)})
        else:
            self.send_error(404, "not found")


class RouteLiveServer:
    """Loopback HTTP server for one routing run's board dump and event stream."""

    def __init__(self, board_json: Path, events: Path, *, title: str) -> None:
        self.board_json, self.events, self.title = Path(board_json), Path(events), title
        self._httpd: ThreadingHTTPServer | None = None
        self.url = ""

    def start(self) -> str:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        httpd.daemon_threads = True
        httpd.live = self  # type: ignore[attr-defined]
        self._httpd = httpd
        host, port = httpd.server_address[:2]
        self.url = f"http://{host}:{port}/"
        threading.Thread(target=httpd.serve_forever, name="openhac-route-live", daemon=True).start()
        return self.url

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def start_route_live(binary: str, dsn_path: Path, events_path: Path, *, open_browser: bool = True) -> RouteLiveServer:
    """Dump the board, empty the event file (pcbroute appends to it) and serve the live page."""
    dsn_path, events_path = Path(dsn_path), Path(events_path)
    board_json = dsn_path.with_suffix(".openhac-route-board.json")
    r = subprocess.run([binary, "-de", str(dsn_path), "--dump-board", str(board_json)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not board_json.is_file():
        logger.warning("pcbroute --dump-board failed (live view shows copper only): %s", r.stderr[-400:])
        board_json.write_text('{"layers":[],"outline":[],"items":[],"keepouts":[],"nets":[]}')
    events_path.write_bytes(b"")
    srv = RouteLiveServer(board_json, events_path, title=dsn_path.stem)
    url = srv.start()
    print(f"Live routing view: {url}", flush=True)
    logger.info("Live routing view at %s", url)
    if open_browser:
        from openhac.compiler.svg_preview import open_preview_browser, want_preview_browser

        if want_preview_browser():
            open_preview_browser(url)
    return srv


def _page(title: str) -> str:
    return _PAGE.replace("__TITLE__", html_lib.escape(title))


_PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>Routing __TITLE__</title>
<style>
 html,body{margin:0;height:100%;background:#0b0f14;color:#d8dee6;font:13px system-ui,sans-serif;overflow:hidden}
 canvas{display:block;position:absolute;inset:0;cursor:grab}
 #hud{position:absolute;top:10px;left:10px;background:#11171ecc;border:1px solid #2a3540;border-radius:6px;
      padding:10px 12px;min-width:260px;backdrop-filter:blur(4px)}
 #hud h1{font-size:14px;margin:0 0 6px}
 .row{display:flex;justify-content:space-between;gap:16px;font-variant-numeric:tabular-nums}
 .row b{font-weight:600}
 #bar{height:6px;background:#26313b;border-radius:3px;margin:8px 0 4px;overflow:hidden}
 #bar>div{height:100%;width:0;background:#4fb37f;transition:width .3s}
 #layers{margin-top:8px;border-top:1px solid #2a3540;padding-top:6px;max-height:40vh;overflow:auto}
 #layers label{display:flex;align-items:center;gap:6px;cursor:pointer;padding:1px 0}
 .sw{width:12px;height:12px;border-radius:2px;display:inline-block}
 #state{font-weight:600}
 .muted{color:#8593a3}
 #help{position:absolute;bottom:8px;left:10px;color:#8593a3}
</style></head><body>
<canvas id="c"></canvas>
<div id="hud">
 <h1>Routing __TITLE__ <span class="muted">· pcbroute</span></h1>
 <div class="row"><span>State</span><span id="state">waiting for router…</span></div>
 <div class="row"><span>Elapsed</span><b id="t">0 s</b></div>
 <div class="row"><span>Phase</span><span id="phase">–</span></div>
 <div id="bar"><div></div></div>
 <div class="row"><span>Routed</span><b id="routed">–</b></div>
 <div class="row"><span>Unrouted</span><b id="unrouted">–</b></div>
 <div class="row"><span>Conflicts</span><span id="conf">–</span></div>
 <div class="row"><span>Nets with copper</span><span id="nets">–</span></div>
 <div id="layers"></div>
</div>
<div id="help">scroll: zoom · drag: pan · double-click: fit · bright: nets just rerouted</div>
<script>
const COLORS=['#c83434','#7fc87f','#ce7d2c','#4fcbcb','#db628b','#a7a5c6','#c8c84a','#5e9ad8',
              '#d18cdb','#6fd0a4','#e0a060','#8ab0e0','#e07a7a','#70c070','#b090e0','#4d7fc4'];
const cv=document.getElementById('c'),ctx=cv.getContext('2d');
let board=null,layers=[],res=10,total=0,offset=0,done=false,view=null;
const nets=new Map();            // name -> {paths: Map(key -> {layer,width,path}), vias:[[size,x,y]], t}
const shown={};                  // layer -> visible
let dirty=true,lastT=0,prog=null,showPours=true;
const $=id=>document.getElementById(id);

function color(layer){
  const i=layers.indexOf(layer); if(i<0) return '#999';
  if(i===layers.length-1&&layers.length>1) return COLORS[15];  // bottom copper blue, as KiCad
  return COLORS[i%15];
}
function viaSize(name){const m=/_(\d+(?:\.\d+)?):/.exec(name||'');return m?parseFloat(m[1]):600;}

function fit(){
  const pts=(board&&board.outline&&board.outline.length)?board.outline:[[0,0],[100000,-100000]];
  let x0=1e18,y0=1e18,x1=-1e18,y1=-1e18;
  for(const [x,y] of pts){x0=Math.min(x0,x);x1=Math.max(x1,x);y0=Math.min(y0,y);y1=Math.max(y1,y);}
  const s=Math.min(cv.width/(x1-x0||1),cv.height/(y1-y0||1))*0.92;
  view={s,cx:(x0+x1)/2,cy:(y0+y1)/2}; dirty=true;
}
function resize(){cv.width=innerWidth*devicePixelRatio;cv.height=innerHeight*devicePixelRatio;
  cv.style.width=innerWidth+'px';cv.style.height=innerHeight+'px'; if(!view) fit(); dirty=true;}
addEventListener('resize',resize);

let staticLayer=null; // Path2D per layer for pads/pours, built once
function buildStatic(){
  staticLayer={pads:{},pours:{},round:{},keep:new Path2D(),outline:new Path2D()};
  for(const L of layers){staticLayer.pads[L]=new Path2D();staticLayer.pours[L]=new Path2D();staticLayer.round[L]=[];}
  const o=board.outline||[];
  if(o.length){staticLayer.outline.moveTo(o[0][0],o[0][1]);for(const [x,y] of o)staticLayer.outline.lineTo(x,y);staticLayer.outline.closePath();}
  for(const it of board.items||[]){
    const L=layers[it.layer]; if(L===undefined) continue;
    if(it.r>0){ for(const s of it.segs) staticLayer.round[L].push([it.r,...s]); continue; }
    const p=it.k==='plane'?staticLayer.pours[L]:staticLayer.pads[L];
    const sg=it.segs; if(!sg.length) continue;
    p.moveTo(sg[0][0],sg[0][1]); for(const s of sg) p.lineTo(s[2],s[3]); p.closePath();
  }
  for(const k of board.keepouts||[]){const sg=k.segs;if(!sg.length)continue;
    staticLayer.keep.moveTo(sg[0][0],sg[0][1]);for(const s of sg)staticLayer.keep.lineTo(s[2],s[3]);staticLayer.keep.closePath();}
}

function layerUI(){
  const box=$('layers'); box.innerHTML='';
  for(const L of layers){ shown[L]=shown[L]!==false;
    const lab=document.createElement('label');
    lab.innerHTML=`<input type="checkbox" ${shown[L]?'checked':''}><span class="sw" style="background:${color(L)}"></span>${L}`;
    lab.querySelector('input').onchange=e=>{shown[L]=e.target.checked;dirty=true;};
    box.appendChild(lab);}
  const pl=document.createElement('label');
  pl.innerHTML=`<input type="checkbox" checked><span class="sw" style="border:1px solid #8593a3"></span>Pours (planes)`;
  pl.querySelector('input').onchange=e=>{showPours=e.target.checked;dirty=true;};
  box.appendChild(pl);
}

function onEvent(ev){
  lastT=ev.t||lastT;
  if(ev.e==='begin'){res=ev.resolution_um||10;total=ev.connections||0;
    if(ev.layers&&ev.layers.length&&!layers.length){layers=ev.layers;layerUI();if(board)buildStatic();}
    $('state').textContent='routing…';}
  else if(ev.e==='pass'){$('phase').textContent=`${ev.phase} · round ${ev.n}`;}
  else if(ev.e==='progress'){prog=ev;}
  else if(ev.e==='net'){
    const paths=new Map();
    for(const [L,w,[ax,ay,bx,by]] of ev.wires){const key=L+'|'+w;
      let e=paths.get(key); if(!e){e={layer:L,width:w/res,path:new Path2D()};paths.set(key,e);}
      e.path.moveTo(ax/res,ay/res); e.path.lineTo(bx/res,by/res);}
    const vias=ev.vias.map(([name,x,y])=>[viaSize(name),x/res,y/res]);
    if(!ev.wires.length&&!ev.vias.length) nets.delete(ev.net);
    else nets.set(ev.net,{paths,vias,t:performance.now()});
  }
  else if(ev.e==='end'){done=true;
    $('state').textContent=ev.ok?`done · ${ev.unrouted} unrouted`:`stopped: ${ev.error||'error'}`;
    $('state').style.color=ev.unrouted===0?'#4fb37f':'#e0a060';
    prog={routed:ev.routed,unrouted:ev.unrouted,conflicts:prog?prog.conflicts:0};}
  dirty=true;
}

function hud(){
  $('t').textContent=lastT>=100?`${Math.floor(lastT/60)} min ${Math.round(lastT%60)} s`:`${lastT.toFixed(1)} s`;
  if(prog){const r=prog.routed,u=prog.unrouted,n=total||(r+u);
    $('routed').textContent=`${r} / ${n}`;$('unrouted').textContent=u;$('conf').textContent=prog.conflicts;
    document.querySelector('#bar>div').style.width=(n?100*r/n:0)+'%';}
  if(!prog&&total){$('routed').textContent=`– / ${total}`;$('unrouted').textContent='first round running…';}
  $('nets').textContent=nets.size;
}

function draw(){
  requestAnimationFrame(draw);
  const now=performance.now(); let flashing=false;
  for(const n of nets.values()) if(now-n.t<900){flashing=true;break;}
  if(!dirty&&!flashing) return; dirty=false; hud();
  ctx.setTransform(1,0,0,1,0,0); ctx.fillStyle='#0b0f14'; ctx.fillRect(0,0,cv.width,cv.height);
  if(!view) return;
  ctx.setTransform(view.s,0,0,-view.s,cv.width/2-view.cx*view.s,cv.height/2+view.cy*view.s);
  const px=1/view.s;  // one screen pixel in µm
  ctx.lineCap='round';ctx.lineJoin='round';
  const order=[...layers].reverse();  // bottom first, top copper last
  if(staticLayer){
    if(showPours) for(const L of order){ if(!shown[L]) continue;
      ctx.globalAlpha=0.035;ctx.fillStyle=color(L);ctx.fill(staticLayer.pours[L]);
      ctx.globalAlpha=0.35;ctx.strokeStyle=color(L);ctx.lineWidth=px;ctx.stroke(staticLayer.pours[L]);}
    ctx.globalAlpha=0.5;ctx.strokeStyle='#8a6d3b';ctx.lineWidth=px;ctx.setLineDash([6*px,4*px]);ctx.stroke(staticLayer.keep);ctx.setLineDash([]);
    ctx.globalAlpha=1;ctx.strokeStyle='#d6c25a';ctx.lineWidth=1.5*px;ctx.stroke(staticLayer.outline);
  }
  for(const L of order){ if(!shown[L]) continue;
    ctx.globalAlpha=0.85;
    for(const n of nets.values()) for(const e of n.paths.values()) if(e.layer===L){
      ctx.strokeStyle=(now-n.t<900)?'#ffffff':color(L);ctx.lineWidth=Math.max(e.width,px);ctx.stroke(e.path);}
    if(staticLayer){ctx.globalAlpha=0.55;ctx.fillStyle=color(L);ctx.fill(staticLayer.pads[L]);
      for(const [r,ax,ay,bx,by] of staticLayer.round[L]){ctx.beginPath();
        if(ax===bx&&ay===by) ctx.arc(ax,ay,r,0,7); else {ctx.lineWidth=2*r;ctx.moveTo(ax,ay);ctx.lineTo(bx,by);ctx.strokeStyle=color(L);ctx.stroke();continue;}
        ctx.fill();}}
  }
  ctx.globalAlpha=1;ctx.fillStyle='#e8e2c0';
  for(const n of nets.values()) for(const [d,x,y] of n.vias){ctx.beginPath();ctx.arc(x,y,Math.max(d/2,1.5*px),0,7);ctx.fill();}
}

let drag=null;
cv.addEventListener('mousedown',e=>{drag=[e.clientX,e.clientY];cv.style.cursor='grabbing';});
addEventListener('mouseup',()=>{drag=null;cv.style.cursor='grab';});
addEventListener('mousemove',e=>{if(!drag||!view)return;const d=devicePixelRatio;
  view.cx-=(e.clientX-drag[0])*d/view.s;view.cy+=(e.clientY-drag[1])*d/view.s;drag=[e.clientX,e.clientY];dirty=true;});
cv.addEventListener('wheel',e=>{e.preventDefault();if(!view)return;const d=devicePixelRatio;
  const mx=e.clientX*d,my=e.clientY*d,wx=view.cx+(mx-cv.width/2)/view.s,wy=view.cy-(my-cv.height/2)/view.s;
  view.s*=Math.exp(-e.deltaY*0.0015);view.cx=wx-(mx-cv.width/2)/view.s;view.cy=wy+(my-cv.height/2)/view.s;dirty=true;},{passive:false});
cv.addEventListener('dblclick',fit);

async function poll(){
  try{const r=await fetch('events?from='+offset);const txt=await r.text();
    offset=parseInt(r.headers.get('X-Next-Offset')||offset);
    if(txt){for(const line of txt.split('\n')) if(line) try{onEvent(JSON.parse(line));}catch(e){}
      setTimeout(poll,done?2000:10);return;}}
  catch(e){if(!done)$('state').textContent='viewer disconnected (router process ended)';else return;}
  setTimeout(poll,done?3000:300);
}
(async()=>{
  try{board=await (await fetch('board.json')).json();}catch(e){board={layers:[],outline:[],items:[],keepouts:[]};}
  if(board.layers&&board.layers.length){layers=board.layers;layerUI();buildStatic();}
  resize();fit();draw();poll();
})();
</script></body></html>
"""
