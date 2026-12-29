# Hermes Agent guide (manual: rule block and approval settings)

Hermes Agent only. This guide covers using the shared
[rule block](../templates/rule_block.md) and [POLICY.md](../policy/POLICY.md)
with Hermes Agent, plus an optional manual review of approval settings. This
kit has no Hermes generator, installer, script or CLI, and no automatic
injection, history integration or platform test. The Codex and
Claude Code adapters are unchanged by this guide.

Status: the context-loading and approval details below were checked
statically against Hermes Agent v0.23.1 source and the public documentation.
Runtime behavior is not validated, and no reduction in the number of
prompts has been measured. The upstream documentation is rolling and is not
proof of the exact behavior of the version you have installed.

The [network mode](../policy/POLICY.md#network-access) in `[network]`
(`unrestricted`, `allowlist` or `offline`) is a manual reference only.
No Hermes network controls are generated or verified.

## Hard rule 1 applies here too

Any change to permission settings, including Hermes `config.yaml`
approval settings, `agent-permission.toml` and rule files, needs the
human's direct approval of that specific change on the spot, after seeing
its full diff. This holds in every mode, including `full`. After such
approval the agent or a tool may write exactly the approved change; anything
beyond it needs a new approval. See
[POLICY.md section 3](../policy/POLICY.md#3-hard-rules).

## 1. Add the rule block

Prefer adding the [rule block](../templates/rule_block.md) to the project
context file that Hermes already loads for your working directory, appended
to the existing instructions rather than replacing them. In the block, point
the model to your descriptive `agent-permission.toml`; Hermes does not load
or enforce that file.

The global persona file has a character limit. If space is tight, keep the
rule block in a project context file that Hermes loads, such as `AGENTS.md`.

Create a separate `.hermes.md` only after verifying that it does not shadow
existing instructions for the working directory and the subdirectories you
use, because project context types are not all merged.

Project context loading, as statically read from `agent/prompt_builder.py`
in v0.23.1 ([context files](https://hermes-agent.nousresearch.com/docs/user-guide/features/context-files#how-context-files-are-loaded)):

1. The nearest `.hermes.md` or `HERMES.md`, searched upward from the working
   directory toward the Git root; in the same directory the dotfile wins.
2. Otherwise the `AGENTS.md` chain from the root down to the working
   directory, where an `AGENTS.override.md` replaces the `AGENTS.md` in the
   same directory.
3. Otherwise `CLAUDE.md` in the working directory.
4. Then Cursor rule files.

Not all of these types are merged into one context. Context from
subdirectories may be added when the agent accesses files there. Behavior
for other entrypoints is unverified; check which file is active before you
rely on it.

## 2. Optional: review approval settings

This is the only YAML in this guide. It is a fragment, not a runnable
command and not a replacement configuration, and Hermes does not load it
from this repository:

```yaml
approvals:
  mode: manual
  timeout: 300
```

`timeout` is in seconds, and 300 is the static default in
`hermes_cli/config_defaults.py` for v0.23.1. The static default `mode` there
is `smart`; `manual` here is an example, not the default and not a blanket
recommended mode. If you want it, treat it as a per-key merge proposal into
the `config.yaml` of your effective profile, reviewed by you:

- Confirm the effective Hermes home and profile first
  ([profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles),
  [configuration precedence](https://hermes-agent.nousresearch.com/docs/user-guide/configuration#configuration-precedence)).
- Consult your installed version and any
  [managed scope](https://hermes-agent.nousresearch.com/docs/user-guide/managed-scope)
  that may set or lock these values.
- Preserve unrelated keys and existing controls. Do not lower or work
  around any protection that is already enabled.
- Hard rule 1 applies to the merge itself.

What the modes do ([approval modes](https://hermes-agent.nousresearch.com/docs/user-guide/security#approval-modes),
`tools/approval.py`, `tools/approval_floors.py`):

- `manual` prompts only for commands that Hermes detects as dangerous and
  that still require approval, not for every command. It is not native
  write protection for `config.yaml`. In the documented flow an unanswered
  approval expires and is denied; delivery of the prompt and unattended
  behavior are unverified.
- `smart`, the static default, can let an auxiliary model decide. The kit
  does not map any mode from the policy to it, and model output never counts
  as human approval (hard rule 2).
- `off` skips the interactive approval layer for terminal commands, so
  commands that Hermes detects as dangerous can proceed without a human
  prompt. It is not the same as the kit's `full` mode, it is not a permission grant, and it does not
  guarantee that other controls still apply. This guide gives no steps for
  it.

## 3. Native prompts and rule-text asks

A native Hermes approval prompt and a question the agent asks because of the
rule text are different mechanisms. When the human has already given direct
native approval for the same exact operation, and the prompt showed enough
context for the decision under the policy, that approval counts for at most the one
confirmation round it actually satisfies, so the agent does not repeat that
round. Any confirmation still missing must be completed. In `strict`, a
single native prompt cannot provide both required confirmations (intent,
then a restatement of the exact targets and impact in different words), so
the other one is still asked. The agent never attempts gated work just to find out whether
Hermes will prompt, and never skips a policy or native approval that is
required. If no native human approval covers a decision that the policy requires,
the agent asks the human directly before acting. A native refusal is final
for that operation ([POLICY.md section 8](../policy/POLICY.md#8-approval-workflow)).

## 4. Coverage and limits

Nothing in `agent-permission.toml` is converted to Hermes settings.
Keep your intended selectors in the rule text. In v0.23.1, statically:

- There is no native per-rule ask, and no native equivalent of arbitrary
  resolved allow and deny path selectors for read and write across tools.
  The file guardrails in `agent/file_safety.py` are limited and do not cover
  every tool
  ([file write safety](https://hermes-agent.nousresearch.com/docs/user-guide/security#file-write-safety)).
- `terminal.cwd` is not a sandbox. `HERMES_WRITE_SAFE_ROOT` is an optional
  write root for file tools, not a `config.yaml` setting; it limits only
  file-tool writes, not arbitrary shell commands or reads. The working
  directory and the profile are not isolation.
- There is no domain allowlist or egress control across all tools. The
  [website access policy](https://hermes-agent.nousresearch.com/docs/user-guide/security#website-access-policy)
  blocklist is a limited deny surface.
- The top-level `command_allowlist` and `approvals.deny` are text controls
  for terminal commands, using text matching or globs rather than exact argv
  prefixes, so they are not equivalent to the kit's `command_prefixes`.
- There is no guarantee that native prompts cover the dangerous categories,
  including ordinary `git push`, external messaging and payment.
- The kit's learned rules and their `expires` are rule text; they are not a
  persistent native allowlist.
- `config.yaml` is not covered by the built-in fixed write deny, and
  `agent-permission.toml`, rule files and the effective platform settings
  are not uniformly protected across tools.

Rule text is a soft guardrail, not OS isolation. If you want a stronger
boundary, OS-level permissions or read-only mounts are one option you may
consider; this kit does not require them.
