import logging
import os
import shutil
import subprocess
import time
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

from .detector import BaseDetector, Detection, make_detection

logger = logging.getLogger(__name__)


def query_dxrt_status() -> Dict[str, Any]:
    """Query DX-RT CLI status (dxcli or dxrt-cli) for hardware/runtime verification."""
    cli = shutil.which("dxcli") or shutil.which("dxrt-cli")
    if not cli:
        return {"cli": None, "available": False, "summary": None}
    try:
        proc = subprocess.run([cli, "-s"], capture_output=True, text=True, timeout=3, check=False)
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        summary = [
            line
            for line in lines
            if any(k in line for k in ("DXRT", "Device 0", "RT Driver", "FW version", "NPU "))
        ]
        return {
            "cli": cli,
            "available": proc.returncode == 0 and any("Device 0" in l for l in summary),
            "summary": summary[:8],
        }
    except Exception as exc:
        return {"cli": cli, "available": False, "error": str(exc)}


class NpuDetector(BaseDetector):
    """DEEPX DX-M1 NPU detector wrapping Ultralytics DXNN inference."""

    def __init__(
        self,
        model_path: str,
        conf_threshold: float = 0.25,
        image_size: int = 640,
        target_classes: Optional[Iterable[str]] = None,
    ) -> None:
        if not model_path:
            raise ValueError("model_path must be specified in config/config.yaml")
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"DXNN model path not found: {model_path}")
        if YOLO is None:
            raise RuntimeError(
                "ultralytics is not installed; install runtime dependencies with "
                "'pip install -r requirements.txt' to use NpuDetector"
            )

        self.model_path = str(model_path)
        self.conf_threshold = float(conf_threshold)
        self.image_size = int(image_size)
        self.target_classes = set(target_classes) if target_classes is not None else None
        self.last_inference_ms: float = 0.0
        self._dxrt_status: Optional[Dict[str, Any]] = None

        logger.info(
            "Loading DEEPX YOLO model from %s (imgsz=%d, conf=%.2f)",
            self.model_path,
            self.image_size,
            self.conf_threshold,
        )
        self._model = YOLO(self.model_path, task="detect")

    def detect(self, frame: np.ndarray) -> List[Detection]:
        if frame is None or frame.size == 0:
            raise ValueError("Input frame is empty or None")

        t0 = time.perf_counter()
        results = self._model(
            frame,
            conf=self.conf_threshold,
            imgsz=self.image_size,
            verbose=False,
        )
        self.last_inference_ms = (time.perf_counter() - t0) * 1000.0

        detections: List[Detection] = []
        if not results:
            return detections

        r0 = results[0]
        names = r0.names
        for box in r0.boxes:
            cls_id = int(box.cls[0])
            class_name = str(names[cls_id])
            if self.target_classes is not None and class_name not in self.target_classes:
                continue
            conf = float(box.conf[0])
            xyxy = box.xyxy[0].tolist()
            detections.append(make_detection(class_name, conf, xyxy))

        return detections

    def get_backend_info(self) -> Dict[str, Any]:
        predictor = getattr(self._model, "predictor", None)
        backend_model = getattr(predictor, "model", None) if predictor is not None else None

        dx_fds: List[str] = []
        try:
            for fd in os.listdir("/proc/self/fd"):
                try:
                    target = os.readlink(f"/proc/self/fd/{fd}")
                    if "dxrt" in target.lower() or "deepx" in target.lower():
                        dx_fds.append(target)
                except OSError:
                    pass
        except OSError:
            pass

        backend_cls = (
            f"{type(backend_model.backend).__module__}.{type(backend_model.backend).__name__}"
            if backend_model is not None and hasattr(backend_model, "backend")
            else None
        )
        engine_cls = (
            f"{type(backend_model.model).__module__}.{type(backend_model.model).__name__}"
            if backend_model is not None and hasattr(backend_model, "model")
            else None
        )
        fmt = getattr(backend_model, "format", None) if backend_model is not None else None

        names = getattr(backend_model, "names", None) or getattr(self._model, "names", None)
        class_count = len(names) if isinstance(names, (dict, list)) else None

        if self._dxrt_status is None:
            self._dxrt_status = query_dxrt_status()

        is_deepx_format = fmt == "deepx"
        is_deepx_backend = bool(backend_cls and "DeepXBackend" in backend_cls)
        is_dx_engine = bool(engine_cls and "dx_engine" in engine_cls)
        has_dxrt_device = bool(self._dxrt_status.get("available")) or bool(dx_fds)

        using_npu = bool(is_deepx_format and is_deepx_backend and is_dx_engine and has_dxrt_device)
        cpu_fallback = (predictor is not None) and (not using_npu)

        return {
            "model_path": self.model_path,
            "image_size": self.image_size,
            "class_count": class_count,
            "format": fmt,
            "backend": backend_cls,
            "engine": engine_cls,
            "npu_device_fds": sorted(set(dx_fds)),
            "dxrt_status": self._dxrt_status,
            "using_dx_m1_npu": using_npu,
            "cpu_fallback": cpu_fallback,
            "last_inference_ms": round(self.last_inference_ms, 2),
        }

    def close(self) -> None:
        self._model = None
