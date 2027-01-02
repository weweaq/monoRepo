from gacore.frontends.qq import _full_group_at_message_payload


def test_full_group_message_mentions_bot_is_normalized():
    data = {
        "id": "m1",
        "content": "<@BOT_ID> 看看昨天的电费",
        "mentions": [
            {"id": "BOT_ID", "member_openid": "BOT_ID", "is_you": True, "username": "韩立"},
        ],
    }
    out = _full_group_at_message_payload(data)
    assert out is not None
    assert out["content"] == "看看昨天的电费"


def test_full_group_message_without_bot_mention_is_kept_for_family_gate():
    data = {
        "id": "m2",
        "content": "随便聊聊",
        "mentions": [{"id": "U1", "member_openid": "U1", "is_you": False, "username": "张三"}],
    }
    out = _full_group_at_message_payload(data)
    assert out is not None
    assert out["content"] == "随便聊聊"
    assert out["_bot_mentioned"] is False

    out2 = _full_group_at_message_payload({"id": "m3", "content": "无 mentions"})
    assert out2 is not None
    assert out2["_bot_mentioned"] is False
    assert _full_group_at_message_payload({"id": "m-empty", "content": "", "mentions": []}) is None


def test_full_group_message_keeps_other_mentions_as_nickname():
    data = {
        "id": "m4",
        "content": "<@BOT_ID> 问问 <@U1> 在吗",
        "mentions": [
            {"member_openid": "BOT_ID", "is_you": True},
            {"member_openid": "U1", "is_you": False, "member_nickname": "张三"},
        ],
    }
    out = _full_group_at_message_payload(data)
    assert out is not None
    assert out["content"] == "问问 @张三 在吗"


def test_full_group_message_only_bot_mention_has_no_text():
    data = {"id": "m5", "content": "<@BOT_ID>  ", "mentions": [{"member_openid": "BOT_ID", "is_you": True}]}
    assert _full_group_at_message_payload(data) is None
