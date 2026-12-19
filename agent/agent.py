"""PC 에이전트: 서버 큐 폴링 -> tela 로컬 생성 -> 결과 제출.

기존 Wowmaru 설치 재사용(권장):
  python agent.py --server http://localhost:8000 ^
      --models-dir "%LOCALAPPDATA%\\wowmaru"

--models-dir에는 설치 폴더(wowmaru)나 그 안의 models 폴더를 넣으면 된다.
bin\\tela.exe와 models\\를 자동으로 찾는다. --tela로 실행 파일만 따로
지정할 수도 있다. 아무것도 안 주면 placeholder 모드(가짜 결과)로 돈다.
"""
import argparse
import json
import time
import urllib.request
from pathlib import Path

from gpu import gpu_check
from tela_client import DEFAULT_SIZE, TelaServer


def http_json(method: str, url: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")


_tela: TelaServer | None = None


def get_tela(args, log_dir: Path) -> TelaServer | None:
    """tela 서버를 한 번만 띄워 재사용한다(모델 상주)."""
    global _tela
    if not (args.models_dir or args.tela or args.checkpoint):
        return None
    if _tela is None:
        checkpoint = "video-generator.safetensors"
        models_dir = args.models_dir
        if args.checkpoint:
            # 구버전 호환: 전체 경로를 주면 폴더/파일명으로 나눈다.
            cp = Path(args.checkpoint)
            if cp.suffix == ".safetensors":
                checkpoint = cp.name
                models_dir = models_dir or str(cp.parent)
            else:
                checkpoint = args.checkpoint
        _tela = TelaServer(
            exe=args.tela,
            models_dir=models_dir,
            checkpoint=checkpoint,
            port=args.tela_port,
            work_dir=args.work_dir,
            vram_budget=args.vram_budget,
            upscaler=args.upscaler,
            log_path=str(log_dir / "tela.log"),
        )
        print("tela:", _tela.exe, "| models:", _tela.models_dir)
        print("tela 시작/모델 로딩 중...", _tela.start())
    return _tela


def generate(prompt: str, out_dir: Path, args) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    tela = get_tela(args, out_dir.parent)
    if tela is None:
        p = out_dir / "placeholder.txt"
        p.write_text(f"prompt: {prompt}\n", encoding="utf-8")
        return p
    return tela.generate_video(
        prompt,
        out_dir / "result.mp4",
        params={"seconds": args.seconds, "size": args.size},
        on_progress=lambda pct, st: print(f"  진행 {pct}% {st}"),
    )


def add_tela_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument(
        "--models-dir",
        help="Wowmaru 설치 폴더 또는 models 폴더 (bin/tela.exe와 models 재사용)",
    )
    ap.add_argument("--tela", help="tela.exe 경로 (기본: --models-dir에서 자동 탐색)")
    ap.add_argument(
        "--checkpoint",
        help="체크포인트 파일명 (기본 video-generator.safetensors, 전체 경로도 가능)",
    )
    ap.add_argument("--work-dir", help="tela 작업 폴더 (기본: 설치 폴더/.tela-work)")
    ap.add_argument("--vram-budget", help="tela --vram-budget 값 (예: 12GB)")
    ap.add_argument("--upscaler", help="tela --upscaler 값 (예: resolution-enhancer.safetensors:x2:vae=upscale-decoder.safetensors)")
    ap.add_argument("--tela-port", type=int, default=8765)


def run_pipeline_job(server: str, job: dict, args) -> None:
    """서버 큐 작업 1건을 파이프라인으로 실행하고 단계/결과를 보고한다."""
    from pipeline import MockVideoBackend, Pipeline, TelaVideoBackend
    from image_gen import make_backend
    sys_path = Path(__file__).resolve().parent.parent
    import sys as _sys
    _sys.path.insert(0, str(sys_path / "shared"))
    from schema import JobInput
    job_input = JobInput.from_dict(job["input"])
    image_backend = make_backend(args.image_backend,
                                 models_dir=args.image_models_dir)
    tela = get_tela(args, Path("jobs"))
    video_backend = TelaVideoBackend(tela) if tela else MockVideoBackend()
    pipe = Pipeline(job_dir=Path("jobs") / job["id"], job=job_input,
                    image_backend=image_backend, video_backend=video_backend,
                    library_dir=Path("library") / "characters",
                    on_stage=lambda st: http_json(
                        "POST", f"{server}/api/relay/jobs/{job['id']}/result",
                        {"status": "waiting_user" if st["stage"] == "waiting_user"
                         else "running", "stage": st["stage"]}))
    state = pipe.run()
    status = {"done": "done", "waiting_user": "waiting_user"}.get(
        state["stage"], "running")
    http_json("POST", f"{server}/api/relay/jobs/{job['id']}/result",
              {"status": status, "stage": state["stage"],
               "result_path": state.get("result_path")})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--seconds", type=float, default=5.0, help="작업당 영상 길이(초)")
    ap.add_argument("--size", default=DEFAULT_SIZE, help="영상 크기 WxH (기본 544x960)")
    ap.add_argument("--image-backend", choices=["mock", "sdxl"], default="mock",
                    help="이미지 모델 백엔드 (sdxl은 모델 파일 필요)")
    ap.add_argument("--image-models-dir",
                    help="SDXL 체크포인트 폴더 (스타일별 파일)")
    add_tela_args(ap)
    args = ap.parse_args()
    print("GPU:", gpu_check())
    while True:
        job = http_json("GET", f"{args.server}/api/relay/poll")
        if job.get("id"):
            try:
                if job.get("input"):
                    run_pipeline_job(args.server, job, args)
                else:  # 구버전 프롬프트만 있는 작업
                    path = generate(job["prompt"], Path("videos") / job["id"], args)
                    http_json("POST",
                              f"{args.server}/api/relay/jobs/{job['id']}/result",
                              {"status": "done", "stage": "done",
                               "result_path": str(path)})
                print("done", job["id"])
            except Exception as e:
                http_json("POST",
                          f"{args.server}/api/relay/jobs/{job['id']}/result",
                          {"status": "failed", "stage": "failed",
                           "error": str(e)})
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
