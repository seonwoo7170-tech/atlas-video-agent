import hashlib, json, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.parent/"agent"))
from gpu import parse_nvidia_smi
from downloader import download_verified, sha256_file
from tela_client import TelaServer
import tempfile

def test_gpu():
    r=parse_nvidia_smi("NVIDIA GeForce RTX 4070, 12282 MiB, 570.00")
    assert r["ok"] and r["vram_mb"]==12282
    assert not parse_nvidia_smi("NVIDIA GeForce RTX 2070, 8192 MiB, 570.00")["ok"]

class FakeTela(BaseHTTPRequestHandler):
    polls=0
    def log_message(self,*a): pass
    def do_GET(self):
        if self.path=="/health": self._j({"ok":True,"ready":True})
        elif self.path.endswith("/content"):
            body=b"FAKEMP4"; self.send_response(200); self.send_header("Content-Type","video/mp4"); self.end_headers(); self.wfile.write(body)
        elif self.path.startswith("/v1/videos/"):
            FakeTela.polls+=1
            self._j({"status":"completed" if FakeTela.polls>=2 else "in_progress","progress":100 if FakeTela.polls>=2 else 50})
    def do_POST(self):
        assert self.path=="/v1/videos"
        body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["prompt"]
        self._j({"id":"vid_1","status":"queued"})
    def _j(self,obj):
        b=json.dumps(obj).encode(); self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b)

def test_tela_flow():
    srv=HTTPServer(("127.0.0.1",0),FakeTela); threading.Thread(target=srv.serve_forever,daemon=True).start()
    t=TelaServer("unused","unused",port=srv.server_address[1])
    with tempfile.TemporaryDirectory() as d:
        out=t.generate_video("a cat",Path(d)/"r.mp4",poll_interval=0.01)
        assert out.read_bytes()==b"FAKEMP4"
    srv.shutdown()

def test_download_hash():
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/"f.bin"; p.write_bytes(b"hello")
        assert sha256_file(p)==hashlib.sha256(b"hello").hexdigest()
        try:
            download_verified("http://example.com/f",Path(d)/"g.bin","0"*64); assert False
        except ValueError: pass

if __name__=="__main__":
    test_gpu(); test_tela_flow(); test_download_hash(); print("ALL PASS")
