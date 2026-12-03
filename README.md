# agent-permission-kit

English | [简体中文](README.zh-CN.md)

Repository: [agent-permission-kit](https://github.com/csl1997/agent-permission-kit)

One `agent-permission.toml` describes how much your AI coding agent may do
on its own, and adapters translate it into native permission settings for
Codex and Claude Code. A Hermes Agent example is planned, not shipped (see
[Status / Roadmap](#status--roadmap)). The goal is fewer permission prompts
while three narrow hard rules hold. This is a design goal, not a guarantee.

Your settings are the final decision. Apart from the three hard rules below,
every rule is a default you can change.

## Problem

Frequent approval requests for routine tasks, such as reading files, editing
code or running tests, interrupt work and make high-risk requests, such as
deleting real work, pushing to a remote, sending messages or spending money,
easy to miss.

## How it works

The kit is a platform-independent policy ([policy/POLICY.md](policy/POLICY.md))
plus a descriptive user configuration and a rule block the agent follows.

- **Ordinary work is allowed by default.** Inside your workspace roots the
  agent may read, write, build and test, and remove temp files that qualify
  (an owner temp glob match, or a file it provably created in this task).
- **Dangerous categories are gated by mode.** The default built-in categories
  are `delete_non_temp`, `git_push`, `external_message` and `payment`; you can
  add your own with matchers, and you may delete or omit any built-in
  category. **Compatibility change:** earlier versions required all four
  built-in IDs. An omitted built-in is no longer gated by mode, and the
  adapters emit no default prompt or ask rules for it; add the ID back to
  keep the previous behavior.
- **Fixed precedence, evaluated per effect.** The settings barrier (hard
  rule 1) comes first, then `always_deny`, then `always_allow`, then the
  mode, then adopted learned rules and the baseline. Each effect of an
  operation is decided separately and the most restrictive result wins.
- **Scope checks are independent.** A path outside the workspace or a
  connection to an unlisted host can still require `ask`, even when
  `always_allow` or `full` permits a dangerous effect of the same operation.
- **Learning only suggests.** It is disabled by default, only proposes narrow
  rules for you to adopt yourself, and never suggests overriding a policy
  `deny` or a user refusal.
- **Timeout is denial.** When the approval window expires without an answer,
  the result is a timeout, which counts as a denial.
- **Your choices are followed where the adapter can translate them.**
  Settings such as `full`, `rm` or `git push` in `always_allow`, an
  interpreter allow or a broad root such as `~/` are translated as written
  when the adapter supports that form, not refused or narrowed; a selector it
  cannot express is omitted and reported. A reminder at the top of the report
  appears only for the cases each adapter guide documents, not for every
  `full`, `rm` or `git push` setting.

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

## Modes

Modes apply only to dangerous effects that are still gated by mode.

| Mode | Requirement |
| --- | --- |
| `strict` | Two separately worded direct confirmations per operation: the first confirms intent, the second confirms the agent's restatement of the exact targets and impact. |
| `normal` | One direct confirmation per operation. Your native approval click counts when the prompt shows enough context and matches the approved scope. |
| `full` | No additional mode confirmation. Owner lists, scope checks, native prompts and other checks still apply. |

When an owner `always_allow` match wins for a dangerous effect, it skips only
the additional mode confirmations the agent would otherwise request. It does
not bypass the platform's native prompt; if the platform still asks, you
answer that prompt.

## Quick start

Setup is manual, in three steps. The TOML file is a descriptive reference for
you and your agent; your platform does not load or enforce it automatically.

1. Copy [templates/agent-permission.example.toml](templates/agent-permission.example.toml)
   to your own `agent-permission.toml` and edit it: workspace roots (such as
   `~/project`), mode, and the allow and deny lists.
2. Paste the [rule block](templates/rule_block.md) into your project's own
   agent instruction file, such as `AGENTS.md` or `CLAUDE.md`, and point the
   agent to your `agent-permission.toml`. These filenames refer to files in
   your own project, not files in this kit.
3. Separately, set your agent platform's actual permission and sandbox
   settings yourself. In `strict` and `normal`, keep native approvals for
   dangerous effects by default, in line with the policy. Codex and Claude Code
   have adapters (next sections); nothing is changed automatically. Their
   coverage reports end in a one-line summary of translated and untranslated
   counts by default, keeping every warning line, and `--verbose` on any
   generator or installer prints the full advisory notes.

## Codex adapter

Two Python 3.11+ standard-library tools translate your `agent-permission.toml`
into Codex command rules and a permission profile snippet. Full guide:
[docs/adapters_codex.md](docs/adapters_codex.md). Target: `codex-cli 0.160.1`;
`codex --version` returned `codex-cli 0.160.1`, and a generated normal-mode
sample was accepted by `codex execpolicy check` (JSON decision `prompt`,
`matchedPrefix` `[git, push]`). An installer `--apply` into a temporary
directory was verified byte for byte. TOML/profile activation and sandbox
runtime remain unverified.

Run from the repository you want to protect, with `<kit>` as the path to this
kit. `--config` defaults to `./agent-permission.toml`:

```sh
python3 -B <kit>/tools/generate_codex.py --config agent-permission.toml
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --apply
```

- The generator prints the complete rules, TOML snippet and coverage report,
  and writes nothing.
- The installer previews by default. `--apply` changes permission settings,
  so hard rule 1 applies to it; it backs up a differing file, writes
  `agent_permission_kit.rules` atomically and verifies it by byte-for-byte
  readback. It never touches `config.toml`.
- Project scope (default) uses `<git top level>/.codex/rules`; `--scope user`
  uses `~/.codex/rules`; `--target-dir` is the exact rules directory, for a
  non-default Codex home. Then trust the project if needed and restart Codex.
- Merge the beta profile snippet into `config.toml` by hand; it and the legacy
  sandbox settings are mutually exclusive.
- **Warning:** an `always_allow` command prefix becomes decision `allow`,
  which runs the command outside the sandbox without a prompt.
- Relative workspace roots, including `"."`, are resolved against the
  directory of the config file and written to the profile; a broad root such
  as `~/` is written as given, with one reminder at the top of the report.
- An `always_allow` prefix that starts an interpreter, shell or task runner
  (the shared list is in the guide) adds one high-risk line at the top of the
  report; the rule is still emitted. Top-level `acknowledge_code_exec = true`
  silences that line.
- Default `prompt` rules come only from the built-in categories present in
  your config, and a default prefix that your own `always_allow` covers is
  not emitted.
- Learned rules are not emitted: exact matching is not expressible and Codex
  rules have no TTL, even for prefixes.
- Conflicts resolve as `forbidden` > `prompt` > `allow`, which is not core
  per-effect precedence. Mode semantics, paths, tools, categories, temp
  classification, learning and non-command integrations stay advisory.
- **Optional autonomy mode.** `--autonomy` on either tool adds approval and
  filesystem keys for your mode. With `install_codex.py --autonomy --apply` the
  installer also writes a separate `agent-permission-kit.config.toml` beside
  the rules file (same backup, atomic write and readback; both targets are
  checked first). Codex does not load that file from the rules directory: you
  copy or merge it into a config layer yourself. Runtime behavior is
  unverified; see the
  [guide](docs/adapters_codex.md#autonomy-mode-opt-in).

## Claude Code adapter

Two Python 3.11+ standard-library tools translate your `agent-permission.toml`
into a Claude Code permissions fragment: the `allow`, `ask` and `deny` arrays
for the `permissions` key of a settings file. Full guide:
[docs/adapters_claude_code.md](docs/adapters_claude_code.md). Target: Claude
Code `2.1.311`; `claude --help` lists `--settings <file-or-json>` (a path to a
settings JSON file or a JSON string to load additional settings from). Initial
baseline: the full suite was 144 tests (108 existing, 36 new) with zero skips
under Python 3.15.2, and the example preview and apply ran in a temporary
directory, including readback; none of this is Claude Code runtime validation.
**Pending:** no runtime acceptance; no Claude Code run has accepted,
loaded or enforced a generated fragment, the version-specific behavior of
`Read(*)` and `Edit(*)` is untested, and how the rules interact with an
enabled sandbox is unverified. Official references:
[permissions](https://code.claude.com/docs/en/permissions),
[settings](https://code.claude.com/docs/en/settings),
[sandboxing](https://code.claude.com/docs/en/sandboxing),
[CLI reference](https://code.claude.com/docs/en/cli-reference) and
[permission modes](https://code.claude.com/docs/en/permission-modes).

Run from the repository you want to protect, with `<kit>` as the path to this
kit. `--config` defaults to `./agent-permission.toml`:

```sh
python3 -B <kit>/tools/generate_claude_code.py --config agent-permission.toml
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --apply
```

- The generator prints the JSON fragment and a coverage report, and writes
  nothing. It never reads your Claude Code settings or account files.
- The installer previews by default. `--apply` changes permission settings,
  so hard rule 1 applies to it; it backs up a differing file, writes only
  `agent-permission-kit.settings.json` atomically and verifies it by
  byte-for-byte readback. A fragment over the 1 MiB readback limit is
  refused before anything is written. It never touches `settings.json` or
  `.claude.json`.
- Project scope (default) uses `<git top level>/.claude`; `--scope user` uses
  `~/.claude`; `--target-dir` is the exact directory.
- **Nothing is loaded automatically.** Load the fragment explicitly with
  `claude --settings <file>`, or merge its three arrays by hand into the
  matching `permissions.allow`, `permissions.ask` and `permissions.deny` arrays
  of your own `settings.json`: keep your other keys, avoid duplicates and
  remove stale entries from earlier fragments. Managed settings and project
  trust can still override or gate it.
- Mapping: command prefixes become `Bash(<prefix> *)`; paths become `Read` and
  `Edit` entries (no `Write(path)` is emitted, but a bare `Write` can be
  emitted for an explicit tool selector); domains become
  `WebFetch(domain:<host>)`; tool names are emitted as written, with one
  grouped spelling reminder for names outside the documented built-ins.
  Paths are not resolved on disk; spaces and Unicode letters are kept.
  Parenthesized MCP rules are skipped in settings per the official
  permissions docs and never emitted; exact `mcp__<server>__<tool>` names and
  the explicit `mcp__<server>__*` and `mcp__<server>__<prefix>*` forms are,
  and a bare `mcp__<server>` is not expanded. Deny and ask entries also accept
  a tool-name glob such as `mcp__*`. Path anchors: `//` is an OS-absolute
  path, `~/` is home and a single `/` is relative to the settings source; a
  Windows drive path `C:\x` becomes `//c/x`, and relative roots are resolved
  against the directory of the config file. The generator never emits the
  single-slash form, nor `Read(*)` or `Edit(*)` (a star-only file-tool entry
  can equal the bare tool name before v2.1.317).
- Broad roots, interpreter allows, and whole-tree or MCP wildcard allows are
  emitted as written, each kind with one grouped reminder in the report. See
  the guide's Known limitations section for the remaining gaps.
- Claude Code evaluates `deny` > `ask` > `allow` (upstream, not verified
  here); overlapping entries are never merged or widened, and an `allow`
  entry covers the whole native tool call.
- **Optional autonomy mode.** The boolean `--autonomy` flag is an opt-in
  (default off), and a TOML `mode` still applies. With the flag, the
  generator prints one independent settings JSON with the `allow`, `ask` and
  `deny` arrays plus optional keys, the same file as the fragment. Load it
  with one `--settings`; the autonomy keys apply only to that generated file.
  Do not add `bypassPermissions` by hand to project or local settings (the
  docs say it is ignored there). Only `--apply` writes it. `strict` keeps the
  original rules with no native mode override. Without the
  flag, output is unchanged (BASE), except that `presets` names from
  `tools/permission_presets.py` (`readonly_git`, `common_build`) add allow
  entries. Builds and tests may run project code. Details, official key
  links and the three required R4 pending items (the synthetic runtime check
  is pending, with no prompt count):
  [adapter guide](docs/adapters_claude_code.md#autonomy-mode).
  - `normal`: `permissions.defaultMode` `acceptEdits`, `sandbox.enabled` and
    `sandbox.autoAllowBashIfSandboxed` true, `workspaces` as
    `additionalDirectories` and `sandbox.filesystem.allowWrite`, and
    `network.allowed_domains` as `sandbox.network.allowedDomains`; `ask`
    entries that translate are preserved. Windows drive roots go only to
    `additionalDirectories` (`allowWrite` syntax unverified).
  - `full`: `bypassPermissions` with empty `allow` and `ask` arrays;
    `always_deny` and protections are preserved. The sandbox stays enabled
    with protection, kept for the shell guard; it bounds `full`, but built-in
    exceptions and merged settings can still exempt tools. No fallback is
    generated.
  - Control plane: `Edit(path)` (never `Write(path)`) plus sandbox
    `denyWrite` under declared roots, the generation cwd and the actual TOML.
    macOS gets wildcards; Linux/WSL2 has a glob limit and gets only the
    literals `.claude/settings.json` and `.claude/settings.local.json` and
    the `.codex/rules` directory. This native protection covers only part of
    hard rule 1; it does not enforce the policy. It is not
    complete shell protection (unsupported platform, excluded
    commands, MCP and hooks, arbitrary installation target). Opt out with
    `[autonomy] protect_control_plane = false`; a warning appears once.
  - `auto` is explicitly refused: its classifier is not a human.
  - Unsupported effect-level gates are reported, including `external_message`
    and `payment` without matchers and exact human confirmation.
- Without `--autonomy`, no sandbox keys are generated; optional sandbox setup
  is manual, via the linked official docs. The sandbox, if enabled, applies to shell commands such
  as `Bash` and their subprocesses, not to the built-in file and web tools, MCP
  tools or hooks. Loaded rules that apply may feed its configuration: scoped
  `WebFetch` domains its network list, `Read` and `Edit` denies its file
  restrictions, and `Edit` allows its writable paths; some rules can be
  ignored depending on their settings source and managed policy. The report
  flags possible widening by such `allow` entries once, in a
  `WARNING: sandbox scope:` line.
- Whether an `ask` entry prompts depends on the permission mode. In `dontAsk`,
  calls that would prompt are denied: a denial, not an approval and not a
  timeout.
- Rules in the `allow` array have no automatic expiry, so they are not suitable
  for learned expiry and learned rules are not emitted; `ask` and `deny` entries
  are not allow rules. A universal expiry for the
  interactive human approval prompt is unverified. Mode semantics, categories,
  temp classification and learning stay advisory.

## Status / Roadmap

Available now: the core policy, the templates, the self-checks, the Codex
adapter and the Claude Code adapter (generators and installers).

Planned:

- An adaptation example for Hermes Agent.
- A reusable skill.

## Limitations

- Rule text and skills are soft guardrails, not an OS security boundary.
- The `strict` double confirmation relies on the agent following rule text.
- There is no guarantee of zero confirmations.
- A file sandbox that grants write access cannot distinguish normal edits
  from malicious deletions.

See the [threat model](docs/threat_model.md) for details.

## Self-checks

Requires Python 3.11 or later; the checks use only the standard library, with
no third-party packages. From the repository root:

```sh
python3 tests/check_public_files.py
python3 -m unittest discover -s tests -p "*_test.py"
```

These check the public documents and the example configuration (privacy
scan, template schema and required wording). They do not test runtime
enforcement.

## License

[MIT](LICENSE)
