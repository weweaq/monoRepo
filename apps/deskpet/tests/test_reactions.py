from __future__ import annotations

import json
import random
from pathlib import Path

from deskpet.reactions import BubblePolicy, IdentityReaction, ReactionBook, load_reactions


def _book(tmp_path: Path, *, cooldown_ms: int = 120_000, max_per_hour: int = 8) -> ReactionBook:
    path = tmp_path / "reactions.json"
    path.write_text(
        json.dumps(
            {
                "identities": {
                    "me": {
                        "display_name": "主人",
                        "greet_action": "default",
                        "switch_action": "angry",
                        "click_action": "angry",
                        "greet_lines": ["你回来了"],
                        "switch_lines": ["又见面了"],
                        "click_lines": ["别戳我"],
                    },
                    "unknown": {
                        "display_name": "客人",
                        "greet_lines": ["你好呀"],
                        "click_lines": [],
                    },
                },
                "fallback_identity": "unknown",
            }
        ),
        encoding="utf-8",
    )
    return load_reactions(
        path,
        policy=BubblePolicy(cooldown_ms=cooldown_ms, max_per_hour=max_per_hour),
        rng=random.Random(0),
    )


def test_resolve_known_and_unknown(tmp_path: Path):
    book = _book(tmp_path)
    assert book.resolve("me").display_name == "主人"
    assert book.resolve("stranger").display_name == "客人"
    assert book.resolve(None).display_name == "客人"


def test_unknown_key_without_fallback_entry_is_safe(tmp_path: Path):
    path = tmp_path / "reactions.json"
    path.write_text(json.dumps({"identities": {}}), encoding="utf-8")
    book = load_reactions(path, rng=random.Random(0))
    reaction = book.resolve("me")
    assert isinstance(reaction, IdentityReaction)
    assert reaction.greet_action == "default"


def test_cooldown_blocks_second_line(tmp_path: Path):
    book = _book(tmp_path, cooldown_ms=60_000)
    assert book.take_line("me", "greet", 0) == "你回来了"
    assert book.take_line("me", "greet", 30_000) is None
    assert book.take_line("me", "greet", 61_000) == "你回来了"


def test_hourly_cap(tmp_path: Path):
    book = _book(tmp_path, cooldown_ms=0, max_per_hour=2)
    assert book.take_line("me", "greet", 0) is not None
    assert book.take_line("me", "greet", 1) is not None
    assert book.take_line("me", "greet", 2) is None
    assert book.take_line("me", "greet", 3_600_001) is not None


def test_empty_pool_returns_none(tmp_path: Path):
    book = _book(tmp_path, cooldown_ms=0)
    assert book.take_line("unknown", "click", 0) is None


def test_shipped_example_gives_fallback_identity_a_click_reaction():
    example = Path(__file__).resolve().parents[1] / "config" / "reactions.example.json"
    book = load_reactions(example, policy=BubblePolicy(cooldown_ms=0), rng=random.Random(0))
    reaction = book.resolve(None)
    assert reaction.click_action != "default"
    assert reaction.click_lines


def test_music_path_resolves_relative_to_reactions_file(tmp_path: Path):
    path = tmp_path / "reactions.json"
    path.write_text(
        json.dumps(
            {
                "identities": {
                    "me": {"music": "bgm/me.mp3"},
                    "guest": {"music": "D:/music/guest.mp3"},
                    "nobody": {},
                }
            }
        ),
        encoding="utf-8",
    )
    book = load_reactions(path, rng=random.Random(0))
    assert book.resolve("me").music == str(tmp_path / "bgm" / "me.mp3")
    assert book.resolve("guest").music == str(Path("D:/music/guest.mp3"))
    assert book.resolve("nobody").music == ""
