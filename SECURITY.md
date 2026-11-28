# Security policy

## Supported versions

MechKeys currently supports the latest 1.7.x release. Older releases may not
receive security fixes.

## Reporting a vulnerability

Please report security issues privately through GitHub's **Report a
vulnerability** button on the repository's Security tab. Do not open a public
issue for a vulnerability before it has been reviewed.

Include:

- the affected version and platform;
- steps to reproduce the issue;
- the expected and observed behavior;
- any relevant logs or configuration, with personal paths removed.

Please do not attach a diagnostic bundle until it has been reviewed for personal
information. MechKeys diagnostics never contain typed text, but they can include
device names, pack names, profile names and local paths.

## Release signing

Windows release binaries are self-signed with the project certificate. A
self-signed certificate is not trusted by Windows by default, so SmartScreen may
still show an unknown-publisher warning. Verify the SHA-256 checksum and the
certificate thumbprint in `SIGNING_STATUS.txt`; the public certificate is
attached to the release as `MechKeys-code-signing.cer`. Install it only if you
trust the publisher; checksums detect a corrupted or substituted download but
are not a substitute for a publicly trusted certificate.

## Scope

MechKeys runs locally as the signed-in user. It is not a privilege boundary and
does not claim to protect against malware already running in the same user
account. Reports about that trust model, or about deliberately modified local
configuration, are usually out of scope.

Useful reports include:

- unintended network activity or telemetry;
- keystroke or typed-text disclosure through logs, traces or diagnostics;
- path traversal, archive extraction, or resource exhaustion in pack imports;
- privilege escalation, unsafe startup entries, or installer issues;
- code execution through configuration or update paths.

## Disclosure

After a report is confirmed, a fix and advisory will be prepared before public
details are shared. Credit is given on request.
