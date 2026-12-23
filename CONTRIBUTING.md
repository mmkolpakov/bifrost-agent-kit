# Contributing

Thank you for contributing to `bifrost-agent-kit`.

## Ground rules

- Keep all Python scripts in `scripts/` **zero-dependency** (Python 3.10+ standard library only).
- Never commit real API keys, bearer tokens, `.env` files, or private gateway credentials.
- Put client-specific snippets and wrappers under `clients/<client>/` rather than mixing harness logic into core scripts.

## Running checks locally

```bash
python3 -W error -m unittest discover -s tests -v
bash -n install.sh bifrost/run-bifrost.sh clients/codex/wrappers/codex clients/codex/wrappers/chatgpt
```

## Bug reports

Include your Linux distro, Python version, `@maximhq/bifrost` version, and redacted output from `bifrost-doctor`. Never attach live API keys or raw provider `.env` files.
