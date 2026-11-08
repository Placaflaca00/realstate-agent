from app.channels.telegram import parse_update
from app.services.history import ConversationHistory
from app.workers.queue import ConversationQueue


async def test_burst_of_messages_is_released_once_after_debounce(redis):
    queue = ConversationQueue(redis, debounce_seconds=2)
    await queue.push("telegram", "42", {"text": "hola"}, now=100)
    await queue.push("telegram", "42", {"text": "busco casa en Luque"}, now=101)

    assert await queue.take_due(now=102.5) == []  # second message pushed the deadline to 103
    (batch,) = await queue.take_due(now=103)
    assert [m["text"] for m in batch.messages] == ["hola", "busco casa en Luque"]
    assert await queue.take_due(now=200) == []


async def test_conversations_are_independent(redis):
    queue = ConversationQueue(redis, debounce_seconds=1)
    await queue.push("telegram", "1", {"text": "a"}, now=0)
    await queue.push("telegram", "2", {"text": "b"}, now=0)
    batches = await queue.take_due(now=5)
    assert sorted(b.conversation for b in batches) == ["1", "2"]


async def test_history_keeps_only_the_latest_messages(redis):
    history = ConversationHistory(redis, max_messages=4, ttl_seconds=60)
    for n in range(3):
        await history.append("telegram", "7", {"role": "user", "content": f"u{n}"}, {"role": "assistant", "content": f"a{n}"})
    assert [m["content"] for m in await history.get("telegram", "7")] == ["u1", "a1", "u2", "a2"]
    await history.clear("telegram", "7")
    assert await history.get("telegram", "7") == []


def test_parse_private_text_message():
    update = {"update_id": 10, "message": {"message_id": 5, "chat": {"id": 99, "type": "private"},
                                           "from": {"id": 99, "first_name": "Ana", "last_name": "Pérez"}, "text": " hola "}}
    message = parse_update(update)
    assert (message.chat_id, message.user_id, message.name, message.text) == ("99", "99", "Ana Pérez", "hola")


def test_photo_without_caption_has_no_text_and_groups_are_ignored():
    photo = {"update_id": 11, "message": {"message_id": 6, "chat": {"id": 99, "type": "private"}, "from": {"id": 99},
                                          "photo": [{"file_id": "x"}]}}
    group = {"update_id": 12, "message": {"message_id": 7, "chat": {"id": -5, "type": "group"}, "from": {"id": 99}, "text": "hola"}}
    assert parse_update(photo).text is None
    assert parse_update(group) is None
    assert parse_update({"update_id": 13, "edited_message": {}}) is None
