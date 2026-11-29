# Claude Code adapter

English | see the paired summary in [README.zh-CN.md](../README.zh-CN.md)

This adapter translates the descriptive `agent-permission.toml` into a Claude
Code permissions fragment: the `allow`, `ask` and `deny` arrays that belong
under `permissions` in a Claude Code settings file. It is a best-effort
translation, not a port of the core policy ([policy/POLICY.md](../policy/POLICY.md)).
Large parts of the policy stay advisory; see [Non-enforcement gaps](#non-enforcement-gaps).

Requirements: Python 3.11 or later, standard library only.

## Status and verification

- Target: Claude Code `2.1.311`.
- Verified:
  - `claude --version` returned `2.1.311 (Claude Code)`.
  - `claude --help` lists `--settings <file-or-json>`, described as a path to a
    settings JSON file or a JSON string to load additional settings from.
  - Initial baseline: the full test suite was 144 tests (108 existing, 36 new)
    with zero skips, under Python 3.15.2. The tests run the tools against fake
    configurations in temporary directories and use no Claude Code CLI, model
    or network; they are not Claude Code runtime validation.
  - The example configuration was previewed and applied in a temporary
    directory, including byte-for-byte readback of the installed file.
- **Still unverified:** no runtime acceptance. No Claude Code run has accepted,
  loaded or enforced a generated fragment, and the version-specific behavior of
  `Read(*)` and `Edit(*)` has not been tested. The rows below are **pending**; the owner
  updates the table with evidence (command, date, output) after checking
  against a real install.

| Item | Status | Evidence |
| --- | --- | --- |
| `claude --help` documents `--settings <file-or-json>` | verified | `claude --help` on `2.1.311 (Claude Code)` |
| A generated fragment is accepted when loaded with `--settings` | pending | |
| Entries from the fragment are enforced as described below | pending | |
| Precedence `deny` > `ask` > `allow` across overlapping entries | pending (documented upstream) | |
| Path anchors `//`, `~/` and `/` resolve as described below | pending (documented upstream) | |
| `Read(*)` and `Edit(*)` behavior by version (the generator never emits them) | pending | |
| Behavior under managed settings and project trust | pending | |
| `dontAsk` mode denies calls that would prompt (a denial, not an approval or a timeout) | pending (documented upstream) | |
| Parenthesized MCP rules are skipped in settings | pending (documented upstream) | |
| Loaded permission rules feed an enabled sandbox as described in [Sandbox](#sandbox-dontask-and-expiry) | pending (documented upstream) | |
| Universal expiry (TTL) of the interactive human approval prompt | not verified | |

Official references (check these first; they, not this document, define Claude
Code behavior):

- [Permissions](https://code.claude.com/docs/en/permissions)
- [Settings](https://code.claude.com/docs/en/settings)
- [Sandboxing](https://code.claude.com/docs/en/sandboxing)
- [CLI reference](https://code.claude.com/docs/en/cli-reference)
- [Permission modes](https://code.claude.com/docs/en/permission-modes)

## What it produces

`tools/generate_claude_code.py` reads `agent-permission.toml` and prints two
blocks to standard output. It writes nothing.

1. **JSON SNIPPET**: an object `{"permissions": {"allow": [...], "ask": [...], "deny": [...]}}`
   with sorted entries, for you to merge by hand or load explicitly.
2. **COVERAGE REPORT**: the mode, entry counts, warnings, conflicts, every
   selector that was not translated, learned-rule status and the fixed list of
   advisory gaps.

The generator reads only the `.toml` file you name. It refuses a config path
inside any `.claude` location or naming a settings or account file
(`settings.json`, `settings.local.json`, `.claude.json`, `.credentials.json`),
and it never reads your Claude Code settings or account files. Diagnostics name
fields and indexes, never raw input values. A selector that cannot be written
safely is reported by index and omitted, never widened.

`tools/install_claude_code.py` previews and installs only the fragment file
`agent-permission-kit.settings.json`. It never reads or writes `settings.json`,
`.claude.json` or any other Claude Code file.

## Use from the target repository

Run both tools from the repository you want to protect (the target repo), and
refer to the tools by their path in this kit. Below, `<kit>` is the directory
where you cloned this kit.

Both tools default `--config` to `./agent-permission.toml`. Create the file
first by copying
[templates/agent-permission.example.toml](../templates/agent-permission.example.toml)
and editing it.

### 1. Generate and review

```sh
cd <target-repo>
python3 -B <kit>/tools/generate_claude_code.py --config agent-permission.toml
```

Read the coverage report before going further. In particular look at
`WARNING:` lines, `conflict:` lines and `not translated:` lines. The generic
`allow` warning is also written to standard error; the `WARNING: sandbox scope:`
line (see [Sandbox](#sandbox-dontask-and-expiry)) appears only in the report.

### 2. Preview the install

```sh
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml
```

The default is a preview. It prints the target path, whether the file is a new
file, unchanged or differs (by byte comparison only), the JSON snippet and the
coverage report, and writes nothing.

### 3. Apply (owner only)

```sh
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --apply
```

Run `--apply` yourself. The policy forbids an agent from editing rule files or
enforcement settings to change its own permissions (POLICY.md section 3); an
agent may only draft the command for you. The installer prints the same
reminder.

`--apply` writes only `agent-permission-kit.settings.json` in the chosen
directory:

- Missing directories are created. Symlinks, reparse points, special files
  and files with multiple hard links in the path or at the target are refused.
- If an existing, different file is present, a timestamped
  `agent-permission-kit.settings.json.<UTC timestamp>.bak` copy of its raw
  bytes is written first (mode `0600`) and read back to verify it. An
  identical file is a no-op.
- The new content goes to an owner-only temporary file in the same directory
  and is atomically moved into place; a new file is mode `0600`.
- **Size limit:** a generated fragment larger than the shared readback limit
  (1 MiB) is refused before any directory, backup or file is written, in
  preview and in apply, because it could not be read back for verification.
- **Verification:** the installed file is read back and must match the
  generated fragment byte for byte, also when it was unchanged; otherwise the
  tool reports failure. This verifies the file on disk, not that Claude Code
  accepts, loads or enforces it.

The target directory must be owned by you. The checks above are not a defense
against a hostile process writing in that directory at the same time.

## Scope and target directory

| Choice | Directory |
| --- | --- |
| `--scope project` (default) | `<git top level of the current directory>/.claude`, found by running `git rev-parse --show-toplevel` from the current directory |
| `--scope user` | `~/.claude` |
| `--target-dir DIR` | exactly `DIR`; overrides `--scope` |

- `--target-dir` is the exact directory, not a parent. The file is written as
  `DIR/agent-permission-kit.settings.json`. The tools do not read
  `CLAUDE_CONFIG_DIR`; use `--target-dir` if your Claude Code configuration
  directory is not `~/.claude`.
- Project scope needs `git` and a work tree; otherwise the tool stops with an
  error and suggests `--scope user` or `--target-dir`.
- Paths containing `.` or `..` components or control characters are refused,
  and so is a target path that names a settings or account file.

```sh
# user scope
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --scope user
# exact directory
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --target-dir <your-dir>
```

## Loading the fragment

**Nothing is loaded automatically.** `agent-permission-kit.settings.json` is
not a settings file name that Claude Code reads on its own, and the installer
never edits one that it does read. Choose one of two manual routes, both run by
you.

### Option A: load explicitly with `--settings`

`claude --help` on `2.1.311` lists `--settings <file-or-json>`: a path to a
settings JSON file, or a JSON string, to load additional settings from.

```sh
claude --settings <path-to>/agent-permission-kit.settings.json
```

Per the [settings](https://code.claude.com/docs/en/settings) page, `--settings`
loads the additional settings for that session. Check the [CLI reference](https://code.claude.com/docs/en/cli-reference)
and [settings](https://code.claude.com/docs/en/settings) pages for how the
additional settings combine with your other scopes in your version. A path
anchored with a single `/` would be read relative to the file's parent
directory; the generator never emits that form (see [Path anchors](#path-anchors)).

### Option B: merge by hand into your own settings

Merge the three arrays into the matching `permissions.allow`,
`permissions.ask` and `permissions.deny` arrays of your own settings file:
`<repo>/.claude/settings.json` for a project, or `~/.claude/settings.json` for
all your projects. Local-only settings go in `settings.local.json`. See the
[settings](https://code.claude.com/docs/en/settings) page for the scopes.

When you merge:

- Edit the JSON as a structured document, not as text. Keep every other key
  (`env`, `hooks`, `model`, other `permissions` keys such as
  `defaultMode` or `additionalDirectories`, and your own entries) exactly as it
  was.
- Add each generated entry to the array of the same name; skip an entry that is
  already present so the arrays hold no duplicates.
- **Remove stale entries.** The tool does not track what you merged before.
  When you regenerate, first remove the entries of the previous generated
  fragment (the installer keeps a `.bak` copy of a replaced file) that the new
  fragment no longer contains, for example after you deleted an
  `always_allow` prefix. Otherwise an old `allow` entry keeps granting access.
  Leave your own unrelated entries alone.
- Review the result before you start Claude Code, and keep a copy of the file
  you started from.

### Managed settings and trust

- Managed (organization) settings are set by an administrator and, per the
  official documentation, take precedence over user and project settings. A
  managed `deny` cannot be lifted by a fragment you load, and a managed
  restriction on where permission rules may come from can ignore your entries
  entirely.
- Project settings come from a repository that you may not have written;
  Claude Code gates some project configuration behind a workspace trust
  decision. Check the official documentation for what trust gates in your
  version. This adapter does not set or read trust.
- Whichever route you choose, confirm with `/permissions` inside Claude Code
  that the entries you expect are present and where they came from.

## Translation

### Mapping and coverage

| Source | Result |
| --- | --- |
| `always_deny.command_prefixes` | `deny` entry `Bash(<prefix> *)` |
| `always_allow.command_prefixes` | `allow` entry `Bash(<prefix> *)` |
| Built-in `delete_non_temp`: `rm`, `rmdir`, `unlink`, `git clean`, `git rm` (not in `full`) | `ask` entries `Bash(<prefix> *)` |
| Built-in `git_push`: `git push` (not in `full`) | `ask` entry `Bash(git push *)` |
| `command_prefixes` in any category's `matchers` (not in `full`) | `ask` entries `Bash(<prefix> *)` |
| `paths` in `always_deny`, `always_allow` and matchers (matchers not in `full`) | `deny`, `allow` or `ask` entries `Read(<path>)` and `Edit(<path>)`; never `Write(<path>)` |
| `domains` | `WebFetch(domain:<host>)` for an exact valid DNS domain |
| `tools` | the bare tool name, for `Bash`, `Read`, `Edit`, `Write`, `WebFetch`, `WebSearch` or a canonical `mcp__<server>__<tool>` name |
| `always_allow.categories`, `always_deny.categories`, `external_message`, `payment` (without matchers) | not translated; reported |
| `workspaces` | only anchors root-relative path selectors; not enforced as a boundary |
| `network.allowed_domains` | report-only; not enforced |
| `learned_rules` | never emitted; each entry is reported |

Details:

- A prefix becomes an argument pattern ending in ` *`. Tokens may use only
  ASCII letters, digits and `_ . / = -`. A prefix with any other token (spaces,
  quotes, shell punctuation, wildcards, non-ASCII text) is omitted and
  reported, never widened.
- Path selectors accept only safe ASCII glob components. Selectors that are
  negations (`!`), Windows paths, ambiguous anchors, traversal (`.` or `..`),
  empty components, or a bare wildcard that would grant a whole tree are
  omitted and reported. A root-relative selector is anchored to each supported
  workspace root; if none can be anchored it is omitted.
- Domains must be exact hosts: no wildcards, schemes, ports, paths or IP
  addresses. For how `WebFetch(domain:...)` entries interact with an enabled
  sandbox, see [Sandbox](#sandbox-dontask-and-expiry).
- MCP entries are exact, canonical tool names only: no wildcards, parameters
  or server-wide entries. Per the official permissions docs, parenthesized MCP
  rules are skipped in settings, so the generator never emits them.
- Paths are not resolved on disk: no symlink, existence or realpath check is
  made, and selectors are translated as text only.
- An emitted `Read` or `Edit` entry does not name `Write(path)`, but a bare
  `Write` is emitted when you list it as an explicit tool selector.
- In `strict` and `normal` the emitted entries are identical. In `full` no mode
  gate exists, so no `ask` entries are emitted; `always_deny` and
  `always_allow` entries are still emitted.

### Path anchors

Claude Code path patterns use these anchors (see the
[permissions](https://code.claude.com/docs/en/permissions) page; resolution
here is pending verification):

| Prefix | Meaning |
| --- | --- |
| `//path` | absolute path on the file system |
| `~/path` | relative to your home directory |
| `/path` | relative to the settings source: the project root (the primary working directory) for project settings, the user `.claude` directory for user settings, and the parent directory of the file for a settings file given on the command line |

The generator translates a configured `~/project` root and `~/x` selectors as
`~/...`, and an OS-absolute `/abs/x` as `//abs/x`. **It never emits the
single-slash source-relative form**, so no entry depends on which settings
source it is loaded from. Roots in other forms (relative, drive letters,
backslashes, unsafe characters) are not anchored, and the selectors that
depended on them are omitted and reported.

### `Read(*)` and `Edit(*)` are never emitted

A star-only file-tool entry such as `Read(*)` or `Edit(*)` can, before Claude
Code `2.1.317`, be equivalent to the bare tool name and so allow every use of
the tool. The generator never emits them: a path pattern with no concrete
component is rejected as a bare wildcard. This adapter has not tested the
behavior by version.

### Native precedence and differences from core

Claude Code evaluates `deny` first, then `ask`, then `allow`, and the first
match decides (documented upstream, not verified here). The generator keeps
overlapping patterns as independent entries and never merges, narrows or
widens them, so a broad `deny` or `ask` overrides a narrower `allow`. Only
exactly identical entries are collapsed, strongest first (`deny` > `ask` >
`allow`), and each such conflict is reported.

This differs from the core policy:

- Core decides per effect with `always_deny` > `always_allow` > mode. An
  `always_allow` match on a dangerous effect skips only the extra mode
  confirmations. In the adapter an identical entry that is both allowed and
  dangerous resolves to `ask`, not `allow`, but a different, broader pattern
  can still resolve differently. This is not parity with core.
- An `allow` entry acts on the entire native tool call, not per effect, so it
  can cover effects the matcher did not name. The generator and installer print
  a `WARNING` whenever `allow` entries exist.
- Bash matching is on the leading command text only. `Bash(git push *)` is not
  guaranteed to match `git -C dir push`, an alias, a wrapper, or a compound or
  generated command.
- Calls with no matching entry follow your permission mode and other settings;
  these entries are not a default-deny allowlist.

### Sandbox, `dontAsk` and expiry

- **Sandbox.** Permission rules and Claude Code's sandbox are separate layers
  that interact (see
  [sandboxing: permission rules](https://code.claude.com/docs/en/sandboxing#permission-rules)):
  - The sandbox, if you enable it, applies to shell commands such as `Bash` and
    their subprocesses. It does not cover the built-in file and web tools, MCP
    tools or hooks. Current upstream documentation may cover other shell tools
    too; check it for your version.
  - Permission rules govern tool calls. Per the
    [permissions](https://code.claude.com/docs/en/permissions#read-and-edit)
    page, `Read` and `Edit` deny rules also apply to recognizable `Bash` file
    commands, but tool rules alone are not an OS boundary.
  - With the sandbox enabled, paths and domains from loaded permission rules
    are merged with the sandbox settings into the final sandbox
    configuration: `WebFetch(domain:...)` allow and deny rules feed its
    network domain list, `Read` and `Edit` deny rules feed its file
    restrictions, and `Edit` allow rules contribute writable paths. Some
    allow rules can be ignored depending on their settings source and managed
    policy. A bare `WebFetch` entry names no domain (see
    [permissions](https://code.claude.com/docs/en/permissions#allow-or-deny-every-fetch)).
  - When the final `allow` array holds `WebFetch(domain:...)` or `Edit(...)`
    entries, the coverage report adds one `WARNING: sandbox scope:` line that
    names the applicable entry types.
  - The adapter generates no sandbox keys. Enabling and configuring the
    sandbox is optional and manual: follow the
    [sandboxing](https://code.claude.com/docs/en/sandboxing) and
    [settings](https://code.claude.com/docs/en/settings) pages.
- **`dontAsk`.** In the `dontAsk` permission mode, calls that would prompt are
  denied. This is a denial, not an approval and not a timeout. Whether an `ask`
  entry prompts at all depends on the permission mode; in `dontAsk` it acts as a
  denial. See [permission modes](https://code.claude.com/docs/en/permission-modes).
- **Expiry.** Two different things must not be mixed up. An entry in the
  `allow` array is a permanent standing allow rule with no expiry, so it is not
  suitable for a learned rule's `expires`; that is why learned rules are never
  emitted. `ask` and `deny` entries are not allow rules. Whether
  the interactive human approval prompt has a universal timeout (TTL) is
  unverified, and this adapter assumes none.

### Learned rules

`learned_rules` are **never emitted**. The report lists each entry as ignored
(invalid or missing field, or unknown key; `expires` must be an unquoted offset
date-time), expired (now >= `expires`), or valid but report-only. If you want a
command allowed without a prompt, you can write it yourself as an
`always_allow` prefix; the report then shows the `allow` warning above.

## Non-enforcement gaps

The generator lists these in every coverage report. Treat each as advisory,
that is, a soft guardrail relying on the agent following rule text
(`templates/rule_block.md`) and not on Claude Code.

- Mode semantics: `strict`'s two confirmations and `normal`'s single approval
  are not enforced. Claude Code only shows its own native prompt for `ask`
  entries.
- Semantic categories: `external_message` and `payment` have no command or tool
  meaning; only explicit matchers added to them are translated (partially).
- Approval context, counts, `approval_timeout_seconds` and
  `notify.on_timeout` are not configured here.
- Learning (`enabled`, `categories_opt_in`, `categories_excluded`,
  `suggestion_ttl_days`) is not enforced.
- Temp classification (`temp_file_patterns`, "created in this task") is not
  translated. Delete prefixes ask even for temp files, and other deletion
  routes (editors, scripts, `mv`, `find -delete`) are not covered. A sandbox or
  permission that grants write access cannot distinguish a normal edit from a
  deletion.
- Scope: `workspaces` only anchor root-relative path selectors and are not
  enforced as a boundary; `network.allowed_domains` is report-only and not
  enforced.
- Other tool integrations are covered only by exact tool names in
  `always_allow`, `always_deny` and matchers.
- Compatibility is provisional: no Claude Code run has accepted this fragment
  here; runtime precedence and acceptance are pending.

As in the core policy, none of this is an OS security boundary beyond what the
Claude Code sandbox itself provides, and no mode guarantees zero confirmations.
See the [threat model](threat_model.md).

## Troubleshooting

- `error: config: ...`: the config is missing, not a regular file (symlinks are
  not followed), over the size limit, not a `.toml` file, inside a `.claude` or
  settings location, or not valid UTF-8 TOML.
- `error: ...` naming a field and index: fix that field; values are never
  echoed.
- `project scope: not inside a Git work tree`: run from the target repo, or use
  `--scope user` or `--target-dir`.
- `refusing symlink ...`: the target directory path or file is a link or has
  multiple hard links; use a directory you own.
- `target: path names a Claude settings or account file; refused`: the target
  directory path contains `settings.json`, `settings.local.json`,
  `.claude.json` or `.credentials.json`. Choose another directory.
- `... is too large`: the generated fragment (or an existing file) exceeds
  1 MiB. Nothing was written. Shorten the allow, deny and matcher lists.
- An expected entry is missing: look for a `not translated:` line naming its
  field and index; the selector was outside the safe forms and omitted.
- Claude Code does not seem to apply the entries: the fragment was not loaded
  (nothing loads it automatically), a managed setting or an unmet trust
  decision overrides it, or a stale or broader entry in another scope matches
  first. Check `/permissions`.
- A command still runs without a prompt: it may not match the leading text of
  the entry (option before the subcommand, alias, wrapper, compound command),
  or a broader `allow` entry elsewhere covers it.
- A command is denied with no prompt: in `dontAsk` mode `ask` entries act as
  denials, or an overlapping `deny` entry won.
- An old grant persists after you removed it from the config: merged entries
  are never removed for you; delete the stale entries from your settings file.
