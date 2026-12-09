# Floorp runner probe

This public experiment checks desktop QA feasibility on the five GitHub-hosted runner configurations used by Floorp's Stable release workflow. It uses the public Floorp `v12.21.4` installer or archive and a temporary browser profile.

Run **Floorp runner probe** from the Actions tab. Select `desktop` to open a local fixture, send native keyboard input to Floorp, and require a browser-generated activation receipt and a desktop screenshot. The `desktop-*` artifacts contain the synthetic test evidence and per-run status.

Select `acp` to stage the official Devin CLI using its public download manifest and verify the stdio `initialize` reply. The `acp-*` artifacts report the CLI version and handshake result.

Select `agent` on `main` to run Devin on Ubuntu x64 with an Actions secret named `WINDSURF_API_KEY`. It requests SWE-2 Flash Medium through ACP and exposes one tool for activating the button in the temporary Floorp fixture. The `agent-linux-x64` artifact includes the model, tool and browser receipts, and desktop screenshot.

Select `relay` on `main` and choose a `relay_target` to keep the Devin CLI on a separate machine. On that machine, use an already signed-in Devin CLI and GitHub CLI, then run `python scripts/probe_relay_controller.py RUN_ID`. The controller forwards two model-selected keys through run-scoped GitHub commit statuses and reads live observations from Actions artifacts. The hosted desktop remains open throughout both operations. The runner receives a read-only GitHub token for the handoff. Devin credentials stay on the controller.

The standalone desktop probe covers one interaction on each target. The relay covers two consecutive keyboard actions on Windows x64, macOS Intel, macOS Apple Silicon, and Linux x64. Linux uses the public release archive under Xvfb. The real release workflow is not connected to this repository.

## Results

- Floorp installed or unpacked, opened the fixture, received native input, and produced both a trusted activation receipt and a PNG on all five runners. The desktop run passed twice. [First run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48092909154) · [Repeat run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48093390295)
- Devin CLI `3000.16.16` completed ACP v1 initialization on all five runners. Windows requires `AppData/Roaming` and `AppData/Local` beneath the isolated `USERPROFILE` when resolving Known Folders. [Final ACP run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48093953956)
- The first macOS screenshots showed a local-network permission prompt for the Python fixture server. The receipt and screenshot checks passed on both Mac configurations.
- An authenticated local Devin ACP session reported `swe-2-flash-medium` and called a single MCP tool that dispatched the hosted desktop probe. The desktop jobs ran the keyboard interaction and captured receipts. The separate `agent` mode requires a CLI credential to authenticate inside the runner. [Model-triggered desktop run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48196325802)
- A local ACP session reported the exact `swe-2-flash-medium` model and selected two consecutive keys in response to three live observations from one Ubuntu desktop, including the final `passed` state. The controller matched both key receipts and all three screenshots to the same browser fixture session. [Live relay run](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48204867513)
- The relay passed on Windows x64, macOS Intel, and macOS Apple Silicon. The Linux x64 rerun passed with the shared relay launcher. Each run returned two native key receipts and three matching desktop screenshots from a single Floorp session, and the controller reported `swe-2-flash-medium`. On Windows, the launcher passes its absolute Python executable path to the relay worker. [Windows x64](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48207076603) · [macOS Intel](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48206111158) · [macOS Apple Silicon](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48206111103) · [Linux x64](https://github.com/Ryosuke-Asano/floorp-actions-qa-probe/actions/runs/48206286169)
