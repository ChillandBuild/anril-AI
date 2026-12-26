// Fake Supabase Auth (GoTrue subset) on loopback, test-only. Signs HS256 JWTs with the same test secret
// the backend harness verifies, so the app's real get_current_user path is what accepts or rejects them.
import { createServer } from "node:http";
import { createHmac, randomUUID, timingSafeEqual } from "node:crypto";
import { JWT_SECRET, USERS } from "./constants.mjs";

const PORT = Number(process.env.E2E_AUTH_PORT || 8799);
const refreshTokens = new Map(); // refresh token -> user

const b64 = (value) => Buffer.from(JSON.stringify(value)).toString("base64url");
const sign = (data) => createHmac("sha256", JWT_SECRET).update(data).digest("base64url");

function userRecord(user) {
  return {
    id: user.id, aud: "authenticated", role: "authenticated", email: user.email,
    email_confirmed_at: "2026-12-01T00:00:00Z", created_at: "2026-12-01T00:00:00Z",
    app_metadata: { provider: "email", providers: ["email"] }, user_metadata: {},
    identities: [], factors: [],
  };
}

function session(user) {
  const now = Math.floor(Date.now() / 1000);
  const claims = {
    iss: `http://127.0.0.1:${PORT}/auth/v1`, sub: user.id, aud: "authenticated", role: "authenticated",
    email: user.email, iat: now, exp: now + 3600, session_id: randomUUID(), aal: "aal1",
  };
  const body = `${b64({ alg: "HS256", typ: "JWT" })}.${b64(claims)}`;
  const refresh = randomUUID();
  refreshTokens.set(refresh, user);
  return {
    access_token: `${body}.${sign(body)}`, token_type: "bearer", expires_in: 3600, expires_at: now + 3600,
    refresh_token: refresh, user: userRecord(user),
  };
}

function userFromBearer(header) {
  const [head, payload, signature] = String(header || "").replace(/^Bearer /i, "").split(".");
  if (!signature) return null;
  const expected = Buffer.from(sign(`${head}.${payload}`));
  const given = Buffer.from(signature);
  if (expected.length !== given.length || !timingSafeEqual(expected, given)) return null;
  const claims = JSON.parse(Buffer.from(payload, "base64url").toString());
  if (claims.exp * 1000 < Date.now()) return null;
  return USERS.find((u) => u.id === claims.sub) || null;
}

createServer((req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  const send = (status, body) => {
    res.writeHead(status, {
      "Content-Type": "application/json",
      "Access-Control-Allow-Origin": req.headers.origin || "*",
      "Access-Control-Allow-Credentials": "true",
      "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
      "Access-Control-Allow-Headers": req.headers["access-control-request-headers"] || "authorization,apikey,content-type",
    });
    res.end(body === undefined ? "" : JSON.stringify(body));
  };
  if (req.method === "OPTIONS") return send(204);
  let raw = "";
  req.on("data", (chunk) => (raw += chunk));
  req.on("end", () => {
    const path = url.pathname;
    if (path === "/health") return send(200, { ok: true });
    if (path === "/auth/v1/token" && req.method === "POST") {
      const body = JSON.parse(raw || "{}");
      const grant = url.searchParams.get("grant_type");
      let user = null;
      if (grant === "password") user = USERS.find((u) => u.email === body.email && u.password === body.password);
      if (grant === "refresh_token") user = refreshTokens.get(body.refresh_token);
      return user ? send(200, session(user)) : send(400, { error: "invalid_grant", error_description: "Invalid login credentials" });
    }
    if (path === "/auth/v1/user" && req.method === "GET") {
      const user = userFromBearer(req.headers.authorization);
      return user ? send(200, userRecord(user)) : send(401, { message: "invalid token" });
    }
    if (path === "/auth/v1/logout") return send(204);
    if (path === "/auth/v1/.well-known/jwks.json") return send(200, { keys: [] });
    console.log(`fake-auth UNMATCHED ${req.method} ${path}`);
    return send(404, { message: "not found" });
  });
}).listen(PORT, "127.0.0.1", () => console.log(`fake-auth on ${PORT}`));
