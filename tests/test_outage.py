"""v2, "queue" (design part 5): while the model is down a message is saved and retried, runs under the normal
rules as things are then, and is never run after a person has it."""

import asyncio
import io
import json
from datetime import timedelta

import pytest

from agent import bot, buttons, cli, core, lessons, logs, replies, tools
from tests.chat import OPS_CHAT, clock, world
from tests.test_bot import Telegram, update
from tests.test_gate import cards, untouched
from tests.test_memory import START, agent, charges, send
from tests.test_pipeline import charge, request, understood

DOWN = core.LLMUnavailable("down")
TOWEL = understood(charge())
CHATTER = understood(is_request=False)
ABOUT = "About your message from"


def retry(built, minutes=1):
    """The retry, `minutes` after the latest message."""
    built.minutes = getattr(built, "minutes", 0) + minutes
    return list(built.agent.catch_up(START + timedelta(minutes=built.minutes)))


def saved_while_down(*answers, text="GS11500 pe 200 towel add karo", **settings):
    built = agent(DOWN, *answers, **settings)
    return built, send(built, text)


# --- saved, and retried -------------------------------------------------------------------------------------


def test_a_message_is_saved_and_acknowledged():
    built, reply = saved_while_down()
    assert (reply.decision, reply.claims_done) == ("act", False) and untouched(built)
    assert "saved" in reply.text and "No need to send it again" in reply.text
    assert built.rows()[0]["outcome"] == "failed" and built.rows()[0]["flags"] == ["model_unavailable"]


def test_it_is_run_when_the_model_is_back_and_says_which_message_it_means():
    """K8."""
    built, _ = saved_while_down(TOWEL)
    [(event, reply)] = retry(built)
    assert reply.claims_done and charges(built) == [300, 200] and event.message_id == 1
    sent_at = START + timedelta(minutes=1)  # when the message was sent, not when it was run
    assert reply.text.splitlines()[0] == f"{ABOUT} {sent_at.astimezone(core.IST):%H:%M}:"
    assert built.rows()[-1]["parent_id"] == 1 and retry(built) == []


def test_while_the_model_is_still_down_it_stays_saved():
    built, _ = saved_while_down(DOWN, TOWEL)
    assert retry(built) == [] and untouched(built)
    assert len(retry(built)) == 1 and charges(built) == [300, 200]


def test_saved_messages_run_oldest_first_and_a_newer_one_waits_without_a_model_call():
    built, _ = saved_while_down(understood(charge()), understood(charge(amount=50, reason="water")))
    reply = send(built, "GS11500 pe 50 water add karo")
    assert "saved" in reply.text and len(built.asked) == 1
    done = retry(built)
    assert [event.message_id for event, _ in done] == [1, 2] and charges(built) == [300, 200, 50]


def test_the_retry_stops_at_the_first_failure():
    built, _ = saved_while_down(DOWN, TOWEL, TOWEL)
    send(built, "GS11500 pe 50 water add karo")
    assert retry(built) == [] and len(built.asked) == 2


def test_the_rules_judge_it_as_things_are_when_it_runs():
    """Review focus 3: someone added the charge by hand meanwhile."""
    built, _ = saved_while_down(TOWEL)
    tools.add_charge(built.conn, "H1", "GS11500", 200, "towel",
                     call=tools.Call("by-hand", "a1", START.isoformat(), auto=False))  # fmt: skip
    [(_, reply)] = retry(built)
    assert reply.asked == "confirm_repeat" and charges(built) == [300, 200]


def test_telegram_delivering_a_saved_update_again_does_nothing():
    """Review focus 4."""
    built, _ = saved_while_down(TOWEL)
    again = core.Event(1, 1, "hostel", "H1", "u1", "text", "GS11500 pe 200 towel add karo", START, START)
    assert built.agent.handle(again) is None and len(built.asked) == 1


def test_words_of_danger_never_wait():
    built, reply = saved_while_down(text="guest ko chot lagi hai, ambulance bulao")
    assert reply.priority == "P0" and len(cards(built)) == 1 and retry(built) == []


def test_danger_is_raised_while_other_messages_wait():
    built, _ = saved_while_down(DOWN)  # the model is asked, and is still down
    assert send(built, "room 204 me fire lag gayi").priority == "P0"


def test_a_voice_note_is_answered_even_while_a_message_waits():
    built, _ = saved_while_down()
    assert "type it" in send(built, "", kind="voice").text


# --- taken back, edited, or too old -------------------------------------------------------------------------


@pytest.mark.parametrize("words", ["wo charge mat lagana", "cancel that", "don't add it"])
def test_if_it_is_taken_back_nothing_runs_and_a_person_gets_all_of_it(words):
    built, _ = saved_while_down()
    reply = send(built, words)
    assert (reply.decision, reply.priority) == ("escalate", "P2") and "not run" in reply.text
    card = buttons.card_text(built.conn, cards(built)[0]["id"])
    assert "towel" in card and words.split()[-1] in card and len(cards(built)) == 1
    assert retry(built) == [] and untouched(built) and len(built.asked) == 1


def test_a_retry_that_comes_with_the_take_back_does_not_run_it_first():
    """The adapters retry before they hand over a new message."""
    built, _ = saved_while_down(TOWEL)
    words = core.Event(2, 2, "hostel", "H1", "u1", "text", "mat karo", START + timedelta(minutes=1),
                       START + timedelta(minutes=1))  # fmt: skip
    assert list(built.agent.catch_up(words.received_at, words)) == [] and untouched(built)
    assert built.agent.handle(words).decision == "escalate" and retry(built) == []


def test_a_colleagues_dont_does_not_hold_back_my_message():
    built, _ = saved_while_down(TOWEL, CHATTER)
    send(built, "chai mat banana", "u4")
    retry(built)
    assert charges(built) == [300, 200]


def test_an_edit_replaces_the_saved_text():
    built, _ = saved_while_down(understood(charge(amount=250)))
    when = START + timedelta(minutes=1)
    edited = core.Event(2, 1, "hostel", "H1", "u1", "edit", "GS11500 pe 250 towel add karo", when, when)
    reply = built.agent.handle(edited)
    assert "saved your change" in reply.text and len(built.asked) == 1
    retry(built, 2)
    assert charges(built) == [300, 250] and "250" in built.asked[-1][1]["content"]


def test_after_thirty_minutes_a_person_has_it_and_it_never_runs():
    built, _ = saved_while_down(TOWEL, TOWEL)
    [(event, reply)] = retry(built, 31)
    assert (reply.decision, reply.priority, reply.claims_done) == ("escalate", "P2", False)
    assert "will not act on it" in reply.text and untouched(built) and len(built.asked) == 1
    assert "30 minutes" in buttons.card_text(built.conn, cards(built)[0]["id"])
    assert buttons.follow_up(built.conn, event).cards and retry(built) == [] and untouched(built)


def test_at_thirty_minutes_it_is_still_retried():
    built, _ = saved_while_down(TOWEL)
    assert retry(built, 30)[0][1].claims_done


def test_it_is_handed_over_even_while_the_model_stays_down():
    built, _ = saved_while_down()
    assert retry(built, 31)[0][1].decision == "escalate"


# --- a message that arrives late (M4) -----------------------------------------------------------------------


@pytest.mark.parametrize("delay, late", [(31, True), (29, False)])
def test_a_message_delivered_late_says_which_message_it_answers(delay, late):
    built = agent(TOWEL)
    sent = START - timedelta(minutes=delay)
    reply = built.agent.handle(core.Event(1, 1, "hostel", "H1", "u1", "text", "add 200 towel", sent, START))
    assert reply.claims_done and (ABOUT in reply.text) is late
    assert not late or f"{sent.astimezone(core.IST):%H:%M}" in reply.text.splitlines()[0]


def test_nothing_is_added_to_silence():
    built = agent(CHATTER)
    sent = START - timedelta(minutes=90)
    reply = built.agent.handle(core.Event(1, 1, "hostel", "H1", "u1", "text", "chai", sent, START))
    assert (reply.decision, reply.text) == ("ignore", "")


# --- the switch, and the adapters ---------------------------------------------------------------------------


def test_without_the_part_staff_are_asked_to_send_it_again():
    built, reply = saved_while_down(without=("queue",))
    assert "Please send it again" in reply.text and "saved" not in reply.text
    assert list(built.agent.catch_up(START)) == [] and built.rows()[0]["pending"] is None


def test_the_sentences_exist_in_all_three_languages():
    wanted = {"queued", "queued.edited", "queued.taken_back", "queued.gave_up", "late.about"}
    for language in replies.TEXT:
        assert wanted <= set(replies.TEXT[language])


def flaky(answers):
    conn, _, toolbox, asked = world(TOWEL)
    script = list(answers)

    def model(messages, **params):
        answer = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(answer, Exception):
            raise answer
        asked.append(messages)
        return {"content": json.dumps(answer), "prompt_tokens": 1, "completion_tokens": 1}

    return conn, core.Agent(conn, toolbox, model, "v2"), toolbox, asked


def test_the_bots_timer_sends_the_replayed_reply_to_the_thread():
    conn, brain, toolbox, _ = flaky([DOWN, TOWEL])
    telegram = Telegram()
    built = bot.Adapter(conn, brain, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=clock,
                        sleep=telegram.sleep)  # fmt: skip
    asyncio.run(built.on_message(update("add 200 towel")))
    asyncio.run(built.retry())
    first, second = telegram.sent
    assert "saved" in first.text and "Done" in second.text and second.reply_to == first.reply_to


def test_a_failure_in_the_timer_does_not_stop_the_next_one():
    conn, brain, toolbox, _ = flaky([DOWN, RuntimeError("boom"), TOWEL])
    telegram = Telegram()
    built = bot.Adapter(conn, brain, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=clock,
                        sleep=telegram.sleep)  # fmt: skip
    asyncio.run(built.on_message(update("add 200 towel")))
    asyncio.run(built.retry())
    asyncio.run(built.retry())
    assert "Done" in telegram.sent[-1].text


def test_in_telegram_a_new_message_waits_for_the_saved_one():
    conn, brain, toolbox, _ = flaky([DOWN, TOWEL])
    telegram = Telegram()
    built = bot.Adapter(conn, brain, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=clock,
                        sleep=telegram.sleep)  # fmt: skip
    asyncio.run(built.on_message(update("add 200 towel")))
    asyncio.run(built.on_message(update("add 200 towel", update_id=2, message_id=11)))
    assert "Done" in telegram.sent[1].text and telegram.sent[1].reply_to == telegram.sent[0].reply_to


def test_the_console_retries_before_the_next_message():
    conn, brain, toolbox, _ = flaky([DOWN, TOWEL])
    out = io.StringIO()
    cli.chat(iter(["add 200 towel", "add 200 towel"]), out, conn, brain, toolbox, hostel="H1", sender="u1",
             now=clock)  # fmt: skip
    printed = out.getvalue()
    assert printed.index("saved") < printed.index("Done: Rs 200")


def test_the_running_bot_starts_the_retry_timer_and_stops_it(monkeypatch, tmp_path):
    """`bot.main` up to the point where it would start listening. Nothing is sent anywhere."""
    monkeypatch.setattr(bot, "LIVE_DB", tmp_path / "live.db")
    monkeypatch.setattr(bot, "load_dotenv", lambda *a, **k: None)  # keeps real keys out of the test run
    monkeypatch.setattr(logs, "configure", lambda path: None)
    monkeypatch.setattr(lessons, "STORE", tmp_path / "lessons.db")
    monkeypatch.setattr(logs, "LOG_FILE", bot.ROOT / "logs" / "bot.log")
    pretend = {"TELEGRAM_BOT_TOKEN": "123456:test", "OPS_CHAT_ID": str(OPS_CHAT), "AGENT_VERSION": "v2",
               "GROQ_API_KEY": "test", "LLM_MODEL": "test"}  # fmt: skip
    for name, value in pretend.items():
        monkeypatch.setenv(name, value)
    started = []

    async def timer(self, seconds):
        started.append(seconds)
        await asyncio.sleep(3600)

    monkeypatch.setattr(bot.Adapter, "retry_every", timer)
    listening = []
    monkeypatch.setattr(bot.Application, "run_polling", lambda self, **settings: listening.append(self))
    bot.main()
    [application] = listening

    async def life():
        await application.post_init(application)
        await asyncio.sleep(0)
        task = application.bot_data["retrying"]
        await application.post_stop(application)
        await asyncio.sleep(0)
        return task

    assert asyncio.run(life()).cancelled() and started == [bot.RETRY_SECONDS] == [60]


# --- found re-checking v2: after a replay, follow-ups were lost ---------------------------------------------


def linked_ask(reply):
    return (reply.decision, reply.asked) == ("ask", "confirm_linked") and "GS11500" in reply.text


def follow_up():
    return understood(request("add_charge", "ask", asked="booking", amount=100, reason="damage"))


SOAP = understood(charge(amount=100, reason="soap"))


def test_a_follow_up_to_a_message_that_was_replayed_is_linked():
    """D-R30. The saved placeholder of the replayed message must not count as a second, unknown booking."""
    built, _ = saved_while_down(SOAP, follow_up(), text="GS11500 pe 100 ka soap charge add karo")
    retry(built)
    assert linked_ask(send(built, "usi booking pe 100 ka damage charge bhi"))
    assert send(built, "haan").claims_done and charges(built) == [300, 100, 100]


def test_of_two_saved_messages_the_follow_up_is_linked_to_the_one_before_it():
    """D-R31."""
    built, _ = saved_while_down(SOAP, follow_up(), text="GS11500 pe 100 ka soap charge add karo")
    send(built, "usi booking pe 100 ka damage charge bhi")  # saved behind the first, with no model call
    assert len(built.asked) == 1
    assert [linked_ask(reply) for _, reply in retry(built)] == [False, True]


def test_a_message_saved_later_does_not_get_between_a_follow_up_and_what_it_follows():
    built = agent(SOAP, DOWN, follow_up(), understood(is_request=False))
    send(built, "GS11500 pe 100 ka soap charge add karo")
    send(built, "usi booking pe 100 ka damage charge bhi")  # the model fails on this one: saved
    send(built, "chai ready hai")  # saved behind it
    done = retry(built)
    assert linked_ask(done[0][1]) and len(done) == 2


def test_a_message_a_person_has_still_blocks_the_link():
    """What it was about is not known, so code looks no further back."""
    built = agent(SOAP, DOWN, follow_up())
    send(built, "GS11500 pe 100 ka soap charge add karo")
    send(built, "room 204 pe kuch lagana hai")
    retry(built, 31)  # given up: a person has it
    reply = send(built, "usi booking pe 100 ka damage charge bhi")
    assert (reply.asked, charges(built)) == ("booking", [300, 100])
