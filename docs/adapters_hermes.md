# Hermes Agent adapter

The kit generates a JSON policy for a `pre_tool_call` shell hook. It prints a
YAML merge example. Only the JSON snapshot is installed. The hook protocol
and approval settings were checked against Hermes Agent v1.0.0 source.
**Runtime verification is pending**, including CLI and gateway prompts,
unattended behavior and enforcement. No reduction in prompts has been measured.

## Preview and install

Run from the target Git root with Python 3.11 or newer. Use a trusted,
stable copy of the kit. The command in the YAML refers to its script by
absolute path, so moving the kit requires a new review.

```sh
python3 -B "<kit>/tools/generate_hermes.py" --config agent-permission.toml --verbose
python3 -B "<kit>/tools/install_hermes.py" --config agent-permission.toml
```

The generator uses the current directory as its example project root.
Use the installer preview for the actual destination. The equivalent sync
target is `python3 -B "<kit>/tools/sync.py" --target hermes`.
Use the same options for preview, installation and subsequent drift checks.

| Option | Destination directory |
| --- | --- |
| Default or `--scope project` | `<git-root>/.hermes/agent-hooks` |
| `--scope user` | `~/.hermes/agent-hooks` |
| `--target-dir DIR` | Exactly `DIR`, overriding scope |

Review the POLICY JSON, CONFIG.YAML SNIPPET and COVERAGE REPORT. Keep
credentials out of selectors. Command tokens, tool names and protected
paths appear in the snapshot. Keep it local and out of version control.

[Hard rule 1](../policy/POLICY.md#3-hard-rules) applies in every mode.
Compare the proposed snapshot with any existing file. Only after the
human directly approves the complete diff on the spot, repeat the installer
command with `--apply`. The installer writes
`agent-permission-kit.hermes.policy.json` with mode `0600` on POSIX,
backs up differing bytes in a timestamped `.bak`, replaces atomically and
verifies by byte-for-byte readback. Use directories under your control.
It refuses links in the directory chain and linked or non-regular targets.

## Activate manually

Review the full diff separately for each manual permission change. After
direct approval, merge the printed keys into the active profile's
`~/.hermes/config.yaml`, preserving existing entries. Avoid duplicate YAML
keys. Keep the hook command from the preview, including its shell quoting.
The following example uses placeholders.

```yaml
approvals:
  mode: manual
  cron_mode: deny
  single_query_mode: deny
  unattended_mode: deny
  deny:
    - "git reset --hard"
    - "git reset --hard *"
hooks:
  pre_tool_call:
    - command: "python3 -B '<kit>/tools/hermes_gate.py' --policy '<dir>/agent-permission-kit.hermes.policy.json'"
      timeout: 15
      fail_closed: true
```

The hook timeout is in seconds (1–300). The example leaves out `matcher`
so all tool names reach the gate. A custom matcher must match the entire
tool name. On first use the human must confirm registration in a terminal.
Hermes maintains `~/.hermes/shell-hooks-allowlist.json`. The kit never
writes that file. Project scope selects a snapshot location only. Check
which projects the active profile will use it for.

Use `manual` when you need human approval. `smart` can delegate decisions
to a model, which cannot provide human consent. `approvals.mode: off` and
`--yolo` skip hook approval requests but do not bypass a hook block.
For individual servers you can review `mcp_servers.<name>.trust: untrusted`
separately. The generator does not edit server definitions.

## Hook decisions

Hermes sends one JSON object on stdin with `hook_event_name` set to
`pre_tool_call`, a `tool_name`, a `tool_input` object and context such as
`cwd`, `session_id`, `profile` and `extra`. The gate reads only the local
snapshot and the event. It does not execute the proposed command, write
logs or contact a service.

| Match in priority order | JSON response |
| --- | --- |
| Protected file write or matching deny | `action` is `block` with a fixed message |
| Matching allow | `{}` leaves other Hermes checks in place |
| Matching ask in normal or strict mode | `action` is `approve` with a fixed message and stable per-rule `rule_key` |
| Other calls, including an ask in full mode | `{}` |

`approve` requests the native human decision. It does not grant permission.
Hermes uses `action` here and ignores Claude Code's `decision` field.
The CLI or gateway may offer once, session, always or deny. Prefer once
for a single decision. A remembered choice can cover other arguments
matching the same rule. Timeout or a missing human channel defaults to
denial. Invalid snapshots and malformed events produce a block.

- For `terminal`, the gate checks prefixes separately across command
  separators, pipelines, parentheses and newlines. Redirection alone
  does not trigger a block. An allow covers only its own segment.
  Any deny blocks the whole command. Otherwise an uncovered ask requests
  approval in normal or strict mode. Multiple distinct asks share one
  request with a separate key for that set of rules.
- The lightweight lexer does not evaluate shell expansions. Unclosed
  quotes and dynamic or complex syntax without a recognized match return
  `{}` for Hermes to handle through `approval/gate.py` and `approvals.deny`.
  Wrappers, aliases and indirect execution can escape prefix matching.
  Native deny globs match text, so quoting and whitespace matter.
- `mcp__server__tool`, `mcp_server_tool` and `server/tool` map to
  `mcp_server_tool`. A final `*` matches all tools with that server
  prefix. Check for overlapping names when server names contain underscores.
  Unsupported selectors appear by field and index in the report.
- `--autonomy` protects the source, snapshot, gate, shared helper,
  standard Hermes configuration and registration paths, and instruction
  files at workspace roots and the working directory. This covers
  `write_file` and `patch` via `path` or `file_path`. For a V4A patch
  without either field, the gate checks every `Update File`, `Add File`,
  `Delete File` and `Move to` header. One protected target blocks the
  whole patch. Paths are compared lexically without opening files or
  resolving links. Symlink aliases, terminal writes and other tools are outside
  that protection. Review `[autonomy]` flags before opting out.
- Enabled deletion prefixes also ask about temporary files. Workspace
  boundaries, arbitrary path and domain selectors, network controls and
  expiring learned rules are not enforced by this adapter.

## Rule text and verification

Keep the [rule block](../templates/rule_block.md) in the project instructions
that Hermes actually loads. Check for a nearer `.hermes.md` or `HERMES.md`
before relying on `AGENTS.md`. Preserve existing instructions and check the
global persona file's size. Hard rules 1, 2 and 3 and the second round of
`strict` confirmation still rely on rule text. A native approval counts
only for the exact operation the human reviewed. A refusal ends the request.

```sh
python3 -B "<kit>/tools/inspect_local.py" --repo .
python3 -B "<kit>/tools/doctor.py" --repo . --config agent-permission.toml
```

An `in_sync` result covers the snapshot only. Check the YAML binding and
first confirmation manually. To roll back, review and undo the manual hook
merge before removing a new snapshot, or restore the previous bytes from
the backup. A dangling hook can block calls when the policy is missing.
