# Security

## Reporting a vulnerability

Please report security issues privately, through GitHub's private vulnerability reporting: the repository's
**Security** tab, **Report a vulnerability**. Don't open a public issue for them.

Say what is affected (version or commit, component: dashboard, tick, MCP server, web app, a connector), how to reproduce
it, and what an attacker could do with it. You'll get an answer within a week; a fix is released as a new tagged version
and the advisory published once the fix is out.

## Supported versions

Only the latest tagged release gets security fixes.

## What is in scope

The code in this repository and the Docker image built from it. A deployment's own configuration, hosting and
secrets (API keys, database passwords, MCP tokens) are its operator's responsibility: never commit them, and keep
`.env` out of the image (the Dockerfile never copies it).
