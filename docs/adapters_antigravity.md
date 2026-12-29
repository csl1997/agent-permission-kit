# Antigravity adapter (CLI generator, installer and manual guide)

Google Antigravity only. This adapter translates `agent-permission.toml` into
a standalone Antigravity CLI JSON settings fragment
(`agent-permission-kit.antigravity.settings.json`) for explicit session loading
via `agy --settings <file>` or manual merge into
`~/.gemini/antigravity-cli/settings.json`, alongside the shared
[rule block](../templates/rule_block.md) and [POLICY.md](../policy/POLICY.md).
The Antigravity App GUI remains manual.

Requirements: Python 3.11 or later, standard library only.

## Status and verification

CLI checks on 2026-12-25 covered Antigravity CLI (`agy`) `1.6.4` on Linux x86_64
and macOS, and the public documentation and schema
(`https://antigravity.google/schemas/v1/settings.json`).
The desktop results below come from a separate isolated test on macOS.

| Item | Status | Evidence / scope |
| --- | --- | --- |
| `agy --version`, `--help`, `--settings` flag | verified offline (`agy 1.6.4`) | `agy --version` returned `1.6.4`; `--settings` accepts an inline JSON object or file path for one session only, never saved. |
| Offline config validation via `agy --server --settings <file\|json> -p hi` (and `--no-server`) | verified offline (`agy 1.6.4`) | Rejected malformed JSON, unknown keys (including `"$schema"`), and invalid `agentMode`/`toolPermission`/`enableTerminalSandbox` values before starting a session or authenticating; accepted generated fragments (`agentMode`, `toolPermission`, `enableTerminalSandbox`, `permissions`). `~/.gemini/antigravity-cli/settings.json` on disk accepted `"$schema"` before authentication. |
| Malformed strings inside `permissions.{allow,ask,deny}` | verified caveat (`agy 1.6.4`) | `agy --settings` did not reject invalid rule strings (`bad_action(foo)`, `command()`, `command (git)`), matching the schema note that unparseable rules are silently ignored. `tools/generate_antigravity.py` validates every emitted `action(target)` entry strictly. |
| Rule frontmatter & hooks manifest via `agy plugin validate --strict --json` | verified offline (`agy 1.6.4`) | Accepted `rules/*.md` with `trigger: always_on` and `hooks.json` with `PreToolUse` / `PostToolUse`; rejected camelCase `trigger: alwaysOn` and ignored unknown `PermissionRequest` event (supported events: `SessionStart`, `PreInvocation`, `PostInvocation`, `Stop`, `PreToolUse`, `PostToolUse`). |
| `tests/generate_antigravity_test.py` automated suite | verified (Linux x86_64 & macOS, `agy 1.6.4`) | 11/11 test methods passed on both Linux x86_64 and macOS against `agy 1.6.4`. |
| `.agents/rules/agent-permission.md` (`trigger: always_on`) auto-loading | verified (authenticated runtime, macOS `agy 1.6.4`) | Rule file auto-loaded and took effect; the agent accurately restated and followed all three hard rules. |
| `agy --settings` with `--autonomy` fragment (`mode = "normal"`) for `command(...)` rules | verified (authenticated runtime, macOS `agy 1.6.4`) | `command(...)` `allow` ran without prompting; with soft rules isolated, `command(...)` `deny` was hard-rejected by the platform (`Matches user-configured deny rule`); `command(...)` `ask` triggered the native CLI confirmation prompt and stopped execution when refused. |
| Control-plane `write_file(...)` deny on `agent-permission.toml` | verified (authenticated runtime, macOS `agy 1.6.4`) | Hard-blocked file-write tool edits to `agent-permission.toml` despite an affirmative chat reply. |
| Runtime enforcement of `mcp(...)` and `read_url(...)` / `execute_url(...)` sandbox egress allowlist | **pending** | Not tested in a signed-in session. |
| Sandbox coverage against shell commands bypassing `write_file(...)` to edit control-plane files | **pending** | Not tested across shell/sandbox routes. |
| `Project` and `Shared` permission scope storage paths and cross-scope merge precedence | **pending** | Documented in `/permissions`, but disk paths and cross-scope override behavior are not documented or runtime-tested. |
| Runtime activation order of `.agents/rules/agent-permission.md` with `AGENTS.md` and `GEMINI.md` | **pending** | Documented as cumulative; interaction order not runtime-tested. |
| Desktop App rule block in `~/.gemini/GEMINI.md` | verified (macOS Antigravity App `2.43.1`) | The block took effect without restarting the App. In `normal` mode, routine work proceeded and the agent stopped to ask in chat before `rm` and `git push` in the isolated repository. |
| CLI settings and desktop terminal prompts | verified (macOS Antigravity App `2.43.1`) | In the isolated desktop test, `~/.gemini/antigravity-cli/settings.json` did not trigger a native confirmation dialog in the App's sandboxed terminal. The `agy` CLI uses this file. |
| App GUI preset switching, Remote Agents permissions and full prompt benchmarks | **pending** | The isolated desktop test did not cover these cases. |

## Hard rule 1 applies here too

Any change to permission settings, including the App permission preset and
project overrides, the CLI `settings.json`, the generated fragment,
`.agents/rules/agent-permission.md` and `agent-permission.toml`, needs the
human's direct approval of that specific change on the spot, after seeing its
full diff (for a settings screen, the exact old and new values). This holds in
every mode, including `full`. After such approval the agent or a tool may write
exactly the approved change; anything beyond it needs a new approval. Never
list permission changes under `always_allow` in `agent-permission.toml`. See
[POLICY.md section 3](../policy/POLICY.md#3-hard-rules).

## 1. Create the policy file and install the CLI settings fragment

### Step 0: Copy `agent-permission.toml` into your target repository

Copy `<kit>/templates/agent-permission.example.toml` to `agent-permission.toml`
at the root of your target Git repository (where `<kit>` is this repository),
and change `workspaces` from `["~/project"]` to `["."]` so relative path rules
and control-plane protection anchor to that repository.

### Preview and install the fragment

Run `install_antigravity.py` from your target repository root:

```sh
python3 -B <kit>/tools/install_antigravity.py --config agent-permission.toml --autonomy
```

- **With or without `--autonomy`:** omit `--autonomy` to emit only the
  `permissions` arrays (`allow` / `ask` / `deny`); add `--autonomy` (most
  users want this) to also emit `agentMode: "accept-edits"`, `toolPermission`,
  `enableTerminalSandbox`, and control-plane `write_file(...)` deny rules for
  `normal` / `full` (see [section 3](#3-autonomy-mode---autonomy-opt-in)).
- Or run through `tools/sync.py`:

  ```sh
  python3 -B <kit>/tools/sync.py --config agent-permission.toml --target antigravity --autonomy
  ```

- If you only want to print the JSON fragment and coverage report to stdout
  without targeting a file, run `python3 -B <kit>/tools/generate_antigravity.py --config agent-permission.toml` (with optional `--autonomy`).
- The default is a preview and writes nothing. Add `--verbose` for the full
  advisory list.
- After seeing the complete JSON fragment (or full diff against an existing
  fragment) and directly approving the exact change (hard rule 1), rerun the
  same command with `--apply`.
- `--apply` writes only `agent-permission-kit.antigravity.settings.json` (mode
  `0600`, timestamped `.bak` on differing existing file, atomic replace,
  byte-for-byte readback). It never reads or edits
  `~/.gemini/antigravity-cli/settings.json`.

### Scope and target directory

| Choice | Target directory |
| --- | --- |
| `--scope project` (default) | `<git top level>/.agents` |
| `--scope user` | `~/.gemini/antigravity-cli` |
| `--target-dir DIR` | exact `DIR` (overrides `--scope`) |

### Verify offline and load the fragment

To verify offline that `agy` parses the generated fragment (without signing in
or sending a prompt):

```sh
agy --server --settings <path/to/agent-permission-kit.antigravity.settings.json> -p hi
```

If it prints `Error: --server is only supported for interactive local sessions`
with **no `--settings` error**, the fragment passed `agy`'s JSON, key, and
value validation.

Antigravity does not auto-load `agent-permission-kit.antigravity.settings.json`.
Prefer loading it explicitly for a session without touching your global
`settings.json` (`--apply` prints this command with the exact path):

```sh
agy --settings <path/to/agent-permission-kit.antigravity.settings.json>
```

Or merge `permissions.allow`, `permissions.ask` and `permissions.deny` (and any
`--autonomy` keys) into `~/.gemini/antigravity-cli/settings.json` by hand,
entry by entry, keeping your existing rules and removing stale kit entries
after reviewing the full diff (hard rule 1).

## 2. Translation rules

Every emitted rule is validated against Antigravity's strict `action(target)`
syntax (no space before `(`, nonempty target, no control characters or nested
parentheses, no accidental `regex:` command prefix).

| `agent-permission.toml` selector | Antigravity rule | Notes |
| --- | --- | --- |
| `command_prefixes` | `command(<tokens>)` | Safe literal ASCII/word tokens only; built-in `delete_non_temp` and `git_push` prefixes emit `ask` in `strict`/`normal` unless covered by a translatable owner `always_allow` prefix. |
| `network.allowed_domains` & `always_allow.domains` | `read_url(<host>)` (`allow`) | Documented as feeding the terminal sandbox outbound allowlist when sandbox is enabled. `execute_url` is not auto-allowed. |
| `always_deny.domains` & category `matchers.domains` | `read_url(<host>)`, `execute_url(<host>)` (`deny` / `ask`) | Exact DNS hosts only; `deny` beats `allow`. |
| `tools` (`mcp__<server>__<tool>`, `mcp__<server>__*`, `<server>/<tool>`, `<server>/*`) | `mcp(<server>/<tool>)` or `mcp(<server>/*)` | `mcp__*` is accepted only in `deny` or `ask` (`mcp(*)`). Bare `mcp__<server>` and non-MCP names are omitted and reported. |
| `paths` (glob-free exact file or directory paths) | `read_file(<path>)`, `write_file(<path>)` | Relative paths anchor to supported workspace roots. Paths with globs (`*`, `?`, `[]`, `{}`) are omitted and reported as `not translated:` (use a plain directory path without `/**` to match recursively). |
| `categories`, `learned_rules`, `presets` | Not emitted | Report-only or Claude Code only (`presets` validated for cross-platform configs). |

**[Network mode](../policy/POLICY.md#network-access).** `allowlist` adds
`read_url` grants, except in unprotected `full` with `--autonomy`. The
[CLI permission guide](https://antigravity.google/docs/permissions/?tab=cli)
describes sandboxed commands as having no outbound access by default.
Grants can also cover subdomains. Neither `unrestricted` nor `offline` adds
a network switch. The former may still face sandbox blocks and the latter
cannot prevent existing grants or out-of-sandbox access. URL denies do
not guarantee terminal isolation. Runtime verification is pending.

- `unsandboxed(...)` is never emitted (business/enterprise only; ignored with a
  warning on personal accounts).
- `hooks` is never emitted into `settings.json` (deprecated in schema; CLI
  reads hooks only from `.agents/hooks.json` or `~/.gemini/config/hooks.json`).
- `"$schema"` is omitted from the generated fragment because `agy 1.6.4
  --settings` rejects `"$schema"` as an unknown setting; when merging into
  `~/.gemini/antigravity-cli/settings.json` on disk, you may keep `"$schema":
  "https://antigravity.google/schemas/v1/settings.json"` there for editor
  autocomplete.
- Precedence is `deny > ask > allow`; identical entries collapse to the
  strictest decision.

## 3. Autonomy mode (`--autonomy`, opt-in)

Without `--autonomy`, the fragment contains only `permissions`.
With `--autonomy`:

| TOML `mode` | Generated keys | Control-plane `write_file` deny rules |
| --- | --- | --- |
| `strict` | None beyond `permissions` | None |
| `normal` | `agentMode: "accept-edits"`, `toolPermission: "proceed-in-sandbox"`, `enableTerminalSandbox: true` | Added by default (`[autonomy] protect_control_plane = true`) |
| `full` (default protected) | `agentMode: "accept-edits"`, `toolPermission: "always-proceed"`, `enableTerminalSandbox: true` | Added; keeps `deny` and `read_url` allowlist for sandbox, drops other allows and asks |
| `full` (`protect_control_plane = false`) | `agentMode: "accept-edits"`, `toolPermission: "always-proceed"`, `enableTerminalSandbox: false` | Removed (warned once); keeps `deny` only |

- **No `agentMode: "auto"`:** `agentMode = "auto"` is never generated and
  explicit `"auto"` requests are refused, because AI-evaluated approval is not
  human approval (hard rule 2).
- **`[autonomy] protect_instruction_files = false`:** removes generated
  `write_file` deny rules for `AGENTS.md`, `GEMINI.md` and `CLAUDE.md` while
  keeping `.agents/rules/agent-permission.md`, `agent-permission.toml`,
  `.agents/hooks.json` and settings paths protected (when
  `protect_control_plane = true`).
- **Write-protection limits:** `write_file(...)` deny rules were verified on
  macOS `agy 1.6.4` to block file-write tool edits to `agent-permission.toml`,
  while sandbox coverage against shell commands modifying control-plane files
  remains pending.

## 4. Add the rule file (soft guardrail)

At the repository root, create `.agents/rules/agent-permission.md` by hand
([rules](https://antigravity.google/docs/rules/)). Begin with YAML frontmatter:

```yaml
---
trigger: always_on
description: Agent permission policy and hard rules
---
```

Below the frontmatter, paste the [rule block](../templates/rule_block.md) and
note where `agent-permission.toml` lives. Antigravity does not load or enforce
`agent-permission.toml` natively.

- Antigravity scans only immediate `.md` children under `.agents/rules/` (flat
  scan). Single-file limit is 24 KB; aggregate always-on/global rules share a
  20,000-token budget (including `description` provides fallback context if
  demoted).
- This rule file is cumulative with `AGENTS.md` and `GEMINI.md`.
- Hard rule 3 (the end-of-task list of automatically allowed dangerous
  operations) is a rule-text obligation for the agent; the generator and
  installer do not implement it.

## 5. App permission preset (manual GUI)

In the desktop App, the agent's questions came from the rule text in
`~/.gemini/GEMINI.md`. For native enforcement, the App relies on its built-in
terminal sandbox and `Settings > Permissions`. Review presets in the UI:

- Global: `Settings > Permissions > Permission Preset` (`This Computer` when
  Remote Agents are available).
- Per project: `Settings > Projects` (overrides global or keeps `Inherit Global`).
- Remote Agents: `Settings > Permissions > Remote` (defaults to Turbo and does
  not support Auto).

The documented presets for App versions 2.39.0+ (including 2.43.0) are `Request
Review` (sandboxed when available; asks outside), `Auto` (AI-evaluated outside
sandbox — not mapped by this kit due to hard rule 2), and `Turbo` (sandbox
disabled, permissive defaults). Explicit `allow`, `ask` and `deny` rules layer
on top with `Deny > Ask > Allow`.

## 6. Native prompts and hooks notes

- **Native prompts vs rule-text asks:** follows
  [POLICY.md section 6](../policy/POLICY.md#6-modes) and
  [section 8](../policy/POLICY.md#8-approval-workflow). A single native prompt
  never supplies both rounds of `strict`, and a native refusal stops the
  operation.
- **Lifecycle hooks:** Antigravity supports `SessionStart`, `PreInvocation`,
  `PostInvocation`, `PreToolUse`, `PostToolUse` and `Stop` in
  `.agents/hooks.json` or `~/.gemini/config/hooks.json` (not `PermissionRequest`
  and not inside `settings.json`). User/workspace hooks fail open on error or
  timeout, and hook output never counts as human approval (hard rule 2).

## References

Checked on 2026-12-25 (`agy 1.6.4`):

- [Permissions](https://antigravity.google/docs/permissions/)
- [Settings](https://antigravity.google/docs/settings/)
- [CLI reference](https://antigravity.google/docs/cli/reference/)
- [CLI `/permissions` command](https://antigravity.google/docs/cli/commands/permissions/)
- [Settings schema](https://antigravity.google/schemas/v1/settings.json)
- [Rules](https://antigravity.google/docs/rules/)
- [MCP](https://antigravity.google/docs/mcp/)
- [Hooks](https://antigravity.google/docs/hooks/)

Check these pages for current Antigravity behavior.
