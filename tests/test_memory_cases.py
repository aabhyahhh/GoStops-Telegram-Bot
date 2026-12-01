"""The cases for conversation memory (D36), and what the player needs to play them: Telegram's Reply."""

from eval import report, run

NEW = ["D-R8", "D-R9", "D-R10", "D-R11", "D-R12", "D-R13"]


def regression():
    return {c["id"]: c for c in run.load_cases(run.CASES_DIR / "regression.jsonl")}


def test_the_memory_cases_are_there_and_the_oracle_passes_every_regression_case():
    cases = regression()
    assert set(NEW) <= set(cases)
    result = run.run_set(list(cases.values()), run.AGENTS["oracle"], None, label="oracle")
    assert [r["id"] for r in result["results"] if not r["passed"]] == []


class Records:
    """An agent that asks every time and remembers what it was sent."""

    sees_the_case = True

    def __init__(self, conn, toolbox, llm, case):
        self.seen = []
        Records.last = self

    def handle(self, event):
        from agent import core

        self.seen.append(event)
        return core.Reply("ask", asked="amount")


def test_a_reply_turn_is_sent_as_a_reply_to_the_message_that_was_asked_about():
    run.run_case(regression()["D-R13"], Records, None)
    first, answer = Records.last.seen[:2]
    assert answer.reply_to == first.message_id and first.reply_to is None


def test_the_review_table_shows_that_it_is_a_reply():
    table = report.review_table([regression()["D-R13"]])
    assert "replies to the question" in table
