import hashlib, json, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.parent/"agent"))
from gpu import parse_nvidia_smi
from downloader import download_verified, sha256_file
from tela_client import TelaServer, frames_for_seconds, resolve_tela_install, REQUIRED_MODEL_FILES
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
        # 실제 tela 형식: frames + size (duration_seconds/width/height 아님)
        assert body["frames"]==124, body  # 5초 -> 24fps 17n+5 격자
        assert body["size"]=="544x960", body
        assert "duration_seconds" not in body and "width" not in body
        self._j({"id":"vid_1","status":"queued"})
    def _j(self,obj):
        b=json.dumps(obj).encode(); self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(b)

def test_tela_flow():
    srv=HTTPServer(("127.0.0.1",0),FakeTela); threading.Thread(target=srv.serve_forever,daemon=True).start()
    t=TelaServer("unused","unused",port=srv.server_address[1],validate=False)
    with tempfile.TemporaryDirectory() as d:
        out=t.generate_video("a cat",Path(d)/"r.mp4",
                             params={"duration_seconds":5,"width":544,"height":960},
                             poll_interval=0.01)
        assert out.read_bytes()==b"FAKEMP4"
    srv.shutdown()

def test_download_hash():
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/"f.bin"; p.write_bytes(b"hello")
        assert sha256_file(p)==hashlib.sha256(b"hello").hexdigest()
        try:
            download_verified("http://example.com/f",Path(d)/"g.bin","0"*64); assert False
        except ValueError: pass

def test_frames_and_command():
    assert frames_for_seconds(2)==56
    assert frames_for_seconds(3)==73
    assert frames_for_seconds(5)==124
    assert frames_for_seconds(15)==362
    with tempfile.TemporaryDirectory() as d:
        root=Path(d)/"wowmaru"; (root/"bin").mkdir(parents=True); (root/"models").mkdir()
        (root/"bin"/"tela.exe").write_bytes(b"x")
        for name in REQUIRED_MODEL_FILES:
            (root/"models"/name).write_bytes(b"x")
        # 설치 폴더와 models 폴더 둘 다 같은 결과
        for given in (root, root/"models"):
            inst=resolve_tela_install(models_dir=given)
            assert inst.exe==root/"bin"/"tela.exe", inst
            assert inst.models_dir==root/"models", inst
            inst.validate()
        t=TelaServer.from_install_dir(root, port=8765)
        cmd=t.build_command()
        joined=" ".join(cmd)
        for frag in ["serve --listen 127.0.0.1:8765",
                     f"--models {root/'models'}",
                     "--checkpoint video-generator.safetensors",
                     "--text-encoder text-encoder.safetensors",
                     "--video-vae minimax_h3_video_vae_int8_convrot.safetensors",
                     "--lora generation-adapter.safetensors:1.0:fold",
                     "--quant dit=int8","--quant text=int8",
                     "--quant vae-video-dec=int8",
                     "--sampler euler --steps 8 --cfg 1.0 --shift 12/3",
                     "--audio generate --spark on --crf 15 --pix-fmt yuv420p",
                     "--max-body-mb 256","--work-dir"]:
            assert frag in joined, (frag, joined)

if __name__=="__main__":
    test_gpu(); test_tela_flow(); test_download_hash(); test_frames_and_command()
    print("ALL PASS")
