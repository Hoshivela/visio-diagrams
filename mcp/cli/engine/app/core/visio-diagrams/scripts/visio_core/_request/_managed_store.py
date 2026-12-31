"""Checked use of VersionStore. No second history, index or repair in the reader."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import uuid4

from .._layout_incremental import version_store as vs

SOURCE = "private unified revision/1"
HEALTHY = dict(generation="GENERATED", structure="PASS", quality="PASS")


def require(ok, code, path, **details):
    if not ok:
        raise vs.VersionStoreError(code, path, path=path, **details)


def stable(value, path):
    try:
        vs._id(value)
        if value.endswith("."):
            raise ValueError()
    except ValueError:
        require(False, "INVALID_ID", path, actual=value)
    return value


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def _direct(p):
    require(not p.is_symlink() and not p.is_junction(), "INDIRECT_STORE", str(p))


def document_path(root, name):
    root = Path(root).resolve(strict=True)
    marker = root/".isolated"
    _direct(marker)
    require(marker.is_file() and marker.read_bytes() == b"private-test/1", "ISOLATION_REQUIRED", str(root))
    path = root/stable(name, "$.version.document")
    _direct(path)
    return path


def _pointers(store, branch):
    p = store.pointers()
    heads = p["branch_head_version_id"]
    require(branch in heads, "BRANCH_NOT_FOUND", "$.version.branch", actual=branch)
    return dict(selected=p["selected_version_id"], head=heads[branch], heads=heads,
                latest_record=p["latest_version_id"])


def describe(store, identifier):
    loaded = store.load_version(identifier)
    m, files = loaded["metadata"], loaded["artifacts"]
    managed = m["creation_source"] == SOURCE
    record = dict(version=identifier, parent=m["parent_version_id"], branch=m["branch_id"],
                  statuses=m["statuses"], attachments=m["artifact_availability"],
                  healthy=False, evidence_origin="legacy", source=m["creation_source"])
    if managed:
        binding = json.loads(Path(files["business.json"]).read_bytes())
        audit = json.loads(Path(files["gate.json"]).read_bytes())
        file = binding["file"]
        req = binding["request"]
        require(binding["document"] == store.document and binding["version"] == identifier
                and binding["parent"] == m["parent_version_id"] and binding["branch"] == m["branch_id"]
                and req["version"] == dict(document=store.document, branch=m["branch_id"])
                and m["statuses"] == HEALTHY and binding["eligibility"] == "production/formal"
                and req.get("delivery", {}).get("verification", "formal") == "formal"
                and req.get("delivery", {}).get("purpose", "production") == "production"
                and audit["status"] == "PASS" and audit["decision"] == "ACCEPT"
                and file.endswith(".vsdx") and audit["sha256"] == binding["sha256"]
                == m["artifact_availability"][file]["sha256"] == digest(files[file])
                == audit["nativeEvidence"]["sourceSha256"], "VERSION_BINDING_INVALID", identifier)
        record.update(healthy=True, evidence_origin="historical_only", engine=binding["engine"],
                      file=file, sha256=binding["sha256"], request=req, mode=binding["mode"])
    return record, loaded


def preflight(store, v, op, identifier=None):
    branch = v["branch"]
    current = _pointers(store, branch)
    if op != "inspect":
        for key in ("selected", "head"):
            expected = v["expected_"+key]
            require(expected == current[key], key.upper()+"_CONFLICT", "$.version.expected_"+key,
                    expected=expected, actual=current[key], pointers=current)
    if op == "generate":
        return current, None, None
    base = v.get("base", current["selected"])
    require(base is not None, "NO_SELECTION", "$.version.base")
    require((store.root/"versions"/base).is_dir(), "VERSION_NOT_FOUND", "$.version.base", actual=base)
    record, loaded = describe(store, base)
    if "base" in v:
        require(record["branch"] == branch, "VERSION_BRANCH_MISMATCH", "$.version.branch",
                expected=record["branch"], actual=branch)
    if op != "inspect":
        require(record["healthy"], "UNHEALTHY_OR_LEGACY_BASE", "$.version.base",
                actual=record["statuses"], source=record["source"])
        if op == "revise" and "new_branch" not in v:
            require(base == current["head"], "EXPLICIT_BRANCH_REQUIRED", "$.version.base",
                    expected=current["head"], actual=base)
        if "new_branch" in v:
            name = v["new_branch"].casefold()
            require(all(name not in (row["name"].casefold(), row["branch_id"].casefold())
                        for row in store.list_branches()), "BRANCH_ALREADY_EXISTS", "$.version.new_branch")
        if identifier is not None:
            require(all(f.name.casefold() != identifier.casefold() for f in (store.root/"versions").iterdir()),
                    "VERSION_ALREADY_EXISTS", "version_id", actual=identifier)
    return current, record, loaded


class ManagedStore(vs.VersionStore):
    """Use the existing serialization boundary for both CAS and readback."""
    guard = None
    expected_files = None

    @classmethod
    def reader(cls, path):
        require(path.is_dir() and path.name in os.listdir(path.parent), "DOCUMENT_NOT_FOUND", "$.version.document")
        for name in ("versions", "branches", "selections", ".staging", "store.json"):
            p = path/name
            _direct(p)
            if name != "store.json":
                require(p.is_dir(), "STORE_INCOMPLETE", str(p))
        require(vs._read_json(path/"store.json") == {"format": vs.STORE_FORMAT},
                "STORE_FORMAT_UNSUPPORTED", str(path))
        # VersionStore.__init__ creates missing records. A reader must not repair.
        self = cls.__new__(cls)
        self.root = path
        self.document = path.name
        return self

    def _verify_directory(self, folder, identifier):
        _direct(folder)
        for path in folder.rglob("*"):
            _direct(path)
        manifest = super()._verify_directory(folder, identifier)
        if folder.parent == self.root/".staging" and self.expected_files is not None:
            files = {k[10:]: row["sha256"] for k, row in manifest["files"].items() if k.startswith("artifacts/")}
            require(files == self.expected_files, "CANDIDATE_CHANGED", "artifacts")
        return manifest

    def _fork_identity(self):
        name = self.guard["version"]["new_branch"]
        return name, name

    @contextmanager
    def _lock(self):
        # O_TEMPORARY is delete-on-last-close on Windows, including abrupt worker exit.
        # Never take over a preexisting lock (including a legacy stale lock).
        path = self.root/".write-lock"
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_TEMPORARY", 0))
        except FileExistsError:
            require(False, "STORE_BUSY", str(path))
        try:
            os.write(fd, vs._json(dict(pid=os.getpid(), token=uuid4().hex)))
            g = self.guard
            if g:
                v, op, new = g["version"], g["operation"], g["new"]
                before, target, _ = preflight(self, v, op, new)
                if target:
                    require(g["binding"] == digest(self.root/"versions"/v["base"]/"manifest.json"),
                            "BASE_CHANGED", "$.version.base")
            yield
            if g:
                # Still inside the exclusive interval. Never return success on an ambiguous read.
                g["published"] = True
                dest = v.get("new_branch", v["branch"])
                after = _pointers(self, dest)
                result, _ = describe(self, new or v["base"])
                heads = dict(before["heads"])
                if new:
                    heads[dest] = new
                require(after["heads"] == heads and after["selected"] == result["version"]
                        and result["healthy"] and result["sha256"] == g["sha256"]
                        and (not new or (result["parent"] == v.get("base")
                                         and after["latest_record"] == new and result["branch"] == dest)),
                        "COMMIT_UNCONFIRMED", "readback")
                g.update(after=after, result=result)
        finally:
            os.close(fd)
            if os.name != "nt":
                path.unlink()


def commit(path, guard, *, state=None, events=(), artifacts=None, hashes=None):
    op, v = guard["operation"], guard["version"]
    if op == "generate":
        require(not path.exists(), "DOCUMENT_EXISTS", "$.version.document")
        store = ManagedStore(path.parent/(".init-"+uuid4().hex))
        store.document = path.name
        store.create_branch(v["branch"], branch_id=v["branch"])
    else:
        store = ManagedStore.reader(path)
    store.guard, store.expected_files = guard, hashes
    if op == "restore":
        store.rollback(v["base"], source=SOURCE)
    else:
        store.save_version(state, branch_id=v["branch"], parent_version_id=v.get("base"),
                           version_id=guard["new"], artifacts=artifacts, events=events,
                           statuses=HEALTHY, source=SOURCE, select=True, _fork="new_branch" in v)
    if op == "generate":
        guard["published"] = False
        vs._publish_directory(store.root, path)
        guard["published"] = True
        fresh = ManagedStore.reader(path)
        require(_pointers(fresh, v["branch"]) == guard["after"]
                and describe(fresh, guard["new"])[0] == guard["result"], "COMMIT_UNCONFIRMED", "readback")
    return guard["after"], guard["result"]
