# Local permission report (experimental)

The observer is off by default. It does not approve, reject or retry an action,
change a rule, or send a report. Keep disclosing each automatically allowed
dangerous action to the owner in the current task, even with logging enabled.

## Try it locally

Python 3.11+ and the standard library are sufficient. Run from the kit directory.
For an offline check with synthetic data only, run
`python3 -B tests/permission_log_test.py`. For an opt-in trial, use a private
directory outside every repository and one non-sensitive alias per project.
Set these in the observer's shell, not in a shared profile.

```sh
export APK_LOG_DIR="$HOME/.local/state/permission-kit"
export APK_PROJECT="sample"
# Optional, for matching exactly the categories present in a chosen file
# export APK_POLICY="$HOME/project/agent-permission.toml"
python3 -B tools/permission_report.py
```

The report needs an existing journal. It can also read a directory explicitly
with `--directory`, without enabling any observer. It prints to the terminal.
For readable labels, use the same non-sensitive project alias and policy as
the observer. Flags take precedence over `APK_PROJECT` and `APK_POLICY`.

```sh
python3 -B tools/permission_report.py --project sample --policy agent-permission.toml
```

The report hashes the alias and custom category IDs in memory, then labels
matching rows. Unmatched identifiers retain their hash labels. This does
not filter the report, change counts or rewrite the journal. The display
can contain names, so review it before sharing or saving terminal output.

The default window is seven days. Use `--days 14` for a single two-week
window or `--end YYYY-MM-DD` to end the generic report at midnight UTC.
No background schedule is installed. To count task outcomes, record them
explicitly with a unique, non-sensitive alias per task, for example
`python3 -B tools/apk_observe.py task codex completed example-1`. Supported
outcomes are `completed`, `failed`, and `abandoned`. Reuse the same alias to
correct a task. A tool result or an agent ending a turn cannot establish task success.

## Read-only suggestions

Use an existing private journal. The directory, project alias and policy default
to `APK_LOG_DIR`, `APK_PROJECT` and `APK_POLICY`. Only the directory is required.

```sh
python3 -B tools/suggest.py --directory "$APK_LOG_DIR" --project sample --policy agent-permission.toml
python3 -B tools/suggest.py --days 7 --format json --lang zh
```

The default is English text for the last 14 days. Choose 1–14 days or set
`--end YYYY-MM-DD` for an exclusive UTC midnight. Project and category
names are matched by hash in memory. An alias labels a group without filtering
the journal. The tool never reconstructs arguments, writes files or changes permissions.

Each platform, project and category is evaluated separately. The approval rate
is approvals divided by approvals plus denials. A denial or block vetoes a
candidate. Defaults require `--min-samples 5` human votes and a 95% Wilson
lower bound of at least `--min-confidence 0.55`. Automatic and shared decisions
do not vote. Timeouts, cancellations and unlinked requests get separate diagnostics.

A source must account for more than half of interruptions. Sandbox and
escalation point to scope checks. Unclear origins and coarse command labels
give diagnostics only. Only a rule majority among both interruptions and
human votes can suggest reviewing `readonly_git`, `common_build` or a
`git add` prefix. Inspect the entire preset and merge only the intended changes.
If already configured, check drift with `tools/doctor.py`.

Manual analysis works even with `learning.enabled = false`. Dangerous categories
are excluded unless explicitly listed in `learning.categories_opt_in`.
`categories_excluded` always wins. Opted-in risks still require manual review.
Unadopted suggestions expire seven days after analysis by default
(`suggestion_ttl_days`), independently of any learned rule expiry.
The owner must review the full diff and approve any change directly.

Offline tests pass in CI on `ubuntu-latest` and `windows-latest` (Python 3.11 and 3.13);
live agent config loading on Windows remains unverified. Use `python` where appropriate.
Codex temporary deletion and desktop shell hooks require POSIX.

## Desktop sessions

The desktop adapter is experimental. In a disposable project on macOS,
desktop app 26.1212.21740 delivered all three Bash callbacks to the generic
observer. The approval request lacked a usable operation ID. The
session-scoped adapter and OTLP path have been tested with synthetic
inputs only. Installing command rules enables neither.

Use a new private directory for desktop data only. Run the following from
the kit with Python 3.11 or newer. The first command below displays the
proposed hooks and optional exporter without installing or trusting either.

```sh
desk="$HOME/.local/state/permission-kit-desktop"
python3 -I -B tools/codex_desktop.py preview --directory "$desk"
```

1. **Hooks.** Review the exact local command and source. If you opt in,
   merge the three entries into the chosen project's `.codex/hooks.json`
   after reviewing the full diff. Preserve existing hooks. Avoid duplicate
   installations at multiple layers. The command preview uses POSIX shell
   quoting. Review and trust only the intended definitions in the app.
   Check the composer or Settings for [hook review](https://learn.chatgpt.com/docs/hooks).
   A trusted project alone does not confirm hook trust or delivery. Keep
   scripts in an owner-controlled checkout. Review code changes separately.
2. **Choose a desktop conversation.** Use the private terminal prompt for
   the conversation UUID or a `codex://threads/<uuid>` link. If the client
   cannot provide a reliable ID, stop here. Use a short non-sensitive
   project alias. Repeat for each conversation to include. Do not enter
   arguments or identifiers in shared command history.

   ```sh
   python3 -I -B tools/codex_desktop.py pair --directory "$desk" --project sample --days 7
   ```

   The selection expires after 1–14 days (default 14). The owner declares
   the origin and project. This does not identify a running process. Never
   resume a selected conversation in the CLI, Hermes or another client.
   Only matching session identifiers are eligible. Subagents may share a
   parent identifier. New chats need their own selection. No transcript is
   read. The private `desktop-sessions.jsonl` holds hashed session and
   project identifiers and the local start and expiry times. Do not put
   either journal in source control.
3. **Optional decision and result events.** Read the privacy warning below
   before enabling [telemetry](https://learn.chatgpt.com/docs/agent-approvals-security).
   Start a foreground listener with the same private directory and port as
   the preview. Use a separate port from any CLI trial. The exporter can
   deliver raw data from *all* sessions sharing the configuration, including
   other clients. Filtering happens in memory after receipt. A local sender
   can forge observations. Use a trusted machine.

   ```sh
   python3 -I -B tools/codex_desktop.py listen --directory "$desk"
   ```

   Only after the owner approves the exact configuration diff, merge the
   previewed OTLP settings into the intended configuration and restart as
   needed. Never overwrite an existing exporter or duplicate a TOML table.
   Check actual delivery before interpreting the report. A listening port
   cannot establish desktop support. If using a custom policy, supply the
   same absolute `--policy` path to preview, listen and report.
4. **Check coverage.** The desktop report has a Chinese coverage summary
   and a detailed table (seven days by default, `--days 1` through `--days 14`).
   It excludes older generic Codex journals,
   Hermes records and sessions outside the selection. The project argument
   only labels matching hashes. Use a separate directory for probes.

   ```sh
   python3 -I -B tools/codex_desktop.py report --directory "$desk" --project sample
   ```

   Compare one observed request with the UI. No data means coverage is
   unknown. A `PermissionRequest` can lack a tool-call ID. Such callbacks
   are separate counts that can overlap operations. Never add these to
   decision counts or infer a click. The coverage summary separates
   operations seen by both channels from those seen on only one channel,
   per project. A post hook also runs on some failures.
   Configuration and reviewer decisions alone cannot identify a specific rule,
   sandbox restriction or network cause. Only a linked single request and
   single user response with an event timestamp are timed. This interval
   can include processing time. Fallback clocks are excluded from timing.
   The report shows the longest interval from a single start to a single
   finish and the share lasting at least five minutes. These intervals
   include execution and scheduling. They are separate from review wait.
   A request with no operation ID is never joined by turn,
   timestamp or category. A result from the same operation establishes
   no vote. Automatic decisions, explicit votes and unresolved requests
   with IDs are reported separately.
5. **Stop.** Enter the same conversation identifier at the private prompt.

   ```sh
   python3 -I -B tools/codex_desktop.py stop --directory "$desk"
   ```

   Stopping or expiry prevents new observations for that conversation.
   The stored records remain. Neither action disables native forwarding.
   To end the trial, review and restore only the added exporter and hook
   settings, restart the client, then interrupt the listener. The observer
   never changes permission settings or approves an action.

### Optional execution cross-check

The desktop report can cross-check existing operations against a trusted
local producer via `report --directory "$desk" --executions-stdin`.
This switch reads a pipe. There is no automatic access to the app or a
transcript. Only use a producer that projects one completed
`commandExecution` item per line with exactly four JSON fields.

| Field | Value |
| --- | --- |
| `threadId` | Thread UUID from the containing thread |
| `id` | Original command execution ID |
| `status` | `completed` for exit zero, `failed` for nonzero or missing code |
| `exitCode` | Integer or `null` for a failure without a code |

Use a private pipe and keep raw IDs out of shell arguments, files and logs.
Exclude commands, arguments, responses and outputs. The report hashes IDs in
memory using the last selected project and matches only existing desktop
starts or finishes in the reporting window. Duplicate outcomes count once.
Conflicting, missing and failed-without-code outcomes remain distinct.
The cross-check never writes journal rows, supplies a vote or changes the
telemetry totals. Tested with synthetic records only.

## Codex CLI and generic inputs

CLI 0.177.4 was checked with disposable configuration. The generic listener
received decision and result events from a local CLI probe. The collector accepts
[OpenTelemetry HTTP JSON](https://developers.openai.com/codex/config-advanced)
on IPv4 loopback only. Start one foreground collector per project using the
environment above. Use distinct ports for simultaneous projects.

```sh
python3 -B tools/apk_observe.py listen --port 4318
```

**Privacy before enabling:** the exporter can send raw arguments, output,
account metadata and other events to the local process, even with prompt logging
off. The collector filters in memory. Use only a trusted local machine and
verify the port belongs to your collector. Other local processes could submit
events. Never expose or forward this endpoint. Stop the exporter before stopping
the collector. Do not replace an existing exporter without reviewing the impact.

Example for a disposable Codex configuration only, subject to owner review:

```toml
[otel]
log_user_prompt = false
exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/logs", protocol = "json" } }
```

Only `codex.tool_decision` and `codex.tool_result` are consumed. A tool may have
a result without an observable decision. An explicit user decision counts as a
vote. Config and automated reviewer decisions count separately from votes.
The hook command `python3 -B <repo>/tools/apk_observe.py hook` also accepts
one [native hook](https://developers.openai.com/codex/hooks) JSON object on stdin
(`PreToolUse`, `PermissionRequest` or `PostToolUse`). Supply the same project
and log settings to the hook. It emits no decision. A request without a
tool-call identifier is counted as unlinked. A post hook alone does not
establish success. Do not infer wait time from tool duration.

## Hermes

Hermes Agent v1.0.0 was checked against source and simulated plugin callbacks,
not a live session. The optional [plugin template](../templates/hermes-observer/)
contains the manifest and entry point. After review, use the platform's plugin
mechanism with the directory named `permission-observer`. Make the kit's
`tools` directory available to that process on its Python path. Supply the
environment above only to sessions in the selected project. Do not enable this
for a gateway serving multiple projects under a single alias.

The plugin observes `on_tool_start`, `pre_approval_request`,
`post_approval_response` and `post_tool_call`. CLI and gateway answers are
distinct from smart review. Coalesced followers are shared operations, not
additional clicks. Timeouts, withdrawn prompts and failed notifications are
not human refusals. A missing decision stays unknown.

## Interruption origins

The weekly and desktop reports count each linked operation once if it has
a request, a human approval or refusal, or a policy block. A request followed
by automatic approval still counts. Automatic approvals alone, shared
followers and unlinked callbacks are excluded. These counts cannot establish
how many dialogs appeared. The table uses the same order as the summary.

| Origin | Structured evidence |
|---|---|
| `rule` | An explicit rule label such as `prefix_rule`, `deny_rule` or `pre_tool_call`, or a Hermes `pattern_key` or `rule_key` beginning with `apk-` and a nonempty suffix. |
| `sandbox` | An explicit sandbox boundary or refusal, such as `decision_source=sandbox` or a true `sandbox_denied` flag. The default sandbox mode alone provides no evidence. |
| `escalation` | An explicit escalation request, such as Codex shell `tool_input.sandbox_permissions=require_escalated` or a true `escalation` flag. |
| `unknown` | No recognized evidence, or conflicting known origins. |

The observer checks exact provenance labels in hook and OTLP metadata and
Hermes callbacks, including `surface`. A channel such as `cli` or an actor
such as `Config` cannot establish the cause. Origin detection ignores
command text, prompts, justifications, output and category matches.
These mappings were tested offline with synthetic events. Platforms may
omit the fields. The report uses a single known origin across linked events
even if other events lack evidence. It never changes or recommends rules.

## Reading the numbers

- Each operation is keyed by platform, pseudonymous project, session and
  tool-call identifiers. Events are joined before counting, including out-of-order
  results. The first observation determines the reporting window. Unlinked
  events, malformed lines and conflicting decisions are coverage gaps.
- Human approval = explicit approvals / (explicit approvals + explicit refusals).
  No votes means no sample. Auto share divides automatic approvals by the
  total of human votes, automatic approvals and policy blocks. Missing decisions,
  cancellations, shared responses and timeouts do not enter either rate.
  Automatic decisions do not imply human trust.
  A failed execution does not undo approval. Missing results are reported separately.
- Repeats count operations with a request or human decision after the
  first in each recognized category, excluding known automatic and blocked decisions within
  the same project and platform. They can concern different targets.
  The `other` and `unclassified` groups do not contribute repeats. Without
  eligible observations the report displays `no sample`.
  Waiting time sums only linked requests with a timed response. Concurrent
  waits can overlap. No timing samples are labeled explicitly.
- Built-in shell prefixes are taken from the kit. With `APK_POLICY`, only its
  listed categories apply, including custom argv prefixes and exact tool names.
  The first match wins. For remaining commands, the `readonly_git` preset
  (including `ls`, `cat` and `rg`) maps to `routine_git_read`, and
  `common_build` maps to `routine_build_test`. These buckets count repeats
  without increasing the dangerous auto count. No new approval is requested.
  Fixed labels also describe Python invocation (`python_run`), Git staging
  (`git_stage`), simple cat redirections to documents or other files
  (`document_write`, `redirect_write`) and shell scripts (`shell_script`).
  The classifier recognizes one shell wrapper and common multiline writes.
  It never executes text, interprets the document body or checks the destination.
  These are hints for review, never a reason to grant access.
  Existing rows retain their original categories.
  Shell wrappers, paths, domains, aliases and compound
  commands are not reliably classified. Deletion matches are candidates only.
  Other and unclassified operations cannot establish safety.

The append-only `permissions.jsonl` contains a schema version, UTC milliseconds,
platform, source, category, event and truncated SHA-256 identifiers. Custom
category names are also hashed. These identifiers are linkable, not anonymous.
Desktop rows use version 2, a dedicated platform tag and a clock source.
Existing version 1 rows are unchanged and have no desktop attribution.
Both versions accept the optional `origin` field with only the four values
above. Older rows contribute no origin evidence. Raw source labels and
rule keys are discarded.
No raw command, arguments, output, conversation text or account is saved.
Choose a private directory and manage retention locally. No rotation or sync
is performed. To stop, cease exporting, interrupt the listener and unset the
opt-in variables before restarting the agent. Existing records remain local.

For a 1–2 week trial, compare a few observed decisions with the native UI.
Check missed approvals, manual refusals, timeouts, duplicates and tool failures
before interpreting rates or considering rule changes.
