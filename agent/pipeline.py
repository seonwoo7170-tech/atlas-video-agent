"""파이프라인 오케스트레이션: 대본 -> 캐릭터 -> 키프레임 -> (확인) -> 클립 -> TTS -> 조립.

- 단계 상태 머신 + state.json: 어느 단계에서 죽어도 그 단계부터 재개한다.
- 실패한 단계/장면만 재시도한다. 이미 만든 산출물은 버리지 않는다.
- 영상 모드는 이미지 확인 단계(waiting_user)에서 멈추고, 승인 후 이어간다.
  auto_approve_images 토글이 켜져 있으면 멈추지 않는다.
- 백엔드는 주입식: 이미지(mock/sdxl), 영상(mock/tela), TTS(mock/외부 명령).
  실제 GPU 생성은 사용자 PC에서 백엔드를 바꿔 끼우는 것으로 확정한다.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "shared"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from schema import JobInput, Mode, Stage, STAGE_LABELS, validate_script  # noqa: E402
from image_gen import ImageRequest, MockImageBackend, profile_for  # noqa: E402

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
MAX_RETRIES = 2


# ---------------------------------------------------------------- 대본 분석

# 역사 다큐: 시대 고증 문구를 장면 프롬프트에 자동으로 붙인다.
HISTORY_SUFFIX = ("historically accurate period clothing, architecture and props, "
                  "no modern objects, documentary composition")


def analyze_script(job: JobInput) -> dict:
    """입력 -> script.json. 1차는 규칙 템플릿, LLM 연동 자리(advanced.llm)는 비워둠.

    - 긴 입력(문장 여러 개): 문장 단위로 장면을 나눈다.
    - 짧은 입력(스토리 한 줄): 기승전결 5장면 템플릿으로 펼친다.
    - "@이름" 표기는 캐릭터 라이브러리 인물로 등록한다(숏드라마 연속극).
    """
    text = job.prompt.strip()
    library_names = re.findall(r"@([\w가-힣]+)", text)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?。])\s+|\n+", text) if s.strip()]
    scene_count = max(3, min(10, round(job.seconds / 6)))
    per_scene = round(job.seconds / scene_count, 1)

    if len(sentences) >= 3:
        # 대본 전문: 문장을 장면 수에 맞춰 묶는다.
        groups: list[list[str]] = [[] for _ in range(scene_count)]
        for i, s in enumerate(sentences):
            groups[min(i * scene_count // len(sentences), scene_count - 1)].append(s)
        visuals = [" ".join(g) for g in groups]
        narrations = visuals[:]
    else:
        beats = ["도입: 주인공의 일상과 결핍을 보여준다",
                 "연결: 예상 못한 매개체로 두 세계가 닿는다",
                 "전개: 대칭처럼 이어지는 두 사람의 하루",
                 "반전: 연결이 끊기고 숨은 진실이 드러난다",
                 "결말: 빛이 바뀌는 순간, 짧은 교차와 여운"]
        visuals = [f"{text} — {beats[i % len(beats)]}" for i in range(scene_count)]
        narrations = [text] + [""] * (scene_count - 1)

    characters = [{"name": n, "description": f"라이브러리 캐릭터 {n}",
                   "library": True} for n in dict.fromkeys(library_names)]
    if not characters and job.mode != Mode.IMAGE:
        characters = [{"name": "주인공", "description": text[:80]}]
    if job.mode == Mode.CHARACTER and not characters:
        characters = [{"name": text[:20] or "새 캐릭터", "description": text}]

    scenes = []
    for i in range(scene_count):
        visual = visuals[i]
        if job.genre == "history":
            visual = f"{visual}, {HISTORY_SUFFIX}"
        scenes.append({
            "index": i + 1, "seconds": per_scene,
            "characters": [c["name"] for c in characters],
            "visual": visual,
            "narration": narrations[i] if job.toggles.narration else "",
            "camera": "slow push-in" if i % 2 == 0 else "gentle tracking shot",
        })
    # 길이 합계 보정 (마지막 장면)
    scenes[-1]["seconds"] = round(
        job.seconds - per_scene * (scene_count - 1), 1)
    return {"title": text[:40], "style": job.style.value, "genre": job.genre,
            "characters": characters, "scenes": scenes,
            "fact_check": ("역사 장르는 대본 사실 검증 필요: 출처 확인 후 승인"
                           if job.genre == "history" else None)}


# ---------------------------------------------------------------- 백엔드 자리

class MockVideoBackend:
    """ffmpeg 단색 클립으로 흐름만 검증. 실제 생성은 tela 백엔드."""
    name = "mock"

    def generate_clip(self, prompt: str, seconds: float, size: str,
                      out: Path, reference: Path | None = None) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        color = hashlib.sha256(prompt.encode()).hexdigest()[:6]
        w, h = size.split("x")
        _run([FFMPEG, "-y", "-f", "lavfi",
              "-i", f"color=c=0x{color}:s={w}x{h}:r=24:d={seconds}",
              "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)])
        return out


class TelaVideoBackend:
    """실제 tela 연동. 이미지 참조 필드 형식은 사용자 PC 실측으로 확정한다.

    현재는 키프레임 경로를 refs로 넘기는 자리만 만든다(shorts.py와 같은 방식).
    """
    name = "tela"

    def __init__(self, server):  # tela_client.TelaServer
        self.server = server

    def generate_clip(self, prompt, seconds, size, out, reference=None):
        from tela_client import frames_for_seconds
        params = {"frames": frames_for_seconds(seconds), "size": size}
        if reference is not None:
            params["refs"] = [str(reference)]  # TODO(실측): 필드명/형식 확정
        return self.server.generate_video(prompt, out, params=params)


class MockTtsBackend:
    """무음 wav 자리표시자. 실제 TTS는 외부 명령/로컬 모델로 교체한다."""
    name = "mock"

    def synthesize(self, text: str, seconds: float, out: Path) -> Path:
        out.parent.mkdir(parents=True, exist_ok=True)
        rate = 16000
        with wave.open(str(out), "wb") as wf:
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(rate)
            wf.writeframes(b"\x00\x00" * int(rate * seconds))
        return out


class CommandTtsBackend:
    """외부 TTS 명령 연동 자리. {text} {out} 자리표시자를 치환해 실행한다."""
    name = "command"

    def __init__(self, command_template: str):
        self.template = command_template

    def synthesize(self, text, seconds, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = self.template.replace("{text}", text).replace("{out}", str(out))
        subprocess.run(cmd, shell=True, check=True)
        return out


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"실패: {' '.join(cmd[:3])}...\n{r.stderr[-1200:]}")


# ---------------------------------------------------------------- 파이프라인

@dataclass
class Pipeline:
    job_dir: Path
    job: JobInput
    image_backend: object = field(default_factory=MockImageBackend)
    video_backend: object = field(default_factory=MockVideoBackend)
    tts_backend: object = field(default_factory=MockTtsBackend)
    library_dir: Path | None = None   # 캐릭터 라이브러리 (숏드라마)
    on_stage: object = None           # 콜백(stage, detail) - 서버 보고용

    # ---- 상태 파일
    @property
    def state_path(self) -> Path:
        return self.job_dir / "state.json"

    def load_state(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"stage": Stage.QUEUED.value, "done_stages": [],
                "attempts": {}, "errors": [], "images": [], "approved": False,
                "result_path": None, "updated_at": None}

    def save_state(self, state: dict) -> None:
        state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.job_dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        if self.on_stage:
            self.on_stage(state)

    def _seed(self, key: str, attempt: int = 0) -> int:
        base = int(hashlib.sha256(
            f"{self.job.prompt}|{key}".encode()).hexdigest()[:8], 16)
        return base + attempt * 1000

    # ---- 단계 실행기: 완료된 단계는 건너뛰고, 실패 시 그 단계만 재시도
    def run(self) -> dict:
        self.job_dir.mkdir(parents=True, exist_ok=True)
        (self.job_dir / "input.json").write_text(
            json.dumps(self.job.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8")
        state = self.load_state()
        try:
            for stage, fn in [
                    (Stage.ANALYZING, self._stage_analyze),
                    (Stage.CHARACTERS, self._stage_characters),
                    (Stage.KEYFRAMES, self._stage_keyframes)]:
                self._run_stage(state, stage, fn)
            if self.job.mode == Mode.IMAGE or self.job.mode == Mode.CHARACTER:
                return self._finish(state)
            if not state["approved"] and not self.job.toggles.auto_approve_images:
                state["stage"] = Stage.WAITING_USER.value
                self.save_state(state)
                return state  # 이미지 확인 대기에서 멈춤 (승인 후 run() 재호출)
            for stage, fn in [
                    (Stage.CLIPS, self._stage_clips),
                    (Stage.NARRATION, self._stage_narration),
                    (Stage.ASSEMBLING, self._stage_assemble)]:
                self._run_stage(state, stage, fn)
            return self._finish(state)
        except Exception as e:  # 단계 정보 포함해 기록, 재호출 시 그 단계부터
            state["stage"] = Stage.FAILED.value
            state["errors"].append({"error": str(e),
                                    "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
            self.save_state(state)
            raise

    def _run_stage(self, state: dict, stage: Stage, fn) -> None:
        if stage.value in state["done_stages"]:
            return
        state["stage"] = stage.value
        self.save_state(state)
        last_error = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                fn(state)
                state["done_stages"].append(stage.value)
                self.save_state(state)
                return
            except Exception as e:
                last_error = e
                state["attempts"][stage.value] = attempt + 1
                self.save_state(state)
        raise RuntimeError(f"{STAGE_LABELS[stage]} 실패: {last_error}")

    def _finish(self, state: dict) -> dict:
        state["stage"] = Stage.DONE.value
        self.save_state(state)
        return state

    # ---- 개별 단계
    def _script(self) -> dict:
        return json.loads((self.job_dir / "script.json").read_text("utf-8"))

    def _stage_analyze(self, state: dict) -> None:
        script = analyze_script(self.job)
        problems = validate_script(script, self.job.seconds)
        if problems:
            raise ValueError("; ".join(problems))
        (self.job_dir / "script.json").write_text(
            json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")

    def _char_dir(self, name: str) -> Path:
        safe = re.sub(r"[^\w가-힣-]", "_", name)
        return self.job_dir / "characters" / safe

    def _stage_characters(self, state: dict) -> None:
        if not self.job.toggles.consistency and self.job.mode == Mode.VIDEO:
            return  # 일관성 OFF: 기존 텍스트 방식
        script = self._script()
        w, h = (int(x) for x in self.job.size.split("x"))
        for char in script["characters"]:
            name = char["name"]
            # 라이브러리에 있으면 재사용 (숏드라마 연속극)
            if self.library_dir:
                lib = self.library_dir / re.sub(r"[^\w가-힣-]", "_", name)
                if (lib / "sheet_front.png").exists():
                    dst = self._char_dir(name)
                    dst.mkdir(parents=True, exist_ok=True)
                    for f in lib.glob("sheet_*.png"):
                        shutil.copy(f, dst / f.name)
                    self._register_images(state, dst, "character", name)
                    continue
            views = [("front", "front view, full body, standing, plain background"),
                     ("side", "side profile view, plain background"),
                     ("expr", "face close-up, gentle expression, plain background")]
            for view, pose in views:
                out = self._char_dir(name) / f"sheet_{view}.png"
                if not out.exists():
                    self.image_backend.generate(ImageRequest(
                        prompt=f"character sheet, {char['description']}, {pose}",
                        out_path=out, style=self.job.style.value,
                        seed=self._seed(f"char:{name}"), width=w, height=h))
            self._register_images(state, self._char_dir(name), "character", name)
            if self.library_dir:  # 다음 화를 위해 라이브러리에 저장
                lib = self.library_dir / re.sub(r"[^\w가-힣-]", "_", name)
                lib.mkdir(parents=True, exist_ok=True)
                for f in self._char_dir(name).glob("sheet_*.png"):
                    shutil.copy(f, lib / f.name)
        self.image_backend.unload()

    def _stage_keyframes(self, state: dict) -> None:
        if not self.job.toggles.consistency and self.job.mode == Mode.VIDEO:
            return
        script = self._script()
        w, h = (int(x) for x in self.job.size.split("x"))
        for scene in script["scenes"]:
            out = self.job_dir / "keyframes" / f"scene{scene['index']:02d}.png"
            if out.exists():
                continue
            refs = [self._char_dir(n) / "sheet_front.png"
                    for n in scene["characters"]
                    if (self._char_dir(n) / "sheet_front.png").exists()]
            self.image_backend.generate(ImageRequest(
                prompt=f"{scene['visual']}, {scene['camera']}",
                out_path=out, style=self.job.style.value,
                seed=self._seed(f"scene:{scene['index']}"),
                width=w, height=h, reference_images=refs))
        self._register_images(state, self.job_dir / "keyframes", "keyframe", "")
        self.image_backend.unload()  # 영상 단계 전 VRAM 해제

    def _register_images(self, state: dict, folder: Path,
                         kind: str, owner: str) -> None:
        known = {img["path"] for img in state["images"]}
        for f in sorted(folder.glob("*.png")):
            rel = str(f.relative_to(self.job_dir))
            if rel not in known:
                state["images"].append({"path": rel, "kind": kind,
                                        "owner": owner, "seed_attempt": 0})

    def _stage_clips(self, state: dict) -> None:
        script = self._script()
        anchor = profile_for(self.job.style.value).video_anchor
        for scene in script["scenes"]:
            out = self.job_dir / "clips" / f"scene{scene['index']:02d}.mp4"
            if out.exists() and out.stat().st_size > 0:
                continue  # 장면 단위 재개
            keyframe = (self.job_dir / "keyframes"
                        / f"scene{scene['index']:02d}.png")
            prompt = f"{anchor}, {scene['visual']}, {scene['camera']}"
            self.video_backend.generate_clip(
                prompt, float(scene["seconds"]), self.job.size, out,
                reference=keyframe if keyframe.exists() else None)
            state["progress"] = f"장면 {scene['index']}/{len(script['scenes'])}"
            self.save_state(state)

    def _stage_narration(self, state: dict) -> None:
        if not self.job.toggles.narration:
            return
        script = self._script()
        parts = []
        for scene in script["scenes"]:
            out = self.job_dir / "audio" / f"scene{scene['index']:02d}.wav"
            if not out.exists():
                try:
                    self.tts_backend.synthesize(
                        scene.get("narration", ""), float(scene["seconds"]), out)
                except Exception:
                    # TTS 실패 시 나레이션 없이 진행 (영상은 살린다)
                    MockTtsBackend().synthesize("", float(scene["seconds"]), out)
                    state.setdefault("warnings", []).append(
                        f"장면 {scene['index']} TTS 실패, 무음으로 대체")
            parts.append(out)
        # 장면 음성을 이어 붙여 narration.wav 하나로
        listing = self.job_dir / "audio" / "concat.txt"
        listing.write_text("".join(f"file '{p.resolve()}'\n" for p in parts),
                           encoding="utf-8")
        _run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
              "-c", "copy", str(self.job_dir / "audio" / "narration.wav")])

    def _stage_assemble(self, state: dict) -> None:
        script = self._script()
        clips = [self.job_dir / "clips" / f"scene{s['index']:02d}.mp4"
                 for s in script["scenes"]]
        missing = [str(c) for c in clips if not c.exists()]
        if missing:
            raise RuntimeError(f"클립 없음: {missing}")
        out = self.job_dir / "output.mp4"
        listing = self.job_dir / "clips" / "concat.txt"
        listing.write_text("".join(f"file '{c.resolve()}'\n" for c in clips),
                           encoding="utf-8")
        joined = self.job_dir / "clips" / "joined.mp4"
        _run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
              "-c", "copy", str(joined)])
        cmd = [FFMPEG, "-y", "-i", str(joined)]
        filters = []
        if self.job.toggles.subtitle:
            srt = self._write_srt(script)
            if srt:
                font = "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR"
                filters.append(
                    f"subtitles={srt}:force_style='FontName={font},FontSize=13,"
                    "Bold=1,PrimaryColour=&HFFFFFF,OutlineColour=&H000000,"
                    "Outline=2,Alignment=2,MarginV=90'")
        narration = self.job_dir / "audio" / "narration.wav"
        has_audio = self.job.toggles.narration and narration.exists()
        if has_audio:
            cmd += ["-i", str(narration)]
        if filters:
            cmd += ["-vf", ",".join(filters)]
        if has_audio:
            cmd += ["-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"]
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(out)]
        _run(cmd)
        state["result_path"] = str(out)

    def _write_srt(self, script: dict) -> Path | None:
        lines, t = [], 0.0
        for i, s in enumerate(script["scenes"], 1):
            text = (s.get("narration") or "").strip()
            if text:
                lines.append(f"{i}\n{_ts(t)} --> {_ts(t + s['seconds'])}\n{text}\n")
            t += float(s["seconds"])
        if not lines:
            return None
        path = self.job_dir / "captions.srt"
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    # ---- 이미지 확인/재생성/승인 (웹 UI 연동)
    def approve_images(self) -> dict:
        state = self.load_state()
        state["approved"] = True
        self.save_state(state)
        return state

    def regenerate_image(self, rel_path: str) -> dict:
        """이미지 한 장만 시드를 바꿔 다시 뽑는다 (장별 다시뽑기)."""
        state = self.load_state()
        target = self.job_dir / rel_path
        if not target.exists() or self.job_dir not in target.resolve().parents:
            raise ValueError(f"이미지 없음: {rel_path}")
        entry = next((i for i in state["images"] if i["path"] == rel_path), None)
        attempt = (entry["seed_attempt"] + 1) if entry else 1
        meta_path = target.with_suffix(".json")
        meta = json.loads(meta_path.read_text("utf-8")) if meta_path.exists() else {}
        w, h = (int(x) for x in self.job.size.split("x"))
        self.image_backend.generate(ImageRequest(
            prompt=meta.get("prompt", self.job.prompt), out_path=target,
            style=self.job.style.value,
            seed=self._seed(rel_path, attempt), width=w, height=h,
            reference_images=[Path(p) for p in meta.get("references", [])]))
        if entry:
            entry["seed_attempt"] = attempt
        self.save_state(state)
        return state


def _ts(sec: float) -> str:
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
