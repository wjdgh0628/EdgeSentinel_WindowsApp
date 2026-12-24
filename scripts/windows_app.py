#!/usr/bin/env python3
"""EdgeSentinel desktop app: the PC version in its own window, without a console or a browser.

The packaged program starts itself a second time with ``--ai-engine`` for webcam and AI work.
"""

import hashlib
import html
import multiprocessing
import os
import shutil
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

# In the packaged app the shipped files are in sys._MEIPASS.
ROOT = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parents[1]).resolve()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TITLE = "EdgeSentinel"
# Settings files shipped with earlier versions. An unedited copy is replaced by the new one.
OLD_SETTINGS_SHA256 = frozenset({
    "f0c154bcaccaf19c5b0cd3290147109f927ef4fe7f26fb4312fcbba50ca4927f",  # first app version, without sensors
    "4df92f005f7788218804a4b83a61b5559b5b7bea7e3c1f44af2cdc33b1fc5e82",  # before camera.flip_horizontal
})
MUTEX_NAME = "Local\\EdgeSentinelDesktopApp"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
PAGE = """<!doctype html><meta charset="utf-8"><style>
body{{background:#0f172a;color:#e2e8f0;font:16px "Segoe UI","Malgun Gothic",sans-serif;display:flex;
align-items:center;justify-content:center;height:90vh;margin:0 40px}}
h1{{font-size:22px}} p{{color:#94a3b8;white-space:pre-wrap;line-height:1.6;word-break:break-word}}
</style><div><h1>{title}</h1><p>{body}</p></div>"""


def page(title: str, body: str) -> str:
    return PAGE.format(title=html.escape(title), body=html.escape(body))


def data_dir() -> Path:
    """The packaged app stores data per user; running from source keeps using the project folder."""
    override = os.environ.get("EDGESENTINEL_DATA_DIR")
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "EdgeSentinel"
    return ROOT


def ensure_settings(root: Path) -> Path:
    """Return the user's settings file, created from the shipped one unless the user edited it."""
    shipped = ROOT / "config" / "windows.yaml"
    if root == ROOT:
        return shipped
    target = root / "settings.yaml"
    if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() in OLD_SETTINGS_SHA256:
        root.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shipped, target)
    return target


def message_box(text: str) -> None:
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10)


def claim_single_instance() -> Optional[Any]:
    """Return a handle to keep, or None after bringing the already running window to the front."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
        return handle
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = ctypes.c_void_p
    window = user32.FindWindowW(None, TITLE)
    if window:
        user32.ShowWindow(ctypes.c_void_p(window), SW_RESTORE)
        user32.SetForegroundWindow(ctypes.c_void_p(window))
    return None


def keep_full_speed() -> bool:
    """Ask Windows not to slow this process down while the app window is covered or minimized.

    The AI process has no window of its own, so Windows would treat it as idle background work.
    """
    import ctypes
    from ctypes import wintypes

    class PowerThrottling(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

    process_power_throttling = 4
    execution_speed = 0x1
    state = PowerThrottling(1, execution_speed, 0)  # controlled by us, throttling off
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    return bool(
        kernel32.SetProcessInformation(
            kernel32.GetCurrentProcess(), process_power_throttling, ctypes.byref(state), ctypes.sizeof(state)
        )
    )


def run_ai_engine() -> int:
    if os.name == "nt":
        keep_full_speed()
    sys.argv = [sys.argv[0], *sys.argv[2:]]
    from ai_engine.main import main as ai_main

    return ai_main()


def port_is_free(port: int) -> bool:
    from scripts.demo import DemoError, bind_port

    try:
        bind_port(port).close()
        return True
    except DemoError:
        return False


def lan_addresses() -> List[str]:
    import socket

    try:
        found = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        return []
    return sorted(ip for ip in found if not ip.startswith(("127.", "169.254.")))


class SensorApi:
    """What the sensor window may call. Public methods only; attributes stay private to pywebview."""

    def __init__(self) -> None:
        self._service: Optional[Any] = None
        self._stop = threading.Event()
        self._testing = threading.Lock()

    def info(self) -> Dict[str, Any]:
        s = self._service
        if s is None:
            return {"ready": False}
        return {
            "ready": True, "sensors": s.users.names(), "lan_open": s.lan_open(), "problems": s.problems(),
            "addresses": lan_addresses(), "lan_port": s.lan_port, "local_port": s.local_port,
        }

    def add(self, sensor_id: str) -> Dict[str, Any]:
        if self._service is None:
            return {"error": "센서 기능이 아직 준비되지 않았습니다."}
        try:
            password = self._service.users.add(str(sensor_id).strip())
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        self._service.refresh_lan()
        return {"password": password}

    def remove(self, sensor_id: str) -> Dict[str, Any]:
        if self._service is None:
            return {"error": "센서 기능이 아직 준비되지 않았습니다."}
        try:
            self._service.users.remove(str(sensor_id))
        except OSError as exc:
            return {"error": str(exc)}
        self._service.refresh_lan()
        return {}

    def test(self) -> Dict[str, Any]:
        from iot_gateway.pc_sensors import send_test_reading

        if self._service is None:
            return {"error": "센서 기능이 아직 준비되지 않았습니다."}
        if not self._testing.acquire(blocking=False):
            return {"error": "시험값을 이미 보내는 중입니다."}
        try:
            ok = send_test_reading(self._service.local_port, stop=self._stop)
        finally:
            self._testing.release()
        return {} if ok else {"error": "시험값을 보내지 못했습니다."}


def run_window(root: Path) -> int:
    import webview
    from webview.menu import Menu, MenuAction

    from scripts import run_windows

    settings_path = ensure_settings(root)
    stop = threading.Event()
    window = webview.create_window(
        TITLE, html=page("준비하는 중입니다", "웹캠과 AI를 켜고 있습니다. 20초쯤 걸릴 수 있습니다."),
        width=1280, height=900, min_size=(480, 400), background_color="#0f172a", text_select=True,
    )
    result = {"code": 0}
    sensor_api = SensorApi()
    sensor_window: Dict[str, Any] = {}

    def open_sensors() -> None:
        if sensor_window.get("open"):
            sensor_window["window"].restore()
            sensor_window["window"].show()
            return
        win = webview.create_window(
            "센서 관리", html=(ROOT / "packaging" / "sensors.html").read_text(encoding="utf-8"),
            js_api=sensor_api, width=620, height=720, background_color="#0f172a", text_select=True,
        )
        sensor_window.update(window=win, open=True)
        win.events.closed += lambda: sensor_window.update(open=False)

    def on_main_closed() -> None:
        stop.set()
        sensor_api._stop.set()
        if sensor_window.get("open"):
            sensor_window["window"].destroy()

    def fail(message: str) -> None:
        result["code"] = 1
        if not stop.is_set():
            window.load_html(page("실행하지 못했습니다", message + f"\n\n자세한 기록: {root / 'logs'}"))

    def work() -> None:
        try:
            port = int((run_windows.load_config(settings_path).get("backend") or {}).get("port", 8000))
            argv = ["--config", str(settings_path)]
            if not port_is_free(port):
                argv += ["--port", "0"]
            code = run_windows.run(
                run_windows.parse_args(argv), on_ready=window.load_url, stop=stop,
                on_sensors=lambda service: setattr(sensor_api, "_service", service),
            )
            if code != 0:
                fail("대시보드가 멈췄습니다. 프로그램을 닫고 다시 실행해 주세요.")
        except run_windows.LaunchError as exc:
            fail(str(exc))
        except Exception:
            traceback.print_exc()
            fail("예상하지 못한 문제가 생겼습니다.")

    def open_path(path: Path) -> None:
        if path.suffix == "":
            path.mkdir(parents=True, exist_ok=True)
        os.startfile(path)

    def open_settings() -> None:
        import subprocess

        subprocess.Popen(["notepad.exe", str(settings_path)])

    menu = [
        Menu("파일", [
            MenuAction("저장된 사진 폴더 열기", lambda: open_path(root / "data" / "events")),
            MenuAction("설정 파일 열기 (저장 후 다시 실행하면 적용)", open_settings),
            MenuAction("기록 폴더 열기", lambda: open_path(root / "logs")),
        ]),
        Menu("센서", [MenuAction("센서 관리", open_sensors)]),
    ]
    worker = threading.Thread(target=work, name="edgesentinel", daemon=True)
    window.events.closed += on_main_closed
    try:
        webview.start(worker.start, gui="edgechromium", menu=menu)
    finally:
        # The window is gone, but the webcam must be off before the program ends.
        stop.set()
        if worker.ident is not None:
            worker.join(timeout=40.0)
    return result["code"]


def main() -> int:
    multiprocessing.freeze_support()
    root = data_dir().resolve()
    os.environ["EDGESENTINEL_DATA_DIR"] = str(root)
    if len(sys.argv) > 1 and sys.argv[1] == "--ai-engine":
        return run_ai_engine()

    mutex = claim_single_instance()
    if mutex is None:
        return 0
    if sys.stdout is None or sys.stderr is None:  # a windowed program has no console to write to
        (root / "logs").mkdir(parents=True, exist_ok=True)
        log = (root / "logs" / "app.log").open("w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    try:
        return run_window(root)
    except Exception:
        traceback.print_exc()
        message_box(
            "앱 창을 열지 못했습니다.\n\nMicrosoft Edge WebView2 런타임이 필요합니다. "
            "Windows 업데이트를 하거나 Microsoft 사이트에서 설치한 뒤 다시 실행해 주세요.\n\n"
            f"자세한 기록: {root / 'logs' / 'app.log'}"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
