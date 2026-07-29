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
