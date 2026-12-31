# Working on instabox-setup

Read README.md before editing. Keep platform packages and tool ownership in
the profiles. Use Python 3.11+ with the standard library and Bash. Keep all
project toolchain pins in the project repositories.

Use feature branches and English repository artifacts. Run the Development
checks from README.md and inspect the full diff before committing.

Merge a pull request only when asked. The merge gate is the Development
checks passing on a Linux box and on the owner's Mac, which agents reach as
a linked T3 environment. Merge as soon as both pass. GitHub CI runs the
same checks and serves as a later check on `main`, so do not wait for it.
If the Mac is unreachable, say so and wait for the macOS check on GitHub.

Use isolated homes and temporary Git repositories in tests. Use dry runs
for cloud operations unless a live trial is authorized. Never test against
a user's credentials or modify a running T3 environment during checks.

Keep diagnostics free of tokens and account details. Test SSH with a
temporary config and a simulated gateway. Leave T3 runtime management to the
desktop app. Never enroll a machine or publish a port during setup.
