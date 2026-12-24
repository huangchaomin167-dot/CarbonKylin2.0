"""Per-owner and per-thread run storage. No global 'last run' or mutable links."""
import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path


RUN_ID = re.compile(r"ck-[0-9a-f]{16}")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def data_hash(obj):
    return hashlib.sha256(encode(obj).encode("utf-8")).hexdigest()


def publish(path, obj):
    """Write an individual JSON document completely before making it visible."""
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8",
                                     delete=False) as fp:
        tmp = Path(fp.name)
        try:
            fp.write(encode(obj) + "\n")
            fp.flush()
            os.fsync(fp.fileno())
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Journal:
    def __init__(self, directory, run_id):
        self.directory = directory
        self.run_id = run_id
        self.events = []

    def emit(self, role, round_no, action, detail, **evidence):
        previous = self.events[-1]["digest"] if self.events else None
        event = {"seq": len(self.events) + 1, "role": role, "round": round_no,
                 "action": action, "detail": detail, "run_id": self.run_id,
                 "evidence": evidence, "previous": previous}
        event["digest"] = data_hash(event)
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as fp:
            fp.write(encode(event) + "\n")
        self.events.append(event)
        return event["seq"]

    def finish(self, summary):
        result = {**summary, "run_id": self.run_id, "events": self.events}
        publish(self.directory / "snapshot.json", result)
        publish(self.directory / "status.json", {
            "run_id": self.run_id, "status": result["status"], "goal": result["goal"],
            "stop_reason": result["stop_reason"], "snapshot_sha256": data_hash(result),
        })
        return result

    def fail(self, goal, error):
        self.emit("Evaluator", 0, "异常暂停", "保留已产生的制品，未自动重试",
                  exception=type(error).__name__)
        publish(self.directory / "status.json", {
            "run_id": self.run_id, "status": "failed", "goal": goal,
            "stop_reason": "执行发生异常，需检查当前运行的事件记录",
        })


def verify_events(run_id, events):
    previous = None
    for index, event in enumerate(events, 1):
        payload = {key: v for key, v in event.items() if key != "digest"}
        if (payload.get("seq") != index or payload.get("run_id") != run_id
                or "previous" not in payload or payload["previous"] != previous
                or event.get("digest") != data_hash(payload)):
            raise ValueError("事件链不完整")
        previous = event["digest"]
    if not previous:
        raise ValueError("缺少运行轨迹")


class Workspace:
    """The server supplies the authenticated subject. Never accept it from JSON."""
    def __init__(self, root: Path, owner: str, thread_id: str):
        if not owner or not thread_id:
            raise ValueError("缺少工作空间身份")
        base = Path(root).resolve()
        self.scope = base / data_hash([str(owner), str(thread_id)])
        if self.scope.is_symlink():
            raise ValueError("工作空间路径无效")

    def path(self, run_id):
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise FileNotFoundError("无效的运行标识")
        directory = self.scope / run_id
        if directory.is_symlink() or not directory.is_dir():
            raise FileNotFoundError("找不到本会话的运行记录")
        return directory

    def start(self, mission, identity=None):
        self.scope.mkdir(parents=True, exist_ok=True)
        name = self.run_key(identity) if identity else "ck-" + uuid.uuid4().hex[:16]
        path = self.scope / name
        path.mkdir(mode=0o700)
        publish(path / "plan.json", mission.plan())
        publish(path / "status.json", {"run_id": name, "goal": mission.goal,
                                      "status": "running", "stop_reason": ""})
        return Journal(path, name)

    @staticmethod
    def run_key(identity):
        return "ck-" + data_hash(["plan", identity])[:16]

    def listing(self):
        if not self.scope.exists():
            return []
        items = []
        for folder in self.scope.iterdir():
            if not RUN_ID.fullmatch(folder.name) or folder.is_symlink():
                continue
            status = folder / "status.json"
            if status.is_file() and not status.is_symlink():
                value = json.loads(status.read_text(encoding="utf-8"))
                items.append((status.stat().st_mtime_ns, value))
        return [row for _, row in sorted(items, key=lambda pair: pair[0], reverse=True)[:100]]

    def load(self, run_id):
        directory = self.path(run_id)
        status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
        if not status.get("snapshot_sha256"):
            raise RuntimeError("运行未生成报告")
        snapshot = json.loads((directory / "snapshot.json").read_text(encoding="utf-8"))
        if snapshot["run_id"] != run_id or data_hash(snapshot) != status["snapshot_sha256"]:
            raise ValueError("运行快照校验失败")
        lines = (directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
        events = [json.loads(line) for line in lines]
        verify_events(run_id, events)
        if events != snapshot["events"]:
            raise ValueError("轨迹与快照不一致")
        return snapshot
