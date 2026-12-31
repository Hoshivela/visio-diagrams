"""Versioned, typed JSON for explicitly allowlisted internal layout values.

This codec never executes pickle or imports a type named by snapshot input.
Live font sessions, trackers and arbitrary application objects are rejected.
"""
from dataclasses import fields, is_dataclass
from enum import Enum
from importlib import import_module
import json
import math


FORMAT = "visio.private.layout-snapshot/2"
_MODEL_MODULES = ("model", "coordinates", "measurement", "sizing", "size_groups", "grids",
                  "outliers", "budget", "goal_schedule", "goal_execution", "block_candidates",
                  "combinations", "layout_plan", "block_geometry", "geometry_goals",
                  "scene_goal_execution", "geometry_scene", "legacy_adapter")
_ALLOWED_MODULES = tuple("visio_core._layout_model."+name for name in _MODEL_MODULES) + (
    "visio_core._layout_render.adapter", "visio_core._layout_render.routing_adapter",
    "visio_core._layout_incremental.state", "visio_core._layout_incremental.dependencies",
    "visio_core._layout_incremental.geometry", "visio_core._layout_incremental.rendering",
    "visio_core._layout_incremental.routing", "visio_core._layout_incremental.execution",
    "visio_core._layout_incremental.pipeline",
)


class SnapshotError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(code+": "+message)


def _registry():
    result = {}
    for name in _ALLOWED_MODULES:
        try:
            module = import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name == name:
                continue
            raise
        for value in vars(module).values():
            if isinstance(value, type) and value.__module__ == name and (is_dataclass(value) or issubclass(value, Enum)):
                result[name+":"+value.__name__] = value
    return result


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def dumps(value):
    registry, active, references, objects = _registry(), set(), {}, []

    def scalar(item):
        kind = type(item)
        if item is None or kind in (str, bool, int):
            return True, item
        if kind is float:
            if not math.isfinite(item):
                raise SnapshotError("SNAPSHOT_NONFINITE", "Nonfinite floating point value")
            return True, item
        name = kind.__module__+":"+kind.__name__
        # IntEnum must be recognized before any isinstance(int) fallback.
        if isinstance(item, Enum):
            if registry.get(name) is not kind:
                raise SnapshotError("SNAPSHOT_UNSUPPORTED_TYPE", name)
            return True, {"@": "enum", "type": name, "name": item.name}
        return False, None

    def stable_key(item):
        """Order hashable keys before allocating reference IDs, not afterwards."""
        simple, result = scalar(item)
        if simple: return _json(result)
        kind = type(item); name = kind.__module__+":"+kind.__name__
        if is_dataclass(item) and not isinstance(item, type) and registry.get(name) is kind:
            return _json([name, [(f.name, stable_key(getattr(item, f.name))) for f in fields(item) if f.init]])
        if kind in (tuple, frozenset):
            values = [stable_key(v) for v in item]
            return _json([kind.__name__, sorted(values) if kind is frozenset else values])
        raise SnapshotError("SNAPSHOT_UNSUPPORTED_TYPE", "Unordered key: " + name)

    def encode(item):
        simple, result = scalar(item)
        if simple: return result
        kind = type(item); name = kind.__module__+":"+kind.__name__
        if id(item) in active:
            raise SnapshotError("SNAPSHOT_CYCLE", name)
        if id(item) in references:
            return {"@": "ref", "id": references[id(item)]}
        number = len(objects); references[id(item)] = number; objects.append(None)
        active.add(id(item))
        try:
            if is_dataclass(item) and not isinstance(item, type):
                if registry.get(name) is not kind:
                    raise SnapshotError("SNAPSHOT_UNSUPPORTED_TYPE", name)
                node = {"@":"dataclass", "type":name,
                        "fields":{f.name:encode(getattr(item,f.name)) for f in fields(item) if f.init}}
            elif kind in (tuple, list, set, frozenset):
                ordered = sorted(item, key=stable_key) if kind in (set, frozenset) else item
                node = {"@":kind.__name__, "items":[encode(v) for v in ordered]}
            elif kind is dict:
                node = {"@":"dict", "items":[[encode(k), encode(item[k])] for k in sorted(item, key=stable_key)]}
            else: raise SnapshotError("SNAPSHOT_UNSUPPORTED_TYPE", name)
            objects[number] = node
            return {"@": "ref", "id": number}
        finally:
            active.remove(id(item))
    try:
        payload = encode(value)
        return _json({"format":FORMAT,"payload":payload,"objects":objects})
    except RecursionError as exc:
        raise SnapshotError("SNAPSHOT_NESTING_LIMIT", "Snapshot nesting exceeds supported Python depth") from exc


def _unique_object(pairs):
    result = {}
    for key,value in pairs:
        if key in result:
            raise SnapshotError("SNAPSHOT_DUPLICATE_FIELD", key)
        result[key] = value
    return result


def loads(text):
    try:
        document = json.loads(text, object_pairs_hook=_unique_object,
                              parse_constant=lambda value:(_ for _ in ()).throw(SnapshotError("SNAPSHOT_NONFINITE",value)))
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, SnapshotError): raise
        raise SnapshotError("SNAPSHOT_JSON_INVALID", str(exc)) from exc
    if not isinstance(document,dict) or set(document) != {"format","payload","objects"} or document["format"] != FORMAT:
        raise SnapshotError("SNAPSHOT_FORMAT_UNSUPPORTED", "Expected "+FORMAT)
    if not isinstance(document["objects"], list):
        raise SnapshotError("SNAPSHOT_VALUE_INVALID", "Expected an indexed object table")
    registry, cache, active = _registry(), {}, set()

    def decode(item):
        if item is None or type(item) in (str,bool,int,float):
            if type(item) is float and not math.isfinite(item):
                raise SnapshotError("SNAPSHOT_NONFINITE", repr(item))
            return item
        if not isinstance(item,dict) or "@" not in item:
            raise SnapshotError("SNAPSHOT_VALUE_INVALID", "Expected a tagged container")
        tag = item["@"]
        if tag == "ref":
            number = item.get("id")
            if set(item) != {"@", "id"} or type(number) is not int or not 0 <= number < len(document["objects"]):
                raise SnapshotError("SNAPSHOT_REFERENCE_INVALID", "Reference must name an existing integer object index")
            if number in active: raise SnapshotError("SNAPSHOT_CYCLE", str(number))
            if number in cache: return cache[number]
            active.add(number)
            try:
                cache[number] = construct(document["objects"][number])
                return cache[number]
            finally: active.remove(number)
        if tag == "enum":
            name = item.get("type")
            cls = registry.get(name)
            if cls is None:
                raise SnapshotError("SNAPSHOT_TYPE_UNAVAILABLE", str(name))
            if set(item)!={"@","type","name"} or not issubclass(cls,Enum):
                raise SnapshotError("SNAPSHOT_VALUE_INVALID", str(name))
            try: return cls[item["name"]]
            except (KeyError,TypeError) as exc:
                raise SnapshotError("SNAPSHOT_ENUM_INVALID", str(item.get("name"))) from exc
        raise SnapshotError("SNAPSHOT_TAG_UNSUPPORTED", str(tag))

    def construct(item):
        if not isinstance(item, dict) or "@" not in item:
            raise SnapshotError("SNAPSHOT_VALUE_INVALID", "Object table entries must be tagged definitions")
        tag = item["@"]
        if tag == "dataclass":
            name = item.get("type"); cls = registry.get(name)
            if cls is None: raise SnapshotError("SNAPSHOT_TYPE_UNAVAILABLE", str(name))
            if set(item)!={"@","type","fields"} or not is_dataclass(cls) or not isinstance(item["fields"],dict):
                raise SnapshotError("SNAPSHOT_VALUE_INVALID", str(name))
            expected = {f.name for f in fields(cls) if f.init}
            if set(item["fields"]) != expected:
                raise SnapshotError("SNAPSHOT_FIELDS_MISMATCH", str(name))
            try: return cls(**{key:decode(value) for key,value in item["fields"].items()})
            except SnapshotError: raise
            except Exception as exc:
                raise SnapshotError("SNAPSHOT_CONTRACT_INVALID", str(name)+": "+str(exc)) from exc
        if set(item)!={"@","items"} or not isinstance(item["items"],list):
            raise SnapshotError("SNAPSHOT_VALUE_INVALID", str(tag))
        if tag == "dict":
            result = {}
            for pair in item["items"]:
                if not isinstance(pair,list) or len(pair)!=2:
                    raise SnapshotError("SNAPSHOT_VALUE_INVALID", "Invalid dictionary entry")
                key,value = decode(pair[0]),decode(pair[1])
                try:
                    if key in result: raise SnapshotError("SNAPSHOT_DUPLICATE_KEY", repr(key))
                    result[key] = value
                except TypeError as exc:
                    raise SnapshotError("SNAPSHOT_VALUE_INVALID", "Unhashable dictionary key") from exc
            return result
        constructors = {"tuple":tuple,"list":list,"set":set,"frozenset":frozenset}
        if tag not in constructors:
            raise SnapshotError("SNAPSHOT_TAG_UNSUPPORTED", str(tag))
        try: return constructors[tag](decode(value) for value in item["items"])
        except TypeError as exc:
            raise SnapshotError("SNAPSHOT_VALUE_INVALID", "Unhashable set member") from exc
    try:
        result = decode(document["payload"])
        if len(cache) != len(document["objects"]):
            raise SnapshotError("SNAPSHOT_UNREACHABLE_OBJECT", "Every stored object must be reachable from the payload")
        return result
    except RecursionError as exc:
        raise SnapshotError("SNAPSHOT_NESTING_LIMIT", "Snapshot nesting exceeds supported Python depth") from exc
