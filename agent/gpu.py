import re, shutil, subprocess
def parse_nvidia_smi(csv: str) -> dict:
    parts=[p.strip() for p in csv.strip().split(",")]
    if len(parts)<3: return {"ok":False,"reason":"parse failed","raw":csv}
    name, mem, driver = parts[0], parts[1], parts[2]
    vram_mb=int(re.search(r"\d+",mem).group()) if re.search(r"\d+",mem) else 0
    supported=bool(re.search(r"RTX\s*(30|40|50)\d\d|RTX PRO|DGX",name,re.I))
    return {"ok":supported and vram_mb>=6000,"name":name,"vram_mb":vram_mb,"driver":driver,"supported_series":supported,"reason":"" if supported else "RTX 30/40/50 시리즈 필요"}
def gpu_check(min_vram_mb=6000):
    exe=shutil.which("nvidia-smi")
    if not exe: return {"ok":False,"reason":"nvidia-smi 없음 (NVIDIA 드라이버 확인)"}
    out=subprocess.run([exe,"--query-gpu=name,memory.total,driver_version","--format=csv,noheader"],capture_output=True,text=True,timeout=15)
    if out.returncode: return {"ok":False,"reason":out.stderr.strip() or "nvidia-smi 실패"}
    r=parse_nvidia_smi(out.stdout.splitlines()[0]); r["ok"]=r["ok"] and r["vram_mb"]>=min_vram_mb; return r
