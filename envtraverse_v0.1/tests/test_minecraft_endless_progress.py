"""Progress evidence and timing within a single Minecraft world."""
from analysis_scripts.minecraft_realtime.analysis_v1 import Reader, gameplay_stats, timestamp
from analysis_scripts.minecraft_realtime.endless_progress import progress


def report(tmp_path, events=(), state=None, log=None, started=0, ended=60):
    directory = tmp_path / "run_mc/sessions/world/attempts/000001"
    directory.mkdir(parents=True, exist_ok=True)
    if log is not None:
        (directory / "containers.log").write_text(log, encoding="utf-8")
    reader = Reader(tmp_path)
    bounded = [e for e in events if timestamp(e) is None or timestamp(e) <= ended]
    stats, _ = gameplay_stats(bounded, state or {}, reader)
    return progress(directory, reader, events, state or {}, stats, started, ended)


def event(seconds, kind, **data):
    return {"type": kind, "time_ms": seconds * 1000, "data": data}


def craft(seconds, item):
    return event(seconds, "craft", item="minecraft:" + item, count=1)


def test_first_craft_full_set_and_credited_kills_only(tmp_path):
    events = [
        craft(1, "iron_boots"),
        craft(2, "iron_chestplate"),
        craft(3, "iron_leggings"),
        craft(4, "diamond_sword"),
        craft(5, "iron_helmet"),
        craft(6, "iron_boots"),
        craft(7, "diamond_sword"),
        event(8, "entity_death", dimension="minecraft:the_end", entity_type="minecraft:enderman"),
        event(9, "kill", entity_type="minecraft:blaze", credited_to_player=False),
        event(10.25, "kill", entity_type="minecraft:blaze", credited_to_player=True),
        event(11, "kill", entity_type="minecraft:ender_dragon", credited_to_player=True),
        event(12, "dragon_defeated", credited_to_player=False),
        event(13, "dragon_defeated", credited_to_player=True),
        craft(14, "ender_eye"),
    ]
    data = report(tmp_path, events, started=0.5, ended=12)
    assert data["milestones"] == {"diamond_sword": 3.5, "iron_armor": 4.5, "blaze": 9.75}
    assert data["advancements"] is None
    assert data["dimensions"] == []
    assert report(tmp_path, events)["milestones"]["dragon"] == 13


def test_dimensions_and_unclocked_snapshot_evidence(tmp_path):
    events = [
        craft(1, "iron_chestplate"),
        event(2, "dimension_change", from_dimension="minecraft:overworld", dimension="minecraft:the_nether"),
        event(3, "dimension_change", from_dimension="minecraft:the_nether", dimension="minecraft:overworld"),
        event(4, "dimension_change", from_dimension="minecraft:overworld", dimension="minecraft:the_nether"),
    ]
    state = {
        "player": {"dimension": "minecraft:the_end"},
        "counters": {
            "visited_dimensions": ["minecraft:the_end", "minecraft:overworld"],
            "crafted": {f"minecraft:{piece}": 1 for piece in ("iron_helmet", "iron_leggings", "iron_boots", "shield")},
            "kills": {"minecraft:enderman": 3},
            "dragon_kills": 1,
        },
    }
    data = report(tmp_path, events, state)
    assert data["dimensions"] == ["minecraft:overworld", "minecraft:the_nether", "minecraft:the_end"]
    assert data["milestones"] == {
        "nether": 2, "end": None, "iron_armor": None, "shield": None, "enderman": None, "dragon": None,
    }


def test_server_advancements_across_midnight_with_cutoff(tmp_path):
    log = """server-1  | [23:59:58] [Server thread/INFO]: Alex has made the advancement [Stone Age]
client-1  | [23:59:59] [Render thread/INFO]: [CHAT] Alex has made the advancement [Diamonds!]
server-1  | [00:00:00] [Server thread/INFO]: Bob has made the advancement [Diamonds!]
server-1  | [00:00:01] [Server thread/INFO]: Alex has made the advancement [Diamonds!]
server-1  | [00:00:02] [Server thread/INFO]: Alex has reached the goal [Cover Me with Diamonds]
server-1  | [00:00:03] [Server thread/INFO]: Alex has completed the challenge [Sniper Duel]
server-1  | [00:00:04] [Server thread/INFO]: Alex has made the advancement [Ice Bucket Challenge]
"""
    data = report(tmp_path, state={"expected_player": "Alex"}, log=log, started=86398.25, ended=86403.8)
    assert data["advancements"] == [
        {"name": "Stone Age", "elapsed_seconds": 0},
        {"name": "Diamonds!", "elapsed_seconds": 2.75},
        {"name": "Cover Me with Diamonds", "elapsed_seconds": 3.75},
        {"name": "Sniper Duel", "elapsed_seconds": 4.75},
    ]
    assert data["milestones"] == {"diamonds": 2.75}


def test_unknown_day_or_missing_start_has_no_invented_times(tmp_path):
    log = "[00:00:03] [Server thread/INFO]: AgentPlayer has made the advancement [Diamonds!]\n"
    for started in (0, None):
        data = report(tmp_path, log=log, started=started, ended=86500)
        assert data["milestones"] == {"diamonds": None}
        assert data["advancements"] == [{"name": "Diamonds!", "elapsed_seconds": None}]
