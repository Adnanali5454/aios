# Security policy

## Reporting a vulnerability

Please **do not** open a public issue for security problems.

Report vulnerabilities privately through GitHub: open the **Security** tab of this repository and choose **Report a vulnerability**. Include the affected version or commit, steps to reproduce and the impact you expect.

You can expect an acknowledgement within a few days. Once a fix is available it will be released and the advisory published, with credit to you unless you prefer otherwise.

## Supported versions

Security fixes are made on the `main` branch.

## Hardening checklist for self-hosters

- Generate every secret in `.env` with a cryptographically secure generator (for example `openssl rand -hex 32`).
- Serve the app over HTTPS only.
- Keep the database off the public internet.
- Keep dependencies up to date (`npm audit`, Dependabot).
