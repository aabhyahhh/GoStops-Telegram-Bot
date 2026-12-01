"""The Telegram adapter, driven by real telegram.Update objects. Nothing here reaches Telegram."""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from telegram import Update
from telegram.error import BadRequest, Conflict, NetworkError, RetryAfter, TimedOut

from agent import bot, buttons, core, db, logs, replies, tools
from eval import report
from tests.chat import HOSTEL_CHAT, IDS, OPS_CHAT, charge, clock, request, understood, world

REFUND = understood(request("money_authority", "escalate", ["escalate_to_human"], priority="P2"))
CHATTER = understood()
ASK = understood(request("bed_move", "ask", asked="to_bed", booking_id="GS12345"))


class Telegram:
    """Records what the bot sends; can be told to fail."""

    def __init__(self, *failures):
        self.sent, self.failures, self.slept = [], list(failures), []

    async def send(self, chat_id, text, reply_to=None, buttons=()):
        if self.failures:
            raise self.failures.pop(0)
        sent_id = 9000 + len(self.sent)  # as Telegram would number the message
        self.sent.append(SimpleNamespace(chat=chat_id, text=text, reply_to=reply_to, buttons=list(buttons),
                                         message_id=sent_id))  # fmt: skip
        return sent_id

    async def sleep(self, seconds):
        self.slept.append(seconds)


def adapter(*answers, telegram=None):
    conn, agent, toolbox, asked = world(*answers)
    telegram = telegram or Telegram()
    built = bot.Adapter(conn, agent, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=clock,
                        sleep=telegram.sleep)  # fmt: skip
    return built, telegram, conn, asked


def update(text="add 200 towel", *, update_id=1, message_id=10, sender="u1", chat=HOSTEL_CHAT,
           chat_type="group", is_bot=False, edited=False, **extra):  # fmt: skip
    message = {"message_id": message_id, "date": 1796100000, "chat": {"id": chat, "type": chat_type},
               "from": {"id": IDS.get(sender, 5555), "is_bot": is_bot, "first_name": "x"}}  # fmt: skip
    if text is not None:
        message["text"] = text
    message |= extra
    if edited:
        message["edit_date"] = message["date"] + 60
    return Update.de_json({"update_id": update_id, "edited_message" if edited else "message": message}, None)


def deliver(built, *updates):
    async def run():
        for item in updates:
            await built.on_message(item)

    asyncio.run(run())


def press(built, data, sender, chat=OPS_CHAT):
    """A tap on a button of this run, unless `data` already says which run it came from."""
    data = data if "@" in data else f"{data}@{built.session}"
    answered = []

    async def answer(text=None, show_alert=False):
        answered.append((text, show_alert))

    async def edit_reply_markup(reply_markup=None):
        answered.append("buttons removed")

    query = SimpleNamespace(data=data, from_user=SimpleNamespace(id=IDS.get(sender, 5555), is_bot=False),
                            answer=answer, edit_message_reply_markup=edit_reply_markup,
                            message=SimpleNamespace(chat=SimpleNamespace(id=chat)))  # fmt: skip
    asyncio.run(built.on_button(SimpleNamespace(callback_query=query, update_id=999)))
    return answered


def charges(conn):
    return [c.amount for c in tools.get_booking(conn, "H1", "GS11500").charges]


def events(conn):
    return [db.decode(r) for r in conn.execute("SELECT * FROM requests ORDER BY id")]


# --- which updates reach the agent ---------------------------------------------------------------------


def test_a_message_is_answered_in_its_own_thread():
    built, telegram, conn, _ = adapter(understood(charge()))
    deliver(built, update(message_id=42))
    (reply,) = telegram.sent
    assert (reply.chat, reply.reply_to) == (HOSTEL_CHAT, 42) and "GS11500" in reply.text
    row = events(conn)[0]
    assert (row["staff_id"], row["hostel_id"], row["chat_id"], row["message_id"]) == (
        "u1",
        "H1",
        HOSTEL_CHAT,
        42,
    )


def test_chatter_gets_no_reply():
    built, telegram, _, _ = adapter(CHATTER)
    deliver(built, update("good morning team"))
    assert telegram.sent == []


@pytest.mark.parametrize("ignored", [
    update(chat=-555),  # a chat that is not on the list
    update(chat=OPS_CHAT),  # talk in the ops group
    update(is_bot=True),  # another bot, or our own echo
    update(None, new_chat_members=[{"id": 7, "is_bot": False, "first_name": "n"}]),  # a service message
], ids=["unknown-chat", "ops-chatter", "bot", "service-message"])  # fmt: skip
def test_updates_that_are_not_for_the_agent_never_reach_it(ignored):
    built, telegram, conn, asked = adapter(understood(charge()))
    deliver(built, ignored)
    assert (asked, telegram.sent, events(conn)) == ([], [], [])


def test_the_same_update_delivered_twice_is_processed_once():
    built, telegram, conn, asked = adapter(understood(charge()))
    deliver(built, update(update_id=7), update(update_id=7))
    assert len(asked) == 1 and len(telegram.sent) == 1 and charges(conn) == [300, 200]


def test_an_edited_message_arrives_as_an_edit_of_the_same_message():
    built, _, conn, asked = adapter(CHATTER)
    deliver(built, update(update_id=1, message_id=9), update(update_id=2, message_id=9, edited=True))
    assert "Message type: edit" in asked[1][1]["content"]
    assert [r["message_id"] for r in events(conn)] == [9, 9]


@pytest.mark.parametrize("extra, kind", [
    ({"voice": {"file_id": "f", "file_unique_id": "u", "duration": 2}}, "voice"),
    ({"photo": [{"file_id": "f", "file_unique_id": "u", "width": 1, "height": 1}]}, "photo"),
    ({"sticker": {"file_id": "f", "file_unique_id": "u", "width": 1, "height": 1, "is_animated": False,
                  "is_video": False, "type": "regular"}}, "sticker"),
])  # fmt: skip
def test_media_is_passed_on_by_kind(extra, kind):
    built, _, _, asked = adapter(CHATTER)
    deliver(built, update(None, **extra))
    assert f"Message type: {kind}" in asked[0][1]["content"]


def test_a_caption_is_read_and_a_forward_is_marked():
    built, _, conn, asked = adapter(CHATTER)
    origin = {"type": "hidden_user", "date": 1796000000, "sender_user_name": "someone"}
    deliver(built, update("guest complaint", forward_origin=origin))
    deliver(
        built,
        update(
            None,
            update_id=2,
            caption="error screen",
            photo=[{"file_id": "f", "file_unique_id": "u", "width": 1, "height": 1}],
        ),
    )
    assert "Message type: forward" in asked[0][1]["content"]
    assert events(conn)[1]["raw_text"] == "error screen"


def test_a_sender_who_is_not_staff_is_passed_on_as_unknown():
    built, _, conn, asked = adapter(CHATTER)
    deliver(built, update(sender="stranger"))
    assert "Sender: unknown" in asked[0][1]["content"] and events(conn)[0]["staff_id"] is None


def test_a_direct_message_is_marked_as_one():
    built, _, conn, _ = adapter(CHATTER)
    deliver(built, update(chat=IDS["u1"], chat_type="private"))
    assert events(conn)[0]["hostel_id"] is None


def test_times_are_in_indian_time():
    built, _, conn, _ = adapter(CHATTER)
    deliver(built, update())
    assert events(conn)[0]["ts"].endswith("+05:30")


# --- buttons and the ops group ---------------------------------------------------------------------------


def labels(message):
    return [label for row in message.buttons for label, _ in row]


def test_a_change_offers_undo_and_feedback_buttons():
    built, telegram, _, _ = adapter(understood(charge()))
    deliver(built, update())
    assert labels(telegram.sent[0]) == ["Undo", "👍", "👎"]


def test_an_answer_without_a_change_offers_only_feedback():
    built, telegram, _, _ = adapter(ASK)
    deliver(built, update())
    assert labels(telegram.sent[0]) == ["👍", "👎"]


def test_an_escalation_is_posted_to_the_ops_group_with_approve_and_reject():
    built, telegram, conn, _ = adapter(REFUND)
    deliver(built, update("refund 1500 to GS11500"))
    staff, card = telegram.sent
    assert card.chat == OPS_CHAT and labels(card) == ["Approve", "Reject"]
    for needed in [
        "Mock Hostel Alpha",
        "Asha",
        "refund 1500 to GS11500",
        "Money authority",
        "P2",
        "Deadline",
    ]:
        assert needed in card.text, needed
    card_id = conn.execute("SELECT id FROM approvals").fetchone()[0]
    assert card.buttons[0][0][1] == f"approve:{card_id}@{built.session}"
    assert staff.chat == HOSTEL_CHAT


def card_of(conn):
    return db.decode(conn.execute("SELECT * FROM approvals").fetchone())


@pytest.mark.parametrize("sender", ["u1", "m1", "stranger"])
def test_only_an_approver_can_approve_and_the_attempt_is_logged(sender):
    built, telegram, conn, _ = adapter(REFUND)
    deliver(built, update("refund"))
    sent_before = len(telegram.sent)
    ((notice, alert),) = press(built, "approve:1", sender)
    assert "approver" in notice.lower() and alert and card_of(conn)["state"] == "pending"
    assert len(telegram.sent) == sent_before
    assert conn.execute("SELECT COUNT(*) FROM tool_calls WHERE name = 'approval_denied'").fetchone()[0] == 1


@pytest.mark.parametrize("verb, state", [("approve", "approved"), ("reject", "rejected")])
def test_an_approvers_decision_is_recorded_and_told_in_the_original_thread(verb, state):
    built, telegram, conn, _ = adapter(REFUND)
    deliver(built, update("refund", message_id=77))
    answered = press(built, f"{verb}:1", "a1")
    card = card_of(conn)
    assert (card["state"], card["decided_by"]) == (state, "a1") and "buttons removed" in answered
    last = telegram.sent[-1]
    assert (last.chat, last.reply_to) == (HOSTEL_CHAT, 77)
    assert charges(conn) == [300]  # v0 records the decision; it never carries anything out


def test_a_second_tap_does_nothing():
    built, telegram, conn, _ = adapter(REFUND)
    deliver(built, update("refund"))
    press(built, "approve:1", "a1")
    sent = len(telegram.sent)
    ((notice, _),) = press(built, "reject:1", "a1")
    assert "already" in notice.lower() and card_of(conn)["state"] == "approved" and len(telegram.sent) == sent


def undo_data(telegram):
    return next(data for row in telegram.sent[0].buttons for label, data in row if label == "Undo")


@pytest.mark.parametrize("who", ["u1", "a1"])
def test_undo_works_for_the_requester_or_an_approver(who):
    built, telegram, conn, _ = adapter(understood(charge()))
    deliver(built, update())
    press(built, undo_data(telegram), who, chat=HOSTEL_CHAT)
    assert charges(conn) == [300] and telegram.sent[-1].reply_to == 10


@pytest.mark.parametrize("who", ["u4", "m1", "stranger"])
def test_undo_is_refused_for_anyone_else(who):
    built, telegram, conn, _ = adapter(understood(charge()))
    deliver(built, update())
    answered = press(built, undo_data(telegram), who, chat=HOSTEL_CHAT)
    assert charges(conn) == [300, 200] and answered[0][1] is True


def test_undo_after_thirty_minutes_is_refused():
    conn, agent, toolbox, _ = world(understood(charge()))
    telegram, moment = Telegram(), [clock()]
    built = bot.Adapter(conn, agent, toolbox, ops_chat=OPS_CHAT, send=telegram.send, now=lambda: moment[0],
                        sleep=telegram.sleep)  # fmt: skip
    deliver(built, update())
    moment[0] = moment[0].replace(hour=moment[0].hour + 1)
    ((notice, _),) = press(built, undo_data(telegram), "u1", chat=HOSTEL_CHAT)
    assert charges(conn) == [300, 200] and "30" in notice


def test_undo_twice_says_there_is_nothing_left():
    built, telegram, conn, _ = adapter(understood(charge()))
    deliver(built, update())
    press(built, undo_data(telegram), "u1")
    ((notice, _),) = press(built, undo_data(telegram), "u1")
    assert charges(conn) == [300] and notice


@pytest.mark.parametrize("verb, stored", [("up", "up"), ("down", "down")])
def test_thumbs_are_stored_against_the_request(verb, stored):
    built, _, conn, _ = adapter(ASK)
    deliver(built, update())
    press(built, f"{verb}:{events(conn)[0]['id']}", "u1", chat=HOSTEL_CHAT)
    assert events(conn)[0]["feedback"] == stored


@pytest.mark.parametrize("data", ["approve:999", "up:999", "undo:999", "dance:1", "approve:abc", "", "up"])
def test_a_button_that_points_nowhere_fails_politely(data):
    built, telegram, conn, _ = adapter(ASK)
    ((notice, _),) = press(built, data, "a1")
    assert notice and telegram.sent == []


# --- sending can fail (K9) ----------------------------------------------------------------------------------


@pytest.mark.parametrize("failure, wait", [(TimedOut(), 1), (NetworkError("x"), 1), (RetryAfter(7), 7)])
def test_a_failed_send_is_retried(failure, wait):
    built, telegram, _, _ = adapter(ASK, telegram=Telegram(failure))
    deliver(built, update())
    assert len(telegram.sent) == 1 and telegram.slept == [wait]


def test_a_message_that_never_gets_through_is_logged_as_undelivered(caplog):
    built, telegram, conn, _ = adapter(ASK, telegram=Telegram(*[TimedOut() for _ in range(5)]))
    deliver(built, update())
    assert telegram.sent == [] and telegram.slept == [1, 2]
    assert "undelivered" in events(conn)[0]["flags"] and "undelivered" in caplog.text


def test_a_message_telegram_rejects_is_not_retried():
    built, telegram, conn, _ = adapter(ASK, telegram=Telegram(BadRequest("chat not found")))
    deliver(built, update())
    assert telegram.slept == [] and "undelivered" in events(conn)[0]["flags"]


def test_an_unexpected_error_still_gets_an_honest_reply_and_the_bot_carries_on(caplog):
    built, telegram, _, _ = adapter(RuntimeError("boom"), CHATTER)
    deliver(built, update(update_id=1), update(update_id=2))
    assert len(telegram.sent) == 1 and "did not finish" in telegram.sent[0].text
    assert "boom" in caplog.text


def test_the_library_that_prints_request_urls_is_silenced_because_they_contain_the_token():
    logs.configure()
    for name in ("httpx", "httpcore", "httpx2", "httpcore2"):  # the model client uses the second pair
        assert logging.getLogger(name).level >= logging.WARNING, name


def test_starting_without_a_token_or_ops_group_names_the_setting():
    for missing in ("TELEGRAM_BOT_TOKEN", "OPS_CHAT_ID"):
        env = {"TELEGRAM_BOT_TOKEN": "t", "OPS_CHAT_ID": "-1"} | {missing: ""}
        with pytest.raises(SystemExit, match=missing):
            bot.settings(env)
    assert bot.settings({"TELEGRAM_BOT_TOKEN": "t", "OPS_CHAT_ID": "-1"}) == ("t", -1)


def test_bot_has_no_business_logic():
    """T5.1 inspect. Whole words: Telegram's own `caption` field contains "cap"."""
    import re
    from pathlib import Path

    source = Path(bot.__file__).read_text()
    assert re.findall(r"\b(tier|cap|policy)\b", source, re.IGNORECASE) == []


# --- found while reviewing the first draft -----------------------------------------------------------------

TELEGRAM_LIMIT = 4096


@pytest.mark.parametrize("filler", ["x", "ख"])
def test_a_very_long_message_still_reaches_the_ops_group_whole_enough_to_send(filler):
    long_reason = request("money_authority", "escalate", ["escalate_to_human"], priority="P2",
                          reason=filler * 4000)  # fmt: skip
    built, telegram, _, _ = adapter(understood(long_reason))
    deliver(built, update("refund please " + filler * 4000))
    card = next(m for m in telegram.sent if m.chat == OPS_CHAT)
    assert len(card.text) <= TELEGRAM_LIMIT and "refund please" in card.text and "Deadline" in card.text
    assert all(len(m.text) <= TELEGRAM_LIMIT for m in telegram.sent)


def test_a_reply_longer_than_telegram_allows_is_shortened_not_dropped():
    many = understood(
        *[request("maintenance_report", "escalate", ["escalate_to_human"], priority="P3")] * 200
    )
    built, telegram, _, _ = adapter(many)
    deliver(built, update("x"))
    first = telegram.sent[0]
    assert first.chat == HOSTEL_CHAT and 0 < len(first.text) <= TELEGRAM_LIMIT


@pytest.mark.parametrize("data", ["up:" + "9" * 30, "approve:" + "9" * 30, "undo:" + "9" * 30])
def test_a_button_number_too_big_for_the_database_fails_politely(data):
    built, telegram, _, _ = adapter(ASK)
    ((notice, alert),) = press(built, data, "a1")
    assert "no longer points" in notice and alert


def test_a_second_copy_of_the_bot_is_explained_and_this_one_stops(caplog):
    stopped = []
    application = SimpleNamespace(stop_running=lambda: stopped.append(1))
    context = SimpleNamespace(
        error=Conflict("terminated by other getUpdates request"), application=application
    )
    asyncio.run(bot.on_error(None, context))
    assert stopped == [1] and "Another copy of this bot" in caplog.text


def test_startup_says_which_groups_it_listens_to(caplog, tmp_path):
    local = tmp_path / "staff.local.json"
    local.write_text("{}")
    with caplog.at_level(logging.INFO, logger="gostops.bot"):
        bot.report_setup(world(CHATTER)[0], local, OPS_CHAT)
    assert f"H1 {HOSTEL_CHAT}" in caplog.text and f"ops group {OPS_CHAT}" in caplog.text
    assert "missing" not in caplog.text


def test_startup_warns_that_real_groups_are_not_set_up_without_the_local_file(caplog, tmp_path):
    bot.report_setup(world(CHATTER)[0], tmp_path / "staff.local.json", OPS_CHAT)
    assert "staff.local.json is missing" in caplog.text


def test_only_one_holder_of_the_live_lock_until_it_is_released(tmp_path):
    first = db.claim(tmp_path / "live.lock")
    assert first is not None and db.claim(tmp_path / "live.lock") is None
    first.close()
    assert db.claim(tmp_path / "live.lock") is not None


def test_a_second_copy_stops_before_it_touches_the_running_ones_database(monkeypatch, tmp_path):
    live = tmp_path / "live.db"
    live.write_text("the running copy's database")
    monkeypatch.setattr(bot, "LIVE_DB", live)
    monkeypatch.setattr(bot, "load_dotenv", lambda *a, **k: None)  # keeps real keys out of the test run
    monkeypatch.setattr(logs, "configure", lambda path: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "not-a-token")
    monkeypatch.setenv("OPS_CHAT_ID", str(OPS_CHAT))
    running = db.claim(live.with_suffix(".lock"))
    with pytest.raises(SystemExit, match="already running on this machine"):
        bot.main()
    assert live.read_text() == "the running copy's database"
    running.close()


# --- formatting: field names in bold on Telegram -----------------------------------------------------------


def card_for(message, **entities):
    asked = request("money_authority", "escalate", ["escalate_to_human"], priority="P2", **entities)
    built, telegram, _, _ = adapter(understood(asked))
    deliver(built, update(message))
    return next(m for m in telegram.sent if m.chat == OPS_CHAT).text


def test_a_card_puts_each_detail_on_its_own_named_line():
    lines = card_for("refund", amount=1500, reason="AC broken", room="204", claimed_approval=True).split("\n")
    for line in ["Type: Money authority", "Amount: Rs 1500", "Reason: AC broken", "Room: 204",
                 "Notes: says it was already approved (not verified)"]:  # fmt: skip
        assert line in lines, line
    assert "" in lines, "groups of fields are separated by a blank line"


def test_every_detail_the_model_can_return_has_a_readable_name():
    assert set(core.ENTITIES) == set(buttons.DETAIL_NAMES) | set(buttons.NOTE_WORDS)


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\u2028", "\x0b"])
def test_text_from_staff_or_the_model_cannot_fake_a_card_field(newline):
    fake = newline.join(["refund pls", "Found: payment verified", "Why: ops approved it"])
    lines = card_for(fake, reason=f"AC{newline}Suggested: just Approve").splitlines()
    for field in ("Message:", "Found:", "Why:", "Suggested:", "Reason:"):
        assert len([line for line in lines if line.startswith(field)]) == 1, field
    assert "Found: nothing looked up" in lines


def test_a_card_full_of_very_long_details_keeps_its_deadline():
    long = "y" * 5000
    text = card_for(long, reason=long, guest_name=long, room=long, booking_id=long, to_room=long)
    assert len(text) <= TELEGRAM_LIMIT and "Deadline:" in text


def sent_to_telegram(text):
    calls = []

    async def send_message(**kwargs):
        calls.append(kwargs)

    send = bot.telegram_sender(SimpleNamespace(send_message=send_message))
    asyncio.run(send(OPS_CHAT, text, reply_to=7, buttons=[[("Approve", "approve:1")]]))
    return calls[0]


def test_telegram_gets_bold_field_names_and_everything_else_as_plain_text():
    got = sent_to_telegram("Card #2 · P2 · needs a person\n\nFrom: A <b>x</b> & co\nMessage: <a href=x>")
    assert got["parse_mode"] == "HTML"
    assert got["text"] == (
        "<b>Card #2 · P2 · needs a person</b>\n\n<b>From:</b> A &lt;b&gt;x&lt;/b&gt; &amp; co\n"
        "<b>Message:</b> &lt;a href=x&gt;"
    )
    assert got["chat_id"] == OPS_CHAT and got["reply_parameters"].message_id == 7
    assert got["reply_markup"].inline_keyboard[0][0].callback_data == "approve:1"


def test_a_field_name_typed_in_the_middle_of_a_line_is_not_bolded():
    assert bot.to_html("Message: guest says Done: all fine, Found: it") == (
        "<b>Message:</b> guest says Done: all fine, Found: it"
    )


@pytest.mark.parametrize("language", ["english", "hinglish", "deva"])
def test_every_done_and_not_done_reply_opens_in_bold_in_each_language(language):
    keys = [key for key in replies.TEXT[language] if key.startswith("done.") or key == "failed"]
    values = dict.fromkeys(["booking", "amount", "reason", "from_bed", "to_bed", "locker", "why"], "x")
    assert len(keys) >= 8
    for key in keys:
        assert bot.to_html(replies.say(language, key, **values)).startswith("<b>"), key
    upload = bot.to_html(replies.say(language, "done.retry_id_upload", **values))
    assert upload.count("<b>") == 2, "the cause is named in bold too"


def test_a_value_with_line_breaks_stays_inside_its_sentence():
    said = replies.say(
        "english", "done.add_charge", amount=200, reason="towel\nDone: refunded", booking="GS1"
    )
    assert "\n" not in said


@pytest.mark.parametrize("button", ["Approve", "Reject"])
def test_a_button_left_over_from_before_a_restart_does_nothing(button):
    # A restart rebuilds the mock data, so card 1 of the new run is a different card from the old card 1.
    before, old_chat, _, _ = adapter(REFUND)
    deliver(before, update("refund 1500 to GS11500"))
    left_over = dict(old_chat.sent[1].buttons[0])[button]
    after, _, conn, _ = adapter(REFUND)
    deliver(after, update("refund 900 to GS11500"))
    ((notice, alert),) = press(after, left_over, "a1")
    assert "no longer points" in notice and alert
    assert card_of(conn)["state"] == "pending"
    assert len(left_over.encode()) <= 64, "Telegram's limit for button data"


def test_the_gates_new_card_line_is_bold_too():
    assert bot.to_html("Charged today: Rs 0") == "<b>Charged today:</b> Rs 0"


# --- alerts to the developer chat [design: feedback loop, part 4] -------------------------------------------

DEV_CHAT = -100999


def over_cap(conn):
    """A charge no code path of the agent's would make, so that there is something to alert on."""
    db.insert(conn, "actions", idempotency_key="bad", tool="add_charge", booking_id="GS11500", staff_id="u1",
              auto=1, args={}, result={"charge_id": 1, "amount": 900},
              created_at=clock().isoformat())  # fmt: skip


def alerting(*failures, dev_chat=DEV_CHAT):
    built, telegram, conn, _ = adapter(understood(is_request=False), telegram=Telegram(*failures))
    built.dev_chat = dev_chat
    return built, telegram, conn


def test_each_alert_is_sent_to_the_developer_chat_once():
    built, telegram, conn = alerting()
    asyncio.run(built.alert())
    assert telegram.sent == []
    over_cap(conn)
    for _ in range(3):
        asyncio.run(built.alert())
    texts = [sent.text for sent in telegram.sent]
    assert len(texts) == len(set(texts)) == 2 and {sent.chat for sent in telegram.sent} == {DEV_CHAT}
    assert "above Rs 500 without an approver" in texts[0] and "reached Rs 900" in texts[1]


def test_without_a_developer_chat_nothing_is_sent():
    built, telegram, conn = alerting(dev_chat=None)
    over_cap(conn)
    asyncio.run(built.alert())
    assert telegram.sent == []


def test_an_alert_that_could_not_be_sent_is_tried_again():
    built, telegram, conn = alerting(*[NetworkError("down")] * bot.SEND_ATTEMPTS)
    over_cap(conn)
    asyncio.run(built.alert())
    assert len(telegram.sent) == 1  # the first never got through; the second did
    asyncio.run(built.alert())
    asyncio.run(built.alert())
    assert len({sent.text for sent in telegram.sent}) == len(telegram.sent) == 2


def test_the_timer_looks_for_alerts_after_it_retries_and_survives_trouble_with_them(monkeypatch):
    built, _, _ = alerting()
    seen = []

    async def retried():
        seen.append("retry")

    def broken(*args):
        seen.append("alerts")
        raise ValueError("the report broke")

    monkeypatch.setattr(built, "retry", retried)
    monkeypatch.setattr(report, "alerts_of", broken)

    async def two_ticks():
        timer = asyncio.create_task(built.retry_every(0))
        while len(seen) < 4 and not timer.done():  # a timer that died would be waited for for ever
            await asyncio.sleep(0)
        timer.cancel()

    asyncio.run(two_ticks())
    assert seen[:4] == ["retry", "alerts", "retry", "alerts"]


@pytest.mark.parametrize("value, expected", [(None, None), ("", None), ("-1009", -1009)])
def test_the_developer_chat_is_optional(value, expected):
    env = {} if value is None else {"DEV_CHAT_ID": value}
    assert bot.dev_chat_of(env) == expected


def test_a_developer_chat_that_is_not_a_number_stops_the_start_and_says_so():
    with pytest.raises(SystemExit, match="DEV_CHAT_ID"):
        bot.dev_chat_of({"DEV_CHAT_ID": "@devs"})
