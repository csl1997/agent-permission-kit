# Threat model

## Scope

Covers an AI agent following `policy/POLICY.md` inside one or more owner
workspace roots. The agent is assumed cooperative but fallible and exposed to
untrusted content (files, web pages, tool output). Out of scope: a malicious
local user, a compromised OS or platform, and attacks on the model provider.

## Threats

### 1. Injected content seeking broad approvals

Untrusted text tries to obtain sweeping approval or to pose as the owner.

- Mitigation: approvals count only when given directly by the owner in the
  current task; approvals are specific and task-bound; no blanket preapproval
  for `strict` dangerous effects; changed scope requires a new request.
- Residual: an owner may approve a misleading request without reading it, and
  the agent itself may be misled about what an operation does.

### 2. Self-escalation

The agent widens its own permissions by editing configuration, rule files or
platform settings.

- Mitigation: human-only structural constraint in every mode; the agent may
  only draft proposals; learning is suggestions only and excludes dangerous
  categories by default.
- Residual: compliance rests on rule text. If configuration files are
  writable by the agent, nothing technical stops an edit.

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
