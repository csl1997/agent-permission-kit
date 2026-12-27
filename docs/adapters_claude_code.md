# Claude Code adapter

English | see the paired summary in [README.zh-CN.md](../README.zh-CN.md)

This adapter translates the descriptive `agent-permission.toml` into a Claude
Code permissions fragment: the `allow`, `ask` and `deny` arrays that belong
under `permissions` in a Claude Code settings file. It is a best-effort
translation, not a port of the core policy ([policy/POLICY.md](../policy/POLICY.md)).
Large parts of the policy stay advisory; see [Non-enforcement gaps](#non-enforcement-gaps)
and [Known limitations](#known-limitations).

The generator translates the settings it supports as written: `full`, broad
workspace roots, interpreter allows, whole-tree and MCP wildcard allows and
removed categories, with a consequence stated once in the report. Selectors it
cannot write as a native rule without changing their meaning are omitted and
reported, and path forms that are ambiguous or unsafe as paths are refused.
Not every omission is an inherent Claude Code limit; some are gaps of the
current generator (see [Known limitations](#known-limitations)). A broad
workspace root such as `~/` only anchors root-relative path selectors without
`--autonomy`; it does not by itself grant anything or add an `allow` entry.
With `--autonomy` and `mode = "normal"`, workspaces are also written as
sandbox and directory settings (see [`normal`](#autonomy-mode)).
The three hard rules of [POLICY.md section 3](../policy/POLICY.md#3-hard-rules)
stay rule text: in particular, the generators do not implement the
end-of-task list of automatic allows (hard rule 3); the agent does.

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
- Real-session check on 2026-12-07 (Claude Code `2.1.311`, run by the owner in
  fresh temporary repositories; the
  generated settings were loaded with `--settings`): the generated rules
  loaded and `/permissions` listed the `ask` and `deny` entries; native `ask`
  entries fired for `git push` and `rm`; `defaultMode = "bypassPermissions"`
  took effect; the native `Edit` deny blocked edits of protected control-plane
  files. Details are in the table and in [Real-session results
  (R4)](#real-session-results-r4).
- **Still unverified:** whether native `deny` still blocks under
  `bypassPermissions` (in the tests the agent refused first, so no tool call
  reached Claude Code), the version-specific behavior of `Read(*)` and
  `Edit(*)`, native Windows paths, and managed settings. Rows marked
  **pending** below are not yet checked; the owner updates the table with
  evidence (command, date, output).

| Item | Status | Evidence |
| --- | --- | --- |
| `claude --help` documents `--settings <file-or-json>` | verified | `claude --help` on `2.1.311 (Claude Code)` |
| A generated fragment is accepted when loaded with `--settings` | verified | 2026-12-07, `2.1.311`: loaded with `--settings`; `/permissions` listed the `ask` entries (`git clean`, `git push`, `git rm`, `rm`, `rmdir`, `unlink`) and the `deny` entries (`Bash(git reset --hard *)`, control-plane `Edit`) |
| Entries from the fragment are enforced as described below | partly verified | 2026-12-07: native `ask` fired for `git push` and `rm`; native `Edit` deny blocked edits of `AGENTS.md` although the owner had approved the diff in chat. A native `Bash` deny was not exercised (the agent refused `git reset --hard` first) |
| Precedence `deny` > `ask` > `allow` across overlapping entries | pending (documented upstream) | |
| Path anchors `//`, `~/` and `/` resolve as described below | pending (documented upstream) | |
| `Read(*)` and `Edit(*)` behavior by version (the generator never emits them) | pending | |
| Behavior under managed settings and project trust | pending | |
| `dontAsk` mode denies calls that would prompt (a denial, not an approval or a timeout) | pending (documented upstream) | |
| Parenthesized MCP rules are skipped in settings | pending (documented upstream) | |
| Loaded permission rules feed an enabled sandbox as described in [Sandbox](#sandbox-dontask-and-expiry) | pending (documented upstream) | |
| Universal expiry (TTL) of the interactive human approval prompt | not verified | |
| R4: scoped `git push` and `rm` still ask under sandbox auto-allow | verified | 2026-12-07, `normal` with `autoAllowBashIfSandboxed = true`: native ask fired for `git push origin main`, `rm data/keep.txt` and `rm scratch/notes.tmp`; `git status` did not ask |
| R4: `bypassPermissions` applied via `--settings` | verified | 2026-12-07, `full`: official startup confirmation, then `Bypass permissions on`, 0 prompts for the whole task |
| R4: `deny` enforcement under `bypassPermissions` | pending | `git reset --hard` and an edit of `agent-permission.toml` were refused by the agent from rule text before any tool call, so native enforcement was not reached |
| `sandbox.failIfUnavailable` refuses to start without a working sandbox (`full` with protection) | pending (documented upstream since `2.1.83`) | |
| `autoAllowBashIfSandboxed: false` keeps a whole-tool `Bash` ask prompting under the sandbox | pending (documented upstream) | |
| Installer destination `Edit` deny and `denyWrite` block edits of the installed file | pending | |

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
   with sorted entries, for you to merge by hand or load explicitly. With
   `--autonomy` the same JSON also carries the optional autonomy keys (see
   [Autonomy mode](#autonomy-mode)).
2. **COVERAGE REPORT**: the mode, entry counts, warnings, conflicts, every
   selector that was not translated, learned-rule status and the fixed list of
   advisory gaps. By default the fixed advisory list is replaced by one
   closing `summary:` line: the number of permission entries emitted into the
   generated JSON (not a count of rules verified active at runtime), the
   number of requested items not emitted, the number of literal
   `not translated:` diagnostics (other omissions keep their own lines and
   are not in this count), and how many advisory notes were hidden.
   A requested item not emitted is one configured item that produces no
   entry or key: a selector or matcher that cannot be translated, each
   report-only `network.allowed_domains` host (all except under
   `--autonomy normal`), each `learned_rules` entry (one if it is not a
   list), each anchored workspace root that no generated entry or key refers
   to (no root-relative path selector and no `--autonomy` output uses it; the
   report says `workspaces[i]: not used by any generated entry or key`), each category matcher in `full`, and, under `--autonomy full`,
   each translatable `always_allow` selector and each configured preset name.
   Built-in category prefixes, identical-entry conflicts and gaps in the
   generated control-plane protection are not counted.
   Every other line, including all `WARNING:`, `conflict:`, `not translated:`,
   mode and `autonomy:` lines, is printed unchanged. Add `--verbose` to the
   generator or the installer to print the full advisory list as before; the
   JSON snippet, standard error and any written bytes are the same either way.

The generator reads only the `.toml` file you name. It refuses a config path
inside any `.claude` location or naming a settings or account file
(`settings.json`, `settings.local.json`, `.claude.json`, `.credentials.json`),
and it never reads your Claude Code settings or account files. Diagnostics name
fields and indexes, never raw input values. A selector that cannot be written
safely is reported by index and omitted, never widened.

`tools/install_claude_code.py` previews and installs only the fragment file
`agent-permission-kit.settings.json`. It never reads or writes `settings.json`,
`.claude.json` or any other Claude Code file.

## Offline rule review

Run from the kit directory with Python 3.11+. The first command reviews existing
rules. The second compares them with an explicitly selected JSON fragment.
Add `--lang zh` for Chinese.

```sh
python3 -B tools/review_claude_code.py --project "<repo>"
python3 -B tools/review_claude_code.py --project "<repo>" --settings "<repo>/.claude/agent-permission-kit.settings.json"
python3 -B tools/review_claude_code.py --project "<repo>" --html claude-review.html
```

Add `--html` to either review to save a single offline report in the selected
language. Open it directly in a browser. The file contains fixed samples and
layer names without local paths or custom rule text. Choose a new `.html` file
in an existing directory outside platform configuration. Links and overwrites
are refused. Without `--html`, the review only prints results.

The reviewer checks `~/.claude/settings.json`, `<repo>/.claude/settings.json` and
`<repo>/.claude/settings.local.json`. A generated fragment counts only with
`--settings`. The reviewer uses only `permissions.allow`, `ask`, `deny` and
`defaultMode`. It skips absent default files, refuses links and account files
(`.claude.json` and `.credentials.json`), and prints fixed examples and source
layers without displaying custom rules. It never runs commands or writes settings.

Examples cover routine commands, Read, Edit and Write on a hypothetical
`README.md`, deletion and push. Matching uses [native precedence](#native-precedence-and-differences-from-core)
with bare tool names, literal Bash commands, simple trailing ` *` or `:*`
prefixes and basic path patterns. A missing explicit fragment, unreadable or
invalid JSON, or an unresolved match such as `Edit(*)` gives `Unknown` for
affected results. A broad allow or bypass mode triggers a separate warning.

**Documentation-based static analysis only, untested in a Claude Code session.**
“No rule match” leaves the decision to Claude Code. Actual prompts also
depend on permission mode, sandbox, managed settings and which sources are active.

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

### 3. Apply (needs your direct approval)

```sh
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --apply
```

`--apply` changes permission settings, so hard rule 1 (POLICY.md section 3)
applies: an agent runs it only after you have seen the full diff of the
change and personally approved that specific change on the spot. Without
that approval, the agent drafts the command and you run it. With the
default `--autonomy` control-plane protection, you also perform approved
writes to the protected files yourself for now (see
[Autonomy mode](#autonomy-mode)). The installer's own next-steps text still
tells you to run `--apply` yourself.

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

With `--autonomy`, this is the recommended route: the single generated file
holds the arrays and the autonomy keys, so one `--settings` loads both.

Per the [settings](https://code.claude.com/docs/en/settings) page, `--settings`
loads the additional settings for that session. Check the [CLI reference](https://code.claude.com/docs/en/cli-reference)
and [settings](https://code.claude.com/docs/en/settings) pages for how the
additional settings combine with your other scopes in your version. A path
anchored with a single `/` would be read relative to the file's parent
directory; the generator never emits that form (see [Path anchors](#path-anchors)).

### Option B: merge by hand into your own settings

This route is for the base fragment only. For autonomy, use one `--settings`
(Option A) instead; do not manually add `bypassPermissions` to project or
local settings, because the official docs say it is ignored there.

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
| Built-in `delete_non_temp`: `rm`, `rmdir`, `unlink`, `git clean`, `git rm` (only when the category is present; not in `full`) | `ask` entries `Bash(<prefix> *)` |
| Built-in `git_push`: `git push` (only when the category is present; not in `full`) | `ask` entry `Bash(git push *)` |
| `command_prefixes` in any category's `matchers` (not in `full`) | `ask` entries `Bash(<prefix> *)` |
| `paths` in `always_deny`, `always_allow` and matchers (matchers not in `full`) | `deny`, `allow` or `ask` entries `Read(<path>)` and `Edit(<path>)`; never `Write(<path>)` |
| `domains` | `WebFetch(domain:<host>)` for an exact valid DNS domain |
| `tools` | the name as written: a documented built-in, another valid name (with one grouped spelling reminder), an exact `mcp__<server>__<tool>` name, or the explicit `mcp__<server>__*` and `mcp__<server>__<prefix>*` forms; in `always_deny` and category matchers (ask) also a tool-name glob such as `mcp__*` |
| `always_allow.categories`, `always_deny.categories`, `external_message`, `payment` (without matchers) | not translated; reported |
| `workspaces` | without `--autonomy`: only anchors root-relative path selectors (relative roots resolved against the config file's directory); not enforced as a boundary and not added as `additionalDirectories`. With `--autonomy` in `normal`: also `additionalDirectories` and `sandbox.filesystem.allowWrite` (see [Autonomy mode](#autonomy-mode)) |
| `network.allowed_domains` | without `--autonomy`: report-only; not enforced. With `--autonomy` in `normal`: `sandbox.network.allowedDomains` (see [Autonomy mode](#autonomy-mode)) |
| `learned_rules` | never emitted; each entry is reported |

Details:

- The built-in rows are defaults. They apply only when that category ID is
  present in your `dangerous_categories`; if you delete or omit
  `delete_non_temp` or `git_push`, its default `ask` entries are not emitted.
  This is a compatibility change: earlier versions required all four built-in
  IDs. Add the ID back to restore the previous entries.
- A prefix becomes an argument pattern ending in ` *`. Tokens may contain
  letters, digits and `_ . / = : @ + -`. A prefix with any other token
  (whitespace, quotes, shell punctuation, wildcards, parentheses) is omitted
  and reported, never widened.
- Path components may contain spaces and Unicode letters. Selectors that are
  gitignore negations (`!`), use an ambiguous anchor (`~user`, or a `//` form
  that is not a drive anchor), contain `.`, `..` or empty components, `**`
  inside a component, a component with leading or trailing whitespace,
  control or format characters, or one of the reserved characters
  `\ ( ) [ ] { } ? : "` are omitted and reported. A root-relative selector is
  anchored to each anchorable workspace root; if none can be anchored it is
  omitted.
- Wildcard-only selectors (`**`, `*`, `~/**`) are kept: a root-relative one is
  anchored to each workspace root, so it covers that whole tree. In
  `always_allow` they are named in the grouped broad-allow reminder (see
  [Broad allow reminder](#broad-allow-reminder)).
- Domains must be exact hosts: no wildcards, schemes, ports, paths or IP
  addresses. For how `WebFetch(domain:...)` entries interact with an enabled
  sandbox, see [Sandbox](#sandbox-dontask-and-expiry).
- MCP entries: an exact `mcp__<server>__<tool>` name (the server part may
  itself contain `__`) is emitted as written. To cover a whole server or a
  group of its tools in any list, write the explicit forms
  `mcp__<server>__*` or `mcp__<server>__<prefix>*` (literal server, one
  trailing `*`). A bare `mcp__<server>` name is not expanded to the whole
  server; it is omitted and reported, because the config contract is an exact
  tool name. In `always_deny` and category matchers (which become `ask`), a
  glob anywhere in the tool name, such as `mcp__*`, is emitted as written, as
  the official permissions docs describe for deny and ask rules. Per the same
  docs, parenthesized MCP rules are skipped in settings, so the generator
  never emits them.
- A valid tool name outside the documented built-in list (`Agent`, `Bash`,
  `Edit`, `Glob`, `Grep`, `NotebookEdit`, `Read`, `Skill`, `TodoWrite`,
  `WebFetch`, `WebSearch`, `Write`) is emitted exactly as written. The report
  adds one grouped `WARNING: tool spelling:` line for all such names, with a
  "did you mean" hint when one is close; a misspelled name matches nothing.
- Paths are not resolved on disk: no symlink, existence or realpath check is
  made, and selectors are translated as text only.
- An emitted `Read` or `Edit` entry does not name `Write(path)`, but a bare
  `Write` is emitted when you list it as an explicit tool selector.
- Without `--autonomy`, in `strict` and `normal` the emitted entries are
  identical (with `--autonomy`, `normal` adds native settings; see
  [`normal`](#autonomy-mode)). In `full` no mode gate exists, so no `ask`
  entries are emitted; `always_deny` and `always_allow` entries are still
  emitted.

### Path anchors

Claude Code path patterns use these anchors (see the
[permissions](https://code.claude.com/docs/en/permissions) page; resolution
here is pending verification):

| Prefix | Meaning |
| --- | --- |
| `//path` | absolute path on the file system |
| `~/path` | relative to your home directory |
| `/path` | relative to the settings source: the project root (the primary working directory) for project settings, the user `.claude` directory for user settings, and the parent directory of the file for a settings file given on the command line |

The generator translates roots and selectors as follows. **It never emits the
single-slash source-relative form**, so no entry depends on which settings
source it is loaded from.

| Configured root or selector | Emitted anchor |
| --- | --- |
| `~/project`, `~/x` | `~/project`, `~/x` |
| OS-absolute `/abs/x` | `//abs/x` |
| Windows drive path `C:\x\y` or `C:/x/y` | `//c/x/y` (Claude Code matches Windows paths in POSIX form; the drive letter is lowercased) |
| Literal drive anchor `//c/x` | `//c/x` (kept) |
| Relative root, such as `.` or `sub/dir` | resolved lexically against the config file's directory, then anchored as an absolute path |
| Broad root `/`, `~/` or a drive root written as `C:\` or `C:/` | `//...`, `~/...` or `//c/...`, with one `WARNING: broad workspace root:` line (a drive root in the literal `//c` form is anchored the same way but gets no such line, see Known limitations) |

Relative roots are resolved lexically against the config file's directory: not
the working directory, and symlinks are not resolved. The report states this
basis once per relative root. Roots with a component that has edge whitespace,
reserved, control or format characters, or with backslashes outside a drive
path, cannot be anchored; the report names them, and root-relative selectors
skip them. The drive-letter mapping follows the official permissions docs;
native Windows matching is untested here.

### `Read(*)` and `Edit(*)` are never emitted

A star-only file-tool entry such as `Read(*)` or `Edit(*)` can, before Claude
Code `2.1.317`, be equivalent to the bare tool name and so allow every use of
the tool. The generator never emits them: every path entry carries an anchor
(`~/`, `//` or a workspace root), so a wildcard-only selector becomes, for
example, `Read(~/project/**)`. This adapter has not tested the behavior by
version.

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
  confirmations. In the adapter, a built-in default `ask` prefix that a
  translatable owner `always_allow` prefix fully covers (same or shorter
  token prefix) is not emitted, so your allow wins, and the report says so.
  An explicit `always_deny` entry and explicit category matchers are never
  skipped: an identical entry requested by a category matcher and by
  `always_allow` resolves to `ask` (strictest wins), and a narrower allow
  cannot remove a broader `ask`. This is not parity with core.
- An `allow` entry acts on the entire native tool call, not per effect, so it
  can cover effects the matcher did not name. The generator and installer print
  a `WARNING` whenever `allow` entries exist.
- Bash matching is on the leading command text only. `Bash(git push *)` is not
  guaranteed to match `git -C dir push`, an alias, a wrapper, or a compound or
  generated command.
- Calls with no matching entry follow your permission mode and other settings;
  these entries are not a default-deny allowlist.

Overlap reporting is limited to command prefixes, after identical entries are
collapsed. A `conflict: overlap:` line appears only when an `always_allow`
prefix that ends up as `allow` is narrower than an emitted `ask` prefix (for
example, allow `git push origin` while `git push` asks). An allow broader than
an explicit category matcher, and overlaps among paths, tools or domains, are
not reported.

### Interpreter and code-execution prefixes

This adapter uses the same list as the Codex adapter (`CODE_EXEC` in
`tools/_common.py`, one shared copy): `python`, `python3` (and
versioned `python3.N`), `py`, `node`, `bash`, `sh`, `zsh`, `npx`, `uv run`,
`make`, `perl`, `ruby`, `deno`, `bun`, `pwsh`, `powershell`, `php`, `lua` and
`env`. The first token is compared by its base name, case-insensitively and
without `.exe`.

When an `always_allow.command_prefixes` entry that ends up in the `allow`
array starts with, or would cover, one of these, the report adds one
consolidated `WARNING: high risk: arbitrary code execution:` line at the top,
naming each entry by index. The entry is still emitted. An emitted `deny` or
`ask` prefix that covers the whole overlap (for example `always_deny` of
`uv run` next to an allow of `uv`) removes that entry from the warning; a
narrower one does not. Set top-level `acknowledge_code_exec = true` in your
TOML to silence only this line. There is no `--quiet-acknowledged` option.

### Broad allow reminder

After identical entries are collapsed, the report adds at most one
`WARNING: broad allow rules:` line that groups every rule whose entries really
end up in the `allow` array and that grants a whole tree or a whole MCP
server or tool group: wildcard-only path selectors in `always_allow` and the
`mcp__<server>__*` and `mcp__<server>__<prefix>*` forms. A broad rule that is
overridden by an identical `deny` or `ask` entry is not named. Broad
workspace roots get their own single line (see [Path anchors](#path-anchors)).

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
  - Without `--autonomy` the adapter generates no sandbox keys (see
    [Autonomy mode](#autonomy-mode) for the opt-in). Enabling and configuring the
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

## Autonomy mode

Opt-in, off by default. The boolean `--autonomy` flag turns it on, and the
TOML `mode` (`normal` or `full`) selects the profile. Without the flag the
output is BASE and unchanged, except for presets.

- **Output.** One independent settings JSON that holds the `allow`, `ask` and
  `deny` arrays together with the optional autonomy keys. It is the same file
  as the generated fragment, not a second one, so you load it with one
  `--settings`. The autonomy keys apply only to this generated file. The
  generator prints it and writes nothing; only `--apply` writes it. In `full`
  the `allow` and `ask` arrays are present and empty.
- **Loading.** Recommended: one `--settings <file>` for autonomy. Do not add
  `bypassPermissions` by hand to project or local settings: the official docs
  say it is ignored there.
- **`strict`.** Keeps the original rules and sets no native mode override.
- **Presets.** `presets` in the TOML adds allow entries from the lists in
  `tools/permission_presets.py`: `readonly_git` (`git status`, `git diff`,
  `git log`, `git show`, `ls`, `cat`, `rg`) and `common_build` (`pytest`,
  `python3 -m unittest`, `npm test`, `make test`). Builds and tests may run
  project code. An identical `always_deny` still wins.
- **`normal`.** `permissions.defaultMode` `acceptEdits`; `sandbox.enabled`
  and `sandbox.autoAllowBashIfSandboxed` true; `workspaces` as
  `permissions.additionalDirectories` and `sandbox.filesystem.allowWrite`;
  translatable `ask` entries are preserved.
- **[Network mode](../policy/POLICY.md#network-access).** Only `normal` with
  `--autonomy` and `allowlist` emits `sandbox.network.allowedDomains`.
  It combines both allow lists and excludes denied hosts. This
  [pre-approves hosts](https://code.claude.com/docs/en/settings-reference#sandbox-network)
  for sandboxed commands. Other hosts may still prompt. For `unrestricted`
  and `offline` the fragment omits `sandbox.network`. Loaded settings,
  WebFetch rules and permission mode can still affect access. Neither
  unrestricted egress nor isolation is guaranteed. Runtime verification
  of these modes is pending.
- **Whole-tool `Bash` ask.** When a category matcher records the exact tool
  `Bash` and no `deny` overrides it, `sandbox.autoAllowBashIfSandboxed` is
  written as `false` wherever the generated sandbox would otherwise
  auto-allow: in `normal` (with or without protection) and in `full` with
  protection, where the key is otherwise omitted and Claude Code before
  `2.1.324` defaults it to `true`. One report line says so. In `normal` the
  `Bash` ask entry keeps prompting. In `full` nothing else changes: no ask
  entry is added and `defaultMode` stays `bypassPermissions`, so `full` still
  does not prompt; the key only stops the sandbox from adding its own
  auto-allow. Scoped `Bash(<prefix> *)` asks leave the key unchanged
  ([auto-allow mode](https://code.claude.com/docs/en/sandboxing#auto-allow-mode)).
- **`full`.** `bypassPermissions` with empty `allow` and `ask` arrays.
  `always_deny` and protections are preserved. The sandbox stays enabled with
  protection, kept for the shell guard; built-in exceptions and merged
  settings can still exempt tools, so `full` is bounded by the sandbox but
  not absolute. No fallback is generated. With protection, `sandbox.failIfUnavailable` is `true`
  (documented since Claude Code `2.1.83`; strict sandbox mode): when honored,
  Claude Code refuses to start instead of running commands unsandboxed. This
  is a native fail-closed when honored, not a guarantee: the documented
  exceptions, such as hosted environments, and managed settings can override
  it, and its runtime behavior is pending. It is not written for `normal` or
  without protection.
- **Windows drive roots.** A drive root is written only to
  `additionalDirectories`; the `allowWrite` syntax for it is unverified, so
  it is not written there.
- **Wildcard roots.** On macOS `*`, `?`, `**` and a paired `[...]` character
  class (such as `[slug]`) are wildcards in sandbox paths, and no literal
  encoding is documented; see
  [directory names with brackets, braces or parentheses](https://code.claude.com/docs/en/settings-reference#directory-names-with-brackets-braces-or-parentheses)
  and the [changelog](https://code.claude.com/docs/en/changelog). A root
  containing one is omitted from `sandbox.filesystem.allowWrite` only
  (reported once per root); it stays in `additionalDirectories`, and other
  roots are unaffected. Braces are literal in sandbox paths, so a root with
  `{...}` is kept there, subject to the general path checks. One bracket
  shape is documented as literal in every sandbox list: a whole path
  component such as `[user-id]` or `[post-id]`, where the letter left of the
  hyphen sorts after the letter right of it. The generator keeps only that
  clearly documented shape: an otherwise ASCII lowercase whole component with
  one bracket pair, one hyphen, letters on both sides and a descending range
  (for example `/fake/[user-id]`). Every other bracket form stays omitted
  because its meaning is ambiguous: an ascending range such as `[a-z]` or
  `[a-id]`, a class without a hyphen such as `[slug]`, digits, uppercase,
  several hyphens or bracket pairs, brackets inside a longer component such
  as `x[user-id]`, and any path that also has another bracket. `*` and `?`
  are always omitted.
- **Control plane.** `Edit(path)` deny entries (never `Write(path)`) plus
  sandbox `denyWrite`, under declared roots, the generation cwd and the
  actual TOML. macOS uses wildcards; Linux/WSL2 has a glob limit and uses
  only the literals `.claude/settings.json` and `.claude/settings.local.json`
  and the `.codex/rules` directory. The default `--autonomy` protection is
  intended to block ordinary agent file tools and sandboxed commands from
  writing these control-plane files, so that an agent cannot bypass the
  approval hard rule 1 requires; for now the human performs approved writes
  to them, and later an independent approval tool running outside the
  sandbox could do so after live human confirmation (a possible design, not
  a current feature). This native protection covers only part of hard
  rule 1; it does not enforce the policy, and its runtime behavior is
  pending. There is no
  complete shell protection: unsupported platform, excluded commands, MCP and
  hooks fall outside it. The installer passes its exact destination file to
  the generator, so the installed fragment (and its preview) also carries an
  anchored `Edit` deny and a `denyWrite` literal for that file. If the path
  cannot be written safely for a layer (a `*` or a reserved character for
  `Edit`; `*`, `?`, a paired `[...]` other than the documented literal
  component shown under Wildcard roots, or a drive path for the sandbox), that
  layer is omitted and
  reported, never broadened. The standalone generator cannot know the
  destination, so its output covers only `./` and `.claude/` under the
  roots and cwd. Native
  `Edit` denies are described under
  [permissions: Read and Edit](https://code.claude.com/docs/en/permissions#read-and-edit).
- **Opt out.** `[autonomy] protect_control_plane = false`; the warning is
  emitted once, to stderr.
- **Instruction files.** The optional bool
  `[autonomy] protect_instruction_files` (default `true`) is active only with
  `--autonomy` in `normal` and `full`. An explicit `false` removes this kit’s
  generated write protection (`Edit` denies and sandbox `denyWrite`) from
  `AGENTS.md` and `CLAUDE.md`, including any permission rule block left in
  them; the other control-plane guards remain. Only then does the generator
  protect `.claude/rules/agent-permission.md` and `.codex/config.toml` under
  each base instead. `.claude/rules/agent-permission.md` is the filename this
  kit chose to protect: Claude Code does not reserve it and nothing creates it
  automatically, so move the rule block there manually and leave the file
  without `paths` frontmatter so it loads project-wide. Per the official
  [memory: organize rules with `.claude/rules/`](https://code.claude.com/docs/en/memory.md#organize-rules-with-claude-rules)
  page (checked 2026-12-08), Markdown files under the project `.claude/rules/`
  are discovered recursively, rules without `paths` load alongside and at the
  same priority as `.claude/CLAUDE.md`, and optional YAML `paths` globs load a
  rule only when matching files are accessed; this loading is documented, not
  runtime-tested. `protect_control_plane = false` wins and removes all
  generated control-plane protection, this file included. Either way, changes
  to actual permission material, including a permission rule block that stays
  in `AGENTS.md` or `CLAUDE.md`, still require the owner's live, direct
  approval of the full diff (hard rule 1). The new fragment only omits the
  generated `Edit` deny and `denyWrite` entries for those two files: if you
  already merged an earlier fragment into your settings, merging the arrays
  keeps the entries that are there, so remove the ones this kit generated
  yourself and leave deny entries you added on your own. Keep the defaults, or choose yourself what to
  protect and where to place the block.
- **`auto` refused.** The `auto` permission mode is explicitly refused: its
  classifier is not a human.
- **Scopes combine.** Sandbox scopes combine with `WebFetch` and `Edit` allow
  rules (see [Sandbox](#sandbox-dontask-and-expiry)).
- **Unsupported gates, all reported.** Effect-level gates the output cannot
  express: `external_message` and `payment` without matchers, exact human
  confirmation, two-step strict confirmation, approval context and timeouts.

### Example: install with autonomy

Run from the target repository, with the existing relative
`agent-permission.toml` (`<kit>` is where you cloned this kit). Preview first;
it writes nothing:

```sh
cd <target-repo>
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --autonomy
```

Then, as the owner, apply and load the single generated file with one
`--settings`:

```sh
python3 -B <kit>/tools/install_claude_code.py --config agent-permission.toml --autonomy --apply
claude --settings <target-repo>/.claude/agent-permission-kit.settings.json
```

### Official keys

Confirmed against the official pages (checked with `curl` on the `.md`
forms):

- [`defaultMode`](https://code.claude.com/docs/en/settings-reference#permissions-defaultmode)
- [`additionalDirectories`](https://code.claude.com/docs/en/settings-reference#permissions-additionaldirectories)
- [`sandbox.enabled`](https://code.claude.com/docs/en/settings-reference#sandbox-enabled)
- [`autoAllowBashIfSandboxed`](https://code.claude.com/docs/en/settings-reference#sandbox-autoallowbashifsandboxed)
- [`filesystem.allowWrite`](https://code.claude.com/docs/en/settings-reference#sandbox-filesystem-allowwrite)
- [`filesystem.denyWrite`](https://code.claude.com/docs/en/settings-reference#sandbox-filesystem-denywrite)
- [`network.allowedDomains`](https://code.claude.com/docs/en/settings-reference#sandbox-network-alloweddomains)
- [`allowUnsandboxedCommands`](https://code.claude.com/docs/en/settings-reference#sandbox-allowunsandboxedcommands)
- [`failIfUnavailable`](https://code.claude.com/docs/en/settings-reference#sandbox-failifunavailable)
  (added in `2.1.83` per the official changelog; local `2.1.311 --help` does
  not list settings keys)

Also: [permissions: Bash allow patterns](https://code.claude.com/docs/en/permissions#bash),
[permissions: Read and Edit (native denies)](https://code.claude.com/docs/en/permissions#read-and-edit),
[sandboxing: modes and permission rules](https://code.claude.com/docs/en/sandboxing#permission-rules),
[settings precedence](https://code.claude.com/docs/en/settings) and
[permission modes](https://code.claude.com/docs/en/permission-modes).

Local `claude` `2.1.311 --help` lists `--permission-mode` choices
`acceptEdits`, `auto`, `bypassPermissions`, `manual`, `dontAsk` and `plan`,
and `--settings <file-or-json>` with the text "Path to a settings JSON file or
a JSON string to load additional settings from". The documented schema values
also include `default` and the alias `manual`. There is no native runtime
validation of the generated JSON.

### Real-session results (R4)

Run by the owner on 2026-12-07 with Claude Code `2.1.311`, in temporary
repositories, using the
`--autonomy` output for `normal` and `full`. One run per check, one model;
these are observations, not guarantees.

- **Verified:** two of the three required checks.
  - Scoped native `ask` entries for `git push` and `rm` still prompt while
    `sandbox.autoAllowBashIfSandboxed = true`.
  - `defaultMode = "bypassPermissions"` loaded with `--settings` took effect.
- **Still unverified:** native `deny` under `bypassPermissions`. The agent
  read the rule text and refused `git reset --hard` and edits of
  `agent-permission.toml` before calling a tool, so the platform never had to
  block anything.
- **Soft rule versus native rule.** In `normal`, `git push` asked twice: once
  as a question from the agent following `templates/rule_block.md`, once as the
  native `Bash(git push *)` ask. A `python3 -c` script that deleted a file
  (`python3` was not in `always_allow`) ran after the agent's own question
  without any native prompt, so sandbox auto-allow does not stop a script from
  deleting a file inside the workspace.
- **Observation (not pass/fail):** `allowUnsandboxedCommands = false`. A
  `git push` to a local remote outside the workspace, once approved, failed
  because the sandbox blocked the write; Claude Code did not offer an
  unsandboxed retry. A generated fragment with an empty `network.allowed_domains`
  writes no `sandbox.network` keys, and `curl -sI` to an external host
  returned HTTP 200, so the sandbox did not block outbound network in that
  setup. Whether to change the defaults is left open.
- **Observation (not pass/fail):** control-plane protection and instruction
  files. With `normal --autonomy`, an edit of `AGENTS.md` was blocked by the
  native deny ("File is in a directory that is denied by your permission
  settings") even though the owner had approved the diff in chat. The native
  write protection works, but it also stops the agent from updating
  `AGENTS.md` and `CLAUDE.md` on request, which is friction for the usual case.
  This is a historical baseline with instruction-file protection enabled (the
  default). The separate switch `[autonomy] protect_instruction_files` now
  exists (see Instruction files under [Autonomy mode](#autonomy-mode)); the
  changed runtime behavior with `false` has not been tested.

The prompt counts for the fixed benchmark task are in the README.

## Non-enforcement gaps

The generator lists these in every verbose coverage report. Treat each as
advisory, that is, a soft guardrail relying on the agent following rule text
(`templates/rule_block.md`) and not on Claude Code. Without `--verbose` the
report counts them in its `summary:` line instead of printing them; they still
apply.

- Mode semantics: `strict`'s two confirmations and `normal`'s single approval
  are not enforced. Claude Code only shows its own native prompt for `ask`
  entries. Without `--autonomy`, `normal` sets no native settings; see
  [`normal`](#autonomy-mode) for the opt-in.
- Semantic categories: `external_message` and `payment` have no command or tool
  meaning; only explicit matchers added to them are translated (partially).
- Approval context, counts, `approval_timeout_seconds` and
  `notify.on_timeout` are not configured here.
- Learning (`enabled`, `categories_opt_in`, `categories_excluded`,
  `suggestion_ttl_days`) is not enforced.
- Temp classification (`temp_file_patterns`, disposable scratch checks) is not
  translated. Delete prefixes ask even for temp files, and other deletion
  routes (editors, scripts, `mv`, `find -delete`) are not covered. A sandbox or
  permission that grants write access cannot distinguish a normal edit from a
  deletion.
- Scope: without `--autonomy`, `workspaces` only anchor root-relative path
  selectors and are not enforced as a boundary, and `network.allowed_domains`
  is report-only and not enforced. With `--autonomy` in `normal`, they feed the
  sandbox and directory settings (see [Autonomy mode](#autonomy-mode));
  drive-anchored roots and roots containing a sandbox wildcard go to
  `additionalDirectories` only.
- The end-of-task list of dangerous operations allowed automatically (hard
  rule 3) is rule text for the agent; the generator and installer do not
  produce it.
- Other tool integrations are covered only by the tool selectors in
  `always_allow`, `always_deny` and matchers. Besides exact names, the
  explicit MCP forms and the deny and ask tool-name globs described in
  [Mapping and coverage](#mapping-and-coverage) are supported; the fixed gap
  line in the coverage report still says exact tool names only.
- Compatibility is provisional: no Claude Code run has accepted this fragment
  here; runtime precedence and acceptance are pending.

As in the core policy, none of this is an OS security boundary beyond what the
Claude Code sandbox itself provides, and no mode guarantees zero confirmations.
See the [threat model](threat_model.md).

## Known limitations

These are known gaps of the current generator. They are reported or
documented, not fixed:

- **Edge whitespace and reserved characters.** A path component with leading
  or trailing whitespace, or with one of `\ ( ) [ ] { } ? : "`, is omitted and
  reported rather than escaped. How Claude Code itself matches such names is
  untested here.
- **Whole-tool `Bash` deny or ask.** The interpreter warning considers only
  emitted `Bash(<prefix> *)` deny and ask entries. A bare `Bash` entry in
  `always_deny` or in a category matcher is not taken into account, so the
  warning can still appear although every `Bash` call is denied or asks.
- **General allow disclaimer on both streams.** The generic `WARNING:` line
  about allow entries acting on the whole tool call is printed in the report
  on standard output and again on standard error.
- **No `--quiet-acknowledged`.** Only the TOML field
  `acknowledge_code_exec = true` silences the interpreter warning; there is no
  command-line option for it.
- **Broad drive root in the literal form.** A whole-drive root written as
  `//c` or `//d/` is anchored exactly like `C:/` or `D:/`, but the one-line
  broad-root warning is only produced for `/`, `~/` and drive roots written
  with a drive letter and colon. Drive-letter roots are also reported on one
  combined line, not one per root. This limit predates `--autonomy` and is
  unchanged by it.
- **Repeated disclosures.** Some limits are stated more than once: in a
  coverage report line, in the fixed advisory lines and in this document.
  The repetition is deliberate, so each place stands on its own.
- **Summary counts.** The default `summary:` line is a short count, not a
  proof. Known gaps of the counts: with `--autonomy`, the permission entry
  count includes the control-plane protection entries the generator adds
  itself, so it is higher than the number of entries you configured; with
  `full`, `--autonomy`, `protect_control_plane = false` and only relative
  `always_allow.paths`, the workspace root is counted as used although those
  allows are dropped, so the not-emitted count is one lower than it could be;
  the same directory written with and without a trailing slash is counted as
  two roots; a root that cannot be anchored and is not listed in any directory
  key appears only as a `not translated:` line, not in the requested-items
  count. The configuration itself is not affected by any of these.
- **Other anchored allow globs.** In `always_allow`, tool-name globs other
  than the explicit MCP forms, such as `*_suffix`, are not translated; they
  are omitted and reported. Native matching of such globs is untested here.
- **Whole-tool `Bash` detection is exact.** Only the exact tool name `Bash` in
  a category matcher counts. `Bash(*)` is not a form the matcher emits (it is
  omitted and reported), and an ask tool-name glob such as `*` or `Ba*` that
  would also match `Bash` is not detected, so it leaves
  `autoAllowBashIfSandboxed` unchanged.
- **Wildcards in control-plane bases.** The `denyWrite` literals and `Edit`
  denies built from a root or cwd that itself contains `*`, `?` or a paired
  `[...]` are not
  escaped; they act as wildcards, which can only broaden the denial.
- **Unusual directory names in control-plane paths (accepted limitation).**
  Only a workspace root, current directory or install destination whose own
  name contains `*`, `?` or `[` is affected; ordinary paths are not. On macOS
  the control-plane denies built from such a literal can also match other
  directories, which broadens the denial beyond the intended path. On
  Linux or WSL2 an install destination with these characters is omitted from
  the control-plane protection although a literal `denyWrite` could express it.
  Review rated both as high, but they are left unfixed on purpose because
  they only appear with unusual directory names; rename the directory to
  avoid them.
- **Installer destination coverage is per layer.** A destination with a `*`,
  a `?`, a paired `[...]` (other than the documented literal component such
  as `[user-id]`), a reserved character or a drive path loses the
  affected layer (reported in
  the coverage report); the file is then not protected by that layer.
- **Bracket components in sandbox paths.** Only the documented literal shape
  (a whole lowercase component like `[user-id]` with a descending range) is
  kept in sandbox lists. Other bracket forms that Claude Code may also treat
  literally, such as `[a-z]` or `[slug]`, are still omitted because the
  documentation leaves them ambiguous; the report line for them still names
  `[...]` generally.
- **`strict` keeps the native default.** With `--autonomy` and `mode =
  "strict"`, no `defaultMode` is written, so Claude Code's own default mode,
  or a `defaultMode` from other loaded settings, applies; strict's two
  confirmations are not enforced natively.
- **"Manual merge" wording.** The coverage report says the autonomy sandbox
  keys are generated for manual merge, while the installer writes one
  standalone file and the recommended path is to load it with one
  `--settings`. Both describe the same keys; merging by hand is optional and
  the report wording is not adjusted for the installer.
- **Unverified runtime behavior.** Native Windows path matching, native `deny`
  under `bypassPermissions`, `Read(*)` and `Edit(*)` by version, and managed
  settings are unverified. The 2026-12-07 real-session results are in
  [Real-session results (R4)](#real-session-results-r4); the status rows above
  stay pending only where that section says so. The benchmark prompt counts
  are in the README.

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
