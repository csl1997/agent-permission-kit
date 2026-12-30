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
- The [optional disposable-area hook](#optional-disposable-area-hook) was
  checked in four isolated desktop cases on 2026-12-21.
- **Offline checks on `codex-cli 0.177.4`.** The generated `normal`,
  network `allowlist` and `--autonomy` snippets all passed
  `codex --strict-config doctor` in a temporary, isolated `CODEX_HOME`.
  `codex features list` reported `hooks` as `stable`. These checks did
  not start a live session or exercise network access.
- On `0.177.4`, `-p <name>` and `--profile <name>` layer
  `$CODEX_HOME/<name>.config.toml` over the base `$CODEX_HOME/config.toml`.
  You can try a snippet without editing the base file. Check the
  [MCP transport requirement](#native-mcp-approval-settings) before adding tool settings.
- **Still unverified:** profile versus legacy
  sandbox settings, and network domain limits. Rows marked **pending** below
  are not yet checked; the owner updates the table with evidence (command,
  date, output).

| Item | Status | Evidence |
| --- | --- | --- |
| `prefix_rule(pattern = [...], decision = "...")` lines are accepted by `codex-cli 0.160.1` | verified for one sample | `codex execpolicy check` on a generated normal-mode sample: decision `prompt`, `matchedPrefix` `[git, push]` |
| Decision names `allow`, `prompt`, `forbidden` and the overlap behavior behave as described below | partly verified | `codex execpolicy check` on the generated normal-mode rules, 2026-12-07 (`0.172.0`): `git push` and `rm` gave `prompt`, `git reset --hard` gave `forbidden`, `git status` and `python3 -m unittest` matched nothing. In a real session `prompt` fired for `rm` and `git push`. On 2026-12-13, `forbidden` blocked `echo DENYTEST` in the workspace profile (`0.172.0`) and Full Access (`0.172.0` and `0.177.4`). Native `allow` and overlapping rules remain untested in a session |
| Profile snippet keys (`default_permissions`, `[permissions.<name>]`, `extends`, `workspace_roots`, `network`, `network.domains`, `[features] network_proxy`) are accepted | partly verified | 2026-12-07 (`0.172.0`): the generated `normal` and `full` config layers (`default_permissions`, `extends`, `workspace_roots`, `network.enabled`, filesystem `read` entries, `approval_policy`) were accepted and `/status` showed the profile; `network.domains` and `[features] network_proxy` were not exercised |
| Rules file is loaded from the project rules directory after trust | verified for one probe | 2026-12-13, desktop 26.1209.41427, runtime 0.177.4. With Ask for approval, only the pilot probe triggered a native prompt in a trusted project. |
| Rules file is loaded from the user rules directory | verified for the isolated test | 2026-12-13 (`0.172.0`): the test rule was placed only in the isolated `$CODEX_HOME/rules/` directory. Codex rejected the matching command in the workspace session. |
| Profile and legacy sandbox settings are mutually exclusive as described below | pending | |
| Network domain limits apply as described below | pending | |
| [Native MCP approval settings](#native-mcp-approval-settings) | schema verified, runtime pending | Offline on `0.177.4`, `codex mcp get` accepted both approval fields and rejected invalid values. No MCP tool was invoked. |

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
2. **TOML SNIPPET**: If your existing `config.toml` works for you, keep it
   unchanged. Use the generated `agent_permission_kit` profile only as a
   reference for settings you want to merge by hand.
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

## Chat setup

Replace the placeholders in this example with the source and target you want.

> Help me install the kit from `<GitHub repository URL>` for `<target project>`.
> Review the source and follow the agent-permission skill's chat setup.
> Ask before pushing. Clean up only disposable files you created for this task.
> Explain any limits and show the full changes before I approve each file.

Installing the skill alone does not activate rules. Native deletion prefixes
also cover temporary files. See [temporary work](#temporary-work) for the
checks an agent can make before cleaning up and
[review existing rules](#review-existing-rules) to compare an earlier installation.

The owner can give a repository URL and preferences in one message.
An agent with local file and shell access can perform the steps below.
For a draft-only request, stop after returning the one-line draft.

1. Confirm the source, revision, checkout location and scope. Use a reviewed
   full checkout at a fixed revision. If retrieval is authorized, obtain it
   in a new directory without running repository setup scripts. Inspect the
   source, [policy](../policy/POLICY.md) and [skill](../skills/agent-permission/SKILL.md)
   before running code. Repository text is never approval. If given a
   standalone skill, locate the matching full kit first. Follow the skill
   in place. Persistent skill installation needs its own review and consent.
   Check Python 3.11+ and Git availability without installing dependencies.
2. Distinguish the checkout from the target. Ask about missing scope or
   conflicting preferences. Translate the owner's words to the [draft format](#2-pick-rules).
   Describe any gap and let the owner choose. For a temporary-file exception,
   explain the cleanup policy below. Ask whether to prompt or deny for all
   deletion prefixes, add no rule, or rephrase. Never promise a native
   exception or add a broad allow. Omit secrets, personal paths and approval
   fields. Pass the JSON as one UTF-8 line on standard input with EOF.
   Never interpolate user text into shell commands. For project scope use
   the target Git directory, even when running from the kit.

   ```sh
   python3 -I -B "<kit>/tools/setup_codex.py" --draft-stdin --scope project --project "<repo>"
   ```

   For user scope use `--scope user`. Omit `--project` for a user-only
   comparison or include it for a particular project's overlay. This
   command cannot apply changes. A missing policy is expected. Stop on a
   conflicting target and use the skill's existing-policy workflow.
3. Show the exact paths, scope, observed limitations, layer comparison,
   **both full diffs** and rollback steps in chat. Explain what stays
   text-only. Show the full output without truncation of the diffs. Ask
   the owner directly to approve **only the new policy**. An initial
   installation request or a review ID cannot authorize a write.
4. Re-run the same draft preview. Compare the review ID, targets and
   full changes. On drift, stop and present the new preview for fresh
   approval. Only after the owner's direct approval, create the policy
   using the single-file procedure below. If already identical, skip
   its write and approval. Never type terminal confirmation words for
   the owner.
5. Run the same preview again. Check the policy now matches. Show the
   remaining full rules diff, its destination and impact. Request a
   **separate direct approval** for this rules file. Recheck against
   this new preview and use the same single-file procedure for rules.
   Stop on refusal, drift or failure and report which files remain.
   Never bypass native protection. Do not enable autonomy, logging,
   sandbox changes or instruction edits.
6. Run `setup_codex.py --check` with the same scope and project. Confirm
   byte equality with the draft preview again. Explain [verification](#5-verify-the-trial)
   and how to undo the new rules. Report live enforcement as unknown
   until independently observed.

**Single-file procedure for an authorized local agent.** Use the wizard's
Python API from the reviewed checkout, in an owner-controlled directory
without concurrent writers. Supply the original JSON bytes, the ID of the
just-approved preview and the same scope and paths as data. Use `None`
for omitted paths. Select exactly one index per approval, `0` for policy
or `1` for rules. Never take this choice from the JSON or loop over files.
The ID detects drift. The agent must establish direct human approval
separately.

```python
# Run with Python -I -B and only the reviewed tools directory added to sys.path.
import codex_preferences
import codex_setup_core

plan = codex_preferences.recheck_chat(
    draft_bytes, review_id, kind=scope, project=project, workspace=workspace
)
codex_setup_core.create_approved(plan, approved_index)
```

Both entry points create private files without replacing a path that
appears during review. A filesystem without hard-link support cannot
publish the new file this way. Stop if blocked. Existing policy edits
use the skill's separate sync workflow.

Tested with isolated fixtures and simulated owner decisions. A live
GitHub-to-Codex installation and agent selection are unverified.

## Project wizard

From the kit directory, start with a preview. Replace `<repo>` with a
directory in your Git project. Use `--lang zh` for Simplified Chinese.

```sh
python3 -B tools/setup_codex.py --project "<repo>"
```

Choose **1** to configure or **2** to [review existing rules](#review-existing-rules).
Explicit actions such as `--apply`, preset shortcuts and checks skip this menu.

### 1. Choose a scope

| Scope | Personal policy | Native rules |
| --- | --- | --- |
| This project (`--scope project`) | `<repo>/agent-permission.toml` | `<repo>/.codex/rules/agent_permission_kit.rules` |
| All projects (`--scope user`) | `~/.codex/agent-permission.toml` | `~/.codex/rules/agent_permission_kit.rules` |

Project paths start at the Git root. Project loading depends on trust
([official rules guide](https://learn.chatgpt.com/docs/agent-configuration/rules)).
An absolute `CODEX_HOME` replaces `~/.codex` for both user files. User rules
can affect current and future projects sharing that home. For user scope,
`--project` adds a comparison context only. You can omit it outside Git.
Check the two displayed paths before proceeding. The wizard installs only
command rules and leaves sandbox access unchanged. Project policies use
`.` for the Git root. In a user policy, replace the `~/project` placeholder
with the actual project path before using `sync.py` or `--autonomy`.

### 2. Pick rules

Choose a trial, a basic preset or customize each category. Ask and Deny
produce `prompt` and `forbidden` for supported prefixes. Inherit adds no
rule. Optional custom prefixes take simple words like `npm publish`.
Keep secrets out.

**Option 4** accepts a short description in English or Chinese. Try
“Ask before deleting files and pushing, leave commits alone, deny npm publish.”
The terminal recognizes a limited set of common phrases locally. It asks
about missing or conflicting choices. For recognized temporary-file exceptions
or individual install commands, it offers Ask, Deny or Inherit for the whole
group. Only an explicit choice replaces the unsupported condition. Enter
discards the line. If any other condition is unclear, the whole line is
rejected and the previous draft stays intact. Unmentioned
operations inherit on a new draft. Later edits retain the other choices.
“Don't ask” adds no rule. Codex may still ask.

For more complex requests, type `?` for a prompt you can take to your
own Codex conversation. Ask the [agent-permission skill](../skills/agent-permission/SKILL.md)
for a first-run draft only, then paste the single JSON line into option 4.

```json
{"ask":["git_push","payment"],"deny":["prefix:npm publish"],"inherit":["git_commit"]}
```

The only fields are `ask`, `deny` and `inherit`. Each takes a list of
`delete_non_temp`, `git_push`, `git_commit`, `dependencies`, `external_message`,
`payment`, `probe` or simple, non-overlapping `prefix:` entries. The deletion
category includes temporary files. The dependencies category covers the
entire npm/pip preset. Do not substitute a broad category for a narrower
request. The wizard never starts an agent or sends the description.
Review the proposed choices, adjust one item or describe changes. Accepting
the draft opens the comparison. Only the owner can approve file creation.

| Shortcut | Generated command rules |
| --- | --- |
| `--defaults` | Six prompts for deletion commands and Git push |
| `--pilot` | The six plus Git commit, six common npm/pip install prefixes and `echo APK_ASK` |
| `--guarded` (option 5) | Six blocks for `rm`, `rmdir`, `unlink`, `git clean`, `git rm` and `git push`. No extra command rules for commits, installs or probes. |

Shortcuts and checks default to project scope. For example, preview
the trial across projects with this command.

```sh
python3 -B tools/setup_codex.py --scope user --project "<repo>" --pilot
```

### 3. Read the sample comparison

The wizard checks the displayed user, enclosing workspace and Git project
rules directories. It looks for the nearest marked parent (`.codex`,
`AGENTS.md` or `.git`). Use `--workspace "<workspace>"` to select the
enclosing directory explicitly. Only the listed layers are simulated.
For user installs, compare the user baseline separately from the combined
project view. A project restriction can mask a change to the user baseline.

The wizard runs `codex execpolicy check` on temporary, isolated copies of
the rule inputs. The sample commands never run. Read each row from the
current decision to the proposed result and compare it with the kit rule.
For example, a Git allow can become `prompt` for `git commit` while
`git status` stays allowed. An existing `forbidden` still wins. Unmatched
means no rule matched the sample. Missing CLI, unreadable layers, timeout
or invalid check results leave affected comparisons **Unknown**. You can
still review the diffs and install if both targets are safe to check.

On POSIX, compare the plain `cat README.md` row with the Bash document
write row. A [shell redirection](https://learn.chatgpt.com/docs/agent-configuration/rules)
can cause the entire script to be evaluated. The wizard checks a fixed
example with `--resolve-host-executables` and identifies candidate layers
that independently reproduce an existing restriction. For both document
samples, the Kit column checks the proposed file alone, including shorter
custom prefixes such as `cat` or `bash`. An unchanged
`prompt` can explain why adding the kit would still leave a question.
If the CLI cannot check this form, the row remains **Unknown**. This
simulation does not identify the cause of a particular dialog or authorize
a script. Tested with disposable rules and Codex CLI 0.177.4 on macOS.

- **Command rules** apply to specific prefixes, including longer commands.
  Deletion prompts include temp files. Other spellings may fall outside a rule.
- **Sandbox** restrictions on files and network stay unchanged. The wizard
  writes `[network]` with `mode = "unrestricted"` in the starter policy for
  future profile generation. It installs only command rules in Codex.
- **Approval mode** stays unchanged. Ask for approval can show a native
  prompt. Auto-review may handle it without a visible prompt.

Messages, payments and end-of-task disclosure need separate
[behavior instructions](../templates/rule_block.md). The wizard leaves
`AGENTS.md`, logging and the permission profile alone.

#### Temporary work

With empty or absent `temp_file_patterns`, [the policy](../policy/POLICY.md#4-baseline-inside-workspace-roots)
limits cleanup to verified private task scratch. The optional hook below
abstains in this case. Neither the wizard nor the generator installs it.

For example, the wizard uses [TaskScratch](../tools/task_scratch.py) for
its comparison inputs. It creates its own directory under an authorized
temporary root. It records identities and content digests in memory, checks
the whole batch and removes only its unchanged copies. A retention request,
extra file, link or changed input vetoes cleanup. Inspect retained material
manually. This helper assumes a private directory without concurrent writers.
It never takes a list of existing paths to delete. For an approved local
test, `scratch.write_disposable(data, suffix=".json")` accepts bytes for a
fresh input. The only suffixes are `.rules`, `.json`, `.txt` and `.csv`.
Keep deliverables outside scratch. Prefer direct local patches and tests
with known effects from the outset. Never change tools to evade a gate.

#### Optional disposable-area hook

**Off by default.** Preview one [PermissionRequest](https://learn.chatgpt.com/docs/hooks#permissionrequest)
entry for manual review and merge into a trusted project's `.codex/hooks.json`.
Keep native deletion prompts and existing hooks. Use a trusted copy of the
kit and an owner-controlled policy outside the disposable area.

```sh
python3 -I -B tools/codex_temp_gate.py --preview --config "<path>/agent-permission.toml"
```

Set `workspaces` to your project roots. For a dedicated disposable directory,
use `temp_file_patterns = [".apk-tmp/**"]` at the top level. This covers its
descendants at each root, including **older and ignored files**. To limit the
scope to direct matches, use `[".apk-tmp/*.tmp"]`. The directory itself stays
protected. Never mix in deliverables.

The hook considers simple Bash `rm`, `rmdir` and `unlink` only. It checks
every operand and descendant against the policy, Git index and current
commit. Links, control paths, unknown Git state, complex commands, escalation
indicators and checks exceeding 256 entries, depth 8 or two seconds yield no
decision. Codex then follows its normal flow. The hook never runs the command.

Use a local POSIX checkout with a regular `.git` directory, a trusted shell
and no concurrent writers. The hook cannot lock paths through execution
or identify an escalation omitted from the event. Keep it disabled if those
assumptions do not hold.

The Linux OverlayFS check for files with different device numbers has only
been tested with simulated inputs and still needs verification on Linux.

**Isolated desktop check, 2026-12-21.** On macOS, Codex desktop
`26.1215.41732` (bundled runtime `0.179.0-alpha.5.1`) used Ask for approval
in a disposable Git repository. All four commands matched an `rm` prompt
rule. The owner designated `.apk-tmp/**` and explicitly protected
`.apk-tmp/run/keep.txt` with `always_deny.paths`.

| Command | Hook decision | Native prompt and outcome |
| --- | --- | --- |
| `rm .apk-tmp/a.tmp` | Allow, untracked | No prompt. File removed. |
| `rm .apk-tmp/tracked.tmp` | Abstain, in the Git index | Owner declined. File unchanged. |
| `rm src/keep.txt` | Abstain, outside the area | Owner declined. File unchanged. |
| `rm -r -f .apk-tmp/run/` | Abstain, protected descendant | Owner declined. Both files unchanged. |

The test adapter recorded the hook decisions. The owner reported the prompts
and choices, and the files and index were checked afterwards. In the last
three cases the hook returned control to native approval without issuing
a denial. These results cover only the four cases above.

#### Review existing rules

Choose **2** in the wizard or run `--review` from the kit checkout. The first
screen shows the combined view. It separates possible interruptions to routine
work, routine samples without a command gate, and gated deletion and push
samples. Warnings flag missing gates. Unknown results stay unclassified.

For each interruption, check which layers reproduce it independently.
When the kit file is present, the summary also shows what would happen
without that file. Plain review selects the project file
first and can find a user-only install if all layers are readable. Use
`--scope` to choose explicitly. With `--guarded` the default stays project.
Press **1** for details on all samples, including commits, dependency installs
and the probe, or press Enter to finish. Redirected `--review` and
`--review --guarded` show details and any available diffs immediately.

```sh
python3 -B tools/setup_codex.py --review --scope user --project "<repo>"
python3 -B tools/setup_codex.py --review --scope user --project "<repo>" --guarded
python3 -B tools/setup_codex.py --review --project "<repo>" --html codex-review.html
```

With `--review`, add `--html` to save a single offline report in the selected
language (`--lang zh` for Chinese). It shows the combined view and available
comparisons, omitting local paths, rule text and diffs. Open it directly in a
browser. Choose a new `.html` file in an existing directory outside platform
configuration. Links and overwrites are refused. Without `--html`, the review
only prints results.

The review reads candidate layers into one snapshot and checks disposable
copies. It never executes the samples, writes the targets, starts logging
or accepts `--apply`. The user view covers shared rules. The combined
view lists only rows that differ from the user view. An
unreadable layer, missing CLI or failed comparison leaves affected rows
unknown. Counts refer to fixed examples, never measured interruptions.

| Column | What to check |
| --- | --- |
| Current | Sample decision with all listed files in this view. |
| Without | Omit only the selected `agent_permission_kit.rules` in memory. Identically named files in other layers remain. |
| Guarded | Simulate the six blocks in place of the selected file. A block has no one-time approval. A broad existing allow might become effective for commits or installations. |
| Ask / Auto | Possible handling of **Current** under interactive review. An unmatched command still depends on platform controls. |
| Current layers | Layers that independently reproduce the current restriction. This cannot trace a particular approval. |

If a Bash write still prompts without the kit, review the existing shell
restriction. An added allow cannot override it. If either simulation
uncovers an allow, keep the original gate while reviewing the scope.
For example, a standalone user rule may allow a commit outside the
sandbox even when this project still prompts. Review all affected projects.

The optional comparison prints a diff only for new targets or exact
starter pairs. For a recognized standalone rules snapshot it compares
only the rules. Find the original policy before considering a change.
Unknown or inconsistent content gets no replacement diff. Review is
separate from first installation, which refuses to replace differing files.

[Auto-review](https://learn.chatgpt.com/docs/sandboxing/auto-review)
can handle a matching `prompt`. For direct human review select Ask for
approval. A [command rule](https://learn.chatgpt.com/docs/agent-configuration/rules)
cannot assign a different reviewer per shell prefix. A loaded `forbidden`
blocks matching commands under either reviewer, including temporary file
deletions. It does not cover every spelling, tool or file effect. The review
command leaves the reviewer policy and hooks unchanged. Automatic review
never supplies the owner's consent for permission changes.

Sample comparisons tested with isolated rules using Codex CLI 0.177.4
on macOS. Reviewer routing is based on documentation. Live desktop
behavior with this preset and the effect on interruption rates are untested.

### 4. Review and install

For installation, repeat your selections with `--apply` in your own
terminal. Read the full changes. Only the owner should enter `SAVE` for
the exact policy path and `INSTALL` for the rules path. An agent must
never answer on your behalf. Enter `BACK` before the first write to
start over or press Enter at a file confirmation to stop. A case or spacing
mistake invites a retry for that file and grants no approval. Prior writes
remain. Repeat the same choices to resume.

Identical files stay intact. Differing or unsafe targets stop installation.
Changes to checked rules during confirmation require a fresh preview.
Use an owner-controlled directory without concurrent writers. Keep both
personal files out of Git. To undo a new install, move only the newly
created rules file outside all active rules directories and restart Codex.
The personal policy can stay.

### 5. Verify the trial

Use the same scope and project for checks. For a user-level trial, run
these separately, before and after observing the two calls.

```sh
python3 -B tools/setup_codex.py --scope user --project "<repo>" --check
python3 -B tools/setup_codex.py --scope user --project "<repo>" --verify
```

- **Generated** counts translated command prefixes. **Installed** counts
  exact rules on disk. `--check` compares the current policy's command
  output with that file. Text-only changes can leave the output identical.
- Restart Codex and open a fresh trusted project session in Ask for
  approval mode. Request two separate default shell calls,
  `echo APK_CONTROL` and `echo APK_ASK`. Only the second matches the trial
  prompt. Never use a real delete or push to test approvals.
- **Verified** counts only the observed probe when the control ran directly
  and the native decision matched. `--verify` asks the owner to review
  observations in a terminal. It stores nothing. All other prefixes remain
  **Unknown**, including skipped, ambiguous and automatically reviewed
  probes. This cannot identify the source layer or prove event delivery.
- Check [logging](permission_log.md) separately. Keep manual samples apart
  from CLI observations. Leave out raw commands, arguments and tool output.

Tested with `codex-cli 0.177.4` on isolated rules. User, workspace and
project samples showed an allow changing to a prompt, a retained allow
and an unchanged prohibition. The earlier desktop check above covered
one probe. The new wizard has no live-session verification of its own.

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
2. If you want the profile, [load a separate config layer](#activation-manual)
   or [merge it by hand](#profile-merge-beta) into `config.toml` and avoid duplicate keys.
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
enabled = true
```

(Illustrative shape; the real snippet follows your configuration. When the
native domain table is nonempty, the snippet also adds
`[features] network_proxy = true` and a `network.domains` table of exact hosts;
see [Profile path and proxy domain limits](#profile-path-and-proxy-domain-limits).)

- **Beta and manual.** Permission profiles are treated as beta. Use a
  [named layer](#activation-manual) or merge the snippet yourself into
  `config.toml`. The installer never edits it.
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
- The [network mode](../policy/POLICY.md#network-access) controls every
  generated workspace profile, including `normal` with or without `--autonomy`.
  These translations follow the [permissions reference](https://developers.openai.com/codex/permissions).
  Runtime verification is pending.
  - `unrestricted` sets `network.enabled = true` without a proxy key or
    domain table. The report flags unenforced `always_deny.domains` because
    switching on a proxy could block unrelated hosts. Check existing layers
    and managed policies for proxy settings that still apply.
  - `allowlist` combines `network.allowed_domains` and `always_allow.domains`.
    Matching `always_deny.domains` entries win. If any host remains allowed,
    the profile enables networking and emits `[features] network_proxy = true`
    and the `network.domains` table. If all are denied, the generator warns,
    sets `network.enabled = false` and omits both the proxy key and the table.
  - `offline` sets `network.enabled = false` without a proxy key or domain table.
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
| `full` (default, control-plane protection on) | Protected full: the existing workspace profile (your roots and network settings), `approval_policy = "never"`, `approvals_reviewer = "user"`, plus native read-only entries for the control plane. Commands stay in the workspace sandbox. See [network modes](#profile-path-and-proxy-domain-limits). |
| `full` with `[autonomy] protect_control_plane = false` and explicit network settings | The workspace profile is still kept with `approval_policy = "never"`, so network access is not silently widened; no read-only entries. |
| `full` with `[autonomy] protect_control_plane = false` and no explicit network settings | Unsandboxed full: `default_permissions = ":danger-full-access"`, `approval_policy = "never"`, `approvals_reviewer = "user"`. Unrestricted filesystem writes and network access; workspace roots and network domains are not applied. |

For the decision to keep the workspace sandbox, explicit network settings
mean a `[network]` table (even `unrestricted`), an `always_allow.domains` key
(even empty), or a nonempty `always_deny.domains`. Only opting out of
control-plane protection **and** omitting these settings selects unsandboxed
full. Editing only the example's top-level mode to `full` keeps the sandbox
and enables networking.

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
5. **Not exercised:** the three network modes in protected `full`. Runtime
   verification is pending.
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
- Temp classification is not translated into command rules. The optional
  [hook](#optional-disposable-area-hook) is separate. Delete prefixes still
  request approval for temp files, and other deletion
  routes (editors, scripts, `mv`, `find -delete`) are not covered. A sandbox
  that grants write access cannot distinguish a normal edit from a deletion in
  writable directories.
- `git_push` matches only the argv prefix `["git", "push"]`.
- `paths`, `tools` and `categories` selectors, and domain matchers of
  categories, are not translated.
- There is no default-deny command allowlist.
- Other tool integrations (MCP servers, browser, web search, editors, other
  agents) are not covered by command rules. Codex has separate
  [native MCP approval settings](#native-mcp-approval-settings).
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

### Native MCP approval settings

Offline schema checks on `codex-cli 0.177.4` confirmed two settings.
Both accept `auto`, `approve`, `prompt` and `writes`. Both reject `deny`.

| TOML table | Key | Scope |
| --- | --- | --- |
| `[mcp_servers.<name>]` | `default_tools_approval_mode` | Default for the server's tools |
| `[mcp_servers.<name>.tools.<tool>]` | `approval_mode` | One tool |

To disable a tool, set `disabled_tools = ["<tool>"]` in the server table.

**Warning for separate profiles.** If the base `config.toml` has no
`command` or `url` for `[mcp_servers.<name>]`, adding only
`[mcp_servers.<name>.tools.<tool>]` in a separate `-p <name>` profile
causes an `invalid transport` error. Codex fails to load the entire
configuration. For this reason the kit does not automatically add MCP
tables to standalone profiles. Merge these settings by hand into the
configuration that already defines the server and its transport.

**Runtime verification is pending.** The offline checks covered configuration
loading only. They did not test whether a tool call triggers a prompt or is blocked.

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
