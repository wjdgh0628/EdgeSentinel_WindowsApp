import logging
import os
import time
from typing import Any, Dict, Iterable, List, Optional

import numpy as np
from ultralytics import YOLO

from .detector import BaseDetector, Detection, make_detection

logger = logging.getLogger(__name__)

DEFAULT_MODEL_PATH = "/home/orangepi/workspace/Nov19/yolo11n_deepx_model"


class NpuDetector(BaseDetector):
    """DEEPX DX-M1 NPU detector wrapping the existing Ultralytics DXNN pipeline."""

    def __init__(
        self,
        model_path: str = DEFAULT_MODEL_PATH,
        conf_threshold: float = 0.5,
        target_classes: Optional[Iterable[str]] = None,
    ) -> None:
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"DXNN model path not found: {model_path}")

        self.model_path = model_path
        self.conf_threshold = float(conf_threshold)
        self.target_classes = set(target_classes) if target_classes is not None else None
        self.last_inference_ms: float = 0.0

        logger.info("Loading DEEPX YOLO model from %s", self.model_path)
        self._model = YOLO(self.model_path, task="detect")

    def detect(self, frame: np.ndarray) -> List[Detection]:
        if frame is None or frame.size == 0:
            raise ValueError("Input frame is empty or None")

        t0 = time.perf_counter()
        results = self._model(frame, conf=self.conf_threshold, verbose=False)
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

        return {
            "model_path": self.model_path,
            "format": fmt,
            "backend": backend_cls,
            "engine": engine_cls,
            "npu_device_fds": sorted(set(dx_fds)),
            "using_dx_m1_npu": bool(fmt == "deepx" and dx_fds),
            "last_inference_ms": round(self.last_inference_ms, 2),
        }

    def close(self) -> None:
        self._model = None
