import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator.models import Step
from orchestrator.planner import Planner
from orchestrator.router import Router


def test_planner_splits_and_structures_intents():
    steps = Planner().plan("calculate 2 + 3 then echo hello; slugify My Post")
    assert [s.tool for s in steps] == ["calculator", "echo", "slugify"]
    assert steps[0].args == {"expression": "2 + 3"}
    assert steps[1].depends_on == (0,)
    assert steps[2].depends_on == (1,)


def test_planner_send_and_delete_intents():
    steps = Planner().plan("send message to team: standup moved")
    assert steps[0].tool == "send_message"
    assert steps[0].args == {"recipient": "team", "message": "standup moved"}
    steps = Planner().plan("delete note shopping")
    assert steps[0].tool == "delete_note"
    assert steps[0].args == {"name": "shopping"}


def test_planner_plain_action_and_empty_goal():
    assert Planner().plan("open notes")[0].tool is None
    assert len(Planner().plan("")) == 1


def test_validate_plan_catches_bad_dependencies():
    steps = [Step("a", depends_on=(1,)), Step("b", depends_on=(9,))]
    problems = Planner.validate_plan(steps)
    assert len(problems) == 2
    assert Planner.validate_plan([]) == ["plan has no steps"]
    assert Planner.validate_plan(Planner().plan("echo hi then echo bye")) == []


def test_replan_drops_failed_and_dependents():
    steps = [
        Step("a"),
        Step("b", depends_on=(0,)),
        Step("c", depends_on=(1,)),
        Step("d"),  # independent of the chain
    ]
    kept = Planner.replan_after_failure(steps, failed_index=1)
    assert [s.action for s in kept] == ["a", "d"]


def test_router_pins_agent_by_tool():
    decision = Router().route(Step("calculate 2+2", tool="calculator"))
    assert decision.agent == "analyst"
    assert decision.tool == "calculator"
    assert "calculator" in decision.reason


def test_router_keyword_and_fallback():
    router = Router()
    assert router.route(Step("write a draft summary")).agent == "writer"
    decision = router.route(Step("frobnicate the widget"))
    assert decision.agent == "generalist"
    assert decision.score == 0


def test_router_infers_tool_from_verb():
    decision = Router().route(Step("send the report"))
    assert decision.tool == "send_message"
    assert decision.agent == "communicator"
