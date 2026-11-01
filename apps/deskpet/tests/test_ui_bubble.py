from __future__ import annotations


def test_bubble_shows_text_and_emits_closed(qapp):
    from deskpet.ui.bubble import Bubble

    bubble = Bubble()
    closed: list[bool] = []
    bubble.closed.connect(lambda: closed.append(True))
    bubble.show_text("你回来了", anchor_x=200, anchor_y=300, duration_ms=50)
    assert bubble.isVisible()
    assert bubble.text() == "你回来了"
    bubble._timer.timeout.emit()
    assert closed == [True]
    assert not bubble.isVisible()
