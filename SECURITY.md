# Security policy

TodoLite is a student project (DevOps course, NTUST, Fall 2026). It is not run as a
public service, but we still want to hear about security problems.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Use GitHub's private reporting instead: **Security → Report a vulnerability** on this
repository. If that option is not available, contact a maintainer listed below and we
will open a private advisory.

Please include:

- what is affected (file, route or workflow),
- steps to reproduce,
- what an attacker could do with it.

We aim to answer within **3 working days** during the semester.

## Supported versions

Only the `main` branch is supported.

## Scope

In scope: the Flask app (login, sessions, role checks, todos, feature flags), the CI
workflow and the dependency setup.

Out of scope: Google's own login service, and anything that needs access to a
maintainer's account or laptop.

## Maintainers

Security and dependencies: @NIU1642329 · Authentication: @Tri-25 · Repository owner: @teresapaa

More detail: [docs/security.md](docs/security.md).
