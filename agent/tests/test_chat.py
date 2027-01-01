"""The conversation, with a scripted language model in place of the real one."""

import asyncio
import json
from types import SimpleNamespace

import httpx2
import pytest
from mcp import Client
from openai import BadRequestError

from agent import config
from agent.chat import Chat, invented_numbers, system_prompt
from agent.tools import build_server


def says(text=None, tool=None, **arguments):
    """One reply of the language model: a text or a tool call."""
    function = SimpleNamespace(name=tool, arguments=json.dumps(arguments))
    calls = [SimpleNamespace(id="1", function=function)] if tool else None
    return SimpleNamespace(content=text, tool_calls=calls)


class ScriptedModel:
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **request):
        self.requests.append(json.loads(json.dumps(request)))
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=self.replies.pop(0))])


@pytest.fixture(autouse=True)
def log_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_FILE", tmp_path / "logs" / "questions.jsonl")
    return config.LOG_FILE


def ask(analyst, model, *questions):
    async def run():
        async with Client(build_server(analyst)) as client:
            chat = Chat(analyst, client, model)
            await chat.load_tools()
            return [await chat.ask(q) for q in questions]

    return asyncio.run(run())


def test_answer_comes_from_a_tool_and_shows_its_source(analyst, log_file):
    model = ScriptedModel(
        says(tool="query_metric", metrics=["revenue"]),
        says("Revenue was **$90.50** from 1 February to 31 March 2017."),
    )
    (answer,) = ask(analyst, model, "What was the revenue?")
    assert answer.text == "Revenue was $90.50 from 1 February to 31 March 2017."
    assert "dates: 2017-02-01 to 2017-03-31" in answer.source()
    assert analyst.ossie.version in answer.source()
    logged = json.loads(log_file.read_text(encoding="utf-8"))
    assert logged["question"] == "What was the revenue?"
    assert logged["queries"][0]["rows"] == 1
    assert "SUM(sessions.revenue_usd)" in logged["queries"][0]["sql"]


def test_an_invented_number_is_sent_back(analyst):
    model = ScriptedModel(
        says("Revenue was $1,000."), says(tool="query_metric", metrics=["revenue"]), says("$90.50.")
    )
    (answer,) = ask(analyst, model, "What was the revenue?")
    assert answer.text == "$90.50."
    assert "not in any tool result: 1000" in model.requests[1]["messages"][-1]["content"]


def test_a_wrong_year_is_sent_back(analyst):
    """A real mistake of 1 January 2027: the model wrote March 2027 for March 2017."""
    model = ScriptedModel(
        says(tool="query_metric", metrics=["revenue"]),
        says("Revenue in March 2027 was $90.50."),
        says("Revenue in March 2017 was $90.50."),
    )
    (answer,) = ask(analyst, model, "What was the revenue?")
    assert answer.text == "Revenue in March 2017 was $90.50."
    assert "not in any tool result: 2027" in model.requests[2]["messages"][-1]["content"]


def test_a_number_that_stays_invented_is_never_shown(analyst):
    (answer,) = ask(analyst, ScriptedModel(says("It was 77."), says("Really, 78.")), "How many?")
    assert "77" not in answer.text and "78" not in answer.text
    model = ScriptedModel(says(tool="query_metric", metrics=["revenue"]), says("$91"), says("$92"))
    (answer,) = ask(analyst, model, "What was the revenue?")
    assert "$90.50" in answer.text and "$92" not in answer.text


def test_the_number_in_a_filter_may_be_named(analyst):
    """Found in a live try: "at least 1,000 sessions" was refused, because only the rows were compared."""
    filters = [{"field": "sessions_count", "op": ">=", "value": 1.5}]
    metrics = ["conversion_rate", "sessions_count"]
    model = ScriptedModel(
        says(tool="query_metric", metrics=metrics, dimensions=["country"], filters=filters),
        says("The United States, with 100.00%, of countries with more than 1.5 sessions."),
    )
    (answer,) = ask(analyst, model, "Which country converts best?")
    assert answer.text.startswith("The United States") and answer.model_calls == 2


def test_follow_up_questions_see_the_conversation(analyst):
    mobile = [{"field": "device", "op": "=", "value": "mobile"}]
    model = ScriptedModel(
        says(tool="query_metric", metrics=["revenue"]), says("$90.50."),
        says(tool="query_metric", metrics=["revenue"], filters=mobile),
        says("On mobile it was $10.50."),
    )  # fmt: skip
    answers = ask(analyst, model, "What was the revenue?", "And on mobile?")
    assert answers[1].text == "On mobile it was $10.50."
    assert "What was the revenue?" in str(model.requests[2]["messages"])


def test_a_tool_error_goes_back_to_the_model(analyst):
    model = ScriptedModel(
        says(tool="query_metric", metrics=["profit"]), says("There is no profit in this data.")
    )
    (answer,) = ask(analyst, model, "What was the profit?")
    assert "ERROR: There is no metric 'profit'" in model.requests[1]["messages"][-1]["content"]
    assert answer.results == []


def test_a_filter_without_operator_goes_back_to_the_model(analyst):
    """Found in a live try: it was read as "=", and a wrong "no country" answer came out."""
    metrics, filters = ["conversion_rate", "sessions_count"], [{"field": "sessions_count", "value": 1000}]
    model = ScriptedModel(says(tool="query_metric", metrics=metrics, filters=filters), says("Sorry."))
    (answer,) = ask(analyst, model, "Which country converts best?")
    assert "ERROR: Filter sessions_count with >, >=" in model.requests[1]["messages"][-1]["content"]
    assert answer.results == []


def test_a_call_refused_by_the_service_is_sent_back_with_the_reason(analyst):
    class RefusesOnce(ScriptedModel):
        async def create(self, **request):
            if not self.requests:
                self.requests.append(request)
                response = httpx2.Response(400, request=httpx2.Request("POST", "http://model"))
                raise BadRequestError("tool call validation failed: missing op", response=response, body=None)
            return await super().create(**request)

    model = RefusesOnce(says("Hello."))
    (answer,) = ask(analyst, model, "Hi")
    assert answer.text == "Hello."
    assert "missing op" in model.requests[1]["messages"][-1]["content"]


def test_an_own_query_is_labelled(analyst):
    sql = "SELECT count(*) AS n FROM sessions WHERE revenue_usd > 20"
    (answer,) = ask(
        analyst, ScriptedModel(says(tool="run_readonly_sql", sql=sql), says("2 visits.")), "How many?"
    )
    assert "not a governed metric" in answer.text


@pytest.mark.parametrize(
    ("answer", "invented"),
    [
        ("Revenue in March 2017 was $150,224.70, up 29.4%.", set()),
        ("From 2017-03-01 to 2017-03-31 it fell \u221229.4 %.", set()),
        ("From 2017\u201103\u201101 it rose 29.4\u202f%.", set()),
        ("1. Direct: $150,224.7\n2. Referral: 29.4%", set()),
        ("Revenue in March 2027 was $150,224.70.", {"2027"}),
        ("Revenue on 2027-03-01 was $150,224.70.", {"2027"}),
        ("Revenue was about $150,000.", {"150000"}),
        ("It rose 30%.", {"30"}),
        ("In March 77 visits and in February 1,450.", {"77", "1450"}),
    ],
)
def test_invented_numbers(answer, invented):
    assert invented_numbers(answer, ["2017-03-01 | $150,224.70 | +29.4%"]) == invented


def test_last_month_is_the_newest_loaded_month_and_no_formula_is_in_the_prompt(analyst):
    prompt = system_prompt(analyst)
    assert '"last month" or "this month" = 2017-03-01 to 2017-03-31;' in prompt
    assert "the month before = 2017-02-01 to 2017-02-28" in prompt
    assert "SUM(" not in prompt
