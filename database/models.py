from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class Event:
    event_id: str
    event_type: str
    class_name: str
    confidence: float
    bbox: List[int]
    camera_id: str
    captured_at: str
    inference_ms: Optional[float] = None
    snapshot_path: Optional[str] = None
    status: str = "new"
    source: str = "camera"
    details: Optional[Dict[str, Any]] = None

    def to_payload(self, device_id: str) -> dict:
        return {"schema_version": 1, "device_id": device_id, **self.__dict__}
