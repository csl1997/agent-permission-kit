# agent-permission-kit

English | [简体中文](README.zh-CN.md)

Repository: [agent-permission-kit](https://github.com/csl1997/agent-permission-kit)

The goal: fewer permission prompts for AI coding agents, without giving up
safety. This is a design goal, not a guarantee.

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
- **Dangerous categories are gated by mode.** The built-in categories are
  `delete_non_temp`, `git_push`, `external_message` and `payment`; you can add
  your own with matchers.
- **Fixed precedence, evaluated per effect.** Human-only settings come first,
  then `always_deny`, then `always_allow`, then the mode, then adopted learned
  rules and the baseline. Each effect of an operation is decided separately
  and the most restrictive result wins.
- **Scope checks are independent.** A path outside the workspace or a
  connection to an unlisted host can still require `ask`, even when
  `always_allow` or `full` permits a dangerous effect of the same operation.
- **Learning only suggests.** It is disabled by default, only proposes narrow
  rules for you to adopt yourself, and never suggests overriding a policy
  `deny` or a user refusal.
- **Timeout is denial.** When the approval window expires without an answer,
  the result is a timeout, which counts as a denial.
- **The agent cannot change its own permissions.** Only you edit the
  settings, rule files and platform permissions; the agent may only draft a
  proposal.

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
   dangerous effects by default, in line with the policy. The kit ships no
   adapter and changes nothing automatically.

## Status / Roadmap

Available now: the core policy, the templates and the self-checks.

Planned:

- Adaptation examples for Codex, Hermes Agent and Claude Code.
- A one-command installer that previews changes by default and writes only
  with `--apply`.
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
python3 -m unittest tests/check_public_files_test.py
```

These check the public documents and the example configuration (privacy
scan, template schema and required wording). They do not test runtime
enforcement.

## License

[MIT](LICENSE)
