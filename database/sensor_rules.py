"""Shared sensor rule key helpers (stdlib-only so backend never imports iot_gateway/paho)."""

from typing import Any, FrozenSet, Iterable

VALID_RULE_OPS: FrozenSet[str] = frozenset({">", ">=", "<", "<="})


def make_rule_key(sensor_type: str, op: str, threshold: float) -> str:
    return f"{sensor_type}:{op}:{repr(float(threshold))}"


def extract_rule_keys(raw_rules: Iterable[Any]) -> FrozenSet[str]:
    keys = set()
    for r in raw_rules or ():
        if not isinstance(r, dict):
            continue
        op = str(r.get("op", "")).strip()
        rtype = str(r.get("type", "")).strip()
        if op not in VALID_RULE_OPS or not rtype:
            continue
        val = r.get("value")
        if isinstance(val, bool):
            continue
        try:
            thr = float(val)
        except (TypeError, ValueError):
            continue
        keys.add(make_rule_key(rtype, op, thr))
    return frozenset(keys)
