// api/tag-link.js -- the only thing that matters is that TAG_TOKEN never
// leaves without a Supabase session behind the request. Lives in lib/ for the
// same reason as sync-endpoint.test.js: anything under api/ is deployed.

import handler from "../api/tag-link.js";

let pass = 0, fail = 0;
const ok = (cond, name) => {
  if (cond) { pass++; console.log(`ok    ${name}`); }
  else { fail++; console.log(`FAIL  ${name}`); }
};

function mockRes() {
  const r = { code: 0, body: null, headers: {} };
  r.status = (c) => { r.code = c; return r; };
  r.setHeader = (k, v) => { r.headers[k] = v; return r; };
  r.json = (b) => { r.body = b; return r; };
  return r;
}
const stubAuth = (userOk) => {
  globalThis.fetch = async (url) => {
    if (String(url).includes("/auth/v1/user")) return { ok: userOk, status: userOk ? 200 : 401, json: async () => ({}) };
    throw new Error("unexpected fetch: " + url);
  };
};

process.env.SUPABASE_URL = "https://example.supabase.co";
process.env.SUPABASE_ANON_KEY = "anon";
process.env.TAG_TOKEN = "secret-tag-token";

const req = (auth) => ({ method: "GET", headers: { host: "pulse.example", ...(auth ? { authorization: auth } : {}) } });

{
  stubAuth(true);
  const r = mockRes(); await handler(req(null), r);
  ok(r.code === 401 && !JSON.stringify(r.body).includes("secret"), "no session header: 401, token not in the body");
}
{
  stubAuth(false);
  const r = mockRes(); await handler(req("Bearer expired"), r);
  ok(r.code === 401 && !JSON.stringify(r.body).includes("secret"), "session Supabase rejects: 401, token not in the body");
}
{
  stubAuth(true);
  const r = mockRes(); await handler(req("Bearer good"), r);
  ok(r.code === 200, "valid session: 200");
  ok(r.body.tapUrl === "https://pulse.example/api/tap?t=secret-tag-token&kind=beer", "tap URL built from the request host");
  ok(r.body.postUrl === "https://pulse.example/api/tap" && r.body.token === "secret-tag-token", "Shortcut URL and token returned");
  ok(r.headers["Cache-Control"] === "no-store", "never cached");
}
{
  stubAuth(true);
  const r = mockRes(); await handler({ method: "POST", headers: { authorization: "Bearer good" } }, r);
  ok(r.code === 405, "POST refused");
}

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
