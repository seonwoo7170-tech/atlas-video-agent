"""공통 스키마: 작업 입력, 모드/스타일/토글, script.json 검증.

웹 UI, 서버 큐, 에이전트 파이프라인이 같은 정의를 공유한다.
선택지는 토글만(사용자 설계 원칙), 구조적 선택은 프로그램이 정한다.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_USER = "waiting_user"   # 이미지 확인/승인 대기
    DONE = "done"
    FAILED = "failed"


class Stage(str, Enum):
    QUEUED = "queued"
    ANALYZING = "analyzing"        # 대본 분석 -> script.json
    CHARACTERS = "characters"      # 캐릭터 시트 (이미지 모델)
    KEYFRAMES = "keyframes"        # 장면 키프레임 (이미지 모델)
    WAITING_USER = "waiting_user"  # 이미지 미리보기 확인/승인
    CLIPS = "clips"                # 장면별 영상 (tela)
    NARRATION = "narration"        # TTS
    ASSEMBLING = "assembling"      # FFmpeg 조립
    DONE = "done"
    FAILED = "failed"


STAGE_ORDER = [Stage.ANALYZING, Stage.CHARACTERS, Stage.KEYFRAMES,
               Stage.WAITING_USER, Stage.CLIPS, Stage.NARRATION,
               Stage.ASSEMBLING, Stage.DONE]

STAGE_LABELS = {
    Stage.QUEUED: "대기 중", Stage.ANALYZING: "대본 분석 중",
    Stage.CHARACTERS: "캐릭터 만드는 중", Stage.KEYFRAMES: "장면 이미지 만드는 중",
    Stage.WAITING_USER: "이미지 확인 대기", Stage.CLIPS: "영상 생성 중",
    Stage.NARRATION: "나레이션 입히는 중", Stage.ASSEMBLING: "합치는 중",
    Stage.DONE: "완성", Stage.FAILED: "실패",
}


class Mode(str, Enum):
    VIDEO = "video"          # 영상 (이미지 확인 단계 포함)
    IMAGE = "image"          # 이미지만
    CHARACTER = "character"  # 캐릭터 만들기 (라이브러리 저장)


class Style(str, Enum):
    ANIME = "anime"          # 2D 애니메이션
    REALISTIC = "realistic"  # 실사


@dataclass
class Toggles:
    consistency: bool = True    # 캐릭터 일관성 (이미지 단계)
    narration: bool = True      # TTS 나레이션
    subtitle: bool = True       # 자막 굽기
    vertical: bool = True       # 세로 영상
    youtube: bool = False       # 유튜브 자동 업로드
    auto_approve_images: bool = False  # 이미지 확인 없이 자동 진행


@dataclass
class JobInput:
    prompt: str
    seconds: int = 30
    mode: Mode = Mode.VIDEO
    style: Style = Style.ANIME
    toggles: Toggles = field(default_factory=Toggles)
    genre: str = "story"  # story | history(역사 다큐) | drama(숏드라마) | shorts
    advanced: dict = field(default_factory=dict)  # 숨긴 고급설정 (덮어쓰기 금지 원칙)

    def validate(self) -> None:
        if not self.prompt.strip():
            raise ValueError("입력이 비어 있음")
        if not 5 <= int(self.seconds) <= 600:
            raise ValueError("길이는 5~600초")
        self.mode = Mode(self.mode)
        self.style = Style(self.style)
        if isinstance(self.toggles, dict):
            known = set(Toggles.__dataclass_fields__)
            self.toggles = Toggles(**{k: bool(v) for k, v in self.toggles.items()
                                      if k in known})

    def to_dict(self) -> dict:
        d = asdict(self)
        d["mode"] = self.mode.value
        d["style"] = self.style.value
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "JobInput":
        job = cls(prompt=d.get("prompt", ""), seconds=int(d.get("seconds", 30)),
                  mode=d.get("mode", "video"), style=d.get("style", "anime"),
                  toggles=d.get("toggles") or {}, genre=d.get("genre", "story"),
                  advanced=d.get("advanced") or {})
        job.validate()
        return job

    @property
    def size(self) -> str:
        return "544x960" if self.toggles.vertical else "960x544"


@dataclass
class Job:
    id: str
    prompt: str
    status: JobStatus = JobStatus.QUEUED
    result_path: str | None = None
    error: str | None = None


def validate_script(script: dict, total_seconds: int) -> list[str]:
    """script.json 검증. 문제 목록 반환(빈 목록이면 통과)."""
    problems = []
    scenes = script.get("scenes") or []
    if not scenes:
        return ["장면이 없음"]
    total = sum(float(s.get("seconds", 0)) for s in scenes)
    if abs(total - total_seconds) > 1.0:
        problems.append(f"장면 길이 합계 {total}초 != 요청 {total_seconds}초")
    names = {c.get("name") for c in script.get("characters") or []}
    for i, s in enumerate(scenes, 1):
        if not 2 <= float(s.get("seconds", 0)) <= 10:
            problems.append(f"장면 {i} 길이 {s.get('seconds')}초 (2~10초 권장)")
        if not (s.get("visual") or "").strip():
            problems.append(f"장면 {i} visual 없음")
        for name in s.get("characters") or []:
            if name not in names:
                problems.append(f"장면 {i}의 인물 '{name}'이 characters에 없음")
    return problems
