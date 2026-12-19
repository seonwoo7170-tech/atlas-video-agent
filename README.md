# Atlas Video Agent

로컬 GPU 영상 생성 에이전트 구조를 처음부터 새로 작성한 학습 프로젝트.

내 PC GPU로 영상 생성 작업을 돌리는 로컬 에이전트.
웹에서 요청 → 서버 큐 → PC 에이전트 폴링 → tela 로컬 실행 → 결과 업로드 → (확장) 유튜브 자동 업로드.

## 구조
- server/ : 작업 큐 API (FastAPI)
- agent/  : PC 에이전트 (폴링, GPU 검사, tela 호출, 결과 업로드)
- shared/ : 공통 스키마
- docs/PLAN.md : 단계별 구현 계획

## 1단계 실행
서버: `cd server && pip install -r requirements.txt && uvicorn main:app --port 8000`
에이전트: `cd agent && python agent.py --server http://localhost:8000`

## 2단계 tela 연동
- `agent/gpu.py` : nvidia-smi 파싱, RTX 30/40/50 + VRAM 6GB 이상 검사
- `agent/downloader.py` : HTTPS 강제, 이어받기(.part), SHA256 검증, 디스크 공간 검사
- `agent/tela_client.py` : 실제 tela CLI 명령으로 serve 시작/종료, /health 대기,
  POST /v1/videos(frames+size) → 폴링 → /content 다운로드
- `agent/models_manifest.json` : 다운로드 URL/해시 채워 넣는 자리 (해시 없으면 받지 않음)
- 기존 Wowmaru 설치 재사용: `--models-dir`에 설치 폴더나 models 폴더를 주면
  `bin/tela.exe`와 `models`를 자동으로 찾는다 (모델 재다운로드 없음)
- 실행: `python agent.py --server http://localhost:8000 --models-dir "%LOCALAPPDATA%\wowmaru"`
- 테스트: `python tests/test_stage2.py` (가짜 tela 서버로 전체 흐름+명령줄 검증)
- Windows 설치/실행: [docs/INSTALL-WINDOWS.md](docs/INSTALL-WINDOWS.md)

## 쇼핑쇼츠 파이프라인 (agent/shorts.py)
15~30초 쇼츠를 샷으로 나눠 tela로 각각 생성한 뒤 FFmpeg로 조립한다.
자막은 모델이 그리지 않고 FFmpeg로 굽고, 음성(TTS 파일)/BGM을 얹는다.
- 조립만: `python shorts.py assemble shorts.json --clips clips/ --voice voice.m4a --out out.mp4`
- 생성까지: `python shorts.py generate shorts.json --models-dir "%LOCALAPPDATA%\wowmaru" --out out.mp4`
- 대본 JSON: fixed(제품/인물 고정 문구) + shots[{seconds, line, prompt}], 선택 refs[제품 이미지 경로]
- 샷 해상도 기본 544x960 (`--size 352x640`으로 빠른 테스트)
- 미검증: 실제 GPU 생성 품질과 제품 일관성은 실기기에서 확정 필요

## 이미지 파이프라인 + 웹 UI (2026-12-19)
Wowmaru 간편함(웹 입력 → 에이전트 전송 → PC 로컬 생성 → PC 저장)에 이미지 모델
단계를 넣어 캐릭터 일관성을 확보한다. 설계: docs/DESIGN-IMAGE-PIPELINE.md

- 웹 UI: 입력 1개 + 길이 + 토글(캐릭터 일관성/나레이션/자막/세로/유튜브/자동진행),
  모드 3종(영상/이미지만/캐릭터 만들기), 스타일 2택(애니메이션/실사),
  이미지 미리보기/크게보기/장별 다시뽑기/승인 후 영상 진행, 진행 상태 표시
- 파이프라인(agent/pipeline.py): 대본 분석(script.json) → 캐릭터 시트 → 키프레임
  → 이미지 확인 대기 → 장면별 클립(tela) → TTS 나레이션 → FFmpeg 조립.
  단계 상태 머신 + state.json 재개, 실패 단계/장면만 재시도
- 이미지 모듈(agent/image_gen.py): mock 백엔드(모델 없이 흐름 검증) +
  SDXL 로컬 실행부(스타일별 체크포인트/앵커 자동 전환, IP-Adapter 자리)
- 서버(server/main.py): 표준 라이브러리 + SQLite 큐, 설치 불필요
- 캐릭터 라이브러리(library/characters): "@이름"으로 재사용, 숏드라마 연속극
- 역사 다큐: genre=history 시 시대 고증 프롬프트 + 사실 검증 표시

실행 (mock으로 흐름 확인):
  python server/main.py --port 8000 --mock-run   # 브라우저에서 http://127.0.0.1:8000
실행 (실제 에이전트):
  python server/main.py --port 8000
  python agent/agent.py --server http://localhost:8000 --models-dir "%LOCALAPPDATA%\wowmaru" --image-backend sdxl --image-models-dir models
테스트: python tests/test_pipeline.py (mock 전체 흐름 32 checks)

미실측 (사용자 PC에서 확정):
- tela 이미지 참조 필드 형식 (agent/pipeline.py TelaVideoBackend의 refs 자리)
- SDXL 체크포인트 다운로드/라이선스, 장당 생성 시간, VRAM
- TTS 실제 목소리 (현재 mock 무음, CommandTtsBackend 자리 있음)
