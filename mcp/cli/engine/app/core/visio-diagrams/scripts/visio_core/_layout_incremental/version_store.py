"""Local, append-only layout versions; no public API, cloud service or database.

Atomic directory rename commits each complete version. Latest/head/selection
are derived from immutable records, so no second index write can half-commit a
version. A process-owned exclusive lock serializes cooperating local writers.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
from uuid import uuid4

from .codec import dumps, loads, FORMAT as SNAPSHOT_FORMAT

FORMAT = "visio.private.layout-version/1"
STORE_FORMAT = "visio.private.layout-store/1"
_ZONE = timezone(timedelta(hours=8))


class VersionStoreError(ValueError):
    def __init__(self, code, message, **details):
        self.code, self.details = code, details
        super().__init__(code+": "+message)


def _fail(code, message, **details): raise VersionStoreError(code,message,**details)
def _digest(data): return sha256(data).hexdigest()
def _json(value): return json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False).encode("utf-8")
def _now(): return datetime.now(_ZONE).isoformat()


def _id(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",value) or value.upper().split(".")[0] in {"CON","PRN","AUX","NUL",*("COM"+str(i) for i in range(1,10)),*("LPT"+str(i) for i in range(1,10))}:
        _fail("INVALID_STORE_ID","Use a safe, nonempty stable identifier")
    return value


def _relative(value):
    if not isinstance(value,str) or "\\" in value or ":" in value or not value:
        _fail("UNSAFE_ARTIFACT_PATH",str(value))
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in (".","..") for part in value.split("/")) or path.as_posix()!=value:
        _fail("UNSAFE_ARTIFACT_PATH",value)
    for part in path.parts:
        if part.endswith((" ",".")) or any(ord(c)<32 for c in part):
            _fail("UNSAFE_ARTIFACT_PATH",value)
    return path


def _write(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _publish_file(temporary, destination):
    if os.name == "nt": os.rename(temporary,destination)
    else:
        os.link(temporary,destination)
        temporary.unlink()


def _publish_directory(temporary, destination):
    if destination.exists(): _fail("VERSION_ALREADY_EXISTS",destination.name,destination=str(destination))
    try:
        os.rename(temporary,destination)
    except OSError as exc:
        # Observe the failure before releasing the writer lock. Do not infer
        # who held a handle from WinError 5, retry, or remove either tree.
        code = ("VERSION_ALREADY_EXISTS" if isinstance(exc,FileExistsError) else
                "VERSION_PUBLISH_DENIED" if isinstance(exc,PermissionError) else "VERSION_SAVE_FAILED")
        raise VersionStoreError(code,str(exc),operation="rename",errno=exc.errno,
            winerror=getattr(exc,"winerror",None),staging_path=str(temporary),
            destination=str(destination),destination_exists=destination.exists(),
            staging_retained=temporary.is_dir(),cleanup="NOT_ATTEMPTED") from exc


def _fork_record(metadata):
    # The first version and the implicit branch are committed in one rename.
    return {"branch_id":metadata["branch_id"],"name":metadata["branch_name"],
            "base_version_id":metadata["parent_version_id"],"created_at":metadata["created_at"],
            "sequence":metadata["sequence"]-1}


def _read_json(path):
    try: return json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError) as exc: _fail("STORE_RECORD_INVALID",str(path),reason=str(exc))


class VersionStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True,exist_ok=True)
        marker = self.root/"store.json"
        if marker.exists():
            if _read_json(marker) != {"format":STORE_FORMAT}:
                _fail("STORE_FORMAT_UNSUPPORTED",str(marker))
        else:
            # Concurrent creators may race only on this identical format marker.
            try: _write(marker,_json({"format":STORE_FORMAT}))
            except FileExistsError:
                if _read_json(marker)!={"format":STORE_FORMAT}: raise
        for name in ("versions","branches","selections",".staging"):
            folder = self.root/name
            if folder.is_symlink(): _fail("STORE_SYMLINK_REJECTED",str(folder))
            folder.mkdir(exist_ok=True)

    @contextmanager
    def _lock(self):
        path = self.root/".write-lock"
        token = uuid4().hex
        try: _write(path,_json({"token":token,"pid":os.getpid(),"created_at":_now()}))
        except FileExistsError: _fail("STORE_BUSY","An existing writer lock is present; stale locks are not removed automatically")
        try: yield
        finally:
            if path.exists() and _read_json(path).get("token")==token:
                path.unlink()

    def _record(self, folder, identifier):
        path = self.root/folder/(_id(identifier)+".json")
        if path.is_symlink(): _fail("STORE_SYMLINK_REJECTED",str(path))
        if not path.is_file(): _fail("STORE_RECORD_NOT_FOUND",identifier,kind=folder)
        wrapper = _read_json(path)
        if not isinstance(wrapper,dict) or set(wrapper)!={"body","sha256"} or _digest(_json(wrapper["body"]))!=wrapper["sha256"]:
            _fail("STORE_RECORD_HASH_MISMATCH",str(path))
        return wrapper["body"]

    def _append_record(self, folder, identifier, body):
        final = self.root/folder/(_id(identifier)+".json")
        if final.exists(): _fail("STORE_RECORD_ALREADY_EXISTS",identifier,kind=folder)
        temporary = self.root/".staging"/(uuid4().hex+".json")
        _write(temporary,_json({"body":body,"sha256":_digest(_json(body))}))
        _publish_file(temporary,final)

    def list_versions(self):
        rows = []
        for path in sorted((self.root/"versions").iterdir()):
            if path.is_symlink() or not path.is_dir(): _fail("STORE_VERSION_ENTRY_INVALID",str(path))
            self.verify_version(path.name)
            rows.append(_read_json(path/"metadata.json"))
        return sorted(rows,key=lambda row:row["sequence"])

    def list_branches(self):
        rows = [self._record("branches",path.stem) for path in sorted((self.root/"branches").glob("*.json"))]
        heads = {row["branch_id"]:row["base_version_id"] for row in rows}
        for version in self.list_versions():
            # Only an explicitly committed, verified fork creates a new row.
            # Never infer missing historical branch records from metadata.
            if (self.root/"versions"/version["version_id"]/"fork.json").is_file():
                row = _fork_record(version)
                if any(r["branch_id"].casefold()==row["branch_id"].casefold()
                       or r["name"].casefold()==row["name"].casefold() for r in rows):
                    _fail("FORK_RECORD_INVALID",version["version_id"])
                rows.append(row)
                heads[row["branch_id"]] = row["base_version_id"]
            if version["branch_id"] not in heads: _fail("BRANCH_NOT_FOUND",version["branch_id"])
            heads[version["branch_id"]] = version["version_id"]
        return [dict(row,branch_head_version_id=heads[row["branch_id"]]) for row in rows]

    def _selections(self):
        return [self._record("selections",path.stem) for path in sorted((self.root/"selections").glob("*.json"))]

    def pointers(self):
        versions, selections = self.list_versions(), self._selections()
        choices = [(row["sequence"],row["version_id"]) for row in selections]
        choices += [(row["sequence"],row["version_id"]) for row in versions if row["selected_by_policy"]]
        selected = max(choices)[1] if choices else None
        if selected is not None: self.verify_version(selected)
        return {"latest_version_id":versions[-1]["version_id"] if versions else None,
                "selected_version_id":selected,
                "branch_head_version_id":{row["branch_id"]:row["branch_head_version_id"] for row in self.list_branches()}}

    def _next_sequence(self):
        rows = self.list_versions()+self._selections()
        rows += [self._record("branches",p.stem) for p in (self.root/"branches").glob("*.json")]
        return max((row["sequence"] for row in rows),default=0)+1

    def create_branch(self, name, from_version_id=None, branch_id=None):
        if not isinstance(name,str) or not name.strip() or any(ord(c)<32 for c in name):
            _fail("INVALID_BRANCH_NAME","Use a nonempty branch name")
        identifier = _id(branch_id or "b-"+uuid4().hex)
        with self._lock():
            branches = self.list_branches()
            if any(row["name"].casefold()==name.casefold() or row["branch_id"].casefold()==identifier.casefold() for row in branches):
                _fail("BRANCH_ALREADY_EXISTS",name)
            if from_version_id is not None: self.verify_version(from_version_id)
            body = {"branch_id":identifier,"name":name,"base_version_id":from_version_id,
                    "created_at":_now(),"sequence":self._next_sequence()}
            self._append_record("branches",identifier,body)
            return dict(body,branch_head_version_id=from_version_id)

    def _fork_identity(self):
        return "b-"+uuid4().hex, "historical-"+uuid4().hex[:10]

    def save_version(self, state, *, branch_id, parent_version_id=None, version_id=None,
                     artifacts=None, source="initial generation", events=(), intent="",
                     statuses=None, select=False, restored_from_version_id=None, _fork=False):
        identifier, branch_id = _id(version_id or "v-"+uuid4().hex),_id(branch_id)
        if type(select) is not bool or not isinstance(source,str) or not source or not isinstance(intent,str):
            _fail("INVALID_VERSION_METADATA","Provide source/intent text and explicit boolean selection policy")
        states = dict(statuses or {"generation":"NOT_EXECUTED","structure":"NOT_EXECUTED","quality":"NOT_EXECUTED"})
        if set(states)!={"generation","structure","quality"} or not all(isinstance(v,str) and v for v in states.values()):
            _fail("INVALID_VERSION_STATUSES","Separate generation, structure and quality states are required")
        encoded = dumps({"state":state,"events":tuple(events)}).encode("utf-8")
        artifacts = dict(artifacts or {})
        names = [_relative(name).as_posix() for name in artifacts]
        if len({name.casefold() for name in names})!=len(names):
            _fail("ARTIFACT_PATH_COLLISION","Artifact paths must also be unique on Windows")
        if states["generation"]=="GENERATED" and not any(name.lower().endswith(".vsdx") for name in names):
            _fail("ARTIFACT_STATE_MISMATCH","A generated version requires an actual VSDX artifact")
        with self._lock():
            versions = self.list_versions()
            if any(row["version_id"].casefold()==identifier.casefold() for row in versions):
                _fail("VERSION_ALREADY_EXISTS",identifier)
            branches = {row["branch_id"]:row for row in self.list_branches()}
            if branch_id not in branches: _fail("BRANCH_NOT_FOUND",branch_id)
            head = branches[branch_id]["branch_head_version_id"]
            parent = head if parent_version_id is None else parent_version_id
            branch_name = branches[branch_id]["name"]
            if _fork:
                if parent is None or self.version_detail(parent)["branch_id"]!=branch_id:
                    _fail("BRANCH_HEAD_CONFLICT","A historical fork needs a parent from its own source branch")
                branch_id, branch_name = self._fork_identity()
                if any(row["branch_id"].casefold()==branch_id.casefold() or row["name"].casefold()==branch_name.casefold()
                       for row in branches.values()):
                    _fail("BRANCH_ALREADY_EXISTS",branch_name)
            elif parent != head:
                _fail("BRANCH_HEAD_CONFLICT","Create a new branch before editing a historical version",expected=head,actual=parent)
            elif parent is not None: self.verify_version(parent)
            if restored_from_version_id is not None: self.verify_version(restored_from_version_id)
            metadata = {"format":FORMAT,"version_id":identifier,"parent_version_id":parent,
                        "branch_id":branch_id,"branch_name":branch_name,"created_at":_now(),
                        "creation_source":source,"intent":intent,"sequence":self._next_sequence()+int(_fork),
                        "statuses":states,"selected_by_policy":select,"restored_from_version_id":restored_from_version_id,
                        "snapshot_format":SNAPSHOT_FORMAT,"artifact_availability":{}}
            stage = self.root/".staging"/(identifier+"-"+uuid4().hex)
            stage.mkdir()
            try:
                _write(stage/"snapshot.json",encoded)
                for name,source_path in artifacts.items():
                    source_path = Path(source_path)
                    if source_path.is_symlink() or not source_path.is_file():
                        _fail("ARTIFACT_NOT_AVAILABLE",str(source_path))
                    data = source_path.read_bytes()
                    _write(stage/"artifacts"/Path(*_relative(name).parts),data)
                    metadata["artifact_availability"][name] = {"status":"AVAILABLE","relative_path":"artifacts/"+name,
                                                              "bytes":len(data),"sha256":_digest(data)}
                _write(stage/"metadata.json",_json(metadata))
                if _fork: _write(stage/"fork.json",_json(_fork_record(metadata)))
                files = {p.relative_to(stage).as_posix():{"bytes":p.stat().st_size,"sha256":_digest(p.read_bytes())}
                         for p in sorted(stage.rglob("*")) if p.is_file()}
                _write(stage/"manifest.json",_json({"format":FORMAT,"version_id":identifier,"files":files}))
                self._verify_directory(stage,identifier)
                _publish_directory(stage,self.root/"versions"/identifier)
            except Exception as exc:
                if isinstance(exc,VersionStoreError):
                    exc.details.setdefault("staging_path",str(stage))
                    raise
                raise VersionStoreError("VERSION_SAVE_FAILED",str(exc),staging_path=str(stage)) from exc
            return metadata

    def _verify_directory(self, folder, identifier):
        if folder.is_symlink() or not folder.is_dir(): _fail("VERSION_NOT_FOUND",identifier)
        manifest = _read_json(folder/"manifest.json")
        if not isinstance(manifest,dict) or set(manifest)!={"format","version_id","files"} or manifest["format"]!=FORMAT:
            _fail("VERSION_FORMAT_UNSUPPORTED",identifier)
        if manifest["version_id"]!=identifier or not isinstance(manifest["files"],dict):
            _fail("VERSION_MANIFEST_INVALID",identifier)
        paths = list(folder.rglob("*"))
        if any(path.is_symlink() for path in paths): _fail("STORE_SYMLINK_REJECTED",identifier)
        actual = {p.relative_to(folder).as_posix() for p in paths if p.is_file()}
        expected = set(manifest["files"])
        if not {"metadata.json","snapshot.json"}.issubset(expected) or actual != expected|{"manifest.json"}:
            _fail("VERSION_FILE_SET_MISMATCH",identifier,missing=sorted(expected-actual),extra=sorted(actual-expected-{"manifest.json"}))
        if len({path.casefold() for path in expected})!=len(expected): _fail("ARTIFACT_PATH_COLLISION",identifier)
        for name,entry in manifest["files"].items():
            relative = _relative(name)
            path = folder/Path(*relative.parts)
            data = path.read_bytes()
            if not isinstance(entry,dict) or set(entry)!={"bytes","sha256"} or len(data)!=entry["bytes"] or _digest(data)!=entry["sha256"]:
                _fail("VERSION_HASH_MISMATCH",identifier,path=name)
        metadata = _read_json(folder/"metadata.json")
        if metadata.get("format")!=FORMAT or metadata.get("version_id")!=identifier:
            _fail("VERSION_METADATA_INVALID",identifier)
        if "fork.json" in expected:
            fork = _read_json(folder/"fork.json")
            if not metadata.get("parent_version_id") or fork!=_fork_record(metadata):
                _fail("FORK_RECORD_INVALID",identifier)
        loads((folder/"snapshot.json").read_text(encoding="utf-8"))
        for name,entry in metadata.get("artifact_availability",{}).items():
            rel = "artifacts/"+_relative(name).as_posix()
            if entry.get("status")!="AVAILABLE" or entry.get("relative_path")!=rel or manifest["files"].get(rel)!={"bytes":entry.get("bytes"),"sha256":entry.get("sha256")}:
                _fail("ARTIFACT_STATE_MISMATCH",identifier,path=name)
        return manifest

    def verify_version(self, version_id):
        return self._verify_directory(self.root/"versions"/_id(version_id),version_id)

    def load_version(self, version_id):
        self.verify_version(version_id)
        folder = self.root/"versions"/version_id
        metadata = _read_json(folder/"metadata.json")
        decoded = loads((folder/"snapshot.json").read_text(encoding="utf-8"))
        if not isinstance(decoded,dict) or set(decoded)!={"state","events"}:
            _fail("VERSION_SNAPSHOT_INVALID",version_id)
        return {"metadata":metadata,"state":decoded["state"],"events":decoded["events"],
                "artifacts":{name:str(folder/entry["relative_path"]) for name,entry in metadata["artifact_availability"].items()}}

    def select_version(self, version_id, *, source="user selection", intent=""):
        with self._lock():
            self.verify_version(version_id)
            record = {"selection_id":"s-"+uuid4().hex,"version_id":version_id,"source":source,"intent":intent,
                      "sequence":self._next_sequence(),"created_at":_now()}
            self._append_record("selections",record["selection_id"],record)
            return self.pointers()

    def rollback(self, version_id, *, source="non-destructive rollback", intent=""):
        return self.select_version(version_id,source=source,intent=intent)

    def version_detail(self, version_id):
        return self.load_version(version_id)["metadata"]

    def branch_detail(self, branch_id):
        row = next((row for row in self.list_branches() if row["branch_id"]==branch_id),None)
        if row is None: _fail("BRANCH_NOT_FOUND",branch_id)
        return row
