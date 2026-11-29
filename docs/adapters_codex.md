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

- Target: `codex-cli 0.160.1`.
- Verified: `codex --version` returned `codex-cli 0.160.1`; a generated
  normal-mode sample was accepted by `codex execpolicy check`, which returned
  the JSON decision `prompt` with `matchedPrefix` `[git, push]`; an installer
  `--apply` into a temporary directory was verified byte for byte.
- **Still unverified:** TOML/profile activation and sandbox runtime. Nothing
  here has been shown to load or enforce the profile under a running Codex.
- The remaining table rows are **pending**. The owner updates the table below
  with evidence (command, date, output) after checking against a real install.

| Item | Status | Evidence |
| --- | --- | --- |
| `prefix_rule(pattern = [...], decision = "...")` lines are accepted by `codex-cli 0.160.1` | verified for one sample | `codex execpolicy check` on a generated normal-mode sample: decision `prompt`, `matchedPrefix` `[git, push]` |
| Decision names `allow`, `prompt`, `forbidden` and the overlap behavior behave as described below | pending | |
| Profile snippet keys (`default_permissions`, `[permissions.<name>]`, `extends`, `workspace_roots`, `network`, `network.domains`, `[features] network_proxy`) are accepted | pending | |
| Rules file is loaded from the project rules directory after trust | pending | |
| Rules file is loaded from the user rules directory | pending | |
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
   advisory gaps.

The generator prints the complete output, so you can review everything before
anything is installed. Diagnostics name fields and indexes, never raw input
values.

`tools/install_codex.py` previews and installs only the rules file
`agent_permission_kit.rules`. It never reads or writes `config.toml` or any
other rules file.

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

### 3. Apply (owner only)

```sh
python3 -B <kit>/tools/install_codex.py --config agent-permission.toml --apply
```

Run `--apply` yourself. The policy forbids an agent from editing rule files or
enforcement settings to change its own permissions (POLICY.md section 3); an
agent may only draft the command for you.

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
gate exists, so no `prompt` rules are emitted; `always_deny` and `always_allow`
prefixes are still emitted.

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

Both generators share one list (`CODE_EXEC` in `tools/generate_codex.py`) of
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
  (including no domains or a deny-only table) it is `false`.
- Network limits apply only to commands that run in the sandbox. Commands
  allowed by an `allow` rule run outside it. Domain matchers inside dangerous
  categories are not enforceable.

## Non-enforcement gaps

The generator lists these in every coverage report. Treat each as advisory,
that is, a soft guardrail relying on the agent following rule text
(`templates/rule_block.md`) and not on Codex.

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
- Compatibility is provisional: only one generated normal-mode sample was
  accepted by `codex execpolicy check` on `codex-cli 0.160.1`; TOML/profile
  activation and sandbox runtime remain unverified.
- Conflicts resolve as `forbidden` > `prompt` > `allow`, not core precedence.

As in the core policy, none of this is an OS security boundary beyond what the
Codex sandbox itself provides, and no mode guarantees zero confirmations. See
the [threat model](threat_model.md).

## Troubleshooting

- `error: config: ...`: the config is missing, not a regular file (symlinks are
  not followed), over 1 MiB, or not valid UTF-8 TOML.
- `error: ...` naming a field and index: fix that field; values are never
  echoed.
- `project scope: not inside a Git work tree`: run from the target repo, or use
  `--scope user` or `--target-dir`.
- `refusing symlink ...`: the rules directory path or file is a link or has
  multiple hard links; use a directory you own.
