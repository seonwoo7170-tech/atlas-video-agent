# Windows 설치/실행 가이드 (Atlas Video Agent)

결론부터: 모델을 새로 받을 필요가 없다. 이미 설치된 Wowmaru의
`bin\tela.exe`와 `models` 폴더를 `--models-dir`로 재사용한다.
준비물은 Python, FFmpeg, 그리고 이 프로젝트 코드뿐이다.

## 0. 전제

- NVIDIA RTX 30/40/50 시리즈 GPU (Wowmaru가 이미 모델 검증을 마쳤다면 충족)
- Wowmaru에서 모델 다운로드/검증이 끝난 상태
- **실행 전에 Wowmaru 앱은 종료**한다. 같은 GPU와 포트를 두고 경쟁하면
  한쪽이 실패하거나 VRAM 부족이 난다.
- 디스크: 모델 재사용이라 약 70GB를 또 받지 않는다. 결과 영상과
  `.tela-work` 작업 폴더 공간만 있으면 된다.

## 1. Python / Git / FFmpeg 설치

PowerShell에서 확인:

```powershell
python --version
git --version
ffmpeg -version
```

없으면 설치 (설치 후 PowerShell을 새로 열 것):

```powershell
winget install Python.Python.3.12
winget install Git.Git
winget install Gyan.FFmpeg
```

`python`이 Microsoft Store로 연결되면 `py --version`을 쓰고,
아래 명령의 `python`을 `py`로 바꿔 실행하면 된다.

## 2. 코드 받기

```powershell
cd $HOME
git clone https://github.com/seonwoo7170-tech/atlas-video-agent.git
cd atlas-video-agent\agent
python shorts.py generate --help
```

도움말에 `--models-dir`가 보여야 최신 코드다. 안 보이면 아직
GitHub에 반영 전이므로, 업데이트된 로컬 폴더를 받아서 실행한다.

## 3. Wowmaru 설치 폴더 확인

기본 설치 위치는 `%LOCALAPPDATA%\wowmaru`다.

```powershell
$WOW = "$env:LOCALAPPDATA\wowmaru"
Test-Path "$WOW\bin\tela.exe"
Get-ChildItem "$WOW\models" -Filter *.safetensors | Select-Object Name
```

아래 4개가 있어야 한다. 하나라도 없으면 Wowmaru를 먼저 실행해
모델 다운로드를 끝낸 뒤 다시 확인한다.

- `video-generator.safetensors`
- `text-encoder.safetensors`
- `minimax_h3_video_vae_int8_convrot.safetensors`
- `generation-adapter.safetensors`

설치 위치가 다르면 `$WOW`를 실제 폴더로 바꾼다. `--models-dir`에는
설치 폴더(`...\wowmaru`)와 models 폴더(`...\wowmaru\models`) 둘 다 넣을 수 있다.

## 4. 첫 테스트: 5초 한 샷 (저해상도)

`agent` 폴더에 `test.json`을 만든다.

```json
{
  "fixed": "Same Korean woman in her late 20s, cream knit sweater and beige coat, holding a pair of roasted sweet-potato-shaped rechargeable hand warmers with a warm orange LED glow, winter bus stop in Korea, light snow",
  "shots": [
    {"seconds": 5, "line": "핫팩 하나로는 한 손만 따뜻하잖아요",
     "prompt": "Close-up: one hand holds a sweet-potato hand warmer, the other bare hand trembles from cold, then both hands each hold one warmer and the LED turns on"}
  ]
}
```

실행 (첫 실행은 모델 로딩 때문에 몇 분 걸릴 수 있다):

```powershell
python shorts.py generate test.json `
  --models-dir "$env:LOCALAPPDATA\wowmaru" `
  --size 352x640 --out test.mp4
```

`test.mp4`가 생기면 성공이다. 샷 클립은 `test_clips\shot0.mp4`,
tela 로그는 `test_clips\tela.log`에 남는다.
이미 있는 샷 클립은 재사용하므로, 다시 뽑으려면 해당 클립을 지운다.

## 5. 15초 쇼핑쇼츠 생성

대본 JSON은 `fixed`(제품/인물 고정 문구) + `shots[{seconds, line, prompt}]`
형식이다. `line`은 자막으로 구워진다. 샷은 24fps 기준
프레임 수(17n+5)로 변환돼 조금 길게 생성되고, 조립 때 정확히 잘린다.

```powershell
python shorts.py generate hand-warmer.json `
  --models-dir "$env:LOCALAPPDATA\wowmaru" `
  --size 544x960 --seed 42 --out hand-warmer.mp4
```

- `--size 544x960`: 기본값. 느리거나 VRAM이 부족하면 `352x640`.
- `--seed`: 같은 대본을 재현할 때. 샷마다 시드가 1씩 증가한다.
- 음성/BGM은 조립 단계에서 얹는다:
  `python shorts.py assemble hand-warmer.json --clips hand-warmer_clips --voice voice.m4a --out final.mp4`
- 제품 사진 참조는 대본에 `"refs": ["C:/path/product.png"]`를 넣으면
  각 샷 요청에 함께 전달된다(제품 일관성은 실측 확인 필요).

## 6. 서버 큐 + 에이전트로 실행

터미널 2개를 연다.

```powershell
# 터미널 1: 작업 큐 서버
cd $HOME\atlas-video-agent\server
pip install -r requirements.txt
uvicorn main:app --port 8000
```

```powershell
# 터미널 2: PC 에이전트 (tela를 한 번 띄워 모델 상주)
cd $HOME\atlas-video-agent\agent
python agent.py --server http://localhost:8000 `
  --models-dir "$env:LOCALAPPDATA\wowmaru" `
  --seconds 5 --size 544x960
```

`--models-dir`를 빼면 placeholder 모드(가짜 결과 파일)로 돈다.
큐 흐름만 확인할 때 쓴다.

## 7. 내부에서 실행되는 tela 명령

참고용이다. 직접 칠 필요는 없다.

```text
tela.exe serve --listen 127.0.0.1:8765 --models <models 폴더>
  --checkpoint video-generator.safetensors
  --text-encoder text-encoder.safetensors
  --video-vae minimax_h3_video_vae_int8_convrot.safetensors
  --lora generation-adapter.safetensors:1.0:fold
  --quant dit=int8 --quant text=int8 --quant vae-video-dec=int8
  --sampler euler --steps 8 --cfg 1.0 --shift 12/3
  --audio generate --spark on --crf 15 --pix-fmt yuv420p
  --max-body-mb 256 --work-dir <설치 폴더>\.tela-work
```

체크포인트 등은 전체 경로가 아니라 `--models` 폴더 안의 파일명이다.
영상 요청은 `POST /v1/videos`에 `{"prompt", "frames", "size"}`를 보내고,
`GET /v1/videos/{id}`로 폴링한 뒤 `/content`에서 mp4를 받는다.

## 8. 문제 해결

| 증상 | 확인 |
|---|---|
| `tela 설치 파일이 없음` | 3번의 파일 4개 확인. Wowmaru 모델 다운로드 완료 여부 |
| 포트 사용 중 / health 응답 없음 | Wowmaru 종료 여부. 그래도 안 되면 `--tela-port 8766` |
| VRAM 부족, 생성 실패 | `--size 352x640`으로 낮추기. 다른 GPU 프로그램 종료 |
| `ffmpeg`를 찾을 수 없음 | `winget install Gyan.FFmpeg` 후 PowerShell 재시작. 또는 `FFMPEG` 환경 변수에 ffmpeg.exe 경로 지정 |
| 자막 글자가 깨짐 | Windows 기본 폰트(맑은 고딕)를 쓴다. 그래도 깨지면 대본 JSON이 UTF-8인지 확인 |
| 첫 실행이 오래 걸림 | 모델 로딩 시간이다. `tela.log`에서 진행 확인 |

## 9. 보안

tela 서버는 기본으로 `127.0.0.1`에만 열린다. 외부에 공개하지 말 것.
꼭 열어야 하면 `TELA_API_KEY` 환경 변수를 설정하면 클라이언트가
`Authorization: Bearer` 헤더를 붙여 보낸다.

## 10. 이미지 파이프라인 웹 UI

```powershell
python server\main.py --port 8000 --mock-run
```
브라우저에서 http://127.0.0.1:8000 을 열면 입력/토글/이미지 확인 화면이 뜬다.
mock-run은 모델 없이 흐름만 확인하는 모드다.

실제 생성은 서버와 에이전트를 따로 띄운다:
```powershell
python server\main.py --port 8000
python agent\agent.py --server http://localhost:8000 --models-dir "$env:LOCALAPPDATA\wowmaru" --image-backend sdxl --image-models-dir models
```
SDXL 사용 전 `pip install -r agent\requirements-image.txt` 와
models 폴더에 스타일별 체크포인트(sdxl-anime.safetensors /
sdxl-realistic.safetensors) 배치가 필요하다. 다운로드 URL/해시는
agent/models_manifest.json에 채워 넣는다(해시 없으면 받지 않음).
