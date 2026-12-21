import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator.approval import ApprovalGate
from orchestrator.audit import AuditLog
from orchestrator.memory import InMemoryMemory, JsonFileMemory, SqliteMemory
from orchestrator.models import Step


def test_in_memory_put_get_search_delete():
    memory = InMemoryMemory()
    memory.put("goal", "ship it", tags=("run",))
    memory.put("note", {"text": "buy milk"}, tags=("note",))
    assert memory.get("goal") == "ship it"
    assert memory.search("milk") == {"note": {"text": "buy milk"}}
    assert memory.search(tag="run") == {"goal": "ship it"}
    assert memory.delete("goal") is True
    assert memory.get("goal") is None
    assert len(memory) == 1


def test_memory_redacts_and_expires():
    now = [1000.0]
    memory = InMemoryMemory(clock=lambda: now[0])
    memory.put("contact", "demo.user@example.com")
    assert memory.get("contact") == "[REDACTED:email]"
    memory.put("temp", "value", ttl_seconds=10)
    now[0] += 11
    assert memory.get("temp") is None


def test_json_file_memory_roundtrip(tmp_path):
    path = tmp_path / "memory.json"
    JsonFileMemory(path).put("k", [1, 2, 3], tags=("t",))
    reopened = JsonFileMemory(path)
    assert reopened.get("k") == [1, 2, 3]
    assert reopened.search(tag="t") == {"k": [1, 2, 3]}


def test_sqlite_memory_roundtrip_and_search(tmp_path):
    path = tmp_path / "memory.db"
    with SqliteMemory(path) as memory:
        memory.put("alpha", "first result", tags=("run",))
        memory.put("beta", "second", tags=("note",))
    with SqliteMemory(path) as reopened:
        assert reopened.get("alpha") == "first result"
        assert reopened.search("result") == {"alpha": "first result"}
        assert reopened.keys() == ["alpha", "beta"]
        assert reopened.delete("beta") is True
        assert len(reopened) == 1


def test_audit_hash_chain_and_tamper_detection():
    audit = AuditLog()
    audit.record("plan_created", goal="echo hi", steps=1)
    audit.record("executed", action="echo hi", detail="hi")
    assert audit.verify() is True
    assert len(audit.filter("executed")) == 1
    audit.events[0]["goal"] = "something else"  # tamper
    assert audit.verify() is False


def test_audit_redacts_and_persists_jsonl(tmp_path):
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(path=path)
    audit.record("executed", detail="mail demo.user@example.com")
    assert "demo.user@example.com" not in audit.to_json()
    reopened = AuditLog(path=path)
    assert len(reopened) == 1
    assert reopened.verify() is True


def test_approval_safe_blocked_and_pending():
    gate = ApprovalGate()
    assert gate.decide(Step("echo hi"), "safe").allowed
    assert gate.decide(Step("rm -rf /"), "blocked").status == "blocked"
    decision = gate.decide(Step("send message", tool="send_message"), "risky")
    assert decision.status == "pending"
    assert not decision.allowed
    gate.approve(decision.request.id, decided_by="tester")
    assert gate.pending() == []
    assert decision.request.status == "approved"


def test_approval_callback_and_broken_approver():
    gate = ApprovalGate(approver=lambda request: False)
    assert gate.decide(Step("send x"), "risky").status == "denied"

    def boom(request):
        raise RuntimeError("approver down")

    gate = ApprovalGate(approver=boom)
    decision = gate.decide(Step("send x"), "risky")
    assert decision.status == "denied"
    assert not decision.allowed
