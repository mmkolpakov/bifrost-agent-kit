# Qwen Code CLI Client Setup

Point Qwen Code CLI (`@qwen-code/qwen-code` 0.31+) at your local Bifrost OpenAI-compatible endpoint.

1. Copy or merge `settings.example.json` into `~/.qwen/settings.json` and set `model.name` to a routed model slug from `bifrost-probe-models` (for example `openai-primary/<model>`).
2. Run `qwen` with loopback `NO_PROXY` and the local Bifrost base URL:

```bash
export NO_PROXY="127.0.0.1,localhost,::1"
export no_proxy="$NO_PROXY"
export OPENAI_BASE_URL="http://127.0.0.1:8088/openai/v1"
export OPENAI_API_KEY="bifrost-local"

qwen --auth-type openai --model "openai-primary/<model>"
```

If you use a local OpenAI-compatible model via Bifrost, make sure the provider preset has a timeout of at least `300` seconds.
