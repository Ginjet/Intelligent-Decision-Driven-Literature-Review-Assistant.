# Security Policy

## Supported versions

Security fixes apply to the latest published release. Older snapshots and
unmaintained forks may not receive fixes.

## Deployment boundary

PageIndex Backend is a local FastAPI service and has no built-in authentication
or authorization. Bind it to a loopback address such as `127.0.0.1` for local
use. Do not expose it to an untrusted network without an authentication and TLS
layer, appropriate network controls, and an independent review of the
deployment.

The API can ingest documents and read evidence from its configured workspace.
Treat source documents, workspace data, logs, model configuration, and
credentials as sensitive according to your environment. Do not include real
secrets or private documents in vulnerability reports.

The absence of built-in authentication on a loopback-only deployment is an
explicit product boundary, not an authentication bypass. Reports about a
remote deployment should describe the additional controls in front of the
service and how the issue crosses those controls.

## Model provider boundary

Configured model and embedding endpoints are separate trust boundaries. The
backend may send document-derived text to an embedding service or metadata
enrichment model. The example ReAct Agent sends the user's question, replay
state, and retrieved text or metadata to its configured Chat Completions
endpoint. When vision is enabled, it also sends rendered pages or extracted
assets as image attachments.

Set each provider `base_url` only to a service that is permitted to receive the
source material. Trace redaction applies to console and JSON trace output; it
does not redact the evidence required by the model request. A `store=false`
setting means this client does not opt in by sending `store=true`. It is not a
guarantee about provider logging, abuse monitoring, or retention. Review the
provider's policy and deployment controls independently.

## Reporting a vulnerability

Contact the maintainers through a private channel provided by the repository
host or distributor. Do not disclose a suspected vulnerability in a public
issue, discussion, or merge request before a fix and disclosure plan are ready.

Include enough information to reproduce and assess the problem:

- affected version or commit;
- operating system and relevant configuration;
- affected endpoint or component;
- minimal reproduction steps or a proof of concept using non-sensitive data;
- expected and observed behavior;
- potential impact and any known mitigations.

Maintainers will use the private advisory to coordinate clarification,
remediation, and disclosure. Avoid testing against systems or data you do not
own or have explicit permission to assess.
