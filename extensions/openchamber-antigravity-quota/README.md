# OpenChamber Antigravity Quota Extension (Zero-Dep, Read-Only)

Adaptive native `provides: ["quota"]` extension for [OpenChamber](https://github.com/openchamber/openchamber) (`>=2.10.0`) when using **`opencode-antigravity-auth`** without the standalone `agy` CLI.

> **Prior art note:** If you have the official Google `agy` CLI installed and signed in, prefer the upstream community extensions (`JoseGalRe/openchamber-extension-antigravity` or `Cachey4467/openchamber-antigravity-acp`). This lightweight zero-dep extension exists specifically for setups using `opencode-antigravity-auth` (`antigravity-accounts.json`) directly.

## Features
- Zero external dependencies (`node:http`, `node:fs`, `node:os`, `node:path` only).
- Zero network calls and zero credential/token/email reads — parses only `cachedQuota`, `cachedQuotaUpdatedAt`, and `rateLimitResetTimes`.
- Adaptive path resolution: `AGY_ACCOUNTS_PATH` -> `$OPENCODE_CONFIG_DIR/antigravity-accounts.json` -> `$XDG_CONFIG_HOME/opencode/antigravity-accounts.json` -> `~/.config/opencode/antigravity-accounts.json`.
- Powers OpenChamber's header quota meter, **Settings -> Usage**, mobile card, and `watch.start({ mode: "quota" })`.

## Install
In OpenChamber **Settings -> Extensions**, add the local path to this directory (or copy it into `~/.config/openchamber/extensions/antigravity-quota`) and approve the `service` capability.
