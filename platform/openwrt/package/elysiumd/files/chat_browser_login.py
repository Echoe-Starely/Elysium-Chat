"""Human-driven X login on a disposable Firefox profile and its private Marionette socket."""
import base64
import contextlib
import json
import os
import re
import secrets
import socket
import stat
import struct
import subprocess
import tempfile
import time
import urllib.parse
from pathlib import Path

LOGIN = "https://x.com/i/flow/login"
ORIGINS = {"https://x.com","https://www.x.com","https://twitter.com","https://www.twitter.com"}
MAX = 8*1024*1024
SIZE = (960,720)
KEYS = {"Enter":"\ue007","Tab":"\ue004","Backspace":"\ue003","Delete":"\ue017","Escape":"\ue00c",
        "ArrowLeft":"\ue012","ArrowUp":"\ue013","ArrowRight":"\ue014","ArrowDown":"\ue015"}
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
# Marionette serializes elements as native stable references. Replacing a
# visually identical field therefore invalidates the old authorization for input.
SURFACE = """
const visible = el => {const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none'};
let budget=300;
function controlsIn(doc,depth){
 const out=[];
 for(const el of doc.querySelectorAll('a[href],input:not([type=hidden]),button,select,textarea,[role=button],[contenteditable=true],iframe')){
  if(budget===0)break;
  if(!visible(el))continue;
  budget--;
  const r=el.getBoundingClientRect(),item=[el,el.tagName,el.type||'',el.disabled||false,el.readOnly||false,
    el.getAttribute('href')||'',el.getAttribute('autocomplete')||'',r.x,r.y,r.width,r.height];
  if(el.tagName==='IFRAME'&&depth<4){
   try{const sub=el.contentDocument;if(sub&&sub.location.origin===location.origin)
    item.push(sub.documentURI,sub.activeElement,sub.defaultView.performance.timeOrigin,controlsIn(sub,depth+1))}catch{}
  }
  out.push(item);
 }
 return out;
}
const controls=controlsIn(document,0);
return {uri:document.documentURI,origin:location.origin,epoch:performance.timeOrigin,width:innerWidth,height:innerHeight,
 outerWidth,outerHeight,scrollX,scrollY,active:document.activeElement,controls};
"""
INSERT = """
const root=arguments[0], allowed=arguments[1], text=arguments[2];
let doc=document;
if (doc.documentURI!==root || !allowed.includes(doc.location.origin)) return false;
for(let depth=0;depth<8;depth++){
  const el=doc.activeElement;
  if (!el || !allowed.includes(doc.location.origin)) return false;
  if(el.tagName==='IFRAME' || el.tagName==='FRAME'){
    try{ doc=el.contentDocument; }catch{return false;}
    if(!doc || !allowed.includes(doc.location.origin))return false;
    continue;
  }
  if(el.disabled || el.readOnly || !(el.tagName==='TEXTAREA'||el.isContentEditable||
    (el.tagName==='INPUT'&&['text','email','password','search','tel','url','number'].includes(el.type))))return false;
  return doc.execCommand('insertText',false,text);
}
return false;
"""
IDENTITY = """
const el=document.querySelector('a[data-testid="AppTabBar_Profile_Link"]');
return document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"]')&&el&&
  new URL(el.href).origin===location.origin ? el.pathname.split('/').filter(Boolean)[0] : null;
"""


class LoginError(Exception):
    pass


class Manual:
    def __init__(self):
        self.profile = tempfile.TemporaryDirectory(prefix="manual-")
        self.process = self.sock = self.stream = self.surface = None
        self.frame_id = None
        self.seq = 0
        self.lease = secrets.token_hex(16)

    def start(self):
        proxy = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
        if proxy.scheme!="socks5h" or proxy.hostname!="127.0.0.1" or not proxy.port:
            raise LoginError("browser_network")
        directory = Path(self.profile.name)
        prefs = {"marionette.port":0,"remote.prefs.recommended":False,"network.proxy.type":1,
                 "network.proxy.socks":"127.0.0.1","network.proxy.socks_port":proxy.port,
                 "network.proxy.socks_version":5,"network.proxy.socks_remote_dns":True,
                 "network.proxy.no_proxies_on":"","network.proxy.allow_hijacking_localhost":True,
                 "network.captive-portal-service.enabled":False,"network.connectivity-service.enabled":False,
                 "media.peerconnection.enabled":False,"signon.rememberSignons":False,
                 "browser.shell.checkDefaultBrowser":False,"browser.startup.homepage_override.mstone":"ignore",
                 "browser.aboutwelcome.enabled":False,"browser.cache.disk.enable":False,
                 "permissions.default.camera":2,"permissions.default.microphone":2,"permissions.default.geo":2,
                 "services.settings.server":"","app.update.auto":False,"app.normandy.enabled":False,"network.trr.mode":5,
                 "datareporting.healthreport.uploadEnabled":False,"toolkit.telemetry.enabled":False}
        (directory/"user.js").write_text("".join("user_pref(%s,%s);\n"%(json.dumps(k),json.dumps(v)) for k,v in prefs.items()))
        self.process = subprocess.Popen(["/opt/elysium/firefox/firefox","--headless","--no-remote","--marionette",
                    "--profile",str(directory),"about:blank"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,env={"HOME":str(directory),"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"})
        path = directory/"elysium-control.sock"
        self.sock = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(22)
        deadline = time.monotonic()+15
        while True:
            try:
                info = path.lstat()
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
                    raise LoginError("browser_identity")
                self.sock.connect(str(path))
                break
            except (FileNotFoundError,ConnectionRefusedError):
                if self.process.poll() is not None or time.monotonic()>=deadline:
                    raise LoginError("browser_unavailable") from None
                time.sleep(.05)
        self.stream = self.sock.makefile("rb")
        hello = self.receive()
        if hello.get("applicationType")!="gecko" or hello.get("marionetteProtocol")!=3:
            raise LoginError("browser_identity")
        self.rpc("WebDriver:NewSession",{"acceptInsecureCerts":False,"pageLoadStrategy":"eager"})
        self.rpc("WebDriver:SetTimeouts",{"pageLoad":20000,"script":5000,"implicit":0})
        for _ in range(4):
            size = self.script("return [innerWidth,innerHeight,outerWidth,outerHeight]")
            if tuple(size[:2])==SIZE:
                break
            self.rpc("WebDriver:SetWindowRect",{"width":960+size[2]-size[0],"height":720+size[3]-size[1]})
        self.rpc("WebDriver:Navigate",{"url":LOGIN})
        deadline = time.monotonic()+8
        while time.monotonic()<deadline:
            try:
                self.visible(adjust=True)
                return
            except LoginError:
                time.sleep(.1)
        raise LoginError("website_origin")

    def receive(self):
        digits = bytearray()
        while len(digits)<=8:
            char = self.stream.read(1)
            if char==b":" and digits and int(digits)<=MAX:
                return json.loads(self.stream.read(int(digits)))
            if not char.isdigit():
                break
            digits.extend(char)
        raise LoginError("browser_protocol")

    def rpc(self, method, params):
        self.seq += 1
        blob = json.dumps([0,self.seq,method,params],ensure_ascii=False).encode()
        self.sock.sendall(str(len(blob)).encode()+b":"+blob)
        response = self.receive()
        if response[:2] != [1,self.seq] or response[2]:
            err = LoginError("browser_action")
            err.method, err.remote_error = method, response[2]
            raise err
        return response[3]

    def script(self,js,*args):
        self.rpc("WebDriver:SwitchToFrame",{"id":None})
        result = self.rpc("WebDriver:ExecuteScript",{"script":js,"args":list(args),"newSandbox":False,"sandbox":None})
        return result["value"]

    def visible(self, adjust=False):
        state = self.script(SURFACE)
        if state.get("origin") not in ORIGINS or not state.get("uri","").startswith(state["origin"]+"/"):
            raise LoginError("website_origin")
        if (state["width"],state["height"])!=SIZE:
            if adjust:
                self.rpc("WebDriver:SetWindowRect",{"width":960+state["outerWidth"]-state["width"],
                                                    "height":720+state["outerHeight"]-state["height"]})
            raise LoginError("website_stale_frame")
        return state

    def cookies(self):
        result = []
        for c in self.rpc("WebDriver:GetCookies",{})["value"]:
            if c.get("domain","").lstrip(".") not in ("x.com","twitter.com") or not c.get("secure"):
                continue
            result.append(dict(name=c["name"],value=c["value"],domain=c["domain"],path=c["path"],secure=True,
                               httpOnly=bool(c.get("httpOnly")),sameSite=c.get("sameSite"),expires=c.get("expiry")))
        return result

    def frame(self):
        last_error = None
        for _ in range(20):
            try:
                before = self.visible(adjust=True)
                png = self.rpc("WebDriver:TakeScreenshot",{"id":None,"full":False,"scroll":False,"hash":False})["value"]
                after = self.visible(adjust=True)
            except LoginError as exc:
                # A navigation may replace the compositor before its first paint.
                # Only retry observation; an input operation is consumed once.
                self.surface = None
                last_error = exc
                time.sleep(.1)
                continue
            if before!=after:
                time.sleep(.04)
                continue
            if not isinstance(png,str) or len(png)>4*1024*1024-30:
                raise LoginError("website_frame")
            header = base64.b64decode(png[:32],validate=True)
            if header[:8]!=b"\x89PNG\r\n\x1a\n" or struct.unpack("!II",header[16:24])!=SIZE:
                raise LoginError("website_frame")
            if self.surface!=after:
                self.frame_id=secrets.token_hex(16)
            self.surface=after
            name=self.script(IDENTITY)
            authenticated=bool(isinstance(name,str) and re.fullmatch(r"[A-Za-z0-9_]{1,15}",name)
                               and any(c["name"]=="auth_token" for c in self.cookies()))
            return {"Frame":{"width":960,"height":720,"frameId":self.frame_id,"image":"data:image/png;base64,"+png,
                             "authenticated":authenticated,"username":name if authenticated else None}}
        self.surface = None
        raise last_error or LoginError("website_stale_frame")

    def act(self, action):
        if action.get("type")=="refresh":
            return self.frame()
        if not self.frame_id or self.frame_id!=action.get("frameId") or self.visible()!=self.surface:
            self.surface = None
            raise LoginError("website_stale_frame")
        uri = self.surface["uri"]
        self.surface=self.frame_id=None
        typ = action.get("type")
        if typ=="text":
            value = action.get("text")
            if (not isinstance(value,str) or not 0<len(value)<=4096 or any(ord(c)<32 for c in value)
                or not self.script(INSERT,uri,list(ORIGINS),value)):
                raise LoginError("website_focus")
        elif typ in ("click","drag"):
            def move(x,y):
                if not all(type(n) in (int,float) and 0<=n<cap for n,cap in ((x,960),(y,720))):
                    raise LoginError("browser_request")
                trusted = self.script("""
                  const el=document.elementFromPoint(arguments[0],arguments[1]);
                  if (!el||document.documentURI!==arguments[3]) return false;
                  if (!['IFRAME','FRAME'].includes(el.tagName))return true;
                  try { return !!el.contentDocument && arguments[2].includes(el.contentDocument.location.origin) } catch { return false }
                  """,x,y,list(ORIGINS),uri)
                if not trusted:
                    raise LoginError("website_focus")
                return {"type":"pointerMove","duration":0,"origin":"viewport","x":int(x),"y":int(y)}
            actions = [move(action.get("x"),action.get("y")),{"type":"pointerDown","button":0}]
            if typ=="drag":
                actions.append(move(action.get("toX"),action.get("toY")))
            actions.append({"type":"pointerUp","button":0})
            self.rpc("WebDriver:PerformActions",{"actions":[{"type":"pointer","id":"mouse","parameters":{"pointerType":"mouse"},"actions":actions}]})
        elif typ=="key" and action.get("key") in KEYS:
            # A cross-origin frame may display a challenge. Never send keys into that origin.
            if not self.script("return !['IFRAME','FRAME'].includes(document.activeElement?.tagName)"):
                raise LoginError("website_focus")
            value = KEYS[action["key"]]
            self.rpc("WebDriver:PerformActions",{"actions":[{"type":"key","id":"keys","actions":[
                {"type":"keyDown","value":value},{"type":"keyUp","value":value}]}]})
        elif typ=="scroll" and type(action.get("deltaY")) is int and abs(action["deltaY"])<=1440:
            self.rpc("WebDriver:PerformActions",{"actions":[{"type":"wheel","id":"wheel","actions":[{
                "type":"scroll","x":480,"y":360,"origin":"viewport","deltaX":0,"deltaY":action["deltaY"],"duration":0}]}]})
        else:
            raise LoginError("browser_request")
        return self.frame()

    def request(self, op):
        if op=="Start" and self.process is None:
            self.start()
            return {"Started":{"lease":self.lease}}
        if not isinstance(op,dict) or len(op)!=1:
            raise LoginError("browser_request")
        name, args = next(iter(op.items()))
        if args.get("lease")!=self.lease or self.process is None:
            raise LoginError("website_session")
        if name=="Frame":
            return self.frame()
        if name=="Act":
            return self.act(args["action"])
        if name=="Cookies":
            frame=self.frame()["Frame"]
            if frame["authenticated"]:
                cookies=self.cookies()
                self.visible()
                if self.script(IDENTITY)==frame["username"]:
                    return {"Cookies":cookies,"username":frame["username"]}
        raise LoginError("website_login")

    def close(self):
        if self.stream:
            self.stream.close()
        if self.sock:
            self.sock.close()
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.profile.cleanup()


def serve():
    if os.geteuid()!=10003:
        raise SystemExit(1)
    with socket.socket(fileno=3) as conn, conn.makefile("rb") as reader:
        conn.setblocking(True)
        engine = Manual()
        try:
            while True:
                hdr = reader.read(4)
                if not hdr:
                    break
                size, = struct.unpack("!I",hdr)
                if not 0<size<=65536:
                    break
                envelope = json.loads(reader.read(size))["Operation"]
                try:
                    answer = {"Ok":engine.request(envelope["request"])}
                except LoginError as exc:
                    answer = {"Err":str(exc)}
                data = json.dumps({"id":envelope["id"],"result":answer},separators=(",",":")).encode()
                conn.sendall(struct.pack("!I",len(data))+data)
        finally:
            engine.close()


if __name__=="__main__":
    with contextlib.suppress(OSError,ValueError,KeyError,EOFError,struct.error):
        serve()
