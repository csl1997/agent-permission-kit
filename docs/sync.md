# Syncing several targets in one run

`tools/sync.py` runs the Codex, Claude Code and Antigravity installers one after
another for the targets you name, and prints a pointer for targets that only
have a manual guide. It adds no new generation logic and no new runtime
compatibility or prompt-reduction claim: what each installer produces, and its
limits, are in the platform guides. Python 3.11 or later, standard library
only.

Before setup or for a checkup, run `python3 -B "<kit>/tools/inspect_local.py" --repo "<target-repo>"`.
This read-only inventory lists policy files, rule summaries and configured MCP server names
with `inherit` as the default. Add `--json` for structured output or `--scope project` or
`--scope user` to limit the scan (default `both`). It cannot verify which settings are active.

## Check permissions before syncing

```sh
python3 -B "<kit>/tools/doctor.py" --repo "<target-repo>" --scope both
python3 -B "<kit>/tools/doctor.py" --repo "<target-repo>" --config agent-permission.toml --json
```

This read-only check runs no commands and makes no network requests. It counts fixed
samples per platform, including simulated Claude Code and agy CLI fragments. Unknown
results need manual review. Hermes is summary-only. The check cannot verify runtime
behavior, desktop sandbox prompts or GUI presets.

Only `--config` enables drift checks. Use the same `--autonomy` flag as the install.
The comparison uses the repository as the working directory and checks the Codex
rules and both JSON fragments, plus the adjacent Codex `agent-permission-kit.config.toml`
with `--autonomy`. An optional `--target-dir DIR` checks the generated files directly
in that directory once, leaving the inventory scope unchanged.
Add `--lang zh` for Chinese or `--html review.html` to save a new offline summary
with MCP counts only. Text and JSON include the configured server names.

## Targets

Use these canonical names exactly (lowercase, with the underscore):

| Name | What the run does | Guide |
| --- | --- | --- |
| `codex` | Runs `install_codex.py` | [Codex guide](adapters_codex.md) |
| `claude_code` | Runs `install_claude_code.py` | [Claude Code guide](adapters_claude_code.md) |
| `antigravity` | Runs `install_antigravity.py` | [Antigravity guide](adapters_antigravity.md) |
| `hermes` | Manual only: prints a pointer, generates nothing | [Hermes guide](adapters_hermes.md) |

Other spellings (for example `claude-code`) and unknown names are refused
before anything runs. Targets are optional and there is no default: with no
`--target` and no `sync_targets`, the run fails and dispatches nothing.

## Choosing targets

Preview two automated targets and list the manual one, with the target names
on the command line:

```sh
python3 -B <kit>/tools/sync.py --config agent-permission.toml --target codex,claude_code,hermes
```

Or set them once in `agent-permission.toml`, as a top-level key before the
first `[table]` header, and omit `--target`:

```toml
sync_targets = ["codex", "claude_code"]
```

```sh
python3 -B <kit>/tools/sync.py --config agent-permission.toml
```

Precedence: if `--target` is given anywhere on the command line, its list
replaces `sync_targets` entirely; the two are never merged. `--config`
defaults to `./agent-permission.toml`.

`--target` is repeatable and accepts comma-separated names. The command-line
list is deduplicated in first-seen order, so
`--target codex,claude_code --target codex` runs `codex` then `claude_code`,
once each. Write the `sync_targets` array in the config as distinct names
yourself, in the order you want them to run.

## Preview first, then apply

Without `--apply` every automated target runs as a preview and writes
nothing. Each target prints a `=== name ===` heading followed by its
installer's own output, unchanged, and the run ends with a one-line summary
such as `Summary: 2 succeeded, 0 failed, 1 manual guides`.

`--apply` writes permission settings, so hard rule 1
([README](../README.md#hard-rules)) applies. Review the complete diff of every
target and approve the exact changes directly, on the spot. When an existing
fragment differs, the Claude Code and Antigravity CLI previews report
`differs` and print only the new JSON. Before `--apply`,
compare that JSON with the existing file yourself (or have the agent show the
full difference), and approve only after seeing it.
Only then do you run `--apply` yourself, or direct an authorized agent to run
it. The command line cannot check that approval happened; the check is yours.
Approval for one target or one earlier preview does not cover changes you have
not seen.

```sh
python3 -B <kit>/tools/sync.py --config agent-permission.toml --apply
```

## Flags forwarded to the installers

`--scope` (`project` or `user`, default `project`), `--target-dir`,
`--autonomy`, `--apply` and `--verbose` are passed unchanged to every
automated installer, together with `--config`. Their meaning is the one in the
platform guides. This example previews the opt-in autonomy layer for
both selected installers in user scope.

```sh
python3 -B <kit>/tools/sync.py --target codex,claude_code --scope user --autonomy
```

`--target-dir` names one exact output directory and overrides `--scope`, so it
is accepted only when exactly one automated target remains after
deduplication. Manual-only targets may accompany it. Otherwise the run fails
before anything is dispatched.

```sh
# valid: one automated target, one manual guide
python3 -B <kit>/tools/sync.py --target codex,hermes --target-dir out

# refused: two automated targets share one directory
python3 -B <kit>/tools/sync.py --target codex,claude_code --target-dir out
```

An empty `--target-dir` is also refused.

## Failures and exit status

Targets are independent. If one installer fails, the error is printed, the
remaining targets still run, and the final summary counts succeeded, failed
and manual entries. The exit status is non-zero if any automated target
failed, and zero otherwise. A configuration problem found before dispatch
(unknown target, no targets, bad `--target-dir`) exits non-zero with nothing
run. Because targets are independent, a failed run can leave some targets
applied and others not; read the summary and rerun the failed target after
fixing its cause.

## Limits

- `hermes` has no installer; follow its manual guide (static review only, not
  runtime-tested). Antigravity has an automated CLI fragment installer; see its
  guide for verified CLI runtime behavior and remaining pending items.
- A successful run means the installers exited normally. It does not show that
  a platform loads or enforces the output; see each platform guide and the
  README's Pending items.
- Coverage reports and warnings come from the installers and are shown as they
  print; `--verbose` forwards the full report.
