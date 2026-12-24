"""Loaded as sitecustomize inside the offline Iter test container only."""

import json
from pathlib import Path
import sys
import time


if Path(sys.argv[0]).name == "client.py":
    import requests

    def start(session, url, **kwargs):
        assert url == "http://offline/game/start" and kwargs["json"] == {"game_id": "alias"}
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({
            "environment_description": "Exercise the tools.",
            "session": {"token": "fixture", "terminal": False},
            "step": {"step_index": 0, "artifacts": []},
        }).encode()
        return response

    requests.Session.post = start

elif Path(sys.argv[0]).name == "iter.py" and len(sys.argv) == 1:
    import httpx

    account = Path("/tmp/synthetic-account")
    account.mkdir()
    (account / "default.json").write_text(json.dumps({
        "client_id": "fixture", "session": {
            "access_token": "test-only", "refresh_token": "test-only", "expires_at": time.time() + 3600,
            "scope": "chatgpt.tokens.use.direct",
        },
    }))

    code = ("import sys, openai, numpy, scipy, sklearn, cv2, z3; "
            "print(sys.executable, sys.prefix, numpy.__file__)")
    # Exercise both import precedence and local helper imports in fresh workers.
    turns = iter((
        {"shell": {"cmd": f'python -c "{code}" && python3 -c "{code}" && '
                          'echo "marker = 42" > task_helper.py && touch inspect.py numpy.py'}},
        {
            "python": {"code": code + '; import inspect, os, task_helper; inspect.signature(len); '
                               'print("workspace helper", task_helper.marker); '
                               'os.rename("inspect.py", "inspect_task.py")'},
            "send": {"channel": "user", "content": "finished"},
            "nop": {},
        },
    ))

    def respond(transport, request):
        with Path("requests.jsonl").open("a") as stream:
            print(json.dumps(json.loads(request.content)), file=stream)
        actions = next(turns, None)
        if actions is None:
            raise KeyboardInterrupt
        calls = [{"type": "function_call", "namespace": "iter", "name": name,
                  "arguments": json.dumps(args), "call_id": name} for name, args in actions.items()]
        event = {"type": "response.completed", "response": {
            "id": "fixture", "model": "demo", "status": "completed", "output": calls,
            "usage": {"input_tokens": 10, "output_tokens": 12},
        }}
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              content=f"data: {json.dumps(event)}\n\n")

    httpx.HTTPTransport.handle_request = respond
