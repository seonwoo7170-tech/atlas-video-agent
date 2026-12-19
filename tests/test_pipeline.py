"""mock 백엔드로 전체 파이프라인 + 서버 API 검증.

실행: python tests/test_pipeline.py
실제 GPU/모델 없이 이미지 확인 대기 -> 승인 -> 영상 완성까지 확인한다.
"""
import json
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "server"))

from schema import JobInput, validate_script          # noqa: E402
from image_gen import ImageRequest, MockImageBackend, profile_for  # noqa: E402
from pipeline import Pipeline, analyze_script          # noqa: E402

PASS = []


def check(name, cond):
    assert cond, f"FAIL: {name}"
    PASS.append(name)
    print(f"  ok {name}")


def test_styles():
    check("애니메이션 앵커", "anime" in profile_for("anime").anchor.lower())
    check("실사 앵커", "photorealistic" in profile_for("realistic").anchor.lower())
    check("스타일별 체크포인트 다름",
          profile_for("anime").checkpoint != profile_for("realistic").checkpoint)
    req = ImageRequest(prompt="test", out_path=Path("/tmp/x.png"), style="anime")
    check("네거티브에 실사 금지", "photorealism" in req.full_negative())


def test_script():
    job = JobInput.from_dict({"prompt": "영사기사와 온실 관리자 이야기",
                              "seconds": 30, "style": "anime"})
    script = analyze_script(job)
    check("script 검증 통과", validate_script(script, 30) == [])
    check("장면 수", 3 <= len(script["scenes"]) <= 10)
    hist = JobInput.from_dict({"prompt": "임진왜란 해전", "seconds": 30,
                               "genre": "history", "style": "realistic"})
    hs = analyze_script(hist)
    check("역사 고증 문구", "historically accurate" in hs["scenes"][0]["visual"])
    check("역사 사실검증 표시", hs["fact_check"] is not None)
    drama = JobInput.from_dict({"prompt": "@민준 과 @서연 의 재회", "seconds": 30,
                                "genre": "drama"})
    names = [c["name"] for c in analyze_script(drama)["characters"]]
    check("@캐릭터 등록", "민준" in names and "서연" in names)


def test_pipeline_video_flow(tmp: Path):
    job = JobInput.from_dict({"prompt": "영사기사와 온실 관리자", "seconds": 30})
    pipe = Pipeline(job_dir=tmp / "job1", job=job, library_dir=tmp / "lib")
    state = pipe.run()
    check("이미지 확인 대기에서 멈춤", state["stage"] == "waiting_user")
    check("캐릭터 시트+키프레임 등록", len(state["images"]) >= 4)
    check("이미지 파일 존재",
          all((tmp / "job1" / i["path"]).exists() for i in state["images"]))
    check("라이브러리 저장", any((tmp / "lib").rglob("sheet_front.png")))

    # 장별 다시 뽑기: 시드 시도 증가
    target = state["images"][0]["path"]
    before = (tmp / "job1" / target).read_bytes()
    pipe.regenerate_image(target)
    check("다시 뽑기 파일 변경", (tmp / "job1" / target).read_bytes() != before)

    # 승인 후 재개 -> 완성 (완료 단계 재실행 없음)
    pipe.approve_images()
    state = pipe.run()
    check("승인 후 완성", state["stage"] == "done")
    check("output.mp4 존재", Path(state["result_path"]).stat().st_size > 0)
    check("자막 파일", (tmp / "job1" / "captions.srt").exists())
    check("나레이션 파일", (tmp / "job1" / "audio" / "narration.wav").exists())
    attempts = json.loads((tmp / "job1" / "state.json").read_text())["attempts"]
    check("재시도 없이 통과", attempts == {})


def test_modes(tmp: Path):
    img = JobInput.from_dict({"prompt": "노을 지는 온실", "mode": "image",
                              "seconds": 30})
    state = Pipeline(job_dir=tmp / "job2", job=img).run()
    check("이미지만 모드 완성", state["stage"] == "done" and state["images"])
    char = JobInput.from_dict({"prompt": "회색 작업복의 70대 영사기사",
                               "mode": "character", "seconds": 30})
    state = Pipeline(job_dir=tmp / "job3", job=char,
                     library_dir=tmp / "lib").run()
    check("캐릭터 모드 완성", state["stage"] == "done")
    sheets = [i for i in state["images"] if i["kind"] == "character"]
    check("캐릭터 시트 3장", len(sheets) == 3)


def test_resume_after_failure(tmp: Path):
    class FlakyVideo:
        calls = 0
        def generate_clip(self, *a, **k):
            FlakyVideo.calls += 1
            raise RuntimeError("tela 죽음 시뮬레이션")
    job = JobInput.from_dict({"prompt": "테스트", "seconds": 12,
                              "toggles": {"auto_approve_images": True}})
    pipe = Pipeline(job_dir=tmp / "job4", job=job, video_backend=FlakyVideo())
    try:
        pipe.run()
        check("실패 발생", False)
    except RuntimeError:
        check("실패 기록", pipe.load_state()["stage"] == "failed")
    # 백엔드 교체 후 재개: 이미지 단계는 다시 안 함
    from pipeline import MockVideoBackend
    pipe2 = Pipeline(job_dir=tmp / "job4", job=job,
                     video_backend=MockVideoBackend())
    state = pipe2.run()
    check("실패 단계부터 재개해 완성", state["stage"] == "done")


def test_server_api(tmp: Path):
    import main as server
    server.JOBS_DIR = tmp / "jobs"
    server.LIBRARY_DIR = tmp / "lib"
    server.DB_PATH = tmp / "jobs.db"
    server.Handler.mock_run = True
    from http.server import ThreadingHTTPServer
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(base + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")

    code, job = req("POST", "/api/jobs",
                    {"prompt": "서버 테스트", "seconds": 12, "style": "realistic"})
    check("작업 생성 201", code == 201)
    for _ in range(50):
        _, job = req("GET", f"/api/jobs/{job['id']}")
        if job["status"] == "waiting_user":
            break
        time.sleep(0.2)
    check("서버: 이미지 확인 대기", job["status"] == "waiting_user")
    check("서버: 이미지 목록+URL", bool(job["images"])
          and job["images"][0]["url"].startswith("/files/"))
    with urllib.request.urlopen(base + job["images"][0]["url"], timeout=10) as resp:
        check("이미지 미리보기 서빙", resp.status == 200
              and resp.headers.get_content_type() == "image/png")
    code, _ = req("POST", f"/api/jobs/{job['id']}/regenerate",
                  {"path": job["images"][0]["path"]})
    check("장별 다시 뽑기 API", code == 200)
    req("POST", f"/api/jobs/{job['id']}/approve", {})
    for _ in range(100):
        _, job = req("GET", f"/api/jobs/{job['id']}")
        if job["status"] in ("done", "failed"):
            break
        time.sleep(0.2)
    check("서버: 승인 후 완성", job["status"] == "done")
    check("결과 URL", bool(job.get("result_url")))
    with urllib.request.urlopen(base + "/", timeout=10) as resp:
        html = resp.read().decode()
    check("웹 UI 서빙", "Atlas Video" in html and "이미지 먼저 만들기" in html)
    httpd.shutdown()


def main():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_styles(); test_script()
        test_pipeline_video_flow(tmp); test_modes(tmp)
        test_resume_after_failure(tmp); test_server_api(tmp)
    print(f"\nALL PASS ({len(PASS)} checks)")


if __name__ == "__main__":
    main()
