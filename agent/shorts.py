"""쇼핑쇼츠 파이프라인: 대본(JSON) -> 샷별 클립 생성(tela) -> FFmpeg 조립.

로컬 모델은 한 번에 긴 영상을 안정적으로 만들기 어렵다고 보고,
15~30초 쇼츠를 4~6초 샷 여러 개로 나눠 생성한 뒤 이어 붙인다.
자막은 모델에게 그리게 하지 않고 FFmpeg로 굽는다(글자 깨짐 방지).
음성은 샷별 오디오 파일(TTS 결과)을 받아 타이밍에 맞춰 얹는다.

사용법:
  # 이미 만든 클립들로 조립만
  python shorts.py assemble shorts.json --clips clips/ --out out.mp4
  # tela로 샷별 생성까지 (기존 Wowmaru 설치 재사용)
  python shorts.py generate shorts.json ^
      --models-dir "%LOCALAPPDATA%\\wowmaru" --out out.mp4
"""
import argparse, json, os, shutil, subprocess, sys
from pathlib import Path

W, H, FPS = 1080, 1920, 30  # 9:16 쇼츠 규격


def load_spec(path: str) -> dict:
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    shots = spec.get("shots") or []
    if not shots:
        raise SystemExit("shots가 비어 있음")
    total = sum(float(s["seconds"]) for s in shots)
    if not 5 <= total <= 60:
        raise SystemExit(f"총 길이 {total}초: 쇼츠 파이프라인은 5~60초만 받음")
    for i, s in enumerate(shots):
        if not s.get("prompt"):
            raise SystemExit(f"shots[{i}]에 prompt 없음")
    spec["_total_seconds"] = total
    return spec


def shot_prompt(spec: dict, shot: dict) -> str:
    """모든 샷에 같은 제품/인물/스타일 고정 문구를 붙여 일관성을 지킨다."""
    fixed = spec.get("fixed", "")
    tail = ("vertical 9:16, photorealistic, bright daylight, "
            "no on-screen text, no subtitles, no price, no logos, realistic hands")
    return ". ".join(p for p in [fixed, shot["prompt"], tail] if p)


def write_srt(spec: dict, path: Path) -> Path | None:
    lines, t = [], 0.0
    for i, s in enumerate(spec["shots"], 1):
        dur = float(s["seconds"])
        text = (s.get("caption") or s.get("line") or "").strip()
        if text:
            lines.append(f"{i}\n{_ts(t)} --> {_ts(t + dur)}\n{text}\n")
        t += dur
    if not lines:
        return None
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _ts(sec: float) -> str:
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def assemble(spec: dict, clips: list[Path], out: Path,
             voice: Path | None = None, bgm: Path | None = None,
             burn_captions: bool = True) -> Path:
    """클립들을 1080x1920으로 정규화해 이어 붙이고 음성/BGM/자막을 얹는다."""
    if len(clips) != len(spec["shots"]):
        raise SystemExit(f"클립 {len(clips)}개 != 샷 {len(spec['shots'])}개")
    out.parent.mkdir(parents=True, exist_ok=True)
    work = out.parent / (out.stem + "_work"); work.mkdir(exist_ok=True)

    norm = []
    for i, (clip, shot) in enumerate(zip(clips, spec["shots"])):
        dst = work / f"shot{i}.mp4"
        dur = float(shot["seconds"])
        # 짧으면 마지막 프레임으로 채우고, 길면 자른다. 화면은 꽉 채워 크롭.
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,"
              f"crop={W}:{H},fps={FPS},"
              f"tpad=stop_mode=clone:stop_duration={dur}")
        _run(["ffmpeg", "-y", "-i", str(clip), "-vf", vf, "-t", str(dur),
              "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dst)])
        norm.append(dst)

    concat_list = work / "concat.txt"
    concat_list.write_text("".join(f"file '{p.resolve()}'\n" for p in norm),
                           encoding="utf-8")
    joined = work / "joined.mp4"
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
          "-c", "copy", str(joined)])

    srt = write_srt(spec, work / "captions.srt") if burn_captions else None
    cmd = ["ffmpeg", "-y", "-i", str(joined)]
    filters, audio_inputs = [], []
    if srt:
        font = "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR"
        style = (f"FontName={font},FontSize=13,Bold=1,"
                 "PrimaryColour=&HFFFFFF,OutlineColour=&H000000,Outline=2,"
                 "Alignment=2,MarginV=90")
        filters.append(f"subtitles={srt}:force_style='{style}'")
    idx = 1
    if voice:
        cmd += ["-i", str(voice)]; audio_inputs.append((idx, 1.0)); idx += 1
    if bgm:
        cmd += ["-stream_loop", "-1", "-i", str(bgm)]
        audio_inputs.append((idx, 0.15)); idx += 1
    if filters:
        cmd += ["-vf", ",".join(filters)]
    if audio_inputs:
        mix = "".join(f"[{i}:a]volume={v}[a{i}];" for i, v in audio_inputs)
        labels = "".join(f"[a{i}]" for i, _ in audio_inputs)
        cmd += ["-filter_complex",
                mix + f"{labels}amix=inputs={len(audio_inputs)}:duration=first[aout]",
                "-map", "0:v", "-map", "[aout]", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out)]
    _run(cmd)
    return out


def generate(spec: dict, out: Path, *, models_dir: str | None = None,
             tela_exe: str | None = None, checkpoint: str | None = None,
             size: str = "544x960", seed: int | None = None,
             work_dir: str | None = None, vram_budget: str | None = None,
             upscaler: str | None = None, tela_port: int = 8765,
             params: dict | None = None) -> Path:
    """샷별 클립을 tela로 생성한 뒤 조립한다.

    models_dir에는 Wowmaru 설치 폴더나 models 폴더를 넣으면
    bin/tela.exe와 models를 재사용한다.
    """
    from tela_client import TelaServer, frames_for_seconds
    clips_dir = out.parent / (out.stem + "_clips"); clips_dir.mkdir(
        parents=True, exist_ok=True)
    cp_name = "video-generator.safetensors"
    if checkpoint:
        cp = Path(checkpoint)
        if cp.suffix == ".safetensors":
            cp_name = cp.name
            models_dir = models_dir or str(cp.parent)
        else:
            cp_name = checkpoint
    server = TelaServer(exe=tela_exe, models_dir=models_dir, checkpoint=cp_name,
                        port=tela_port, work_dir=work_dir,
                        vram_budget=vram_budget, upscaler=upscaler,
                        log_path=str(clips_dir / "tela.log"))
    print("tela:", server.exe, "| models:", server.models_dir)
    server.start()
    clips = []
    try:
        for i, shot in enumerate(spec["shots"]):
            clip = clips_dir / f"shot{i}.mp4"
            if clip.exists() and clip.stat().st_size > 0:
                print(f"샷 {i + 1}: 기존 클립 재사용 {clip}")
            else:
                # 실제 tela 형식: frames(24fps, 17n+5) + size "WxH".
                # 샷보다 조금 길게 뽑고 조립 단계에서 정확히 자른다.
                p = {"frames": frames_for_seconds(float(shot["seconds"])),
                     "size": size, **(params or {})}
                if seed is not None:
                    p.setdefault("seed", seed + i)
                refs = shot.get("refs") or spec.get("refs")
                if refs:
                    p.setdefault("refs", refs)
                server.generate_video(
                    shot_prompt(spec, shot), clip, params=p,
                    on_progress=lambda pct, st, i=i: print(f"  샷 {i + 1} {pct}% {st}"))
                print(f"샷 {i + 1}: 생성 완료 {clip}")
            clips.append(clip)
    finally:
        server.stop()
    return assemble(spec, clips, out)


FFMPEG = os.environ.get("FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"


def _run(cmd: list[str]) -> None:
    if cmd and cmd[0] == "ffmpeg":
        cmd = [FFMPEG, *cmd[1:]]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"실패: {' '.join(cmd[:3])}...\n{r.stderr[-1500:]}")


def main() -> None:
    ap = argparse.ArgumentParser(description="쇼핑쇼츠 생성/조립")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("assemble"); a.add_argument("spec")
    a.add_argument("--clips", required=True); a.add_argument("--out", required=True)
    a.add_argument("--voice"); a.add_argument("--bgm")
    a.add_argument("--no-captions", action="store_true")
    g = sub.add_parser("generate"); g.add_argument("spec")
    g.add_argument("--models-dir",
                   help="Wowmaru 설치 폴더 또는 models 폴더 (bin/tela.exe 재사용)")
    g.add_argument("--tela", help="tela.exe 경로 (기본: --models-dir에서 자동 탐색)")
    g.add_argument("--checkpoint",
                   help="체크포인트 파일명 (기본 video-generator.safetensors)")
    g.add_argument("--size", default="544x960",
                   help="샷 해상도 WxH (기본 544x960, 빠른 테스트는 352x640)")
    g.add_argument("--seed", type=int, help="기본 시드 (샷마다 +1)")
    g.add_argument("--work-dir"); g.add_argument("--vram-budget")
    g.add_argument("--upscaler"); g.add_argument("--tela-port", type=int, default=8765)
    g.add_argument("--out", required=True)
    args = ap.parse_args()
    spec = load_spec(args.spec)
    if args.cmd == "assemble":
        clips = sorted(Path(args.clips).glob("shot*.mp4"))
        out = assemble(spec, clips, Path(args.out),
                       voice=Path(args.voice) if args.voice else None,
                       bgm=Path(args.bgm) if args.bgm else None,
                       burn_captions=not args.no_captions)
    else:
        if not (args.models_dir or args.tela or args.checkpoint):
            ap.error("generate에는 --models-dir (또는 --tela/--checkpoint)가 필요함")
        out = generate(spec, Path(args.out), models_dir=args.models_dir,
                       tela_exe=args.tela, checkpoint=args.checkpoint,
                       size=args.size, seed=args.seed, work_dir=args.work_dir,
                       vram_budget=args.vram_budget, upscaler=args.upscaler,
                       tela_port=args.tela_port)
    print(f"완료: {out} ({spec['_total_seconds']:.0f}초)")


if __name__ == "__main__":
    main()
