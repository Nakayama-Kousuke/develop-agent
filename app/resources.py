"""Sample CPU, GPU, and storage usage of this machine."""

import os
import subprocess
import threading
import time
from pathlib import Path


lock = threading.Lock()
last_cpu: tuple[int, int] | None = None


def read_cpu_times(text: str | None = None) -> tuple[int, int]:
    """Return (busy, total) jiffies from the first line of /proc/stat text (read from the system when omitted)."""
    text = text if text is not None else Path("/proc/stat").read_text(encoding="utf-8")
    values = [int(part) for part in text.splitlines()[0].split()[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values) - idle, sum(values)


def cpu_usage() -> dict:
    """Return the CPU percent since the previous call (sampled over 0.2 s on the first call), core count, and 1-minute load."""
    global last_cpu
    with lock:
        before = last_cpu
        if before is None:
            before = read_cpu_times()
            time.sleep(0.2)
        after = read_cpu_times()
        last_cpu = after
    total = after[1] - before[1]
    return {"percent": round(100 * (after[0] - before[0]) / total, 1) if total > 0 else 0.0, "cores": os.cpu_count(), "load1": round(os.getloadavg()[0], 2)}


def gpu_usage(runner=subprocess.run) -> list[dict]:
    """Return utilization percent, memory used and total (MiB), temperature, and name per GPU from nvidia-smi, or an empty list without it."""
    try:
        result = runner(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    gpus = []
    for line in result.stdout.splitlines() if result.returncode == 0 else []:
        name, utilization, used, total, temperature = [part.strip() for part in line.split(",")]
        gpus.append({"name": name, "percent": float(utilization), "memory_used_mb": float(used), "memory_total_mb": float(total), "temperature": float(temperature)})
    return gpus


def mount_point(path: Path) -> Path:
    """Return the mount point that contains path."""
    path = path.resolve()
    while not os.path.ismount(path):
        path = path.parent
    return path


def storage_usage(paths: list[Path]) -> list[dict]:
    """Return used and total bytes and the percent per distinct filesystem that contains an existing path in paths."""
    seen = {}
    for path in paths:
        if path.exists() and os.stat(path).st_dev not in seen:
            seen[os.stat(path).st_dev] = path
    entries = []
    for path in seen.values():
        usage = os.statvfs(path)
        used, available = (usage.f_blocks - usage.f_bfree) * usage.f_frsize, usage.f_bavail * usage.f_frsize
        entries.append({"mount": str(mount_point(path)), "used": used, "total": used + available, "percent": round(100 * used / (used + available), 1) if used + available else 0.0})
    return entries


def read_resources(paths: list[Path]) -> dict:
    """Return CPU, GPU, and storage usage (storage for the filesystems of paths) with the sampling time."""
    return {"cpu": cpu_usage(), "gpu": gpu_usage(), "storage": storage_usage(paths), "sampled_at": time.time()}
