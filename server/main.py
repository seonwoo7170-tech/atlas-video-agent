import uuid
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Local Video Agent Server")
jobs: dict[str, dict] = {}

class CreateJob(BaseModel):
    prompt: str

class Result(BaseModel):
    status: str
    result_path: str | None = None
    error: str | None = None

@app.post("/api/jobs")
def create_job(body: CreateJob):
    job = {"id": str(uuid.uuid4()), "prompt": body.prompt, "status": "queued"}
    jobs[job["id"]] = job
    return job

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    if job_id not in jobs: raise HTTPException(404)
    return jobs[job_id]

@app.get("/api/relay/poll")
def poll():
    for job in jobs.values():
        if job["status"] == "queued":
            job["status"] = "running"
            return job
    return {"job": None}

@app.post("/api/relay/jobs/{job_id}/result")
def submit_result(job_id: str, body: Result):
    if job_id not in jobs: raise HTTPException(404)
    jobs[job_id].update(body.model_dump())
    return jobs[job_id]
