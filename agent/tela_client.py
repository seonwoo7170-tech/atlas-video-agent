"""tela serve 프로세스 관리 + v1/videos 비동기 작업 클라이언트.

실제 tela CLI(Wowmaru 0.1.12가 실행하는 명령 기준):

    tela.exe serve --listen 127.0.0.1:<port> --models <models-dir> \
        --checkpoint video-generator.safetensors \
        --text-encoder text-encoder.safetensors \
        --video-vae minimax_h3_video_vae_int8_convrot.safetensors \
        --lora generation-adapter.safetensors:1.0:fold \
        --quant dit=int8 --quant text=int8 --quant vae-video-dec=int8 \
        --sampler euler --steps 8 --cfg 1.0 --shift 12/3 \
        --audio generate --spark on --crf 15 --pix-fmt yuv420p \
        --max-body-mb 256 --work-dir <work-dir>

즉 --checkpoint 등은 전체 경로가 아니라 --models 폴더 안의 파일명이다.
영상 요청(POST /v1/videos)은 {"prompt", "frames", "size": "544x960"} 형식이며
MiniMax-H3는 24fps, 프레임 수는 17n+5 격자에 맞춘다.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

FPS = 24
DEFAULT_SIZE = "544x960"  # Wowmaru 9:16 고해상도 프리셋
CHECKPOINT = "video-generator.safetensors"
TEXT_ENCODER = "text-encoder.safetensors"
VIDEO_VAE = "minimax_h3_video_vae_int8_convrot.safetensors"
LORA = "generation-adapter.safetensors:1.0:fold"
REQUIRED_MODEL_FILES = (
    CHECKPOINT,
    TEXT_ENCODER,
    VIDEO_VAE,
    "generation-adapter.safetensors",
)


class TelaError(RuntimeError):
    pass


def frames_for_seconds(seconds: float) -> int:
    """초를 MiniMax-H3 24fps / 17n+5 프레임 격자로 올림한다."""
    if seconds <= 0:
        raise ValueError("seconds는 0보다 커야 함")
    raw = math.ceil(seconds * FPS)
    n = max(0, math.ceil((raw - 5) / 17))
    return 17 * n + 5


@dataclass
class TelaInstall:
    """tela.exe와 models 폴더 위치."""

    exe: Path
    models_dir: Path

    def missing_files(self) -> list[Path]:
        missing = []
        if not self.exe.is_file():
            missing.append(self.exe)
        for name in REQUIRED_MODEL_FILES:
            p = self.models_dir / name
            if not p.is_file():
                missing.append(p)
        return missing

    def validate(self) -> "TelaInstall":
        missing = self.missing_files()
        if missing:
            raise TelaError(
                "tela 설치 파일이 없음:\n  " + "\n  ".join(str(p) for p in missing)
            )
        return self


def _exe_candidates(models_dir: Path) -> list[Path]:
    return [
        models_dir.parent / "bin" / "tela.exe",  # <install>/models + <install>/bin
        models_dir / "bin" / "tela.exe",
        models_dir.parent / "tela.exe",
        models_dir / "tela.exe",
    ]


def resolve_tela_install(
    models_dir: str | Path | None = None,
    tela_exe: str | Path | None = None,
) -> TelaInstall:
    """--models-dir 값 하나로 기존 Wowmaru 설치를 재사용할 수 있게 해석한다.

    받는 형태:
      1) 설치 폴더      예) %LOCALAPPDATA%\\wowmaru
         -> bin\\tela.exe + models\\
      2) models 폴더    예) %LOCALAPPDATA%\\wowmaru\\models
         -> 같은 설치 폴더의 bin\\tela.exe를 찾음
      3) 모델 파일이 직접 든 폴더 (tela.exe는 --tela로 따로 지정 가능)
    """
    if models_dir is None and tela_exe is None:
        raise TelaError("--models-dir 또는 --tela 중 하나는 필요함")

    exe = Path(tela_exe).expanduser() if tela_exe else None
    models: Path | None = None

    if models_dir is not None:
        root = Path(models_dir).expanduser()
        if (root / "models").is_dir() or (root / "bin" / "tela.exe").is_file():
            models = root / "models"
            if exe is None and (root / "bin" / "tela.exe").is_file():
                exe = root / "bin" / "tela.exe"
        else:
            models = root

    if models is not None and exe is None:
        for cand in _exe_candidates(models):
            if cand.is_file():
                exe = cand
                break
        if exe is None:
            # 존재하지 않아도 예상 위치를 돌려줘서 validate()가 정확히 알려준다.
            exe = models.parent / "bin" / "tela.exe"

    if models is None:
        # --tela만 준 경우: <install>/bin/tela.exe -> <install>/models 추정
        assert exe is not None
        models = exe.parent.parent / "models" if exe.parent.name == "bin" else exe.parent / "models"

    return TelaInstall(exe=exe, models_dir=models)


class TelaServer:
    def __init__(
        self,
        exe: str | Path | None = None,
        models_dir: str | Path | None = None,
        *,
        checkpoint: str = CHECKPOINT,
        host: str = "127.0.0.1",
        port: int = 8765,
        work_dir: str | Path | None = None,
        vram_budget: str | None = None,
        upscaler: str | None = None,
        extra_args: list[str] | None = None,
        log_path: str | Path | None = None,
        api_key: str | None = None,
        validate: bool = True,
    ):
        # 구버전 호환: TelaServer(exe, "....safetensors")로 부르면 체크포인트로 본다.
        if models_dir is not None and str(models_dir).endswith(".safetensors"):
            checkpoint_path = Path(models_dir)
            checkpoint = checkpoint_path.name
            models_dir = checkpoint_path.parent
        install = resolve_tela_install(models_dir=models_dir, tela_exe=exe)
        self.install = install
        self.exe = str(install.exe)
        self.models_dir = install.models_dir
        self.checkpoint = checkpoint
        self.host, self.port = host, port
        self.work_dir = (
            Path(work_dir).expanduser()
            if work_dir
            else self.models_dir.parent / ".tela-work"
        )
        self.vram_budget = vram_budget
        self.upscaler = upscaler
        self.extra_args = extra_args or []
        self.log_path = log_path
        self.api_key = api_key or os.environ.get("TELA_API_KEY")
        self.validate = validate
        self.proc = None
        self._log_file = None

    @classmethod
    def from_install_dir(cls, path: str | Path, tela_exe=None, **kwargs) -> "TelaServer":
        """Wowmaru 설치 폴더(또는 그 models 폴더)를 그대로 재사용한다."""
        install = resolve_tela_install(models_dir=path, tela_exe=tela_exe)
        return cls(exe=install.exe, models_dir=install.models_dir, **kwargs)

    @property
    def base(self) -> str:
        return f"http://{self.host}:{self.port}"

    def build_command(self) -> list[str]:
        cmd = [
            self.exe,
            "serve",
            "--listen", f"{self.host}:{self.port}",
            "--models", str(self.models_dir),
            "--checkpoint", self.checkpoint,
            "--text-encoder", TEXT_ENCODER,
            "--video-vae", VIDEO_VAE,
            "--lora", LORA,
            "--quant", "dit=int8",
            "--quant", "text=int8",
            "--quant", "vae-video-dec=int8",
            "--sampler", "euler",
            "--steps", "8",
            "--cfg", "1.0",
            "--shift", "12/3",
            "--audio", "generate",
            "--spark", "on",
            "--crf", "15",
            "--pix-fmt", "yuv420p",
            "--max-body-mb", "256",
            "--work-dir", str(self.work_dir),
        ]
        if self.vram_budget:
            cmd += ["--vram-budget", str(self.vram_budget)]
        if self.upscaler:
            cmd += ["--upscaler", str(self.upscaler)]
        cmd += self.extra_args
        return cmd

    def start(self, timeout: float = 600):
        if self.validate:
            self.install.validate()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        if self.log_path:
            Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)
            self._log_file = open(self.log_path, "ab")
            log = self._log_file
        else:
            log = subprocess.DEVNULL
        env = dict(os.environ)
        if self.api_key:
            env["TELA_API_KEY"] = self.api_key
        self.proc = subprocess.Popen(
            self.build_command(), stdout=log, stderr=subprocess.STDOUT, env=env
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise TelaError(
                    f"tela 종료됨 code={self.proc.returncode} "
                    f"(로그 확인: {self.log_path or '없음'})"
                )
            try:
                h = self._get("/health")
                if h.get("ready") or h.get("ok") or h.get("status") == "ok":
                    return h
            except Exception:
                pass
            time.sleep(2)
        raise TelaError("tela 준비 시간 초과 (모델 로딩이 길 수 있음)")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self._log_file:
            self._log_file.close()
            self._log_file = None

    def _headers(self, json_body: bool = False) -> dict:
        headers = {}
        if json_body:
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _req(self, method, path, payload=None, timeout=30):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers=self._headers(json_body=payload is not None),
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            raise TelaError(f"{method} {path} HTTP {e.code}: {e.read()[:300]!r}") from e

    def _get(self, path):
        return self._req("GET", path, timeout=5)

    @staticmethod
    def normalize_params(params: dict | None) -> dict:
        """구버전 파라미터(duration_seconds/width/height)를 실제 tela 형식으로 바꾼다."""
        p = dict(params or {})
        seconds = p.pop("duration_seconds", None)
        if seconds is None:
            seconds = p.pop("seconds", None)
        else:
            p.pop("seconds", None)
        if seconds is not None and "frames" not in p:
            p["frames"] = frames_for_seconds(float(seconds))
        width = p.pop("width", None)
        height = p.pop("height", None)
        if width and height and "size" not in p:
            p["size"] = f"{int(width)}x{int(height)}"
        return p

    def generate_video(
        self,
        prompt: str,
        out_path: Path,
        params: dict | None = None,
        poll_interval: float = 3,
        timeout: float = 3600,
        on_progress=None,
    ) -> Path:
        body = {"prompt": prompt, **self.normalize_params(params)}
        job = self._req("POST", "/v1/videos", body)
        vid = job.get("id")
        if not vid:
            raise TelaError(f"작업 id 없음: {job}")
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self._req("GET", f"/v1/videos/{vid}")
            status = st.get("status")
            if on_progress:
                on_progress(st.get("progress", st.get("generation_progress")), status)
            if status in ("completed", "complete", "succeeded", "done"):
                break
            if status in ("failed", "error", "cancelled", "canceled"):
                raise TelaError(f"생성 실패: {st}")
            time.sleep(poll_interval)
        else:
            raise TelaError("생성 시간 초과")
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(
            self.base + f"/v1/videos/{vid}/content", headers=self._headers()
        )
        with urllib.request.urlopen(req, timeout=120) as r, open(out_path, "wb") as f:
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
        return out_path
