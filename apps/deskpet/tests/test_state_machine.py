from __future__ import annotations

import random

from deskpet.ports import PresenceEvent
from deskpet.reactions import BubblePolicy, IdentityReaction, ReactionBook
from deskpet.state import StateConfig, StateMachine


def _machine(cooldown_ms: int = 0, max_per_hour: int = 100) -> StateMachine:
    book = ReactionBook(
        identities={
            "me": IdentityReaction(
                key="me",
                display_name="主人",
                greet_action="default",
                switch_action="angry",
                click_action="angry",
                greet_lines=("你回来了",),
                switch_lines=("又见面了",),
                click_lines=("别戳我",),
                music="D:/music/me.mp3",
            ),
            "guest": IdentityReaction(
                key="guest", display_name="客人", switch_action="default", music="D:/music/guest.mp3"
            ),
            "silent": IdentityReaction(key="silent", display_name="安静客人", switch_action="default"),
        },
        policy=BubblePolicy(cooldown_ms=cooldown_ms, max_per_hour=max_per_hour),
        rng=random.Random(0),
    )
    return StateMachine(book, StateConfig(absent_after_ms=60_000))


def _present(identity: str, ts: int = 0) -> PresenceEvent:
    return PresenceEvent(present=True, identity=identity, confidence=0.9, ts_ms=ts)


def test_absent_then_greeting():
    sm = _machine()
    assert sm.handle_presence(PresenceEvent(False, None, 0.0, 0), 0) is None
    decision = sm.handle_presence(PresenceEvent(False, None, 0.0, 60_000), 60_000)
    assert decision.state == "nobody"
    assert decision.action == "sleep"

    decision = sm.handle_presence(_present("me", 61_000), 61_000)
    assert decision.state == "greeting"
    assert decision.action == "default"
    assert decision.bubble == "你回来了"
    assert sm.state == "greeting"


def test_identity_switch_reacts_with_new_action():
    sm = _machine()
    sm.handle_presence(_present("me", 0), 0)
    decision = sm.handle_presence(_present("guest", 5_000), 5_000)
    assert decision.state == "reacting"
    assert decision.action == "default"
    assert sm.identity == "guest"


def test_click_reacts_but_not_while_dragging():
    sm = _machine()
    sm.handle_presence(_present("me", 0), 0)
    decision = sm.handle_click(1_000)
    assert decision.state == "reacting"
    assert decision.action == "angry"
    assert decision.bubble == "别戳我"

    sm.handle_drag_start()
    assert sm.handle_click(2_000) is None


def test_drag_and_fall():
    sm = _machine()
    assert sm.handle_drag_start().action == "drag"
    assert sm.handle_drag_end().action == "fall"
    assert sm.state == "fallen"


def test_action_finished_goes_to_talking_when_bubble_open():
    sm = _machine()
    sm.handle_presence(_present("me", 0), 0)
    sm.handle_presence(_present("me", 0), 0)
    sm.on_bubble_shown()
    decision = sm.handle_action_finished()
    assert decision.state == "talking"
    assert sm.on_bubble_closed().state == "idle"


def test_no_repeat_greeting_within_same_session():
    sm = _machine(cooldown_ms=0)
    sm.handle_presence(PresenceEvent(False, None, 0.0, 0), 0)
    sm.handle_presence(PresenceEvent(False, None, 0.0, 60_000), 60_000)
    sm.handle_presence(_present("me", 61_000), 61_000)
    assert sm.handle_presence(_present("me", 62_000), 62_000) is None


def test_music_follows_identity_on_greet_and_switch():
    sm = _machine()
    sm.handle_presence(PresenceEvent(False, None, 0.0, 0), 0)
    sleeping = sm.handle_presence(PresenceEvent(False, None, 0.0, 60_000), 60_000)
    assert sleeping.stop_music is True

    greeting = sm.handle_presence(_present("me", 61_000), 61_000)
    assert greeting.music == "D:/music/me.mp3"

    switched = sm.handle_presence(_present("guest", 62_000), 62_000)
    assert switched.music == "D:/music/guest.mp3"


def test_switching_to_identity_without_music_requests_stop():
    sm = _machine()
    greeting = sm.handle_presence(_present("me", 1_000), 1_000)
    assert greeting.music == "D:/music/me.mp3"

    switched = sm.handle_presence(_present("silent", 2_000), 2_000)
    assert switched.music == ""
    assert switched.stop_music is False


def test_waking_to_identity_without_music_requests_stop():
    sm = _machine()
    sm.handle_presence(PresenceEvent(False, None, 0.0, 0), 0)
    sm.handle_presence(PresenceEvent(False, None, 0.0, 60_000), 60_000)

    greeting = sm.handle_presence(_present("silent", 61_000), 61_000)
    assert greeting.music == ""
