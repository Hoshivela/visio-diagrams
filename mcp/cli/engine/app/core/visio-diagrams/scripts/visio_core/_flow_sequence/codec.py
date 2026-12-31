"""Strict JSON decoding and value ownership for the internal flow snapshot."""
import json
import math
from types import MappingProxyType

from .records import FlowError


class _Pairs(list):
    """Keep duplicate keys visible until their path is known."""


def _unpack(value, path):
    if isinstance(value, _Pairs):
        obj = {}
        for key, item in value:
            if key in obj:
                raise FlowError("DUPLICATE_FIELD", f"{path}.{key}", "Repeated JSON field")
            obj[key] = _unpack(item, f"{path}.{key}")
        return obj
    if isinstance(value, list):
        return [_unpack(item, f"{path}[{i}]") for i, item in enumerate(value)]
    return value


def decode(text):
    if not isinstance(text, (str, bytes)):
        raise FlowError("INVALID_JSON", "$", "Expected a JSON document")
    try:
        return _unpack(json.loads(text, object_pairs_hook=_Pairs), "$")
    except FlowError:
        raise
    except (ValueError, RecursionError) as exc:
        raise FlowError("INVALID_JSON", "$", str(exc)) from exc


def check_unicode(value, path, sid=None):
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise FlowError("INVALID_UNICODE", path, "Text must be representable in UTF-8", sid) from exc


def _freeze(value, path):
    if isinstance(value, dict):
        items = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise FlowError("INVALID_ATTRIBUTE", path, "Attribute keys must be strings")
            check_unicode(key, path)
            items[key] = _freeze(item, f"{path}.{key}")
        return MappingProxyType(items)
    if isinstance(value, list):
        return tuple(_freeze(item, f"{path}[{i}]") for i, item in enumerate(value))
    if type(value) is str:
        check_unicode(value, path)
        return value
    if value is None or type(value) in (int, bool) or (type(value) is float and math.isfinite(value)):
        return value
    raise FlowError("INVALID_ATTRIBUTE", path, "Expected a finite JSON value")


def attributes(row, path):
    data = row.get("attributes", {})
    path += ".attributes"
    if not isinstance(data, dict):
        raise FlowError("INVALID_ATTRIBUTE", path, "Expected a JSON object")
    try:
        return _freeze(data, path)
    except RecursionError as exc:
        raise FlowError("INVALID_ATTRIBUTE", path, "Recursive or deeply nested attributes") from exc
