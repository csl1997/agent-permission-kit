# Codex adapter

English | see the paired summary in [README.zh-CN.md](../README.zh-CN.md)

This adapter translates the descriptive `agent-permission.toml` into the parts
of Codex configuration that can be enforced by Codex itself: command rules
(`.rules` file) and a permission profile snippet. It is a best-effort
translation, not a port of the core policy ([policy/POLICY.md](../policy/POLICY.md)).
Large parts of the policy stay advisory; see [Non-enforcement gaps](#non-enforcement-gaps).

The generator follows what you write: `full`, broad workspace roots,
interpreter allows and removed categories are translated as written, with a
consequence stated once in the report. It refuses only path forms that are
ambiguous or unsafe as paths (control characters, `..`, alternate data
streams). The three hard rules of [POLICY.md section 3](../policy/POLICY.md#3-hard-rules)
stay rule text: in particular, the generators do not implement the
end-of-task list of automatic allows (hard rule 3); the agent does.

Requirements: Python 3.11 or later, standard library only.

## Status and verification

- Target: `codex-cli 0.160.1`. The 2026-12-07 real-session check ran on the
  newer `codex-cli 0.172.0`; see [Real-session results
  (R4)](#real-session-results-r4).
- Verified: `codex --version` returned `codex-cli 0.160.1`; a generated
  normal-mode sample was accepted by `codex execpolicy check`, which returned
  the JSON decision `prompt` with `matchedPrefix` `[git, push]`; an installer
  `--apply` into a temporary directory was verified byte for byte.
- Real-session check on 2026-12-07 (`codex-cli 0.172.0`, run by the owner in
  fresh temporary repositories): the generated
  rules file and the profile config layer loaded (`/status` showed the profile
  `agent_permission_kit`, workspace, `Ask for approval`); `prompt` rules fired
  for `rm` and `git push`; the unsandboxed `:danger-full-access` profile
  started without error and `/status` showed `Full Access`; the read-only
  control-plane entries blocked an edit of `CLAUDE.md`.
- On 2026-12-13, a generated `forbidden` rule blocked a harmless test command
  in `workspace, never` and Full Access on `0.172.0`, and in Full Access on
  `0.177.4`. See [Real-session results](#real-session-results-r4).
- **Still unverified:** project-scope rules after trust, profile versus legacy
  sandbox settings, and network domain limits. Rows marked **pending** below
  are not yet checked; the owner updates the table with evidence (command,
  date, output).

| Item | Status | Evidence |
| --- | --- | --- |
| `prefix_rule(pattern = [...], decision = "...")` lines are accepted by `codex-cli 0.160.1` | verified for one sample | `codex execpolicy check` on a generated normal-mode sample: decision `prompt`, `matchedPrefix` `[git, push]` |
| Decision names `allow`, `prompt`, `forbidden` and the overlap behavior behave as described below | partly verified | `codex execpolicy check` on the generated normal-mode rules, 2026-12-07 (`0.172.0`): `git push` and `rm` gave `prompt`, `git reset --hard` gave `forbidden`, `git status` and `python3 -m unittest` matched nothing. In a real session `prompt` fired for `rm` and `git push`. On 2026-12-13, `forbidden` blocked `echo DENYTEST` in the workspace profile (`0.172.0`) and Full Access (`0.172.0` and `0.177.4`). Native `allow` and overlapping rules remain untested in a session |
| Profile snippet keys (`default_permissions`, `[permissions.<name>]`, `extends`, `workspace_roots`, `network`, `network.domains`, `[features] network_proxy`) are accepted | partly verified | 2026-12-07 (`0.172.0`): the generated `normal` and `full` config layers (`default_permissions`, `extends`, `workspace_roots`, `network.enabled`, filesystem `read` entries, `approval_policy`) were accepted and `/status` showed the profile; `network.domains` and `[features] network_proxy` were not exercised |
| Rules file is loaded from the project rules directory after trust | pending | |
| Rules file is loaded from the user rules directory | verified for the isolated test | 2026-12-13 (`0.172.0`): the test rule was placed only in the isolated `$CODEX_HOME/rules/` directory. Codex rejected the matching command in the workspace session. |
| Profile and legacy sandbox settings are mutually exclusive as described below | pending | |
| Network domain limits apply as described below | pending | |

Official references (check these first; they, not this document, define Codex
behavior):

- [Basic configuration](https://developers.openai.com/codex/config-basic)
- [Agent approvals and security](https://developers.openai.com/codex/agent-approvals-security.md)
- [Rules](https://developers.openai.com/codex/rules.md)
- [Permissions](https://learn.chatgpt.com/docs/permissions.md)

## What it produces

`tools/generate_codex.py` reads `agent-permission.toml` and prints three
blocks to standard output. It writes nothing.

1. **RULES**: the full text of `agent_permission_kit.rules`, a list of
   `prefix_rule(pattern = [...], decision = "...")` lines.
2. **TOML SNIPPET**: a permission profile named `agent_permission_kit` for you
   to merge into your own `config.toml` by hand.
3. **COVERAGE REPORT**: the mode, rule counts, warnings, conflicts, every
   selector that was not translated, learned-rule status and the fixed list of
   advisory gaps. By default the fixed advisory list is replaced by one
   closing `summary:` line: the number of command rules emitted into the
   generated rules file and the number of TOML settings in the final TOML
   snippet (neither is a count of rules verified active at runtime),
   the number of literal `not translated:` diagnostics (other omissions keep
   their own lines and are not in this count), and how many advisory notes
   were hidden. A TOML setting is one `key = value` line of the snippet as
   printed, after any `--autonomy` changes: support keys such as
   `default_permissions`, `features.network_proxy`, `extends` and
   `network.enabled` count, while table headers, comments and blank lines do
   not. The diagnostic count is not a total of omitted items. Every other line,
   including all `WARNING:`, `conflict:`, `not translated:`, mode and
   `autonomy:` lines, is printed unchanged. Add `--verbose` to the generator or
   the installer to print the full advisory list as before; the rules, the TOML
   snippet, standard error and any written bytes are the same either way.

The generator prints the complete output, so you can review everything before
anything is installed. Diagnostics name fields and indexes, never raw input
values.

`tools/install_codex.py` previews and installs only the rules file
`agent_permission_kit.rules`, plus, with `--autonomy`, the independent file
`agent-permission-kit.config.toml` (see [Autonomy mode](#autonomy-mode-opt-in)).
It never reads or writes `config.toml` or any other rules file.

## Use from the target repository

Run both tools from the repository you want to protect (the target repo), and
refer to the tools by their path in this kit. Below, `<kit>` is the directory
where you cloned this kit (or the paths as they appear in this repository:
`tools/generate_codex.py` and `tools/install_codex.py`).

Both tools default `--config` to `./agent-permission.toml`, the file in the
current directory. The examples pass it explicitly; a different path works the
same way. Create the file first by copying
[templates/agent-permission.example.toml](../templates/agent-permission.example.toml)
and editing it.

### 1. Generate and review

```sh
cd <target-repo>
python3 -B <kit>/tools/generate_codex.py --config agent-permission.toml
```

`-B` stops Python from writing bytecode (the tools also set
`sys.dont_write_bytecode`), so running them leaves no `__pycache__` in the kit.

Read the coverage report before going further. In particular look at
`WARNING:` lines, `conflict:` lines and `not translated:` lines. Warnings are
also written to standard error.

### 2. Preview the install

```sh
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml
```

The default is a preview. It prints the target path, whether the file is a new
file, unchanged or differs, a unified diff, the TOML snippet and the coverage
report, and writes nothing.

### 3. Apply (needs your direct approval)

```sh
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --apply
```

`--apply` changes permission settings, so hard rule 1 (POLICY.md section 3)
applies: an agent runs it only after you have seen the full diff (the
preview prints it) and personally approved that specific change on the
spot. Without that approval, the agent drafts the command and you run it.
With the default `--autonomy` control-plane protection, you also perform
approved writes to the protected files yourself for now (see
[Relation to the core policy](#relation-to-the-core-policy)).

`--apply` writes only `agent_permission_kit.rules` in the chosen rules
directory:

- Missing directories are created. Symlinks, reparse points, special files
  and files with multiple hard links in the path or at the target are refused.
- If an existing, different file is present, a timestamped
  `agent_permission_kit.rules.<UTC timestamp>.bak` copy is written first (mode
  `0600`) and read back to verify it. An identical file is a no-op.
- The new content is written to a temporary file in the same directory and
  atomically moved into place.
- **Verification:** the installed file is read back and must match the
  generated rules byte for byte; otherwise the tool reports failure. This
  verifies the file on disk, not that Codex accepts or enforces it.

The rules directory must be owned by you. The checks above are not a defense
against a hostile process writing in that directory at the same time.

### 4. Merge the profile, trust and restart

The installer prints the TOML snippet but never touches `config.toml`. After
installing:

1. Review the rules file.
2. Merge the snippet into your own `config.toml` by hand (see
   [Profile merge](#profile-merge-beta)); avoid duplicate keys.
3. For project scope, mark the project as trusted in Codex; check the official
   docs above for how trust gates project-level configuration and rules.
4. Restart Codex so it reloads rules and configuration.

## Scope and target directory

| Choice | Rules directory |
| --- | --- |
| `--scope project` (default) | `<git top level of the current directory>/.codex/rules`, found by running `git rev-parse --show-toplevel` from the current directory |
| `--scope user` | `~/.codex/rules` |
| `--target-dir DIR` | exactly `DIR`; overrides `--scope` |

- `--target-dir` is the exact rules directory, not a parent. The file is
  written as `DIR/agent_permission_kit.rules`. Use it when your Codex home is
  not `~/.codex`, for example `--target-dir <your-codex-home>/rules`.
- Project scope needs `git` and a work tree; otherwise the tool stops with an
  error and suggests `--scope user` or `--target-dir`.
- Paths containing `.` or `..` components or control characters are refused.

```sh
# user scope
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --scope user
# non-default Codex home
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --target-dir <your-codex-home>/rules
```

## Translation

Only `command_prefixes` become Codex rules. For each prefix the generator
emits one `prefix_rule`:

| Source | Decision |
| --- | --- |
| `always_deny.command_prefixes` | `forbidden` |
| `always_allow.command_prefixes` | `allow` |
| Built-in `delete_non_temp`: `rm`, `rmdir`, `unlink`, `git clean`, `git rm` (not in `full`) | `prompt` |
| Built-in `git_push`: `git push` (not in `full`) | `prompt` |
| `command_prefixes` in any category's `matchers` (not in `full`) | `prompt` |

The built-in rows are defaults. They apply only when that category ID is
present in your `dangerous_categories`; if you delete or omit `delete_non_temp`
or `git_push`, its default `prompt` rules are not emitted. This is a
compatibility change: earlier versions required all four built-in IDs. Add the
ID back to restore the previous rules. `external_message` and `payment` have no
built-in command prefix, so they are advisory unless you add matchers.

In `strict` and `normal` the emitted rules are identical. In `full` no mode
gate exists, so no `prompt` rules are emitted; without `--autonomy`,
`always_deny` and `always_allow` prefixes are still emitted. With `--autonomy`
in `full`, `always_allow` prefixes are handled differently; see
[Autonomy mode](#autonomy-mode-opt-in).

### Engine priorities and differences from core

Codex applies the most restrictive decision when several rules match a
command: `forbidden` > `prompt` > `allow`. The generator applies the same
order when two entries share an identical prefix, and reports each such
conflict.

This differs from the core policy:

- Core decides per effect with `always_deny` > `always_allow` > mode. An
  `always_allow` match on a dangerous effect skips only the extra mode
  confirmations. In the adapter, a built-in default `prompt` prefix that an
  owner `always_allow` prefix fully covers (same or shorter token prefix) is
  not emitted, so your allow wins, and the report says so. An explicit
  `always_deny` prefix and explicit category matchers are never skipped: an
  identical prefix in a category matcher and in `always_allow` resolves to
  `prompt` (strictest wins), and a narrower allow cannot remove a broader
  `prompt`. This is not parity with core.
- Matching is on leading command tokens only. A `git push` rule does not match
  `git -C dir push`, an alias or a shell wrapper (`sh -c "git push"`).
- Codex rules decide a whole command. They do not enumerate other effects of
  the command (paths, hosts) the way core does.
- Commands with no matching rule follow your sandbox and approval settings;
  this file is not a default-deny allowlist.

Overlap reporting is limited to command prefixes. A `conflict: overlap:` line
appears only when an `always_allow` prefix that is emitted as `allow` is
narrower than an emitted `prompt` prefix (for example, allow `git push origin`
while `git push` prompts). An allow broader than an explicit category matcher,
and overlaps among paths, tools or domains, are not reported.

### Interpreter and code-execution prefixes

Both generators share one list (`CODE_EXEC` in `tools/_common.py`) of
leading command names that can run arbitrary code: `python`, `python3` (and
versioned `python3.N`), `py`, `node`, `bash`, `sh`, `zsh`, `npx`, `uv run`,
`make`, `perl`, `ruby`, `deno`, `bun`, `pwsh`, `powershell`, `php`, `lua` and
`env`. The first token is compared by its base name, case-insensitively and
without `.exe`.

When an `always_allow.command_prefixes` entry that ends up as `allow` starts
with, or would cover, one of these, the report adds one consolidated
`WARNING: high risk: arbitrary code execution:` line at the top, naming each
entry by index. The rule is still emitted. A stricter emitted rule that
covers the whole overlap (for example `always_deny` of `uv run` next to an
allow of `uv`) removes that entry from the warning; a narrower one does not.
Set top-level `acknowledge_code_exec = true` in your TOML to silence only this
line. There is no `--quiet-acknowledged` option.

### Warning: `allow` runs outside the sandbox

A rule with decision `allow` lets Codex run the matching command **outside the
sandbox without a prompt**, and permission profiles do not apply to it. Each
`always_allow` command prefix is therefore a significant grant, much broader
than "skip the extra confirmation" in core. The generator and installer print
a `WARNING` whenever `allow` rules exist. The rules are still emitted as you
wrote them. See the
[approvals and security](https://developers.openai.com/codex/agent-approvals-security.md)
and [rules](https://developers.openai.com/codex/rules.md) pages.

### Learned rules

`learned_rules` are **never emitted**:

- Codex rules express command prefixes, not exact argv, so `match = "exact"`
  (the default) cannot be expressed. Emitting it as a prefix would widen it.
- Codex rules have no automatic expiry, so even `match = "prefix"` entries are
  not emitted: a permanent rule would defeat the TTL that `expires` provides.
- The report lists each entry as ignored (invalid or missing field; `expires`
  must be an unquoted offset date-time), expired (now >= `expires`), or valid
  but report-only.

If you want a command allowed without a prompt in Codex, write it yourself as
an `always_allow` prefix and accept the `allow` warning above.

## Profile merge (beta)

The TOML snippet defines a permission profile and selects it:

```toml
default_permissions = "agent_permission_kit"

[permissions.agent_permission_kit]
extends = ":workspace"

[permissions.agent_permission_kit.workspace_roots]
"~/project" = true

[permissions.agent_permission_kit.network]
enabled = false
```

(Illustrative shape; the real snippet follows your configuration. When the
native domain table is nonempty, the snippet also adds
`[features] network_proxy = true` and a `network.domains` table of exact hosts;
see [Profile path and proxy domain limits](#profile-path-and-proxy-domain-limits).)

- **Beta and manual.** Permission profiles are treated as beta. Merge the
  snippet yourself into your `config.toml`; the installer never edits it.
  Avoid duplicate keys (for example an existing `default_permissions`).
- **Top-level selector first.** `default_permissions` is a top-level key. Put
  it before the first `[table]` header of `config.toml`; after a table header
  it would belong to that table.
- **No dual legacy output.** The snippet never emits legacy sandbox settings
  (such as `sandbox_mode`) next to the profile.
- **Profile and legacy settings are mutually exclusive.** Use either the
  profile or the legacy sandbox settings (such as `sandbox_mode`), not both.
  Check the [config](https://developers.openai.com/codex/config-basic) and
  [permissions](https://learn.chatgpt.com/docs/permissions.md) docs for your
  version before choosing. Verification pending (see the table above).
- The profile extends `:workspace`, which keeps Codex's own runtime roots,
  temp roots and protections; the roots you list add to them.

### Profile path and proxy domain limits

- Absolute roots (`~/...`, `/...`, or a drive path) are written to
  `workspace_roots` as given.
- Relative roots are resolved lexically against the config file's directory
  (not the working directory; symlinks are not resolved) and written as that
  absolute path; a root of `"."` means that directory itself. The report
  states this basis once per root.
- Broad roots such as `/`, `~/` or a drive root are written as given. The
  report adds one `WARNING: broad workspace root:` line near the top: the
  sandbox may then allow writes anywhere beneath that root.
- Path-safety refusals stay: roots with control characters, `.` or `..`
  components, alternate data stream syntax, `~user` forms, or backslashes in
  a relative root on a non-Windows host are errors.
- `paths` selectors in `always_allow`, `always_deny` and category matchers are
  not translated (glob, precedence and per-effect semantics differ).
- Domains must be exact hosts: no wildcards, schemes, ports, paths or IP
  addresses.
- `network.allowed_domains` and `always_allow.domains` both become `allow`
  entries in the profile's domain table (sandboxed commands only); the report
  lists each added `always_allow.domains` host by index.
- `always_deny.domains` overlays `deny` entries and wins over an allow of the
  same host; the report names each host that is both allowed and denied.
- The `network_proxy` feature and the `network.domains` table are emitted
  whenever the native domain table is nonempty, including a deny-only table.
- `network.enabled` is `true` only if at least one host is `allow`; otherwise
  (including no domains or a deny-only table) it is `false`, so omitted network
  fields stay offline, without `--autonomy` and in `normal`. The one exception
  is protected full under `--autonomy` with no network policy at all; see
  [Per mode](#per-mode).
- Network limits apply only to commands that run in the sandbox. Commands
  allowed by an `allow` rule run outside it. Domain matchers inside dangerous
  categories are not enforceable.

## Autonomy mode (opt-in)

`--autonomy` is accepted by both tools. Without it nothing below applies and
the output is unchanged. Everything here is a generated translation for you to
review and merge by hand; none of it has been shown to load or enforce under a
running Codex (see [Real-session results](#real-session-results-r4)).

### What the installer writes

```sh
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --autonomy          # preview
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --autonomy --apply  # hard rule 1
```

- The default is still a preview and writes nothing. The preview shows two
  diffs: `DIFF` (rules file) and `CONFIG DIFF` (config layer file).
- `--autonomy --apply` writes a second, independent file with the fixed name
  `agent-permission-kit.config.toml` in the same directory as
  `agent_permission_kit.rules`. Its content is the TOML snippet. Each file gets
  its own timestamped backup of a differing file, atomic replace and
  byte-for-byte readback.
- Both targets are checked (links, special files, hard links, encoding, size)
  before either is written. The pair is not atomic: if the second file fails
  after the first was written, the error says which file was already installed;
  nothing is rolled back.
- The `--config` input may not be the same file as either output; the run is
  refused. Both actual output paths are passed to the generator and added to
  the protected paths.
- Codex does not read this file from the rules directory. The installer never
  edits `config.toml` or activates a config layer.

### Per mode

| Mode | Generated keys |
| --- | --- |
| `strict` | Comment-only. No sandbox, approval, root or domain keys; nothing is claimed as active. |
| `normal` | `approval_policy = "on-request"`, `approvals_reviewer = "user"`, the existing profile, plus read-only entries for the control plane. |
| `full` (default, control-plane protection on) | Protected full: the existing workspace profile (your roots and network settings), `approval_policy = "never"`, `approvals_reviewer = "user"`, plus native read-only entries for the control plane. Commands stay in the workspace sandbox. Network: see the three cases below. |
| `full` with `[autonomy] protect_control_plane = false` and explicit network settings | The workspace profile is still kept with `approval_policy = "never"`, so network access is not silently widened; no read-only entries. |
| `full` with `[autonomy] protect_control_plane = false` and no explicit network settings | Unsandboxed full: `default_permissions = ":danger-full-access"`, `approval_policy = "never"`, `approvals_reviewer = "user"`. Unrestricted filesystem writes and network access; workspace roots and network domains are not applied. |

"Explicit network settings" means a `network.allowed_domains` key or an
`always_allow.domains` key is present, **including an empty list**, or any
`always_deny` domain exists. So the raw template, edited only to
`mode = "full"`, stays protected and offline: protection is on by default and
its `allowed_domains = []` keeps the workspace profile with network disabled.
Only the combination of the opt-out and no explicit network settings goes
unsandboxed; the report states that consequence once (commands run outside the
sandbox and can modify the control-plane files).

Network in sandboxed full. Natively, `permissions.<name>.network.enabled` is
a boolean and `features.network_proxy` is off by default (Configuration
reference); the domain table applies through that proxy. The exception to the
offline default is the first case:

- **Fields omitted** (protected full, no explicit network settings): the
  profile gets `network.enabled = true` with no `[features] network_proxy`
  key and no `network.domains` table, and no proxy override. Sandboxed
  commands get direct outbound network, unless an existing base config layer
  or a managed policy already enables the network proxy, in which case that
  proxy still applies. Runtime unverified.
- **Offline** (an explicit key with no effective allowed host: an empty
  `allowed_domains` or `always_allow.domains`, a deny-only table, or every
  allowed host also denied): `network.enabled = false`; a deny-only table
  still emits the proxy feature and `deny` entries.
- **Allowlist** (at least one usable exact host from `allowed_domains` or
  `always_allow.domains`): `[features] network_proxy = true`,
  `network.enabled = true` and the generated `network.domains` allowlist. The
  report keeps the per-host lines and deny-wins notes.

`approval_policy = "never"` means Codex never asks. Per the `codex --help`
text for `-a` in `codex-cli 0.172.0`: "Never ask for user approval. Execution
failures are immediately returned to the model." In protected full, a command
that the sandbox blocks (for example a write to a read-only control-plane
entry or an unlisted host) fails and the failure goes back to the model; no
prompt is shown. Sandbox and approval are independent settings: `never` does
not remove the sandbox, as the "Common sandbox and approval combinations"
table (including read-only with `never`) on the approvals page shows.

- The reviewer is forced to `user` in every non-strict mode. Automatic
  approval review (`auto_review`, `guardian_subagent`,
  `approvals_reviewer = "auto_review"`) is rejected in the input TOML. Do not
  pass Codex's `--approve-for-me`, which overrides the human reviewer.
- In unsandboxed full, `always_allow` command prefixes are ignored (counted
  in the report) and only `forbidden` rules are emitted.
- In sandboxed full (protected, or opted out with explicit network settings),
  an `always_allow` prefix is emitted as `allow` only if listed in
  `codex_allow_outside_sandbox` (below); prefixes fully covered by an
  `always_deny` prefix are dropped because `forbidden` wins anyway.
- `presets` are validated but never become `allow` rules.

### Per-prefix exception: `codex_allow_outside_sandbox`

A native `allow` rule runs the command outside the sandbox (Rules,
"Understand rule fields"). In sandboxed full that would bypass the sandbox
the owner kept, so the generator does not emit `always_allow` prefixes there
by default. `codex_allow_outside_sandbox` is a top-level field of
`agent-permission.toml` (a kit field, not a native Codex key) for the owner's
explicit, per-prefix choice:

```toml
codex_allow_outside_sandbox = [["example-tool", "sync"]]

[always_allow]
command_prefixes = [["example-tool", "sync"]]
```

- Each entry must exactly match an `always_allow.command_prefixes` entry
  (same tokens; not a shorter or longer prefix); otherwise the run fails with
  an error naming the index. It is an exact subset; there are no defaults.
- A listed prefix is emitted as `allow` in sandboxed full. Matching commands
  then run outside the sandbox without a prompt: the network and
  control-plane restrictions of the profile no longer apply to them (or to
  what they start). The remaining limits are preserved for every other
  command, and a matching `forbidden` rule still wins (strictest decision:
  `forbidden` > `prompt` > `allow`).
- Unlisted `always_allow` prefixes are not emitted; they are reported once in
  a single `conflict:` line. Matching commands get no `allow` rule and are
  attempted under the kept sandbox policy without approval; execution is not
  guaranteed, since the sandbox may block their writes or network access.
  Resolve it by removing the `always_allow` entry, or, after review,
  explicitly listing the exact prefix in `codex_allow_outside_sandbox`.
- In other modes and in unsandboxed full the field is validated and has no
  effect; the report says so.
- This is not the global opt-out. `protect_control_plane = false` changes the
  whole profile; `codex_allow_outside_sandbox` only lifts the sandbox for the
  listed prefixes.

### Relation to the core policy

In [POLICY.md](../policy/POLICY.md) `full` removes only the mode gate:
dangerous-category confirmations are no longer requested. It does not remove
the separate resource-scope checks (workspace roots, unlisted hosts) or the
structural rule that permission settings change only after the human has
seen the full diff and directly approved that specific change on the spot
(hard rule 1).
The generated keys follow that: protected full keeps roots, network and
control-plane read-only entries. The opt-outs above
(`protect_control_plane = false`, `codex_allow_outside_sandbox`) disable
native safety only; they do not lift the agent's behavioral duties under the
policy text, including hard rule 1.
- Control-plane protection adds read-only entries for `agent-permission.toml`,
  `AGENTS.md`, `CLAUDE.md`, `.claude/settings.json`,
  `.claude/settings.local.json`, `.codex/rules` and `.codex/config.toml`
  under the workspace roots, plus the absolute paths of both output files, the
  config file and `$CODEX_HOME/config.toml` and `rules`. Absolute paths
  containing glob characters or control characters are reported as
  unrepresentable and not emitted.
- The default `--autonomy` protection is intended to block ordinary agent
  file tools and sandboxed commands from writing these control-plane files,
  so that an agent cannot bypass the approval hard rule 1 requires; for now
  the human performs approved writes to them, and later an independent
  approval tool running outside the sandbox could do so after live human
  confirmation (a possible design, not a current feature). The gaps under
  [Limits](#limits) still apply, and runtime enforcement is pending.
- `[autonomy] protect_control_plane = false` removes these entries. The report
  warns once and names the consequence: sandboxed commands can then modify
  those files.
- The optional bool `[autonomy] protect_instruction_files` (default `true`) is
  active only with `--autonomy` in `normal` and `full`. An explicit `false`
  removes this kit’s generated write protection (read-only entries) from
  `AGENTS.md` and `CLAUDE.md`, including any permission rule block left in
  them; the other control-plane entries remain. Codex has no standalone instruction
  rules file to protect instead: per the official
  [AGENTS.md guide](https://developers.openai.com/codex/guides/agents-md) and
  [rules](https://developers.openai.com/codex/rules) pages (checked
  2026-12-08), instructions are discovered from `AGENTS.override.md`, then
  `AGENTS.md`, then configured fallback filenames, and `.codex/rules/` accepts
  command `.rules` files, not instructions. This is documented, not
  runtime-tested. Keep the default, or choose yourself which files to protect
  and where to place the block. `protect_control_plane = false` wins and
  removes all generated control-plane entries. Either way, changes to actual
  permission material, including a permission rule block that stays in
  `AGENTS.md` or `CLAUDE.md`, still require the owner's live, direct approval
  of the full diff (hard rule 1). The new snippet only omits the two `read`
  entries: if you merged an earlier snippet into `config.toml`, merging by key
  keeps the entries already there, so remove the ones this kit generated
  yourself; leave read-only entries you added on your own.

### Limits

- **No protection in unsandboxed full.** `:danger-full-access` has no
  filesystem rules, so the control plane cannot be protected; the report says
  so. It is reached only by the opt-out without explicit network settings.
- **Read-only entries cover sandboxed commands only.** Commands allowed by an
  `allow` rule or approved to run outside the sandbox are not constrained by
  them, and editors or other tools are not covered. Entries are exact paths.
- **Settings wildcards.** Other Claude settings files (a wildcard such as
  `.claude/settings*.json`) are not covered. The v0.172.0 profile compiler does
  not support arbitrary write-protection globs with `read` access; `deny`
  globs also deny reads. Only exact standard settings files are emitted.
- **Sandboxed full.** Control-plane protection, or explicit network settings
  after the opt-out, keep the workspace profile instead of
  `:danger-full-access`; the report gives the reason. Its enforcement under a
  running Codex is only partly verified (see [Real-session results](#real-session-results-r4)).
- A strict config emits no profile, so workspace roots and domains in it are
  reported as not applied.

### Activation (manual)

- Copy or merge the generated file into a config layer yourself, for example
  `$CODEX_HOME/<name>.config.toml`, which Codex layers on top of the base user
  config when started with `--profile <name>` (`-p`), or merge it into your
  `config.toml`.
- Remove legacy sandbox keys (`sandbox_mode` and similar) across all layers;
  they are mutually exclusive with a permission profile.
- Rules trust is separate: the rules file is loaded only from a trusted
  project or the user rules directory.
- Related CLI flags: `-a` (`--ask-for-approval`) accepts `on-request` or
  `never` as used here; `-s` (`--sandbox`) accepts the legacy names
  `read-only`, `workspace-write` or `danger-full-access`, not colon-prefixed
  profile names such as `:danger-full-access`. `codex execpolicy check` only
  matches rules against an argv; it does not run commands or show runtime
  behavior.

### Real-session results (R4)

Run by the owner on 2026-12-07 with `codex-cli 0.172.0`, in temporary
repositories. One run per check, one model;
these are observations, not guarantees.

1. **Verified:** a sandboxed `rm` produces a native prompt under the
   generated `prompt` rule (`normal`, `/status`: profile
   `agent_permission_kit`, workspace, `Ask for approval`). `git push` also
   prompted, and after approval it succeeded in pushing to a local remote.
2. **Verified:** the unsandboxed full snippet's `default_permissions =
   ":danger-full-access"` starts without error and `/status` shows `Full
   Access`.
3. **Inconclusive on December 7.** The agent declined before making a tool
   call. See the December 13 follow-up below for the native `forbidden` test.
4. **Partly verified:** read-only control-plane entries. In `normal`, an
   edit of `CLAUDE.md` was blocked ("blocked by the filesystem permissions")
   and the file was unchanged. Protected `full` under `never`, and a
   `codex_allow_outside_sandbox` prefix running outside the sandbox, were not
   exercised. Pending.
5. **Not exercised:** protected `full` network cases (fields omitted, explicit
   empty list, allowlist). Pending; nothing here is claimed as verified.
6. **Observation:** in `full` (`approval_policy = "never"`, no `prompt` rules
   generated), `rm` ran without any prompt. In `normal`, the control-plane
   protection also stops the agent from updating `AGENTS.md`/`CLAUDE.md` on
   request, which is friction for the usual case. This is a historical
   baseline with instruction-file protection enabled (the default). The
   separate switch `[autonomy] protect_instruction_files` now exists (see
   [Relation to the core policy](#relation-to-the-core-policy)); the changed
   runtime behavior with `false` has not been tested.

**Follow-up on 2026-12-13.** The two test profiles used separate Codex homes
and the same generated `forbidden` prefix rule. Each run made two separate
tool calls. The control printed `CONTROL`. Codex rejected the second call
before process creation and identified the forbidden prefix.

| Codex CLI | Active permissions | Mode evidence | `echo CONTROL` | `echo DENYTEST` |
| --- | --- | --- | --- | --- |
| `0.172.0` | `agent_permission_kit (workspace, never)` | Recorded `/status` | Ran | Blocked |
| `0.172.0` | Full Access | Confirmed by the tester | Ran | Blocked |
| `0.177.4` | Full Access | Recorded `/status` after upgrading | Ran | Blocked |

These observations cover the exact command prefix in the listed sessions.
The workspace profile was not retested on `0.177.4`. The December 7
benchmark counts in the README are unchanged.

### References for this section

Syntax checked against `codex-cli 0.172.0` help and official pages fetched
with `curl -sL`. `codex execpolicy --help` describes `check` as “Check
execpolicy files against a command”; this is not a session test.

- [Permissions](https://developers.openai.com/codex/permissions.md): “Define and
  select a profile” and “Extend a profile” (`default_permissions`, `:workspace`,
  `:danger-full-access`, `extends`, and incompatibility with `sandbox_mode`);
  “Filesystem permissions” (`workspace_roots`, `filesystem`, `:workspace_roots`,
  literal `read`); and “Network permissions” (`features.network_proxy`,
  `network.enabled`, `network.domains`; checked at lines 346-378 of the
  fetched `permissions.md`).
- [Rules](https://developers.openai.com/codex/rules.md): "Understand rule
  fields" (an `allow` decision runs out of the sandbox, universally; the
  strictest decision wins: `forbidden` > `prompt` > `allow`).
- [Agent approvals and security](https://developers.openai.com/codex/agent-approvals-security.md):
  “Sandbox and approvals” (`approval_policy`), “Common sandbox and approval
  combinations” (sandbox independent of approval, including read-only with
  `never`), “Protected paths in writable
  roots” (inherited workspace safeguards), and “Automatic approval reviews”
  (`approvals_reviewer`: `user` and `auto_review`).
- [Configuration reference](https://developers.openai.com/codex/config-reference.md)
  (`approval_policy`; `permissions.<name>.network.enabled`, a boolean; and
  `features.network_proxy`, off by default).
- `codex --help` (`codex-cli 0.172.0`): `--config` takes TOML overrides;
  `-a never` "Never ask for user approval. Execution failures are immediately
  returned to the model"; `-s` takes legacy sandbox names. This is help text,
  not a runtime check.
- [Configuration schema](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/config.schema.json)
  and [permission-profile compiler](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/src/config/permissions.rs)
  at tag `rust-v0.172.0`.

## Non-enforcement gaps

The generator lists these in every verbose coverage report. Treat each as
advisory, that is, a soft guardrail relying on the agent following rule text
(`templates/rule_block.md`) and not on Codex. Without `--verbose` the report
counts them in its `summary:` line instead of printing them; they still apply.

- Mode semantics: `strict`'s two confirmations and `normal`'s single approval
  are advisory. Codex only shows its own native prompt for `prompt` rules.
- Approval context, counts, `approval_timeout_seconds` and
  `notify.on_timeout` are not configured here.
- Learning (`enabled`, `categories_opt_in`, `categories_excluded`,
  `suggestion_ttl_days`) is not enforced.
- Temp classification (`temp_file_patterns`, "created in this task") is not
  translated. Delete prefixes prompt even for temp files, and other deletion
  routes (editors, scripts, `mv`, `find -delete`) are not covered. A sandbox
  that grants write access cannot distinguish a normal edit from a deletion in
  writable directories.
- `git_push` matches only the argv prefix `["git", "push"]`.
- `paths`, `tools` and `categories` selectors, and domain matchers of
  categories, are not translated.
- There is no default-deny command allowlist.
- Other tool integrations (MCP servers, browser, web search, editors, other
  agents) are not covered by command rules.
- The end-of-task list of dangerous operations allowed automatically (hard
  rule 3) is rule text for the agent; the generator and installer do not
  produce it.
- The original target was `0.160.1`. Real-session tests covered `0.172.0`
  and a Full Access prefix check on `0.177.4`. Project scope, legacy-sandbox
  exclusivity and network domain limits remain unverified.
- Conflicts resolve as `forbidden` > `prompt` > `allow`, not core precedence.

As in the core policy, none of this is an OS security boundary beyond what the
Codex sandbox itself provides, and no mode guarantees zero confirmations. See
the [threat model](threat_model.md).

## Known limitations

These are known gaps of the autonomy output. They are documented, not fixed;
review rated them medium or low because they only appear in unusual setups.

- **Profile activated by name.** If you activate the generated profile with
  `--profile <name>`, Codex loads `$CODEX_HOME/<name>.config.toml`. The
  generator and installer protect the staged files they write, but not that
  final activation file. This only matters if you deliberately make a
  workspace root that contains the Codex home (for example your whole home
  directory) writable. Keep the Codex home outside every workspace root, or
  protect that file yourself.
- **Directory names with wildcard characters.** If an absolute destination or
  workspace path contains `*`, `?` or `[`, the control-plane protection entry
  for that path is omitted and reported rather than escaped.
- **Non-standard Claude settings names.** The protection lists
  `.claude/settings.json` and `.claude/settings.local.json`; other
  `settings*.json` names are not covered because no arbitrary write-protection
  glob is generated.
- **Repeated consequence text.** When protection is switched off and `full`
  runs unsandboxed, the consequences are stated in two report lines.
- **Sandbox overview wording.** The short overview of `full` does not repeat
  the explicit `always_allow` exception; the later section does.
- **Runtime behavior.** See [Real-session results](#real-session-results-r4)
  for the observed `prompt` and `forbidden` decisions and remaining gaps.
  The benchmark prompt counts are in the README.

## Troubleshooting

- `error: config: ...`: the config is missing, not a regular file (symlinks are
  not followed), over 1 MiB, or not valid UTF-8 TOML.
- `error: ...` naming a field and index: fix that field; values are never
  echoed.
- `project scope: not inside a Git work tree`: run from the target repo, or use
  `--scope user` or `--target-dir`.
- `refusing symlink ...`: the rules directory path or file is a link or has
  multiple hard links; use a directory you own.
