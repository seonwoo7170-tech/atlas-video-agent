"""4단계 확장 스텁: 영상 폴더 감시 -> YouTube Data API v3 업로드.
구현 시 google-api-python-client + OAuth 사용자 동의 필요.
제목/설명 템플릿, AI 고지, 비공개 업로드 후 검수 옵션을 기본값으로 둔다."""
from pathlib import Path

def upload(video: Path, title: str, description: str, privacy: str = "private"):
    raise NotImplementedError("4단계에서 구현")
