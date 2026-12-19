"""작업 큐 서버 + 웹 UI 서빙 (표준 라이브러리만 사용, 설치 불필요).

Wowmaru 방식: 웹에서 설정 -> 서버 큐 -> PC 에이전트 폴링 -> 로컬 생성 -> PC 저장.
혼자 쓰는 1차 구현이라 서버와 에이전트가 같은 PC에서 jobs/ 폴더를 공유한다.
이미지 미리보기/승인/장별 재생성은 이 서버 API로 처리한다.

실행: python server/main.py --port 8000 [--mock-run]
  --mock-run: 에이전트 없이 서버가 mock 백엔드로 직접 실행(흐름 확인용)
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sqlite3
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "agent"))

from schema import JobInput, Stage, STAGE_LABELS  # noqa: E402

WEB_DIR = ROOT / "web"
JOBS_DIR = ROOT / "jobs"
LIBRARY_DIR = ROOT / "library" / "characters"
DB_PATH = ROOT / "server" / "jobs.db"
_lock = threading.Lock()


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, input TEXT, status TEXT, stage TEXT,
        result_path TEXT, error TEXT, created_at TEXT, updated_at TEXT)""")
    return conn


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def job_row(job_id: str) -> dict | None:
    with _lock, db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def update_job(job_id: str, **fields) -> None:
    fields["updated_at"] = now()
    sets = ", ".join(f"{k}=?" for k in fields)
    with _lock, db() as conn:
        conn.execute(f"UPDATE jobs SET {sets} WHERE id=?",
                     (*fields.values(), job_id))
        conn.commit()


def job_view(row: dict) -> dict:
    """웹 UI용 작업 표현: 입력, 단계 라벨, 이미지 목록, 결과."""
    view = {"id": row["id"], "status": row["status"], "stage": row["stage"],
            "stage_label": STAGE_LABELS.get(Stage(row["stage"]), row["stage"])
            if row["stage"] in Stage._value2member_map_ else row["stage"],
            "input": json.loads(row["input"]), "result_path": row["result_path"],
            "error": row["error"], "created_at": row["created_at"],
            "images": [], "approved": False}
    state_file = JOBS_DIR / row["id"] / "state.json"
    if state_file.exists():
        state = json.loads(state_file.read_text(encoding="utf-8"))
        view["images"] = [{**img, "url": f"/files/{row['id']}/{quote(img['path'])}"}
                          for img in state.get("images", [])]
        view["approved"] = state.get("approved", False)
        view["progress"] = state.get("progress")
        view["warnings"] = state.get("warnings", [])
    if row["result_path"]:
        view["result_url"] = f"/files/{row['id']}/output.mp4"
    return view


def run_pipeline(job_id: str) -> None:
    """mock 백엔드로 파이프라인 실행 (에이전트 없을 때 흐름 확인용)."""
    from pipeline import Pipeline
    row = job_row(job_id)
    job = JobInput.from_dict(json.loads(row["input"]))
    pipe = Pipeline(job_dir=JOBS_DIR / job_id, job=job, library_dir=LIBRARY_DIR,
                    on_stage=lambda s: update_job(
                        job_id, stage=s["stage"],
                        status="waiting_user" if s["stage"] == "waiting_user"
                        else "running"))
    try:
        state = pipe.run()
        status = {"done": "done", "waiting_user": "waiting_user"}.get(
            state["stage"], "running")
        update_job(job_id, status=status, stage=state["stage"],
                   result_path=state.get("result_path"))
    except Exception as e:
        update_job(job_id, status="failed", stage="failed", error=str(e))


class Handler(BaseHTTPRequestHandler):
    mock_run = False

    def log_message(self, *args):  # 조용히
        pass

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            return self._file(WEB_DIR / "index.html")
        if path == "/api/jobs":
            with _lock, db() as conn:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT 50").fetchall()
            return self._json(200, [job_view(dict(r)) for r in rows])
        if path == "/api/characters":
            chars = []
            if LIBRARY_DIR.exists():
                for d in sorted(LIBRARY_DIR.iterdir()):
                    if (d / "sheet_front.png").exists():
                        chars.append({"name": d.name,
                                      "url": f"/library/{quote(d.name)}/sheet_front.png"})
            return self._json(200, chars)
        if path == "/api/relay/poll":
            with _lock, db() as conn:
                row = conn.execute(
                    "SELECT * FROM jobs WHERE status='queued' "
                    "ORDER BY created_at LIMIT 1").fetchone()
                if row:
                    conn.execute("UPDATE jobs SET status='running',updated_at=? "
                                 "WHERE id=?", (now(), row["id"]))
                    conn.commit()
            if not row:
                return self._json(200, {"job": None})
            return self._json(200, {"id": row["id"],
                                    "input": json.loads(row["input"])})
        if path.startswith("/api/jobs/"):
            row = job_row(path.split("/")[3])
            return self._json(200, job_view(row)) if row else self._json(404, {})
        if path.startswith("/files/"):
            return self._file(JOBS_DIR / path[len("/files/"):], safe_root=JOBS_DIR)
        if path.startswith("/library/"):
            return self._file(LIBRARY_DIR / path[len("/library/"):],
                              safe_root=LIBRARY_DIR)
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        try:
            body = self._body()
        except Exception:
            return self._json(400, {"error": "JSON 형식 오류"})
        if path == "/api/jobs":
            try:
                job = JobInput.from_dict(body)
            except Exception as e:
                return self._json(400, {"error": str(e)})
            job_id = uuid.uuid4().hex[:12]
            with _lock, db() as conn:
                conn.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)",
                             (job_id, json.dumps(job.to_dict(), ensure_ascii=False),
                              "queued", "queued", None, None, now(), now()))
                conn.commit()
            if self.mock_run:
                threading.Thread(target=run_pipeline, args=(job_id,),
                                 daemon=True).start()
            return self._json(201, job_view(job_row(job_id)))
        parts = path.split("/")
        if len(parts) >= 5 and parts[1:3] == ["api", "jobs"]:
            job_id, action = parts[3], parts[4]
            row = job_row(job_id)
            if not row:
                return self._json(404, {})
            if action == "approve":  # 이미지 승인 -> 영상 진행
                from pipeline import Pipeline
                job = JobInput.from_dict(json.loads(row["input"]))
                Pipeline(job_dir=JOBS_DIR / job_id, job=job).approve_images()
                update_job(job_id, status="queued", stage="clips")
                if self.mock_run:
                    threading.Thread(target=run_pipeline, args=(job_id,),
                                     daemon=True).start()
                return self._json(200, job_view(job_row(job_id)))
            if action == "regenerate":  # 이미지 한 장 다시 뽑기
                from pipeline import Pipeline
                job = JobInput.from_dict(json.loads(row["input"]))
                try:
                    Pipeline(job_dir=JOBS_DIR / job_id, job=job,
                             library_dir=LIBRARY_DIR).regenerate_image(
                                 body.get("path", ""))
                except Exception as e:
                    return self._json(400, {"error": str(e)})
                return self._json(200, job_view(job_row(job_id)))
        if len(parts) == 6 and parts[1:3] == ["api", "relay"] and parts[5] == "result":
            job_id = parts[4]
            if not job_row(job_id):
                return self._json(404, {})
            update_job(job_id, status=body.get("status", "running"),
                       stage=body.get("stage", body.get("status", "running")),
                       result_path=body.get("result_path"),
                       error=body.get("error"))
            return self._json(200, job_view(job_row(job_id)))
        return self._json(404, {"error": "not found"})

    def _file(self, target: Path, safe_root: Path | None = None):
        target = target.resolve()
        if safe_root and safe_root.resolve() not in target.parents:
            return self._json(403, {"error": "forbidden"})
        if not target.is_file():
            return self._json(404, {"error": "not found"})
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type",
                         mimetypes.guess_type(target.name)[0]
                         or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def main():
    ap = argparse.ArgumentParser(description="Atlas Video 서버 큐 + 웹 UI")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--mock-run", action="store_true",
                    help="에이전트 없이 mock 백엔드로 서버가 직접 실행")
    args = ap.parse_args()
    Handler.mock_run = args.mock_run
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"http://{args.host}:{args.port}  (mock-run={args.mock_run})")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
