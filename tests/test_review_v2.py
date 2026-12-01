"""Faults found by the independent review of v2 on 1 Dec. Each failed before its fix."""

import asyncio
import io
import json
from datetime import timedelta

from agent import bot, cli, core
from tests.chat import HOSTEL_CHAT, OPS_CHAT, clock, world
from tests.test_bot import Telegram, update
from tests.test_followups import edit
from tests.test_memory import START, agent, charges, open_now, send
from tests.test_outage import DOWN, retry, saved_while_down
from tests.test_pipeline import charge, request, understood

SOAP = understood(charge(amount=100, reason="soap"))
CHATTER = understood(is_request=False)


def pointing(amount, reason="towel"):
    return understood(request("add_charge", "ask", asked="booking", amount=amount, reason=reason))


# --- an edit replaces what the message said, its open questions included (C1) ------------------------------


def test_editing_a_message_closes_the_question_it_had_asked():
    """D-R27."""
    built = agent(SOAP, pointing(100), pointing(200))
    send(built, "GS11500 pe 100 ka soap charge add karo")
    send(built, "aur 100 ka towel bhi lagao")
    edit(built, "aur 200 ka towel bhi lagao", message=2)
    assert [q.data["entities"]["amount"] for q in open_now(built)] == [200]
    send(built, "haan")
    assert charges(built) == [300, 100, 200]


def test_a_number_after_an_edit_answers_only_the_new_question():
    unpriced = [understood(request("add_charge", "ask", asked="amount", booking_id="GS11500", reason=reason))
                for reason in ("towel", "soap")]  # fmt: skip
    built = agent(*unpriced)
    send(built, "GS11500 pe towel ka charge lagao")
    edit(built, "GS11500 pe soap ka charge lagao")
    send(built, "200")
    assert charges(built) == [300, 200]
    assert built.conn.execute("SELECT reason FROM charges ORDER BY id DESC").fetchone()[0] == "soap"


def test_a_question_asked_after_an_answer_closes_too_when_the_first_message_is_edited():
    bare = understood(request("add_charge", "ask", asked="amount", booking_id="GS11500"))
    built = agent(bare, understood(charge(amount=300, reason="soap")), CHATTER)
    send(built, "GS11500 pe charge lagao")
    assert send(built, "200").asked == "reason"
    assert edit(built, "GS11500 pe 300 soap lagao").claims_done
    assert open_now(built) == []
    send(built, "towel")
    assert charges(built) == [300, 300]


def test_a_first_message_edited_into_nothing_leaves_none_of_its_questions_open():
    """Here no newer request replaces the question: only the edit itself can close it."""
    bare = understood(request("add_charge", "ask", asked="amount", booking_id="GS11500"))
    built = agent(bare, CHATTER, CHATTER)
    send(built, "GS11500 pe charge lagao")
    assert send(built, "200").asked == "reason" and len(open_now(built)) == 1
    edit(built, "sorry galti se bhej diya")
    assert open_now(built) == []
    send(built, "towel")
    assert charges(built) == [300]


def test_an_edit_closes_the_old_question_even_while_the_model_is_down():
    built = agent(SOAP, pointing(100), DOWN)
    send(built, "GS11500 pe 100 ka soap charge add karo")
    send(built, "aur 100 ka towel bhi lagao")
    edit(built, "aur 200 ka towel bhi lagao", message=2)
    send(built, "haan")
    assert charges(built) == [300, 100]


def test_an_edited_follow_up_never_takes_the_booking_from_its_own_earlier_version():
    unpriced = understood(request("add_charge", "ask", asked="amount", booking_id="GS11400", reason="towel"))
    built = agent(SOAP, unpriced, pointing(100))
    send(built, "GS11500 pe 100 ka soap charge add karo")
    send(built, "GS11400 pe towel charge")
    reply = edit(built, "usi booking pe 100 ka towel charge bhi", message=2)
    assert "GS11500" in reply.text and "GS11400" not in reply.text


# --- a Reply to something else answers no question (I4) -----------------------------------------------------


def repeat_asked(*then):
    built = agent(SOAP, SOAP, *then)
    send(built, "100 soap")
    assert send(built, "100 soap", minutes=15).asked == "confirm_repeat"
    return built


def test_a_yes_said_in_reply_to_another_message_is_not_an_answer():
    built = repeat_asked(CHATTER, CHATTER)
    send(built, "chai piyoge?", "u4")
    reply = send(built, "haan", reply_to=3)  # Reply on the chai message
    assert reply.decision == "ignore" and charges(built) == [300, 100] and len(open_now(built)) == 1


def test_a_yes_with_no_reply_at_all_still_answers():
    built = repeat_asked()
    assert send(built, "haan").claims_done and charges(built) == [300, 100, 100]


def test_in_a_topic_group_a_plain_message_is_not_taken_for_a_reply():
    """Telegram marks every message in a forum topic as a reply to the topic's first, service message."""
    conn, brain, toolbox, _ = world(SOAP)
    built = bot.Adapter(conn, brain, toolbox, ops_chat=OPS_CHAT, send=Telegram().send, now=clock)
    root = {"message_id": 5, "date": 1796100000, "chat": {"id": HOSTEL_CHAT, "type": "supergroup"},
            "forum_topic_created": {"name": "ops", "icon_color": 7322096}}  # fmt: skip
    assert built.event_from(update("haan", reply_to_message=root)).reply_to is None
    plain = {"message_id": 6, "date": 1796100000, "chat": {"id": HOSTEL_CHAT, "type": "supergroup"},
             "text": "how much?"}  # fmt: skip
    assert built.event_from(update("150", reply_to_message=plain)).reply_to == 6


# --- retrying saved messages (I1, I2, I3, and the timer) ---------------------------------------------------


def next_minute(built):
    built.minutes += 1
    return START + timedelta(minutes=built.minutes)


def two_saved(*after):
    built, _ = saved_while_down(*after, text="GS11500 pe 200 towel add karo")
    send(built, "GS11500 pe 50 water add karo")
    return built


def test_a_reply_already_made_is_delivered_even_if_a_later_saved_message_breaks():
    water = understood(charge(amount=50, reason="water"))
    built = two_saved(understood(charge()), RuntimeError("boom"), water)
    done = []
    try:
        for pair in built.agent.catch_up(next_minute(built)):
            done.append(pair)
    except RuntimeError:
        pass
    assert [event.message_id for event, _ in done] == [1] and done[0][1].claims_done
    assert [event.message_id for event, _ in retry(built)] == [2] and charges(built) == [300, 200, 50]


def scripted(*answers):
    """A v2 agent whose model answers in order, raising the exceptions among them."""
    conn, _, toolbox, _ = world(CHATTER)
    script, asked = list(answers), []

    def model(messages, **params):
        asked.append(messages[1]["content"])
        answer = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(answer, Exception):
            raise answer
        return {"content": json.dumps(answer), "prompt_tokens": 1, "completion_tokens": 1}

    return conn, core.Agent(conn, toolbox, model, "v2"), toolbox, asked


def telegram_bot(*answers, send_hook=None):
    conn, brain, toolbox, asked = scripted(*answers)
    telegram = Telegram()

    async def sending(*args, **kwargs):
        sent = await telegram.send(*args, **kwargs)
        if send_hook:
            await send_hook(built, telegram)
        return sent

    built = bot.Adapter(conn, brain, toolbox, ops_chat=OPS_CHAT, send=sending, now=clock,
                        sleep=telegram.sleep)  # fmt: skip
    return built, telegram, conn, asked


def says(telegram, text):
    return [m.text for m in telegram.sent if text in m.text]


def billed(conn):
    return [r[0] for r in conn.execute("SELECT amount FROM charges WHERE booking_id = 'GS11500' ORDER BY id")]


def test_the_bot_sends_what_was_done_even_when_the_next_saved_message_breaks():
    built, telegram, conn, _ = telegram_bot(DOWN, DOWN, understood(charge()), RuntimeError("revoked"))
    asyncio.run(built.on_message(update("add 200 towel")))
    asyncio.run(built.on_message(update("add 50 water", update_id=2, message_id=11)))  # still down: waits
    assert len(telegram.sent) == 2 and billed(conn) == [300]
    asyncio.run(built.retry())
    assert says(telegram, "Rs 200") and billed(conn) == [300, 200]


def test_the_console_still_handles_the_typed_line_when_a_retry_breaks():
    conn, brain, toolbox, _ = scripted(DOWN, RuntimeError("boom"), RuntimeError("boom"))
    out = io.StringIO()
    cli.chat(iter(["add 200 towel", "add 50 water"]), out, conn, brain, toolbox, hostel="H1", sender="u1",
             now=clock)  # fmt: skip
    assert out.getvalue().count("saved") >= 2 and "error: RuntimeError" in out.getvalue()


def test_an_edit_arriving_as_the_model_returns_runs_the_new_text_not_the_old():
    """D-R29."""
    built, telegram, conn, asked = telegram_bot(DOWN, understood(charge(amount=50)))
    asyncio.run(built.on_message(update("GS11500 pe 400 towel add karo")))
    asyncio.run(built.on_message(update("GS11500 pe 50 towel add karo", update_id=2, edited=True)))
    assert billed(conn) == [300] and says(telegram, "saved your change") and len(asked) == 1
    asyncio.run(built.retry())
    assert billed(conn) == [300, 50] and "50 towel" in asked[-1]


def test_a_danger_message_waits_for_no_model_call_while_others_are_saved():
    built, telegram, conn, asked = telegram_bot(DOWN)
    asyncio.run(built.on_message(update("add 200 towel")))
    asyncio.run(built.on_message(update("room 204 me guest ko chot lagi hai", update_id=2, message_id=11)))
    assert len(asked) == 1  # only the first message's own, failed, call
    assert says(telegram, "112") and [m for m in telegram.sent if m.chat == OPS_CHAT and "P0" in m.text]


def test_the_timer_cannot_run_a_message_while_it_is_being_taken_back():
    """The timer wakes while the bot is still sending an earlier replayed reply."""
    woken = []

    async def timer_wakes(built, telegram):
        if "Rs 50" in telegram.sent[-1].text and not woken:
            woken.append(asyncio.create_task(built.retry()))
            for _ in range(5):
                await asyncio.sleep(0)

    water = understood(charge(amount=50, reason="water"))
    built, telegram, conn, _ = telegram_bot(DOWN, DOWN, water, understood(charge()), send_hook=timer_wakes)

    async def story():
        await built.on_message(update("add 50 water", sender="u4"))
        await built.on_message(update("add 200 towel", update_id=2, message_id=11))  # still down: waits
        assert len(telegram.sent) == 2 and billed(conn) == [300]
        await built.on_message(update("wo charge mat lagana", update_id=3, message_id=12))
        await asyncio.gather(*woken)

    asyncio.run(story())
    assert woken and billed(conn) == [300, 50]
    assert says(telegram, "not run your waiting messages")
