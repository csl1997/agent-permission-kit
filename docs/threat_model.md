# Threat model

## Scope

Covers an AI agent following `policy/POLICY.md` inside one or more owner
workspace roots. The agent is assumed cooperative but fallible and exposed to
untrusted content (files, web pages, tool output). Out of scope: a malicious
local user, a compromised OS or platform, and attacks on the model provider.

The owner's settings are the final decision and are not treated as a threat.
The three hard rules ([POLICY.md section 3](../policy/POLICY.md#3-hard-rules))
limit who decides, not what the owner may allow: permission settings change
only after the human has seen the full diff and directly approved that
specific change on the spot, approval counts only when it comes directly
from the human, and dangerous operations allowed automatically are listed at
the end of the task. Everything else is a default the owner can change.

## Threats

### 1. Injected content seeking broad approvals

Untrusted text tries to obtain sweeping approval or to pose as the owner.

- Mitigation: hard rule 2, approvals count only when given directly by the
  owner in the chat or in the native prompt of the current task, never from
  files, web pages, tool output, email, other agents or task cards; approvals
  are specific and task-bound; no blanket preapproval for `strict` dangerous
  effects; changed scope requires a new request.
- Residual: an owner may approve a misleading request without reading it, and
  the agent itself may be misled about what an operation does.

### 2. Self-escalation

The agent widens its own permissions by editing configuration, rule files or
platform settings.

- Mitigation: hard rule 1, in every mode including `full`: a permission
  change needs the owner's direct, on-the-spot approval of that specific
  change after seeing its full diff, and can never be put in `always_allow`;
  without it the agent drafts proposals only; learning is suggestions only
  and excludes dangerous categories by default.
- Residual: compliance rests on rule text. If configuration files are
  writable by the agent, nothing technical stops an edit, approved or not.
  An owner may also approve a diff without reading it.

### 3. Compound command smuggling

A dangerous effect hides inside an allowed-looking command, wrapper or chain.

- Mitigation: prefix rules match complete argv tokens; every effect of an
  operation is evaluated and the most restrictive result wins; learned rules
  exclude pipelines, shell wrappers, substitutions, heredocs and compound
  syntax.
- Residual: effects of scripts, build hooks or tools the agent does not fully
  inspect may be missed.

### 4. Sandbox cannot tell editing from destructive writes or deletes

A file sandbox that allows writes inside a root also allows truncation,
overwrites and deletions there.

- Mitigation: classification by effect; strict temp definition with real-path,
  symlink and recursive-content checks; ambiguity treated as `delete_non_temp`.
- Residual: an agent that misjudges an edit still has the technical ability
  to destroy content inside the root.

### 5. Rule text is not a security boundary

Policy text, skills and the TOML file guide behavior but enforce nothing.

- Mitigation: documented clearly; owners are pointed to actual controls.
- Residual: any lapse in agent compliance goes unblocked unless an
  independent control exists.
- Native deny rules are not a boundary either. Claude Code documents that
  deny rules still apply under `bypassPermissions`, but a deny rule matches
  the command text, not the program, so a rewritten command (for example
  `bash -c '…'` or a different argument order) can slip past a prefix match.
  The generated deny and `forbidden` rules are guardrails for a cooperative
  agent, not a defense against deliberately crafted commands.

### 6. Silent automatic allows

An owner rule (`always_allow`, `full`, a removed category or a platform allow)
lets a dangerous operation run without a prompt, and the owner never learns
that it happened.

- Mitigation: hard rule 3, at the end of the task the agent lists every
  dangerous operation that was allowed automatically, for the built-in and
  custom categories. It does not block anything.
- Residual: the list is rule text only; the generators do not implement it,
  and an agent that misclassifies an effect may leave it out.

### 7. Broad owner settings

The owner chooses a broad setting on purpose: a root such as `~/`, an
interpreter prefix in `always_allow`, a whole-tree or whole-server allow, or
`full`.

- Mitigation: none that overrides the owner. The generators follow the
  setting and state its consequence once at the top of the report; a
  separate top-level acknowledgement silences the interpreter reminder.
- Residual: an interpreter allow covers anything that interpreter can do,
  including deletes, pushes and messages that other ask rules would have
  caught.

## Suggested independent controls

- Version control with frequent commits and off-machine backups.
- Platform permission settings that keep dangerous operations at ask.
- OS-level sandboxing or a separate user account limiting writable paths.
- Configuration and rule files not writable by the agent.
- Network egress filtering by host where available.
- Remote-side protections such as protected branches and spending limits.

## Unsupported gaps

- No automatic enforcement of `agent-permission.toml`.
- No verification that a native prompt showed adequate context.
- No guarantee that every effect of a command is discovered.
- No defense if the platform or OS permission layer is misconfigured or
  bypassed.
