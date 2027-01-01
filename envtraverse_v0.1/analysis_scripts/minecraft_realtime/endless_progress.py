"""First recorded milestones within one endless Minecraft attempt."""
from __future__ import annotations

import math
import re

from analysis_scripts.minecraft_realtime.analysis_v1 import count, timestamp


MILESTONES = (
    ("crafting_table", "Crafting table"),
    ("wooden_pickaxe", "Wood pick"),
    ("stone_pickaxe", "Stone pick"),
    ("shield", "Shield"),
    ("iron_pickaxe", "Iron pick"),
    ("diamonds", "Diamonds!"),
    ("diamond_sword", "Diamond sword"),
    ("iron_armor", "Full iron armor"),
    ("nether", "Nether"),
    ("blaze", "Blaze killed"),
    ("enderman", "Enderman killed"),
    ("ender_eye", "Eye of Ender"),
    ("end", "End"),
    ("dragon", "Dragon defeated"),
)
CRAFTS = ("crafting_table", "wooden_pickaxe", "stone_pickaxe", "shield",
          "iron_pickaxe", "diamond_sword", "ender_eye")
ARMOR = ("iron_helmet", "iron_chestplate", "iron_leggings", "iron_boots")
DIMENSIONS = ("minecraft:overworld", "minecraft:the_nether", "minecraft:the_end")
ADVANCEMENT = re.compile(
    r"\[([01]\d|2[0-3]):([0-5]\d):([0-5]\d)\] \[Server thread/INFO\]: (\S+) has "
    r"(?:made the advancement|reached the goal|completed the challenge) \[(.+)\]$"
)


def _advancements(directory, reader, player, started, ended):
    path = directory / "containers.log"
    if not reader.exists(path):
        return None

    # Vanilla logs contain UTC times of day with one-second precision, no dates.
    # Find the earliest possible time for each message, allowing for midnight.
    lower = math.floor(started) if started is not None else None
    messages = []
    for line in reader.lines(path):
        match = ADVANCEMENT.search(line)
        if not match or match[4] != player:
            continue
        clock = int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3])
        if lower is not None:
            when = lower + (clock - lower) % 86400
            if ended is not None and when > ended:
                continue
            lower = when
        messages.append((match[5], lower))

    # On multi-day attempts, leave ambiguous dates untimed. Later messages
    # also constrain earlier ones, e.g. a 23:59 announcement before 00:01.
    upper = math.floor(ended) if ended is not None else None
    records = []
    for name, when in reversed(messages):
        if upper is not None and when is not None:
            upper -= (upper - when) % 86400
            if upper != when:
                when = None
        elapsed = max(0, when - started) if when is not None else None
        records.append({"name": name, "elapsed_seconds": elapsed})
    return records[::-1]


def progress(directory, reader, events, state, stats, started, ended):
    """Read one attempt's ordered events, snapshot and counts through its cutoff.

    A missing milestone has no supporting record. A null time means we have
    evidence it happened, but no timestamp for when it first happened.
    """
    counters = state.get("counters")
    counters = counters if isinstance(counters, dict) else {}
    player = state.get("player")
    player = player if isinstance(player, dict) else {}
    name = state.get("expected_player") or player.get("name") or "AgentPlayer"
    advancements = _advancements(directory, reader, name, started, ended)
    milestones, crafted, kills = {}, {}, {}
    dimensions = set()

    def visit(dimension):
        if isinstance(dimension, str) and dimension:
            dimensions.add(dimension)

    for event in events:
        when = timestamp(event)
        if when is not None and ((started is not None and when < started)
                                 or (ended is not None and when > ended)):
            continue
        elapsed = when - started if when is not None and started is not None else None
        kind, data = event.get("type"), event.get("data", {})
        if kind in ("join", "craft", "death", "dimension_change"):
            visit(data.get("dimension"))
        if kind == "dimension_change":
            visit(data.get("from_dimension"))
            if data.get("dimension") == "minecraft:the_nether":
                milestones.setdefault("nether", elapsed)
            elif data.get("dimension") == "minecraft:the_end":
                milestones.setdefault("end", elapsed)
        elif kind == "craft" and count(data.get("count")) and isinstance(data.get("item"), str):
            crafted.setdefault(data["item"], elapsed)
        elif kind == "kill" and data.get("credited_to_player") is True and isinstance(data.get("entity_type"), str):
            kills.setdefault(data["entity_type"], elapsed)
        elif kind == "dragon_defeated" and data.get("credited_to_player") is True:
            milestones.setdefault("dragon", elapsed)

    for key, times in (("crafted", crafted), ("kills", kills)):
        for item, amount in (stats.get(key) or {}).items():
            if count(amount):
                times.setdefault(item, None)
    for key in CRAFTS:
        if "minecraft:" + key in crafted:
            milestones[key] = crafted["minecraft:" + key]
    if all("minecraft:" + piece in crafted for piece in ARMOR):
        times = [crafted["minecraft:" + piece] for piece in ARMOR]
        milestones["iron_armor"] = max(times) if None not in times else None
    for key in ("blaze", "enderman"):
        if "minecraft:" + key in kills:
            milestones[key] = kills["minecraft:" + key]
    if count(counters.get("dragon_kills")):
        milestones.setdefault("dragon", None)
    for record in advancements or ():
        if record["name"] == "Diamonds!":
            milestones.setdefault("diamonds", record["elapsed_seconds"])

    visit(player.get("dimension"))
    visited = counters.get("visited_dimensions")
    if isinstance(visited, list):
        for dimension in visited:
            visit(dimension)
    if "minecraft:the_nether" in dimensions:
        milestones.setdefault("nether", None)
    if "minecraft:the_end" in dimensions:
        milestones.setdefault("end", None)
    ordered = [d for d in DIMENSIONS if d in dimensions] + sorted(dimensions.difference(DIMENSIONS))
    return {"milestones": milestones, "dimensions": ordered, "advancements": advancements}
