"""tela serve 프로세스 관리 + v1/videos 비동기 작업 클라이언트."""
import json, os, subprocess, time, urllib.request, urllib.error
from pathlib import Path
class TelaError(RuntimeError): pass
class TelaServer:
    def __init__(self, exe: str, checkpoint: str, host="127.0.0.1", port=8765, extra_args=None, log_path=None):
        self.exe, self.checkpoint, self.host, self.port = exe, checkpoint, host, port
        self.extra_args=extra_args or []; self.log_path=log_path; self.proc=None
    @property
    def base(self): return f"http://{self.host}:{self.port}"
    def start(self, timeout=600):
        cmd=[self.exe,"serve","--checkpoint",self.checkpoint,"--listen",f"{self.host}:{self.port}",*self.extra_args]
        log=open(self.log_path,"ab") if self.log_path else subprocess.DEVNULL
        self.proc=subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT)
        deadline=time.time()+timeout
        while time.time()<deadline:
            if self.proc.poll() is not None: raise TelaError(f"tela 종료됨 code={self.proc.returncode} (로그 확인)")
            try:
                h=self._get("/health")
                if h.get("ready") or h.get("ok"): return h
            except Exception: pass
            time.sleep(2)
        raise TelaError("tela 준비 시간 초과 (모델 로딩이 길 수 있음)")
    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try: self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired: self.proc.kill()
    def _req(self, method, path, payload=None, timeout=30):
        data=json.dumps(payload).encode() if payload is not None else None
        req=urllib.request.Request(self.base+path,data=data,method=method,headers={"Content-Type":"application/json"})
        try:
            with urllib.request.urlopen(req,timeout=timeout) as r:
                body=r.read(); return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            raise TelaError(f"{method} {path} HTTP {e.code}: {e.read()[:300]!r}") from e
    def _get(self,path): return self._req("GET",path,timeout=5)
    def generate_video(self, prompt: str, out_path: Path, params: dict|None=None, poll_interval=3, timeout=3600, on_progress=None) -> Path:
        body={"prompt":prompt,**(params or {})}
        job=self._req("POST","/v1/videos",body)
        vid=job.get("id")
        if not vid: raise TelaError(f"작업 id 없음: {job}")
        deadline=time.time()+timeout
        while time.time()<deadline:
            st=self._req("GET",f"/v1/videos/{vid}")
            status=st.get("status")
            if on_progress: on_progress(st.get("progress"),status)
            if status=="completed": break
            if status=="failed": raise TelaError(f"생성 실패: {st}")
            time.sleep(poll_interval)
        else: raise TelaError("생성 시간 초과")
        out_path.parent.mkdir(parents=True,exist_ok=True)
        with urllib.request.urlopen(self.base+f"/v1/videos/{vid}/content",timeout=120) as r, open(out_path,"wb") as f:
            shutil_copy(r,f)
        return out_path
def shutil_copy(src,dst):
    while True:
        chunk=src.read(1024*256)
        if not chunk: break
        dst.write(chunk)
