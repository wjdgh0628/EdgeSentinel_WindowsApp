import shutil
from pathlib import Path


def read_cpu_times():
    values = [int(v) for v in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
    return sum(values), values[3] + values[4]


def cpu_percent(prev, cur) -> float:
    total = cur[0] - prev[0]
    return round(100.0 * (1 - (cur[1] - prev[1]) / total), 1) if total > 0 else 0.0


def memory_percent() -> float:
    info = {
        line.split(":")[0]: int(line.split()[1])
        for line in Path("/proc/meminfo").read_text().splitlines()
    }
    return round(100.0 * (1 - info["MemAvailable"] / info["MemTotal"]), 1)


def max_temperature_c():
    temps = []
    for path in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            temps.append(int(path.read_text()) / 1000.0)
        except (OSError, ValueError):
            pass
    return max(temps) if temps else None


def collect(prev_cpu, root: Path):
    cur = read_cpu_times()
    disk = shutil.disk_usage(root)
    return {
        "cpu_percent": cpu_percent(prev_cpu, cur),
        "memory_percent": memory_percent(),
        "disk_percent": round(100.0 * disk.used / disk.total, 1),
        "disk_free_mb": disk.free // (1024 * 1024),
        "temperature_c": max_temperature_c(),
    }, cur
