"""PC 에이전트 1단계: 폴링 -> (가짜) 생성 -> 결과 제출.
2단계에서 generate()를 tela 로컬 API 호출로 교체한다."""
import argparse, json, shutil, subprocess, time, urllib.request
from pathlib import Path

from gpu import gpu_check
from tela_client import TelaServer

def http_json(method: str, url: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")

_tela = None
def generate(prompt: str, out_dir: Path, tela_exe=None, checkpoint=None) -> Path:
    global _tela
    out_dir.mkdir(parents=True, exist_ok=True)
    if not tela_exe or not checkpoint:
        p = out_dir / "placeholder.txt"
        p.write_text(f"prompt: {prompt}\n", encoding="utf-8")
        return p
    if _tela is None:
        _tela = TelaServer(tela_exe, checkpoint, extra_args=["--spark","on"], log_path=str(out_dir.parent/"tela.log"))
        print("tela 시작/모델 로딩 중...", _tela.start())
    return _tela.generate_video(prompt, out_dir/"result.mp4",
        on_progress=lambda pct,st: print(f"  진행 {pct}% {st}"))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--tela", help="tela.exe 경로 (없으면 placeholder 모드)")
    ap.add_argument("--checkpoint", help="모델 체크포인트 .safetensors 경로")
    args = ap.parse_args()
    print("GPU:", gpu_check())
    while True:
        job = http_json("GET", f"{args.server}/api/relay/poll")
        if job.get("id"):
            try:
                path = generate(job["prompt"], Path("videos") / job["id"], args.tela, args.checkpoint)
                http_json("POST", f"{args.server}/api/relay/jobs/{job['id']}/result",
                          {"status": "done", "result_path": str(path)})
                print("done", job["id"])
            except Exception as e:
                http_json("POST", f"{args.server}/api/relay/jobs/{job['id']}/result",
                          {"status": "failed", "error": str(e)})
        time.sleep(args.interval)

if __name__ == "__main__":
    main()
