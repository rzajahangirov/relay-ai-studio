# Relay dual-mode implementation checklist

- [x] Read the 1.3.0 audit and inspect shared entry points and provider adapters.
- [x] Stage Python and UI sources away from the installed backend.
- [x] Establish the 50-test baseline and add a legacy Standard contract test.
- [x] Implement task-scoped persistence, legacy recovery and session conflict detection.
- [x] Implement Supervisor decisions, strict validation, bounded execution and evidence.
- [x] Add local project memory, aggregate model observations and account-aware Codex metadata.
- [x] Connect Studio, ACP, Standard CLI recovery, shared UI and Review safeguards.
- [x] Pass Python and UI tests and build local VSIX and IntelliJ ZIP with mocked verification.
- [x] Back up the live install, deploy the verified 1.4.0 backend and all three IDE integrations, and test source rollback in a fixture.
- [x] Write Azerbaijani guides and report verified limits.

Remaining scope for a future release includes isolated write worktrees, direct Supervisor terminal recovery,
native IDE and provider smoke tests, account profile selection, long-running external account change
notifications, richer evidence attribution, and attachment cleanup controls.
