# Harness control plane

> فارسی: [راهنمای فارسی](راهنمای-فارسی.md)
>
> Panel: [task panel](WEB-PANEL.md)

`harness2-harness` manages the agent frameworks installed on this machine as
**independent peers** and points them all at one model gateway. They are never
nested: each keeps its own config file, its own CLI, its own skills, and its own
model group. The only thing they share is where their traffic meets.

```bash
harness2-harness list                # every registered harness
harness2-harness show pi             # one harness's config and model group
harness2-harness models pi           # the gateway models it may see
harness2-harness apply pi            # write its model group into its config
harness2-harness run pi "task"       # one headless run through the gateway
harness2-harness trace pi            # where that harness's own log lives
harness2-harness keys                # the gateway's access keys
harness2-harness sync-keys           # ensure one key per installed harness
```

## How a harness is described

One TOML manifest per harness in `harness2/harnesses/manifests/` is the *only*
place a harness is described, so adding a sixth means adding a file, not editing
Python:

```toml
id = "pi"
label = "pi (Earendil Works)"
config_path = "~/.pi/agent/models.json"
config_format = "pi-provider"
adapter = "pi"
key_name = "pi_harness"

binary = "pi"
headless = ["--print", "{prompt}"]
model_flag = "--model"
continue_flag = "--continue"
trace_glob = "~/.pi/agent/sessions/**/*.jsonl"

# A model group. Globs match gateway ids; an empty list means unrestricted.
allowed_models = ["All", "Safe", "Coding", "General", "Fast", "FreeFallback", "Reasoning", "Vision", "Audio", "local"]
```

`continue_flag` is how that harness resumes its previous conversation in the same
working directory (`claude -p --continue`). A harness with no such flag leaves it
empty, and asking it to continue is then refused rather than silently starting a
fresh session. The task panel uses this to offer **Continue this task** — claude,
pi and opencode declare one.

dsh resumes too, but not this way, so it declares no `continue_flag`: its headless
profile takes `--session-id <id>`, which ADOPTS an existing session and errors on
an id it does not know (`does not exist; omit --session-id to start a new
Session`). There is no way to pick the id up front, so continuing means capturing
the id it prints in its `session` event on the first turn and passing it back on
the next. Nothing does that yet, so dsh is start-only in the panel.

`allowed_models` globs are matched against the gateway's own ids, which are
namespaced (`bai/glm-5.3`, `Yeta/deepseek-v4.1-flash`), so a family pattern must
be `*glm*`, not `glm*` — the anchored form matches nothing and leaves the harness
with an empty group, which reads as a provider failure rather than a glob one.

A manifest whose `allowed_models` starts with a glob must also name a concrete
`default_model`: with no default, a run sends `allowed_models[0]` as a model id,
and `gemini*` is a 404, not a model. `claude-desktop` hit exactly that — its
group leads with `gemini*` — and now names `claude-sonnet-4-6`.

A group must also name every model that harness should be able to run, because
`apply` REWRITES the harness's own model list from it verbatim: a model missing
from the group is removed by the next `apply`, even when it works. dsh shows both
halves of this. Its intended lane (qwen/glm/deepseek) is unfunded on a 9router
gateway, so the group also carries `claude-sonnet-4-6` and `ag/*`, which do
answer, and `default_model` names the fast one. The adapter writes that
`default_model` into dsh's `agent-default-model` plugin; it used to write
`models[0]`, silently ignoring the manifest and picking whichever id sorted first.

An **adapter** (`harness2/harnesses/adapters.py`) knows that harness's config
shape and nothing else. Writes are always merge-with-backup: a harness config is
the user's own file, often carrying settings this package knows nothing about.

## Registered harnesses

| id | config | headless | model group |
|---|---|---|---|
| `pi` | `~/.pi/agent/models.json` | `pi --print` | routing combos (incl. `FreeFallback`, `Audio`) |
| `opencode` | `~/.config/opencode/opencode.json` | `opencode run … --format json` | Claude |
| `freehand` | `~/.freehand/config.json` | `freehand -p … --json` | routing combos (incl. `FreeFallback`, `Audio`) |
| `deepseek` (dsh) | `~/.dsh/profiles/headless/cordis.patch.yml` | `dsh --profile headless` | `claude-sonnet-4-6`, `ag/*`, `*qwen*`/`*glm*`/`*deepseek*` |
| `claude-code` | `~/.claude/settings.json` | `claude -p … --permission-mode bypassPermissions --output-format stream-json --verbose` | local first, Claude on `--model` |
| `claude-desktop` | `~/.config/Claude/claude_desktop_config.json` | *(none)* | Gemini |
| `kiro-cli` | `~/.kiro/settings/cli.json` | `kiro-cli chat … --output-format stream-json` | Kiro's own entitlement |
| `ori` | `~/.ori` | `ori code prompt …` | OpenRouter's catalog (Ori's own account) |
| `perch` | `~/.perch` | `perch run "<task>" --json` | Perch account's models (Roost tiers) |
| `free-pi` | `~/.free-pi` | *(none)* | Freepi's account catalog (free DeepSeek V4.1 Flash + daily allowance) |
| `codebuddy` | `~/.codebuddy` | `codebuddy -p … --output-format stream-json --dangerously-skip-permissions` | CodeBuddy/WorkBuddy account's models (incl. `deepseek-v4.1-flash`) |
| `t3code` | `/media/kourosh/DEVNVME/tools/t3code-001/data` | `claude-sonnet-4-6` (pinned) | *(chosen in T3 Code)* |

`claude-desktop` is inventory-only: the Electron app has no flag that takes a
prompt and prints an answer. Its Code sessions run through the `claude` CLI, so
they are the `claude-code` harness.

`t3code` is [T3 Code](https://github.com/pingdotgg/t3code), and it is the odd one
out in three ways, all verified by running it:

- **It is a control surface, not an agent** — the same category as this package.
  It wraps agents it finds on PATH and adds web/mobile/desktop frontends. It is
  registered here as a peer because it has a headless mode (`t3 thread start …`)
  and a dotenv its server inherits, which is how its own docs point its claude
  provider at a gateway.
- **`apply` writes no model group.** Every other peer names its models in a
  config file, so `apply` rewrites the group into it. t3 keeps providers and
  models in a SQLite database, so there is nowhere to put one. What it writes
  instead is `service.env` — the one file t3 reads — carrying
  `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN`/`ANTHROPIC_API_KEY` (the last
  explicitly empty) so its claude provider spends the gateway. `show` reports
  `configured (none)` for the same reason.
- **It is containerized.** t3 runs from its own container at
  `/media/kourosh/DEVNVME/tools/t3code-001/`, image
  `192.168.1.13:7001/t3code:0.1.7`. `docker exec` is the only way in: the CLI
  finds its server through `<home>/userdata/server-runtime.json` and has no
  `--url`, so a host `t3` cannot reach a containerized server over the network.
  `~/.local/bin/t3` is that wrapper, and it passes `-w "$PWD"` because a relative
  project argument (`t3 thread start .`) resolves against the container's cwd.
  The harness2 tree is bind-mounted at its own absolute path so a workspace
  resolves to the same project on both sides.

**What runs in it.** t3 only *drives* agents — it never ships one — so
`claude@2.1.318` is baked into the image and is the one provider t3
acknowledges. It reaches 9router through the `ANTHROPIC_BASE_URL`/
`ANTHROPIC_AUTH_TOKEN` this adapter puts in `service.env`; t3 reports it as
`auth: customEndpoint`. Two things had to be true for a run to complete, and both
were found by running it:

- **Not root.** t3 starts claude with `--dangerously-skip-permissions`, which
  claude refuses as root ("exited before it started"). `compose.yml` sets
  `user: "1000:1000"`, which is also this host's uid and the image's `node`
  user — so `data/` and every run workspace stay owned by the same account on
  both sides of the bind mount.
- **A model the gateway answers.** t3's argv pins `--provider claudeAgent
  --model claude-sonnet-4-6` as literal arguments, not through `model_flag`: a
  manifest holds one flag, and t3 refuses `--model` without `--provider`.
  `claude-sonnet-4-6` is the id 9router serves BARE. t3's own default
  (`claude-opus-5-5`) is not served that way, so a bare `thread start` fails with
  "It may not exist or you may not have access to it".

A thread needs its working directory inside a project registered with
`t3 project add`; this repo's root is registered, so `harness2-harness run
t3code` works from the repo root. t3 reports no token usage, so `turn_count` and
the token counts in `metrics.json` are null rather than zero.

The deepseek adapter needs `pyyaml` (`uv pip install -e '.[harnesses]'`).

Note the two dsh facts the manifest encodes, both verified by running it:

- **Each profile has its own config file** under `~/.dsh/profiles/<name>/`. The
  one that runs headlessly is `headless`; `web` belongs to the browser UI. A
  model group written to the wrong profile has no effect on a `--profile
  headless` run.
- **`dsh --profile headless` takes no `--model` flag.** The model comes from the
  profile's `agent-default-model` plugin, so `model_flag` is empty and `apply`
  writes that entry — a provider block alone would leave the run with no model.

Three more facts the opencode manifest encodes, each one a way a run failed
before it was written down:

- **The model id carries the provider prefix.** `opencode run --model` wants
  OpenCode's `provider/model` form, so `default_model` is
  `9router/claude-sonnet-4-6`. A bare id resolves to `Model not found:
  claude-sonnet-4-6/.` — and the reverse holds for `claude-code`, which takes
  the bare id, which is why `_resolve_model` does not qualify the id for every
  harness and each manifest states its own.
- **`--format json` is required, not decorative.** In its default text mode
  opencode prints the closing message as bare prose. Both readers here
  (`_final_text`, `render_events`) parse the event stream instead, so a task
  that answered correctly was recorded as `answer: null` and shown as having
  produced nothing. The JobBench runner passes the same flag.
- **The session needs `OPENCODE_PERMISSION`.** Without it opencode auto-rejects
  reads of its own working tree, so the agent stops after its first tool call
  and the run looks like a completed task that did nothing. The fence allows the
  run's workspace and denies the rest; `OpencodeAdapter.run_env_set` supplies it
  from the workspace `exec_env` is told about.

`freehand` (Microsoft, added 2026-12-09) is the one peer that keeps no model
*group*: `~/.freehand/config.json` is a connection (provider, api_base,
api_key_env, one `model`). So `apply` writes the connection — pointing the CLI
at 9router — rather than a model list, and records the manifest's default model
as the connection's `model`; the model for a run still comes from `--model` per
call. Its `--json` stream closes with a `result` event whose `summary` is the
final reply, which `_final_text` reads (it also emits `model_call` per
assistant round, counted as a turn).

`perch` (Perch AI, added 2026-12-16) is the fourth account-based peer after kiro-cli, ori and codebuddy. It signs in to Perch's own service (`perch login`, Google/GitHub), and Perch has no public API, so nothing here can point it at 9router: `apply` writes nothing, `allowed_models` is empty and `model_flag` is deliberately empty because `--model` takes a Perch Roost tier, never a gateway id. `perch run "<task>" --json` prints one pretty-printed JSON object (not JSONL), so `_final_text` reads `assistantText` from the whole document; without that branch a successful run records `answer: null`. Bring-your-own-key custom endpoints require a public https URL (localhost is rejected), though `perch byolm` can attach a local OpenAI-compatible endpoint at the cost of Perch's own allowance. Not signed in yet (2026-12-16), so no successful run is recorded.

`free-pi` (Freepi CLI, added 2026-12-18) is the fifth account-based peer. It signs in to Freepi's own service (GitHub device flow or a guest trial — `free-pi-cli`, node >=22.19), so nothing here points it at 9router: `apply` writes nothing and `allowed_models` is empty, like perch/ori. It is inventory-only in the same sense as claude-desktop: the CLI is a terminal TUI with no flag that takes a prompt and prints an answer — its own CLI-args test matrix locks `-p`/`--print` and a positional prompt as unknown args that exit non-zero — so `can_run = false` and `run` refuses with "has no non-interactive mode". Registered because it is a real free agent (the mirror at `/media/kourosh/DEVNVME/tools/free_pi_harness`, wrapper `~/.local/bin/free-pi`) and belongs in the harness inventory; interactive use is `free-pi` in a terminal. Not signed in yet (2026-12-18), so no successful run is recorded.

`kiro-cli` is the exception to the gateway story. Kiro authenticates to its own
service (`kiro-cli login`, Google/IdC) and its model list is the account's
entitlement, so no part of the binary takes a base URL and nothing points it at
9router. `apply` therefore writes only `chat.defaultModel` into
`~/.kiro/settings/cli.json` — the manifest's `default_model`, never the caller's
gateway `allow` list, because a 9router combo id names a model Kiro does not
serve. It is registered because it is a real agent here that the panel and `do`
can route to, and because its flat dotted-key settings file is the one surface
harness2 should read and write. Its headless stream is ACP
(`--output-format stream-json`), not the codex or claude shape, so both readers
carry a kiro branch: `_final_text` concatenates `agent_message_chunk` prose, and
`_render_acp_events` maps `tool_call`/`tool_call_update`/`agent_message_chunk`
onto the shared `[ACTION]`/`[OBSERVATION]` grammar.

`ori` (OpenRouter, added 2026-12-09) is the second exception to the gateway
story. Ori signs in to OpenRouter's own account (`ori login`, OAuth, or
`OPENROUTER_API_KEY`) and launches agents against **OpenRouter's catalog**, so
nothing in it points at 9router: `apply` writes nothing (a gateway model list
would name ids OpenRouter does not serve, and a credential is the one thing an
adapter must never touch), `--model` is left empty so a 9router combo is never
sent upstream, and `allowed_models` is empty. Its own agent is Ori Code (`ori
code prompt …` runs one prompt headlessly); `ori` can also launch the other
peers' CLIs through OpenRouter, but those are registered directly. Not signed
in yet (2026-12-09), so no successful run is recorded — `ori login` is the sole
remaining step.

## Getting the binaries on PATH

`harness2-harness run` and `bench` exec the harness's `binary` by name, so it
must be resolvable on `PATH`. `harness2-harness list` does not check this: its
`runs` column reflects the manifest's `can_run` (whether the harness has a
non-interactive mode at all), so a missing binary still shows `runs: yes` and the
failure only appears when a run execs it.

`claude` does not necessarily install itself somewhere every shell can see: the
npm install on this machine puts it under nvm
(`~/.nvm/versions/node/<ver>/bin/claude`), which only reaches `PATH` from a login
shell that has run `nvm use`. The other three do not install onto `PATH` either,
and each needs a different treatment. Putting all four in `~/.local/bin` is what
makes them resolvable by name:

```bash
# claude: a symlink to the nvm install is enough.
ln -sf ~/.nvm/versions/node/<ver>/bin/claude ~/.local/bin/claude

# pi and dsh ship an executable file with a `#!/usr/bin/env node` shebang,
# so a symlink is enough.
ln -sf ~/tools/pi_harness/packages/coding-agent/dist/bundle/cli.js ~/.local/bin/pi
ln -sf ~/tools/deepseek_harness/apps/cli/lib/bin.js           ~/.local/bin/dsh

# opencode needs a wrapper, not a symlink: the pinned checkout has no built
# dist, and its `bin/opencode` is CommonJS inside an ESM package, which fails
# with "ReferenceError: require is not defined". Harness2 runs it from source
# through bun, so the wrapper mirrors that.
```

```bash
cat > ~/.local/bin/opencode <<'EOF'
#!/bin/bash
exec /media/kourosh/DEVNVME/tools/harness2/dependencies/tools/node_modules/.bin/bun \
  run --cwd /media/kourosh/DEVNVME/tools/opencode/packages/opencode \
  --conditions=browser src/index.ts "$@"
EOF
chmod +x ~/.local/bin/opencode
```

Verify with `claude --version`, `pi --version`, `dsh --version`,
`opencode --version`.

`~/.local/bin` is on `PATH` for a login shell (via `~/.bashrc` / `~/.profile`)
but **not** for a systemd unit, which sources neither — so a harness that works
from your terminal can still die at `exec` with exit 127 when the
[panel runs as a service](WEB-PANEL.md#the-unit-needs-localbin-on-path). Give the
unit an explicit `Environment=PATH=...`, or set `binary` in the manifest to an
absolute path and skip `PATH` entirely — the runner takes either.

## Model isolation

Two layers, and only one of them actually isolates:

- **The harness config is the real fence.** `apply` writes only that harness's
  model group into its own config. A model outside the group is absent from the
  config, which the harness then refuses:

  ```console
  $ harness2-harness apply pi
  pi: 8 models -> /home/kourosh/.pi/agent/models.json
    backup /home/kourosh/.pi/agent/models.json.bak-20261025-072619

  $ pi --print "hi" --model 9router/gemini-2.5-flash
  Warning: Model "gemini-2.5-flash" not found for provider "9router"...
  404: {"message":"No active credentials for provider: gemini",...}
  ```

- **The gateway key's allow-list does not enforce anything.** `sync-keys` records
  a model allow-list on each harness's key, for the 9router dashboard only.
  Against 9router 0.5.109 it was verified that a key restricted to `All` still
  served `Safe` with HTTP 200, so do not rely on it. It is written because the
  intent is worth recording and a later 9router may honour it.

## Images and vision

A task with an image works, but **which combo you send it to decides whether the
image survives**. Verified against the gateway on 2026-10-26 with a rendered
digit:

| Combo | Routed to | Read the image? |
|---|---|---|
| `claude-sonnet-4-6` | `deepseek-ai/DeepSeek-V4.1-Flash` | yes |
| `General` | `gemini-3.8-flash-n` | yes |
| `Safe` | `claude-opus-4-6-thinking` | **no** — "no image attached" |
| `Reasoning` | a Cloudflare-hosted Qwen distill | **no** |
| `All`, `Coding`, `Vision` | (timed out at 45s) | unknown |

Both wire protocols carry the image: the Anthropic Messages shape
(`/v1/messages`, which claude code and claude desktop use) and the OpenAI shape
(`/v1/chat/completions`) each returned the right digit. So the protocol is not
the variable — the *route the combo lands on* is. A combo resolves over many
upstreams, and the one that answers may not accept image content.

The practical consequence: if a task has an image, name a route known to work
(`9router/claude-sonnet-4-6`) rather than leaving it to a combo such as `Safe`
or `Reasoning`, and do not assume that a combo which works for text works for an
image.

## Reading the gateway catalog

`/v1/models` — the model API's own list — renders the entire upstream catalog and
has been observed to take tens of seconds or time out. The dashboard API answers
the same set quickly, and it is the source `harness2-harness models` uses:

| Endpoint | Latency | Contents |
|---|---|---|
| `/api/models` | ~0.4s | ~1690 individual models |
| `/api/combos` | fast | the routing combos (`All`, `Safe`, `Coding`, `FreeFallback`, `Audio`, …) |

Both are merged by `ninerouter.fetch_models()`, which caches the result on disk
(`dependencies/.9router-models.json`). Combos do **not** appear in `/api/models`,
so a harness configured with `All` would otherwise match nothing.

## Tracing a run

`trace` reports two things: the harness's own session log (attributed, and the
one that identifies the caller), and the gateway's recent request lines (global).

```console
$ harness2-harness trace pi --limit 2 --tail 2
pi (Earendil Works): /home/kourosh/.pi/agent/sessions
  …/2026-10-25T06-06-09-611Z_01a171aa-….jsonl
  --- last session: …jsonl ---
  {"type":"message","message":{"role":"user",…"text":"Reply with exactly: PONG"}}
  {"type":"message","message":{"role":"assistant",…"text":"PONG"}}
  --- gateway (all harnesses; 9router logs do not name the caller) ---
  OPENAI-COMPATIBLE-CHAT-…  deepseek-ai/DeepSeek-V4.1-Flash via kouroshvega
```

Two limits worth knowing:

- 9router's log lines carry **no caller attribution** — only the upstream account
  (`conn=…`) and pool. There is no way to tell from the gateway which harness
  made a request, which is why the harness's own session log is the useful half.
- `HARNESS2_9ROUTER_ADMIN_PASSWORD` is needed for the key and settings APIs. It
  is the dashboard password and is never used for a model call.

## Routing a task to a harness

`do` takes a task, decides which harness should run it, runs it, and falls back
if that harness fails:

```bash
harness2-harness do "fix the auth bug in parser.py"
harness2-harness do "draft a legal memo about this contract" --task-dir ./matter
```

```
→ pi  (model 9router/All)
  ok — delivered ['answer.txt']
  run dir: runs/do/t1/pi
  routed by: matched bug
```

A task need not produce a file. Asking a question is a task, and the reply is
its result, so `do` reports an answered run as the success it is and prints the
answer:

```
→ claude-code  (model claude-sonnet-4-6)
  ok — answered (no file written)
  answer:
    The parser drops the trailing token because …
```

`route` shows the decision without running anything:

```bash
harness2-harness route "translate these support emails in bulk"
```

### How the decision is made

Each manifest declares the task words it is good for, and its rank:

```toml
routes = ["code", "coding", "debug", "bug", "refactor", "test"]
priority = 10
default = false          # the fallback when nothing matches
```

The router scores every **runnable** harness (installed, with a headless mode)
by how many of its `routes` words the task mentions, breaks ties on `priority`,
and picks the winner. An unmatched task goes to the harness marked `default`,
or failing that to the highest-priority candidate — routing always answers.

Keywords match **whole words**. A substring test would fire `git` inside
`digital` and `web` inside `website`, which is what makes a keyword list
untrustworthy; the boundary check is why it does not.

Override the decision with `--harness pi`, or pin a model with `--model`.

### Falling back

A harness that exits non-zero is not a success, so `do` tries the next candidate
in priority order — the task is what matters, not which agent ran it. A clean
run counts as a success whether it delivered a file or answered in prose; only a
non-zero exit (or no metrics at all) sends `do` on to the next candidate.
Every attempt gets its own run directory
(`<results-root>/<run-id>/<harness-id>/`), and the attempts are listed at the
end. `--no-fallback` runs only the chosen harness.

Fallback costs a full run per attempt, and a slow gateway can make each one
expensive; pass `--no-fallback` when you want a single, predictable call.

## Running a task through a named harness

`bench` runs one task through a registered harness and writes a *substrate run
directory* — the same layout the OpenCode and Codex runners produce, so a
downstream reader does not care which harness ran:

```bash
harness2-harness bench claude-code "Summarize documents/report.pdf" \
  --run-id demo/claude-code/base1 \
  --results-root runs/lab/results/claude-code \
  --task-dir /path/to/task_folder \
  --model claude-sonnet-4-6
```

```
<results-root>/<run-id>/
    workspace/                the task's own files, plus output/, which is graded
    output/                   the graded copy of workspace/output
    config.json               harness, model and resolved argv
    <harness>_session.jsonl   the captured stream
    metrics.json              turn/token/wall figures, written LAST as the completion mark
```

`metrics.json` also carries **`answer`**, the harness's own closing message.
A task need not write a file — a question is answered in prose, and that reply
is the deliverable — so the closing message is recorded here for the task panel
to show, and a clean run that produced only an answer counts as `done` rather
than as an empty run. It is read from wherever the harness puts it: claude's
terminal `result.result`, codex's last `agent_message` item.

`harness2.substrate.ExternalCliSubstrate` is the underlying class. It is driven
by the manifest: the argv comes from `headless`, the binary from `binary`, the
environment from `env` plus the adapter's `run_env_set`/`run_env_drop` hooks.
The editable tree is the **AGENTS.md + `.agents/skills/`** convention, which pi,
codex and claude code all read, so one surface covers every external harness.

Two things worth knowing about this path:

- **`--substrate <harness-id>` is accepted by the LAB benchmark only.**
  `harness2-run --bench lab --substrate claude-code` (and `pi`, `deepseek`, …)
  runs a registered harness as a real LAB cell: it is scored by LAB's own judge
  and appears in reports and namespaces like the in-tree `oc`/`cx` cells.

  It works because an external harness is codex-shaped to every consumer that
  branches on the surface (`ExternalCliSubstrate.surface()` returns the same
  `AGENTS.md` surface `cx` uses), so `lab.py` shares one launcher body, base
  tree and result path with the cx cell and differs only in the argv — which
  comes from the harness manifest. A manifest `default_model` is what the run
  uses, so no gateway round trip is needed to resolve it.

  `jobbench.py` and `workbuddy.py` still hardcode the two-way `oc`/`cx` split
  and refuse an external id with a message saying so: jb's run directories and
  `TASK_IDS`-driven launchers need a bridge that does not exist yet, and wb
  resolves a Harbor harness *slug* against its own config tree and runs trials
  in Docker, where a foreign CLI has none. Do not add an id to `SUBSTRATES` to
  "make it work" — an id accepted there would silently build a `CodexSubstrate`.

  The doc-reader default is podman sandbox mode; on a host with only Docker,
  pass `LAB_DOC_PARSER=host` / `--doc-parser host` or the agent's binary-document
  reads return noise.

  **Trajectory and token metrics for a non-codex harness.** The capture is the
  harness's own stdout, which only the codex renderer understood, so `claude -p`
  used to render as "(no parseable events)" with a `metrics_note` saying the
  counts were absent — leaving the improver and selector, which read
  trajectories, blind for such a harness. Grading was never affected:
  deliverables are read from `output/`, not from the stream.

  Closed for claude code by asking the harness for structured output rather than
  teaching the renderer only: its manifest's `headless` now carries
  `--output-format stream-json --verbose` (the latter is required under
  `--print`, not decorative), and two small branches read that schema —
  `parse_session` in the LAB runner and `render_events` in
  `harness2/substrate/codex.py`. Two facts that shape the code:

  - **Usage lives only on the terminal `result` event.** The per-assistant events
    carry an all-zero `usage`, so summing them reports zero; the totals
    (`input_tokens`, `output_tokens`, `cached_input_*`, `num_turns`) are read from
    `result` alone. A stream that ends before that event reports its usage as
    *absent* (`usage_present: false`, plus the `metrics_note`) rather than as
    zeroes, so a rollout killed mid-turn cannot be mistaken for a cheap one.
    Both outcomes are verified on real runs: a finished one reports
    `turns=17 in=832808 out=5811` matching its raw `result` event, while one killed
    at the wall reports `tool_calls: 141` with tokens absent and the note naming the
    incomplete session.
  - **Claude writes `type` last.** Its `result` event begins
    `{"duration_api_ms":...`, so a reader that keys on the codex `{"type":` line
    prefix silently drops it. The claude branch parses by the `{` prefix instead;
    codex's own reading rule is unchanged.

  A third shape arrived with `kiro-cli`: ACP wraps each event as
  `{"type", "data": {"update": {...}}}`, tagged by the update's own
  `sessionUpdate`. It is identified structurally (`_acp_stream_raw` looks for any
  event carrying a `sessionUpdate` key) rather than by harness name, and
  `_render_acp_events` maps `tool_call`, `tool_call_update` and
  `agent_message_chunk` onto the same `[ACTION]`/`[OBSERVATION]` grammar. The
  bookkeeping updates (`config_option_update`, `session_info_update`,
  `available_commands_update`) are dropped. A harness that emits none of the
  three shapes still gets the honest `metrics_note`.

  `harness2-harness bench` writes the same stream to `<harness>_session.jsonl`,
  and `harness2/benchmarks/external_runner.py` summarises it with its own reader;
  that reader applies the same rule. Measured on a two-line probe: with the flag,
  a bench run reported `turn_count: 1, input_tokens: 30952, output_tokens: 1`
  matching its raw `result` event, where before the fix `turn_count` was null
  (the totals only looked right by luck, because the assistant events are zero).
- **Headless delivery needs a permission mode that lets Bash run, and neither
  `acceptEdits` nor `auto` survives a slow gateway.** With a prompting mode
  `claude -p` holds every unlisted action for approval, has nobody to ask, and
  the agent burns its whole wall retrying: one measured rollout spent 5400s on
  322 denials and delivered a scratch file. `acceptEdits` auto-approves only
  edits and a small safe-command allowlist — `echo` passes, `python3 -c`,
  `unzip -l`, `pandoc` and `awk` do not (0 allowed / 1 denied on a straight
  probe). LAB cannot work under that, because reading a binary document *is*
  `python3 scripts/read_doc.py <path>`. `auto` lets Bash run, but its safety
  classifier is itself a model call through the `haiku` alias; on a slow 9router
  combo that call times out, the command is auto-rejected, and a panel task
  spends its whole hour retrying for no output.
  The manifest therefore carries `--permission-mode bypassPermissions`, which
  takes the classifier off the critical path — the same posture the codex cell
  already takes (`--dangerously-bypass-approvals-and-sandbox`). The workspace is
  a per-run scratch clone either way. The `[env]` block still pins the three
  `ANTHROPIC_DEFAULT_*_MODEL` aliases to fast local models, because the agent's
  own calls hit those aliases even with the classifier bypassed.
