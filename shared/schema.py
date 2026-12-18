from dataclasses import dataclass, field
from enum import Enum

class JobStatus(str, Enum):
    QUEUED="queued"; RUNNING="running"; DONE="done"; FAILED="failed"

@dataclass
class Job:
    id: str
    prompt: str
    status: JobStatus = JobStatus.QUEUED
    result_path: str | None = None
    error: str | None = None
