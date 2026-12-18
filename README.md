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
- `agent/tela_client.py` : tela serve 시작/종료, /health 대기, POST /v1/videos → 폴링 → /content 다운로드
- `agent/models_manifest.json` : 다운로드 URL/해시 채워 넣는 자리 (해시 없으면 받지 않음)
- 실행: `python agent.py --server http://localhost:8000 --tela bin/tela.exe --checkpoint models/checkpoint.safetensors`
- 테스트: `python tests/test_stage2.py` (가짜 tela 서버로 전체 흐름 검증)
