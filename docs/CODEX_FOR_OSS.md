# Codex for Open Source

This project is maintained with Codex as an assistant for routine open-source work. Codex does not receive production credentials, user identifiers, chat content, received files, runtime logs, or local workspace data.

## Maintainer workflow

- **PR review:** inspect changes for credential leaks, unsafe defaults, missing error handling, and regressions in the remote-control flow.
- **Test generation:** add focused regression tests for parsing, configuration loading, scheduling, and CDP interaction boundaries.
- **Documentation maintenance:** keep setup instructions, environment-variable examples, security guidance, and release notes current.
- **Release automation:** prepare changelog entries, run public-repository checks, draft release notes, and verify that generated artifacts exclude private runtime data.

## Human review points

The maintainer reviews all external effects, including publishing a release, merging a pull request, changing Feishu application permissions, and any action that could send messages or operate a local machine.
