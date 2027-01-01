# Running tests

Run these commands from the repository root on Linux with Python 3.11 or later:

```bash
python3 -m venv .venv-tests
.venv-tests/bin/python -m pip install -r tests/requirements.txt
.venv-tests/bin/python -m pytest -q
```

The test environment is separate from system Python and the experiment Docker
images. The requirements include Flask/Werkzeug for server and HTTP-client tests,
plus the ARC image dependencies, including OpenCV. Installing the test runner
alone is insufficient for these suites.

The default suite covers the controller, agents, account tools, analysis,
HTTP server/client, Minecraft unit tests, and ARC image transformations. Tests
use local fixtures and mocked model/game services; no ChatGPT login is needed.
Docker/model integration checks remain opt-in as documented in their test files.
Video tests require `ffmpeg` and `ffprobe` and skip when those programs are absent.

For the controller and agent tests alone:

```bash
.venv-tests/bin/python -m pytest -q tests
```

`pytest.ini` explicitly selects these suites and uses pytest's
[importlib mode](https://docs.pytest.org/en/stable/explanation/pythonpath.html#import-modes)
to keep similarly named test modules distinct. Image tests read the checked-in
configuration examples under `run_config_examples/`, not local run configs.

## Minecraft image retention

This optional Docker test builds small disposable images using isolated names.
It replaces the shared tags during a simulated run, recreates both containers
by their original image IDs, and checks that cleanup leaves the other run intact.
It requires no Minecraft assets or accounts.

```bash
RUN_MINECRAFT_IMAGE_TESTS=1 .venv-tests/bin/python -m pytest -q tests/test_minecraft_run_image_retention.py
```

## Minecraft keyboard rollover

The optional test uses Docker and a local JDK with `javac` 11 or later. Build
both default client images, then run the test from the repository root.

```bash
for env in minecraft_realtime minecraft_realtime_v2; do
  game="src/server/environments/$env/game"
  docker build -t "${env//_/-}-client" -f "$game/client/Dockerfile" "$game"
done
RUN_MINECRAFT_GLFW_TESTS=1 .venv-tests/bin/python -m pytest -q tests/test_minecraft_glfw.py
```

Each test runs in an isolated client container with a private Xvfb display.
It sends synthetic X11 timestamps across rollover and checks the Java key
callbacks for all 21 controls, including duplicate and stale events. It
leaves the host clock unchanged and requires no Minecraft login or game server.

## Independent projects

Terminal-Bench's host runtime and the vendored Labyrinth project have their own
test imports and entrypoints. Run them in separate processes; their tests are
retained, but are not collected by the default EnvTraverse command above.

The Terminal-Bench unit suite uses its existing test script. This override lets
it use the test environment without installing the live Harbor/Docker setup:

```bash
PYTHON="$PWD/.venv-tests/bin/python" \
  bash src/server/environments/terminal_bench/host_runtime/test.sh -q
```

Live Terminal-Bench and native Harbor checks keep their existing opt-in
requirements; see the [Terminal-Bench guide](../src/server/environments/terminal_bench/README.md).

Run Labyrinth's tests with its own pytest configuration and import mode:

```bash
.venv-tests/bin/python -m pytest -q --import-mode=prepend \
  -c src/server/environments/agimaze_single/labyrinth/pyproject.toml \
  src/server/environments/agimaze_single/labyrinth/tests
```
