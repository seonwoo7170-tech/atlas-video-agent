"""이미지 모델 모듈: 캐릭터 시트 + 장면 키프레임 생성.

백엔드 2종:
- MockImageBackend: 모델 없이 동작하는 자리표시자 PNG 생성 (테스트/미리보기 흐름 검증용)
- SdxlImageBackend: 로컬 SDXL(diffusers) 실행부. 실제 모델 다운로드와 GPU 실측은
  사용자 PC 몫이며, 여기서는 코드와 설정 자리만 만든다. 모델 파일이 없으면
  명확한 오류를 낸다(조용히 가짜로 대체하지 않음).

스타일(애니메이션/실사)에 따라 체크포인트와 프롬프트 앵커가 자동 전환된다.
영상 모델과 동시 상주 금지: 단계 종료 시 unload()로 VRAM을 비운다.
"""
from __future__ import annotations

import hashlib
import json
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- 스타일 프로필

@dataclass
class StyleProfile:
    key: str
    label: str
    checkpoint: str          # models/ 아래 파일명 (다운로드 자리, 해시는 매니페스트에서)
    anchor: str              # 모든 이미지/영상 프롬프트 앞에 붙는 스타일 문장
    negative: str
    video_anchor: str        # tela 영상 프롬프트용 (움직임 중심)


STYLE_PROFILES: dict[str, StyleProfile] = {
    "anime": StyleProfile(
        key="anime", label="애니메이션",
        checkpoint="sdxl-anime.safetensors",
        anchor=("Authentic 2D Japanese anime aesthetic, traditional hand-drawn "
                "cel animation, Kyoto Animation and Makoto Shinkai style, crisp "
                "clean anime line art, vibrant cel-shaded color palette, "
                "hand-painted scenic backgrounds, luminous skies, lens flare "
                "and bloom, delicate rim lighting"),
        negative=("photorealism, 3D render, CGI, realistic skin texture, "
                  "live-action, extra fingers, distorted faces, text, watermark"),
        video_anchor=("2D Japanese anime, hand-drawn cel animation, smooth "
                      "subtle motion, luminous light, no text, no subtitles"),
    ),
    "realistic": StyleProfile(
        key="realistic", label="실사",
        checkpoint="sdxl-realistic.safetensors",
        anchor=("Photorealistic cinematic still, natural skin texture, detailed "
                "fabric and material, soft directional daylight, shallow depth "
                "of field, 35mm film look, realistic hands"),
        negative=("anime, cartoon, illustration, CGI look, plastic skin, "
                  "extra fingers, distorted faces, text, watermark, logo"),
        video_anchor=("Photorealistic live-action footage, natural motion, "
                      "cinematic lighting, no text, no subtitles, no logos"),
    ),
}


def profile_for(style: str) -> StyleProfile:
    if style not in STYLE_PROFILES:
        raise ValueError(f"알 수 없는 스타일: {style} (anime|realistic)")
    return STYLE_PROFILES[style]


# ---------------------------------------------------------------- 요청/결과

@dataclass
class ImageRequest:
    prompt: str
    out_path: Path
    style: str = "anime"
    seed: int = 0
    width: int = 544
    height: int = 960
    reference_images: list[Path] = field(default_factory=list)  # IP-Adapter 참조
    negative: str = ""

    def full_prompt(self) -> str:
        return f"{profile_for(self.style).anchor}, {self.prompt}"

    def full_negative(self) -> str:
        base = profile_for(self.style).negative
        return f"{base}, {self.negative}" if self.negative else base


# ---------------------------------------------------------------- mock 백엔드

def _png_bytes(width: int, height: int, seed_text: str) -> bytes:
    """표준 라이브러리만으로 그라디언트 PNG 생성 (mock 미리보기용)."""
    digest = hashlib.sha256(seed_text.encode()).digest()
    top, bottom = digest[:3], digest[3:6]
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter: none
        t = y / max(height - 1, 1)
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        raw += bytes((r, g, b)) * width

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + chunk(b"IEND", b""))


class MockImageBackend:
    """모델 없이 흐름만 검증하는 백엔드. 프롬프트/시드가 같으면 같은 이미지."""
    name = "mock"

    def generate(self, req: ImageRequest) -> Path:
        req.out_path.parent.mkdir(parents=True, exist_ok=True)
        key = f"{req.style}|{req.seed}|{req.full_prompt()}"
        # 미리보기는 작게 (실제 해상도 기록은 메타에 남김)
        w = min(req.width, 272)
        h = max(1, round(req.height * w / req.width))
        req.out_path.write_bytes(_png_bytes(w, h, key))
        meta = {"backend": self.name, "style": req.style, "seed": req.seed,
                "prompt": req.full_prompt(), "negative": req.full_negative(),
                "width": req.width, "height": req.height,
                "references": [str(p) for p in req.reference_images]}
        req.out_path.with_suffix(".json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return req.out_path

    def unload(self) -> None:
        pass


# ---------------------------------------------------------------- SDXL 백엔드

@dataclass
class SdxlConfig:
    models_dir: Path                     # 체크포인트/IP-Adapter 파일이 있는 폴더
    steps: int = 28
    guidance: float = 7.0
    ip_adapter_scale: float = 0.7        # 캐릭터 참조 강도
    device: str = "cuda"


class SdxlImageBackend:
    """로컬 SDXL 실행부 (diffusers). 실측/다운로드는 사용자 PC에서 확정한다.

    필요 패키지: torch, diffusers, transformers, accelerate (agent/requirements-image.txt)
    필요 파일: models_dir/<스타일 체크포인트>, ip-adapter-faceid 파일(선택).
    """
    name = "sdxl"

    def __init__(self, config: SdxlConfig):
        self.config = config
        self._pipe = None
        self._loaded_style: str | None = None

    def _load(self, style: str):
        if self._pipe is not None and self._loaded_style == style:
            return self._pipe
        self.unload()
        ckpt = self.config.models_dir / profile_for(style).checkpoint
        if not ckpt.exists():
            raise FileNotFoundError(
                f"이미지 모델 파일 없음: {ckpt} "
                f"(models_manifest.json에 URL/해시를 채워 다운로드하거나 직접 배치)")
        try:
            import torch
            from diffusers import StableDiffusionXLPipeline
        except ImportError as e:
            raise RuntimeError(
                "SDXL 실행 패키지 없음: pip install -r agent/requirements-image.txt"
            ) from e
        pipe = StableDiffusionXLPipeline.from_single_file(
            str(ckpt), torch_dtype=torch.float16)
        pipe.to(self.config.device)
        # IP-Adapter FaceID: 파일이 있으면 로드해 캐릭터 참조를 건다.
        ip_file = self.config.models_dir / "ip-adapter-faceid-plusv2_sdxl.bin"
        if ip_file.exists():
            pipe.load_ip_adapter(str(self.config.models_dir),
                                 subfolder="", weight_name=ip_file.name)
            pipe.set_ip_adapter_scale(self.config.ip_adapter_scale)
        self._pipe, self._loaded_style = pipe, style
        return pipe

    def generate(self, req: ImageRequest) -> Path:
        import torch
        from PIL import Image
        pipe = self._load(req.style)
        kwargs = dict(prompt=req.full_prompt(),
                      negative_prompt=req.full_negative(),
                      width=req.width, height=req.height,
                      num_inference_steps=self.config.steps,
                      guidance_scale=self.config.guidance,
                      generator=torch.Generator(self.config.device)
                      .manual_seed(req.seed))
        if req.reference_images and hasattr(pipe, "set_ip_adapter_scale"):
            kwargs["ip_adapter_image"] = [
                Image.open(p).convert("RGB") for p in req.reference_images]
        image = pipe(**kwargs).images[0]
        req.out_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(req.out_path)
        return req.out_path

    def unload(self) -> None:
        """영상 모델 단계 전에 VRAM을 비운다 (동시 상주 금지)."""
        if self._pipe is not None:
            del self._pipe
            self._pipe = None
            self._loaded_style = None
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass


def make_backend(kind: str = "mock", models_dir: str | Path | None = None):
    if kind == "mock":
        return MockImageBackend()
    if kind == "sdxl":
        if not models_dir:
            raise ValueError("sdxl 백엔드에는 models_dir 필요")
        return SdxlImageBackend(SdxlConfig(models_dir=Path(models_dir)))
    raise ValueError(f"알 수 없는 이미지 백엔드: {kind} (mock|sdxl)")
