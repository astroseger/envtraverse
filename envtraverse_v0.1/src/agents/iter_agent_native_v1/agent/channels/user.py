"""Deliver one multiline task and record messages sent to Iter's user channel."""

import json
from pathlib import Path


RUN = Path(__file__).resolve().parents[2]


def receive(experience):
    # Iter persists incoming messages before the first model request.
    if not experience:
        return (RUN / "initial_prompt.md").read_bytes().decode("utf-8")


def send(content):
    with (RUN / "messages.jsonl").open("a", encoding="utf-8") as log:
        print(json.dumps({"content": content}, ensure_ascii=False), file=log)
