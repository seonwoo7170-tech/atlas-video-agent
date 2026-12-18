"""모델/엔진 다운로드: HTTPS 강제, 이어받기(.part), SHA256 검증, 디스크 공간 검사."""
import hashlib, shutil, urllib.request, urllib.parse
from pathlib import Path
def sha256_file(p: Path) -> str:
    h=hashlib.sha256()
    with open(p,"rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""): h.update(chunk)
    return h.hexdigest()
def ensure_space(path: Path, need_bytes: int):
    free=shutil.disk_usage(path).free
    if free<need_bytes: raise RuntimeError(f"디스크 공간 부족: 필요 {need_bytes/1e9:.1f}GB, 여유 {free/1e9:.1f}GB")
    return free
def download_verified(url: str, dest: Path, expected_sha256: str, expected_size: int|None=None, progress=None) -> Path:
    if urllib.parse.urlparse(url).scheme!="https": raise ValueError("HTTPS만 허용")
    dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists() and sha256_file(dest)==expected_sha256.lower(): return dest
    if expected_size: ensure_space(dest.parent, expected_size)
    part=dest.with_suffix(dest.suffix+".part"); resume=part.stat().st_size if part.exists() else 0
    req=urllib.request.Request(url,headers={"Range":f"bytes={resume}-"} if resume else {})
    with urllib.request.urlopen(req,timeout=60) as r:
        if resume and r.status!=206: resume=0  # 서버가 이어받기 미지원이면 처음부터
        mode="ab" if resume else "wb"; done=resume
        with open(part,mode) as f:
            while True:
                chunk=r.read(1024*256)
                if not chunk: break
                f.write(chunk); done+=len(chunk)
                if progress: progress(done, expected_size)
    actual=sha256_file(part)
    if actual!=expected_sha256.lower():
        part.unlink(missing_ok=True); raise RuntimeError(f"해시 불일치: {actual} != {expected_sha256}")
    part.replace(dest); return dest
