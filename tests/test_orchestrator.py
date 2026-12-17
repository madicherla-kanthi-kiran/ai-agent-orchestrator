import sys, pathlib
sys.path.insert(0,str(pathlib.Path(__file__).parents[1]))
from orchestrator.core import Orchestrator, SafetyGate, Step, Decider
from orchestrator.providers import Provider, ProviderRouter, RateLimited, ProviderError
from orchestrator.routines import RoutineStore
import pytest

def test_plan_splits_steps():
    r=Orchestrator().run_goal("open notes then summarise")
    assert [x.status for x in r]==["ok","ok"]

def test_dry_run_executes_nothing():
    calls=[]
    from orchestrator.core import Executor
    orch=Orchestrator(dry_run=True, executor=Executor({"open":lambda **k: calls.append(1)}))
    r=orch.run_goal("open notes")
    assert r[0].status=="dry-run" and calls==[]

def test_risky_needs_confirmation():
    r=Orchestrator().run_goal("send email to team")
    assert r[0].status=="needs-confirmation"

def test_risky_with_confirmation():
    orch=Orchestrator(gate=SafetyGate(confirm=lambda s: True))
    assert orch.run_goal("send email")[0].status=="ok"

def test_blocked_stops_plan():
    r=Orchestrator().run_goal("rm -rf / then open notes")
    assert len(r)==1 and r[0].status=="blocked"

def test_audit_log_records():
    orch=Orchestrator(); orch.run_goal("open notes")
    assert orch.audit and orch.audit[0]["status"]=="ok"

def test_provider_fallback():
    router=ProviderRouter([Provider("a",lambda p:(_ for _ in ()).throw(RateLimited())),
                           Provider("b",lambda p:"hello")])
    name,out=router.complete("hi"); assert (name,out)==("b","hello")

def test_provider_all_fail():
    router=ProviderRouter([Provider("a",lambda p:(_ for _ in ()).throw(ValueError("down")))])
    with pytest.raises(ProviderError): router.complete("hi")

def test_routines_roundtrip(tmp_path):
    s=RoutineStore(tmp_path/"r.json"); s.save("morning","open notes then summarise")
    assert s.get("morning").startswith("open") and s.names()==["morning"]

def test_decider_verdicts():
    d=Decider()
    assert d.judge(Step("open notes"))=="safe"
    assert d.judge(Step("delete file"))=="risky"
    assert d.judge(Step("drop table users"))=="blocked"
