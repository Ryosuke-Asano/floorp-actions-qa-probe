# Floorp runner probe

This public experiment checks desktop QA feasibility on the five GitHub-hosted runner configurations used by Floorp's Stable release workflow. It uses the public Floorp `v12.21.4` installer or archive and a temporary browser profile.

Run **Floorp runner probe** from the Actions tab. Each desktop job opens a local fixture, sends native keyboard input to Floorp, and requires a browser-generated activation receipt and a desktop screenshot. The `desktop-*` artifacts contain the synthetic test evidence and per-run status.

This experiment covers a single desktop interaction on each target. Linux uses the public release archive under Xvfb. The real release workflow is not connected to this repository.
