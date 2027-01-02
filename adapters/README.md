# Optional adapters

Ready-made commands for the `config.toml` hooks of the loop. None is used by default and the engine does not import
them: copy one, or name it in your configuration. Each reads its settings from its arguments.

| File | Hook | What it needs |
|---|---|---|
| `opencode_reviewer.py PROVIDER/MODEL` | `[loop.review]` | [OpenCode](https://opencode.ai) |
| `claude_reviewer.py MODEL [EFFORT]` | `[loop.review]` | [Claude Code](https://claude.com/claude-code), logged in |
| `agy_agent.py review\|fix MODEL [EFFORT]` | `[loop.review]`, chains | Antigravity's `agy` command, logged in; no shell, files of the current folder only |
| `gpu_gate.py ready` and `gpu_gate.py watch` | `[loop.gate]` | [llama-swap](https://github.com/mostlygeek/llama-swap); optional `egpu` from [local-inference](https://github.com/mahdidaemon/local-inference) |
| `gpu_if_local.py WRAPPER ::: COMMAND` | your scheduler | runs the GPU wrapper only when the Triage chain starts on the local model |
| `routines_paused.py TASK` | `[loop] pause_command` | [routines](https://github.com/mahdidaemon/routines) |

```toml
[loop]
pause_command = ["~/src/agent-loop/adapters/routines_paused.py", "my-task"]
[loop.gate]
ready = ["~/src/agent-loop/adapters/gpu_gate.py", "ready"]
watch = ["~/src/agent-loop/adapters/gpu_gate.py", "watch"]
[loop.review]
sandbox = "none"      # these reviewers only get reading tools
first = { type = "command", command = ["~/src/agent-loop/adapters/opencode_reviewer.py", "provider/model"] }
```

A reviewer takes the prompt on stdin, prints the model's answer on stdout and exits non-zero without an answer.
Put `env NAME=value` in front of a command to set a variable for it.
