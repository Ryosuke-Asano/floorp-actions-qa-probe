# Floorp runner probe

This public experiment checks desktop QA feasibility on the five GitHub-hosted runner configurations used by Floorp's Stable release workflow. It uses the public Floorp `v12.21.4` installer or archive and a temporary browser profile.

Run **Floorp runner probe** from the Actions tab and select `desktop` or `acp`. Each desktop job opens a local fixture, sends native keyboard input to Floorp, and requires a browser-generated activation receipt and a desktop screenshot. The `desktop-*` artifacts contain the synthetic test evidence and per-run status.

The ACP probe stages the official Devin CLI using its public download manifest and verifies the stdio `initialize` reply. Its `acp-*` artifacts report the CLI version and handshake result. An authenticated model session and its use of GUI tools remain separate checks.

This experiment covers a single desktop interaction on each target. Linux uses the public release archive under Xvfb. The real release workflow is not connected to this repository.

## Results

- Floorp installed or unpacked, opened the fixture, received native input, and produced both a trusted activation receipt and a PNG on all five runners. The desktop run passed twice. [First run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48092909154) · [Repeat run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48093390295)
- Devin CLI `3000.16.16` completed ACP v1 initialization on all five runners. Windows requires `AppData/Roaming` and `AppData/Local` beneath the isolated `USERPROFILE` when resolving Known Folders. [Final ACP run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48093953956)
- The first macOS screenshots showed a local-network permission prompt for the Python fixture server. The receipt and screenshot checks passed on both Mac configurations.
