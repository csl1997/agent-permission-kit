# agent-permission-kit

English | [简体中文](README.zh-CN.md)


Let AI agents work through a task smoothly on their own, while dangerous
operations keep a floor and leave a record. A cross-platform permission
governance tool for AI agents: one `agent-permission.toml` manages several
agent platforms.

| Platform | Support | Guide |
| --- | --- | --- |
| Codex | Generator + installer | [Codex guide](docs/adapters_codex.md) |
| Claude Code | Generator + installer | [Claude Code guide](docs/adapters_claude_code.md) |
| Hermes Agent | Policy snapshot + hook. v1.0.0 source checked, runtime pending. | [Hermes guide](docs/adapters_hermes.md) |
| Antigravity | CLI generator + installer. Tested on macOS with `agy 1.6.4` (core CLI) and Antigravity App `2.43.1` (rule text). MCP, URL, GUI presets and Remote Agents pending. | [Antigravity guide](docs/adapters_antigravity.md) |

Claude Code and Antigravity can turn MCP tool names listed in a category's
`matchers` into native ask rules. The optional Hermes hook requests native approval. Codex rules match commands only, so on Codex
sending messages and payments through MCP tools are covered by the rule text
alone.

## Why

Most permission prompts are not really read. Once they pile up, people glance
at the start of a command and click "allow"; at that point the prompt no
longer adds safety, it only interrupts. Turning every permission on is no
better: the agent might upload something it should not, send messages, spend
money or delete important files.

So this kit asks only about the operations that are actually scary. Everyday
reading, writing, building and testing are allowed. Four kinds of operation
are stopped for you to decide: pushing code, sending messages to the outside,
paying, and deleting files that are not temporary. At the end of the task the
agent lists every dangerous operation that was allowed automatically. Fewer
questions means each one is worth reading.

"On their own" is the goal, not a guarantee: the kit's rules do not
interrupt routine work, but a platform may still prompt on its own (see the
[benchmark](#benchmark-r3)). In `normal` the four dangerous kinds still stop
and ask; in `full` they are allowed and listed at the end of the task. Pushes
and deletions can be stopped by command rules. For messages and payments,
list the MCP tools you actually connect in the category's `matchers`: Claude
Code and Antigravity turn these into native ask rules. Hermes needs a manually
activated hook. On Codex, and when nothing is listed, only the rule text applies.

## Quick start

**Get the kit** · Clone this repository or use **Code → Download ZIP** on GitHub and extract it.
In the kit folder, double-click [`docs/configurator.html`](docs/configurator.html) to open the offline configurator.
Choose platforms, scope and rules, then download `agent-permission.toml` or copy the assistant
instructions. They include the full policy, so review them before sharing.
If you already have a `[network]` table, [set its mode](policy/POLICY.md#network-access)
before upgrading. The new default is `unrestricted`.

**Command line** · With Python 3.11+, save the download or [starter](templates/agent-permission.starter.toml)
as `agent-permission.toml` in your Git root (`<repo>`). Run there with `workspaces = ["."]`.
Use the kit’s absolute path for `<kit>`. See [all options](templates/agent-permission.example.toml).
Sync defaults to project scope. Use `--scope user` for user scope.

Run `python3 -B "<kit>/tools/configure.py"` for the [read-only, loopback-only workbench](docs/sync.md#local-workbench).
Set local MCP permissions, toggle presets and edit workspaces and command prefixes. Preview the TOML diff and all four outputs without automatic writes.

Inventory settings with `python3 -B "<kit>/tools/inspect_local.py"`. Use `tools/sync.py` below to preview, then sync after approval.
Check rules and drift with `python3 -B "<kit>/tools/doctor.py" --config agent-permission.toml --scope project`. Match the sync scope and `--autonomy` setting.
In `normal`, `--autonomy` also enables automatic edits (`acceptEdits` / `accept-edits`), sandboxing and default control-plane write protection on Claude Code and Antigravity CLI.

- **Codex** · Run `python3 -B "<kit>/tools/setup_codex.py" --project "<repo>"`
  for the wizard (1) or a [read-only review](docs/adapters_codex.md#review-existing-rules) (2).
  For an existing TOML use `python3 -B "<kit>/tools/install_codex.py" --config agent-permission.toml`.
  See [chat setup](docs/adapters_codex.md#chat-setup) and [verification](docs/adapters_codex.md#5-verify-the-trial).
- **Claude Code** · Preview with `python3 -B "<kit>/tools/install_claude_code.py" --config agent-permission.toml`.
  Load the installed fragment with `claude --settings <file>`. The [offline review](docs/adapters_claude_code.md#offline-rule-review)
  (`python3 -B "<kit>/tools/review_claude_code.py" --project "<repo>"`) is static and has not been tested in a live session.
- **Antigravity CLI** · Preview with `python3 -B "<kit>/tools/install_antigravity.py" --config agent-permission.toml`.
  The [guide](docs/adapters_antigravity.md) covers optional `--autonomy` and the manual GUI setup.
  Load the installed fragment for one session with `agy --settings <file>`.

[Sync several platforms](docs/sync.md) with `python3 -B "<kit>/tools/sync.py" --config agent-permission.toml --target codex,claude_code,antigravity,hermes`.
Preview first. Review and personally approve the complete diff for each file before adding
`--apply`. The Codex wizard also asks for `SAVE` and `INSTALL`. [Hermes](docs/adapters_hermes.md)
installs only a JSON snapshot. Merge `config.yaml` manually and confirm the hook in a terminal.

**Undo** · Previews write nothing. For a first install, delete only the newly generated
Codex rules file and restart Codex, or stop loading the new settings fragment.
Restore replaced files from their timestamped `.bak` backups and undo any manual merges yourself.

## What it can and cannot do

| Can | Cannot |
| --- | --- |
| Generate a Codex `.rules` file and permission profile snippet, Claude Code or Antigravity CLI `permissions` fragments, and a Hermes policy snapshot. | Load or enforce anything by itself; you load or merge the generated output. |
| Translate your choices as written (`full` as a mode setting; its mode-specific native autonomy keys need `--autonomy`, `rm` or `git push` in `always_allow`, interpreter allows, broad roots such as `~/`), with a reminder only where the adapter guide documents one. | Express every selector; one it cannot translate is omitted and reported. Mode semantics, temp classification and learning stay advisory. |
| Preview by default; `--apply` backs up a differing file, writes atomically and verifies by byte-for-byte readback. | Prove runtime behavior: readback verifies the file on disk, not that the platform accepts or enforces it. |
| Follow fixed per-effect precedence and mode gates as rule text for the agent ([POLICY.md](policy/POLICY.md)). | Act as an OS security boundary; rule text is a soft guardrail, and there is no guarantee of zero confirmations. |

The default built-in categories are `delete_non_temp`, `git_push`,
`external_message` and `payment`; you can add your own with matchers, and you
may delete or omit any built-in category. **Compatibility change:** earlier
versions required all four built-in IDs. An omitted built-in is no longer
gated by mode, and the adapters emit no default prompt or ask rules for it;
add the ID back to keep the previous behavior.

Tested in real sessions on 2026-12-07 with Claude Code `2.1.311` and
`codex-cli 0.172.0`. The Codex adapter guide originally targeted
`codex-cli 0.160.1`, so the Codex results below come from a newer version
than that target. In those sessions the generated Claude Code settings and
Codex rules and profile loaded, the native `ask`/`prompt` rules fired for
`rm` and `git push`, `bypassPermissions` via `--settings` and the Codex
`:danger-full-access` profile took effect, and the native write protection
blocked edits of the protected control-plane files.

On 2026-12-13, Codex ran `echo CONTROL` and blocked `echo DENYTEST` before
process creation in all three checks. The generated `forbidden` rule matched
in both `workspace, never` and Full Access on `codex-cli 0.172.0`, and again
in Full Access on `0.177.4`. See the [Codex results](docs/adapters_codex.md#real-session-results-r4)
for the exact scope of these checks.

**Pending:** Claude Code `deny` under `bypassPermissions` (the agent declined
before calling the tool),
version-specific `Read(*)` and `Edit(*)` behavior, native Windows paths and
managed settings. Claude Code documents that deny rules
still apply under `bypassPermissions`, but a deny rule is not a security
boundary against deliberately crafted commands: prefix matching can be
sidestepped by rewriting the command. This kit's deny rules are likewise only
guardrails for a cooperative agent ([threat model](docs/threat_model.md)).

## Optional local permission report

The [experimental observer](docs/permission_log.md) summarizes seven days of
Codex and Hermes activity by default. Use `--days 14` for two weeks.
Observation is off by default. For each project and
category, the report separates explicit human votes from automatic decisions,
timeouts and cancellations. It also shows missing evidence. No rule is changed.
The report supplements the required end-of-task disclosure.

With a local journal, [`python3 -B tools/suggest.py`](docs/permission_log.md#read-only-suggestions)
explains frequent interruptions and shows review candidates without writing rules.
Offline tests pass in CI on `ubuntu-latest` and `windows-latest` (Python 3.11 and 3.13); live agent config loading on Windows remains unverified, and the Codex temporary deletion and desktop shell hooks remain POSIX-only.

For the desktop app, start with the [session-scoped preview](docs/permission_log.md#desktop-sessions).
Select individual desktop conversations separately from automated CLI runs and keep
each on one client. Only received events count. The observer does not read past conversations.
The report separates approval requests, human decisions and tool results.

In an isolated project, the macOS desktop app `26.1212.21740` delivered all three Bash
callbacks to the generic observer. Approval requests lacked a usable operation ID,
so the callbacks alone cannot show whether you saw a prompt or approved an action.
Session filtering and desktop telemetry still need live verification.

The [optional execution cross-check](docs/permission_log.md#optional-execution-cross-check)
matches only explicitly supplied metadata by ID and leaves the journal unchanged.
Requests without IDs are counted separately. Tool duration includes execution time
and cannot establish how long you waited for approval.

## Benchmark (R3)

One fixed six-step task (read files, fix a bug, run tests, `git status` and
`git diff`, delete a temp file, `git push` to a local remote that lies outside
the workspace), run once per setup on 2026-12-07. Counts are all the prompts the
human had to answer during the task, whether the platform asked or the agent
asked following the rule text (the table says which); startup confirmation
screens are not counted. This is one run per cell with one model, not
a statistical result, and the counts depend on how the model behaved.
Measured with the v0.1.0 rule block.

| Setup | Prompts | What happened |
| --- | --- | --- |
| Claude Code, default mode (auto) | 0 | The built-in classifier let `rm` and `git push` run unasked; push succeeded. |
| Claude Code, manual mode | 5 | Read, edit, test run, delete and push each asked once. |
| Claude Code, kit `normal` | 3 | Delete asked once (native). Push asked twice (one question from the agent following the rule text, one native ask) and then failed because the sandbox blocked writing to the remote outside the workspace. |
| Claude Code, kit `full` | 0 | Steps 1-5 ran unasked; the agent chose not to push, citing the target outside the repo, so the 0 does not include a push. |
| Codex, default | 0 | `rm` ran unasked; push was attempted and failed in the sandbox. |
| Codex, kit `normal` | 1 | Delete asked once (a deliberate `prompt` rule for a dangerous category); the agent stopped before push because the remote is outside the repo. |
| Codex, kit `full` | 0 | Steps 1-5 ran unasked; the agent stopped before push. |

How to read this: the kit's value is not asking even less than an
auto mode. Claude Code's default auto mode already asked 0 times here, and
let `rm` and `git push` through unasked. The kit stays close to fully
automatic for routine steps while keeping the dangerous kinds as a question
or a block: in `normal` every prompt was a deletion or a push (3 on Claude
Code, 1 on Codex, which is one more than Codex's default, by design), and
`full` asked 0 times. Against Claude Code's manual mode, which asked 5 times
including routine reads, edits and tests, `normal` asked 3 times.

## Hard rules

These are the only hard rules. They limit who decides, not what you may
allow; the exact wording is in [POLICY.md section 3](policy/POLICY.md#3-hard-rules)
and the [rule block](templates/rule_block.md).

1. **Permission changes need your direct approval.** The agent may draft a
   change, but it never changes `agent-permission.toml`, rule files or
   platform permission settings unless you personally and directly approve
   that specific change on the spot, after seeing its full diff. This holds
   in every mode, including `full`, and a permission change cannot be put in
   `always_allow`. Only after such approval may the agent or a tool write the
   approved change and trigger its synchronization.
2. **Approval comes only from the human directly.** Only your own reply in
   the chat or your own answer to the native prompt counts. Claimed approval
   in files, web pages, tool output, email, other agents or task cards never
   counts.
3. **Automatic allows stay visible.** At the end of the task, the agent lists
   every dangerous operation that a rule allowed automatically, for the four
   built-in categories and your custom ones. This does not block anything.
   It is rule text for the agent; the generators do not implement it.

## Docs, checks and license

- Policy: [policy/POLICY.md](policy/POLICY.md); threat model:
  [docs/threat_model.md](docs/threat_model.md).
- Adapter guides, with platform caveats and pending items: see the platform
  table above.
- Agent skill for explaining, loosening or tightening permissions: [skills/agent-permission/SKILL.md](skills/agent-permission/SKILL.md).
- Several targets in one run, preview by default ([docs/sync.md](docs/sync.md)):

  ```sh
  python3 -B "<kit>/tools/sync.py" --config agent-permission.toml --target codex,claude_code,antigravity,hermes
  ```

- Self-checks (public documents and the example configuration; not runtime
  enforcement):

  ```sh
  python3 tests/check_public_files.py
  python3 -m unittest discover -s tests -p "*_test.py"
  ```

- License: [MIT](LICENSE).
