# agent-permission-kit

English | [简体中文](README.zh-CN.md)


One `agent-permission.toml` describes how much your AI coding agent may do on
its own, and the kit generates native permission config from it for Codex and
Claude Code today (a Hermes Agent adapter is not available); fewer permission
prompts is the goal, not a verified result.

## Quick start (30 seconds)

Requires Python 3.11 or later, standard library only. Run from the repository
you want to protect; `<kit>` is the path to this kit.

1. Copy [templates/agent-permission.example.toml](templates/agent-permission.example.toml)
   to `agent-permission.toml` and edit the workspace roots, mode and allow and
   deny lists. The file is descriptive; no platform loads it.
2. Paste the [rule block](templates/rule_block.md) into your own `AGENTS.md`
   or `CLAUDE.md` and point the agent to your `agent-permission.toml`.
3. Preview. This is the default and writes nothing:

   ```sh
   python3 -B <kit>/tools/install_codex.py --config agent-permission.toml
   python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml
   ```

4. Review the full diff and the coverage report, then apply explicitly with
   `--apply`. It changes permission settings, so hard rule 1 applies.
   For Codex, merge the printed profile snippet into `config.toml`, trust
   the project if needed and restart. For Claude Code, the preview shows
   the JSON fragment rather than a diff: compare it with the target file
   before applying, then load it with `claude --settings <file>` or merge
   its arrays. The rules-file preview is not the diff of a later `config.toml`
   merge; if an agent does that merge, the full diff and your on-the-spot
   approval apply to it separately (hard rule 1).

Before you apply, two things worth knowing. The Codex default snippet already
contains the base profile settings (`:workspace`, workspace roots, network),
and the Claude Code default is the base permission entries only. The extra
platform-native autonomy layer (sandbox keys and mode-specific additions or
replacements) is opt-in via `--autonomy`; `full` alone does not turn it on. See the
[Codex](docs/adapters_codex.md#autonomy-mode-opt-in) and
[Claude Code](docs/adapters_claude_code.md#autonomy-mode) guides. For Codex,
the profile and legacy sandbox settings such as `sandbox_mode` are mutually
exclusive (use one, not both), and a rule with decision `allow` runs outside
the sandbox without a prompt, so each `always_allow` command prefix is a
significant grant ([details](docs/adapters_codex.md#warning-allow-runs-outside-the-sandbox)).

Coverage reports count generated entries (Codex rules and TOML settings,
Claude Code permission entries), not converted user selectors, and not rules
verified active at runtime. The default summary keeps every `WARNING:`,
`conflict:` and `not translated:` line; `--verbose` prints the full advisory
notes.

## What it can and cannot do

| Can | Cannot |
| --- | --- |
| Generate a Codex `.rules` file and permission profile snippet, and a Claude Code `permissions` fragment. | Load or enforce anything by itself; you load or merge the generated output. |
| Translate your choices as written (`full` as a mode setting; its mode-specific native autonomy keys need `--autonomy`, `rm` or `git push` in `always_allow`, interpreter allows, broad roots such as `~/`), with a reminder only where the adapter guide documents one. | Express every selector; one it cannot translate is omitted and reported. Mode semantics, temp classification and learning stay advisory. |
| Preview by default; `--apply` backs up a differing file, writes atomically and verifies by byte-for-byte readback. | Prove runtime behavior: readback verifies the file on disk, not that the platform accepts or enforces it. |
| Follow fixed per-effect precedence and mode gates as rule text for the agent ([POLICY.md](policy/POLICY.md)). | Act as an OS security boundary; rule text is a soft guardrail, and there is no guarantee of zero confirmations. |

The default built-in categories are `delete_non_temp`, `git_push`,
`external_message` and `payment`; you can add your own with matchers, and you
may delete or omit any built-in category. **Compatibility change:** earlier
versions required all four built-in IDs. An omitted built-in is no longer
gated by mode, and the adapters emit no default prompt or ask rules for it;
add the ID back to keep the previous behavior.

Codex: target `codex-cli 0.160.1`; one generated normal-mode sample was
accepted by `codex execpolicy check`. TOML/profile activation and sandbox
runtime remain unverified. Claude Code: target `2.1.311`.
**Pending:** no runtime acceptance; no Claude Code run has accepted,
loaded or enforced a generated fragment, the version-specific behavior of
`Read(*)` and `Edit(*)` is untested, and how the rules interact with an
enabled sandbox is unverified.

## Benchmark (R3)

Placeholder. The R3 prompt-count measurement has not been run, and no results
are claimed.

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
- Adapter guides, with platform caveats, autonomy mode and pending items:
  [Codex](docs/adapters_codex.md) and [Claude Code](docs/adapters_claude_code.md).
- Self-checks (public documents and the example configuration; not runtime
  enforcement):

  ```sh
  python3 tests/check_public_files.py
  python3 -m unittest discover -s tests -p "*_test.py"
  ```

- License: [MIT](LICENSE).
