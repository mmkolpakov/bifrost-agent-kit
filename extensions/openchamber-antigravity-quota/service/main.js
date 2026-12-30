import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

const PORT = Number(process.env.OPENCHAMBER_SERVICE_PORT || 0);
const TOKEN = String(process.env.OPENCHAMBER_SERVICE_TOKEN || "");
const DEFAULT_WINDOW_SECONDS = 5 * 3600;

function resolveAccountsPath() {
  const candidates = [];
  if (process.env.AGY_ACCOUNTS_PATH) {
    candidates.push(process.env.AGY_ACCOUNTS_PATH);
  }
  if (process.env.OPENCODE_CONFIG_DIR) {
    candidates.push(path.join(process.env.OPENCODE_CONFIG_DIR, "antigravity-accounts.json"));
  }
  if (process.env.XDG_CONFIG_HOME) {
    candidates.push(path.join(process.env.XDG_CONFIG_HOME, "opencode", "antigravity-accounts.json"));
  }
  candidates.push(path.join(os.homedir(), ".config", "opencode", "antigravity-accounts.json"));
  for (const p of candidates) {
    if (p && fs.existsSync(p)) return p;
  }
  return candidates[0];
}

function toEpochMs(value) {
  if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
    return Math.trunc(value);
  }
  if (typeof value === "string" && value.trim()) {
    const parsed = Date.parse(value);
    if (Number.isFinite(parsed) && parsed >= 0) return Math.trunc(parsed);
  }
  return null;
}

function clampPercent(val) {
  if (!Number.isFinite(val)) return 0;
  return Math.round(Math.min(100, Math.max(0, val)) * 100) / 100;
}

export function buildQuotaUsageData(accountsFilePath = resolveAccountsPath()) {
  if (!accountsFilePath || !fs.existsSync(accountsFilePath)) {
    return {
      ok: false,
      configured: false,
      error: "opencode-antigravity-auth accounts file not found",
      usage: null,
    };
  }

  let parsed;
  try {
    parsed = JSON.parse(fs.readFileSync(accountsFilePath, "utf8"));
  } catch (err) {
    return {
      ok: false,
      configured: true,
      error: `Failed to parse antigravity-accounts.json: ${err instanceof Error ? err.message : String(err)}`,
      usage: null,
    };
  }

  const accounts = Array.isArray(parsed?.accounts) ? parsed.accounts : [];
  const enabled = accounts.filter((a) => a && a.enabled !== false);
  if (enabled.length === 0) {
    return {
      ok: false,
      configured: false,
      error: "No enabled Antigravity accounts found",
      usage: null,
    };
  }

  const activeIdx = Number.isInteger(parsed?.activeIndex) ? parsed.activeIndex : 0;
  const primary = accounts[activeIdx]?.enabled !== false ? accounts[activeIdx] : enabled[0];
  const cachedQuota = primary?.cachedQuota && typeof primary.cachedQuota === "object" ? primary.cachedQuota : null;
  if (!cachedQuota || Object.keys(cachedQuota).length === 0) {
    return {
      ok: false,
      configured: true,
      error: "No cachedQuota recorded yet (make one Antigravity request to populate)",
      usage: null,
    };
  }

  const now = Date.now();
  const rateLimits = primary?.rateLimitResetTimes && typeof primary.rateLimitResetTimes === "object"
    ? primary.rateLimitResetTimes
    : {};
  const activeCooldowns = Object.entries(rateLimits).filter(
    ([, ts]) => typeof ts === "number" && ts > now,
  );

  const windows = {};
  for (const [groupName, info] of Object.entries(cachedQuota)) {
    if (!info || typeof info !== "object") continue;
    if (groupName === "__proto__" || groupName === "constructor" || groupName === "prototype") continue;
    const remFrac = typeof info.remainingFraction === "number" && Number.isFinite(info.remainingFraction)
      ? info.remainingFraction
      : null;
    const usedPercent = remFrac === null ? null : clampPercent((1 - remFrac) * 100);
    const resetAt = toEpochMs(info.resetTime ?? info.remainingFractionResetTime);
    const modelCount = typeof info.modelCount === "number" ? info.modelCount : null;
    const remLabel = remFrac === null ? "unknown" : `${clampPercent(remFrac * 100).toFixed(1)}% left`;
    const countPart = modelCount !== null ? ` (${modelCount} models)` : "";
    const cooldownMatch = activeCooldowns.find(([k]) => k.toLowerCase().includes(groupName.split("-")[0]));
    const cdPart = cooldownMatch ? " [429 cooldown]" : "";
    windows[groupName] = {
      usedPercent,
      windowSeconds: DEFAULT_WINDOW_SECONDS,
      resetAt,
      valueLabel: `${remLabel}${countPart}${cdPart}`.slice(0, 64),
    };
  }

  if (Object.keys(windows).length === 0) {
    return {
      ok: false,
      configured: true,
      error: "cachedQuota has no readable quota groups",
      usage: null,
    };
  }

  const updatedAt = toEpochMs(primary?.cachedQuotaUpdatedAt);
  const ageMin = updatedAt ? Math.max(0, Math.round((now - updatedAt) / 60000)) : null;
  const acctLabel = enabled.length > 1 ? `${enabled.length} accts` : "1 acct";
  const ageLabel = ageMin !== null ? ` · ${ageMin}m ago` : "";
  const planLabel = `Antigravity (${acctLabel}${ageLabel})`.slice(0, 64);

  return {
    ok: true,
    configured: true,
    planLabel,
    usage: { windows },
  };
}

function isAuthorized(req) {
  if (!TOKEN) return true;
  const auth = String(req.headers.authorization || "");
  return auth === `Bearer ${TOKEN}`;
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > 1024 * 1024) {
        reject(new Error("body too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      try {
        resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString("utf8")) : {});
      } catch (e) {
        reject(e);
      }
    });
    req.on("error", reject);
  });
}

export function createServer() {
  return http.createServer(async (req, res) => {
    if (!isAuthorized(req)) {
      res.writeHead(401, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: false, error: { message: "Unauthorized" } }));
      return;
    }

    const urlPath = (req.url || "/").split("?")[0];
    if (req.method === "GET" && urlPath === "/health") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
      return;
    }

    if (req.method === "POST" && urlPath === "/quota") {
      let body;
      try {
        body = await readJsonBody(req);
      } catch {
        res.writeHead(400, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: false, error: { message: "Invalid JSON body" } }));
        return;
      }
      if (!body || body.v !== 1 || body.method !== "usage.read") {
        res.writeHead(400, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: false, error: { message: "Unsupported quota method" } }));
        return;
      }
      const data = buildQuotaUsageData();
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true, data }));
      return;
    }

    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: false, error: { message: "Not found" } }));
  });
}

if (PORT > 0 && process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname)) {
  const server = createServer();
  server.listen(PORT, "127.0.0.1");
}
