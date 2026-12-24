"""Temperature and CPU, GPU, NPU, RAM, and SSD use of a Windows PC, without administrator rights.

Uses the Windows performance counters behind Task Manager. NVIDIA, AMD, and Intel GPUs all report
there, and so do NPUs with a current driver. Anything a PC does not report is left as None.
"""

import ctypes
import logging
import re
import shutil
import sys
from collections import defaultdict
from ctypes import wintypes
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("edgesentinel.hardware")
COUNTERS = {
    # Share of time in use. "% Processor Utility" also counts turbo speed and reads near 100% too early.
    "cpu": r"\Processor Information(_Total)\% Processor Time",
    "engines": r"\GPU Engine(*)\Utilization Percentage",
    "disk_idle": r"\PhysicalDisk(*)\% Idle Time",
    "temperature": r"\Thermal Zone Information(*)\High Precision Temperature",
}
ENGINE_RE = re.compile(r"luid_(\w+?)_phys_(\d+)_eng_(\d+)_engtype_(.*)$", re.IGNORECASE)
PDH_FMT_DOUBLE = 0x200
PDH_FMT_NOCAP100 = 0x8000
PDH_MORE_DATA = 0x800007D2
GPU_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
NPU_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{f01a9d53-3ff6-48d2-9f97-c8a7004be10c}"

Values = List[Tuple[str, float]]


def _percent(value: float) -> float:
    return round(min(100.0, max(0.0, value)), 1)


def adapter_usage(engines: Values) -> Tuple[Optional[float], Optional[float]]:
    """(GPU %, NPU %) from the per-process engine counters, computed as Task Manager does: add up
    the processes of each engine, then take the busiest engine. An NPU only has compute engines."""
    load: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    kinds: Dict[str, set] = defaultdict(set)
    for name, value in engines:
        m = ENGINE_RE.search(name)
        if m is None:
            continue
        adapter = f"{m[1]}_{m[2]}".lower()
        load[adapter][m[3]] += value
        kinds[adapter].add(m[4].strip().lower())
    gpu, npu = [], []
    for adapter, engine_load in load.items():
        is_npu = "3d" not in kinds[adapter] and any(k.startswith("compute") for k in kinds[adapter])
        (npu if is_npu else gpu).append(max(engine_load.values()))
    return (_percent(max(gpu)) if gpu else None), (_percent(max(npu)) if npu else None)


def hottest_celsius(zones: Values) -> Optional[float]:
    """Hottest thermal zone. Values are tenths of a kelvin; empty zones report 0 or nonsense."""
    temps = [value / 10.0 - 273.15 for name, value in zones if not name.startswith("_Total")]
    temps = [t for t in temps if 0.0 < t < 125.0]
    return round(max(temps), 1) if temps else None


def is_ssd(number: int) -> Optional[bool]:
    """Whether Windows reports a physical disk as having no seek penalty; None if it does not say."""
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(kernel32.CreateFileW(f"\\\\.\\PhysicalDrive{number}", 0, 3, None, 3, 0, None))
    if handle.value in (None, wintypes.HANDLE(-1).value):
        return None
    try:
        query = (wintypes.DWORD * 3)(7, 0, 0)  # StorageDeviceSeekPenaltyProperty, standard query
        answer = (ctypes.c_ubyte * 12)()  # version, size, IncursSeekPenalty
        done = wintypes.DWORD()
        ok = kernel32.DeviceIoControl(
            handle, 0x2D1400, query, ctypes.sizeof(query), answer, ctypes.sizeof(answer), ctypes.byref(done), None
        )
        return not answer[8] if ok and done.value >= 9 else None
    finally:
        kernel32.CloseHandle(handle)


def disk_usage(idle: Values, usage: Callable[[str], Any] = shutil.disk_usage) -> List[Dict[str, Any]]:
    """Activity and used space for each physical disk; instance names look like '0 C: D:'."""
    disks = []
    for name, value in sorted(idle):
        drives = re.findall(r"\b([A-Z]:)", name)
        if name.startswith("_Total") or not drives:
            continue
        total = used = 0
        for drive in drives:
            try:
                space = usage(drive + "\\")
            except OSError:
                continue
            total += space.total
            used += space.used
        disks.append({
            "number": int(name.split()[0]),
            "drives": drives,
            "active_percent": _percent(100.0 - value),
            "used_gb": round(used / 1024**3, 1),
            "total_gb": round(total / 1024**3, 1),
            "used_percent": _percent(100.0 * used / total) if total else None,
        })
    return disks


class _Pdh:
    """The few PDH calls needed to read counters by their English names on any Windows language."""

    class _Value(ctypes.Structure):
        _fields_ = [("status", wintypes.DWORD), ("value", ctypes.c_double)]

    class _Item(ctypes.Structure):
        pass

    _Item._fields_ = [("name", wintypes.LPWSTR), ("value", _Value)]

    def __init__(self) -> None:
        self._dll = ctypes.WinDLL("pdh")
        for name in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData",
                     "PdhGetFormattedCounterArrayW", "PdhCloseQuery"):
            getattr(self._dll, name).restype = wintypes.DWORD
        self._query = wintypes.HANDLE()
        if self._dll.PdhOpenQueryW(None, None, ctypes.byref(self._query)):
            raise OSError("PdhOpenQuery failed")
        self._counters: Dict[str, wintypes.HANDLE] = {}
        for key, path in COUNTERS.items():
            handle = wintypes.HANDLE()
            if self._dll.PdhAddEnglishCounterW(self._query, path, None, ctypes.byref(handle)) == 0:
                self._counters[key] = handle
            else:
                logger.info("Not available on this PC: %s", path)

    def read(self) -> Dict[str, Values]:
        self._dll.PdhCollectQueryData(self._query)
        return {key: self._values(handle) for key, handle in self._counters.items()}

    def _values(self, handle: wintypes.HANDLE) -> Values:
        fmt = PDH_FMT_DOUBLE | PDH_FMT_NOCAP100
        for _ in range(3):  # processes may start between the size query and the read
            size, count = wintypes.DWORD(0), wintypes.DWORD(0)
            args = (handle, fmt, ctypes.byref(size), ctypes.byref(count))
            if self._dll.PdhGetFormattedCounterArrayW(*args, None) != PDH_MORE_DATA:
                return []
            buf = ctypes.create_string_buffer(size.value)
            rc = self._dll.PdhGetFormattedCounterArrayW(*args, buf)
            if rc == 0:
                items = ctypes.cast(buf, ctypes.POINTER(self._Item))
                return [(items[i].name, items[i].value.value) for i in range(count.value)
                        if items[i].value.status in (0, 1)]
            if rc != PDH_MORE_DATA:
                return []
        return []

    def close(self) -> None:
        self._dll.PdhCloseQuery(self._query)


def _memory() -> Optional[Dict[str, Any]]:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
            (n, ctypes.c_ulonglong)
            for n in ("total", "avail", "page_total", "page_avail", "virt_total", "virt_avail", "ext_avail")
        ]

    status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    used = status.total - status.avail
    return {
        "percent": _percent(100.0 * used / status.total),
        "used_gb": round(used / 1024**3, 1),
        "total_gb": round(status.total / 1024**3, 1),
    }


def _registry_names(key_path: str, value: str, subkeys: bool = True) -> List[str]:
    import winreg

    names: List[str] = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            children = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])] if subkeys else [""]
            for child in children:
                try:
                    with winreg.OpenKey(key, child) as sub:
                        name = " ".join(str(winreg.QueryValueEx(sub, value)[0]).split())
                except OSError:
                    continue
                if name and name not in names:
                    names.append(name)
    except OSError:
        pass
    return names


class PcHardware:
    """``read()`` returns the use since the previous call; the first call has no rates yet."""

    def __init__(self) -> None:
        self._pdh = _Pdh()
        self._pdh.read()
        cpu = _registry_names(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString", subkeys=False)
        self._ssd: Dict[int, Optional[bool]] = {}
        self._names = {
            "cpu": cpu[0] if cpu else None,
            "gpu": " + ".join(_registry_names(GPU_CLASS, "DriverDesc")) or None,
            "npu": " + ".join(_registry_names(NPU_CLASS, "DriverDesc")) or None,
        }

    def read(self) -> Dict[str, Any]:
        raw = self._pdh.read()
        cpu = raw.get("cpu") or []
        gpu, npu = adapter_usage(raw.get("engines") or [])
        if npu is None and self._names["npu"] and raw.get("engines"):
            npu = 0.0  # installed, but no program has it open
        disks = disk_usage(raw.get("disk_idle") or [])
        for disk in disks:
            number = disk["number"]
            if number not in self._ssd:
                self._ssd[number] = is_ssd(number)
            disk["ssd"] = self._ssd[number]
        return {
            "temperature_c": hottest_celsius(raw.get("temperature") or []),
            "cpu": {"name": self._names["cpu"], "percent": _percent(cpu[0][1]) if cpu else None},
            "gpu": {"name": self._names["gpu"], "percent": gpu},
            "npu": {"name": self._names["npu"], "percent": npu},
            "ram": _memory(),
            "disks": disks,
        }

    def close(self) -> None:
        self._pdh.close()


def open_hardware() -> Optional[PcHardware]:
    if sys.platform != "win32":
        return None
    try:
        return PcHardware()
    except (OSError, AttributeError) as exc:
        logger.warning("Hardware use is not available: %s", exc)
        return None
