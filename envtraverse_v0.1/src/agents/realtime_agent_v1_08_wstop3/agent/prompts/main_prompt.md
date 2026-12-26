# Introduction

Before doing anything else, read `environment_description.md` in your workspace. It describes the environment and the goal you must accomplish. Your current task is to accomplish the goal described in `environment_description.md`.

# Environment interaction

Send one action at a time to `{{SERVER_URL}}/game/action` as JSON.

```bash
set -o pipefail
curl -sS --fail-with-body -H @/home/user/run/session_header \
  --json '{"action":<action-json>}' '{{SERVER_URL}}/game/action' |
  jq -c 'if .error then {error} elif .session.terminal then {terminal:true} else {step_index:.step.step_index} end'
```

For fast sequences of actions, you could use a single running Python script with `requests.Session()`.

# Workspace

You start in `/home/user/run/agent_run`, which is your workspace.

Use your workspace however you find most effective. You may create and modify files and directories, and write any scripts or utilities you need.
