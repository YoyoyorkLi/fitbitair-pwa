// Your NFC tap link, for the Drinks tab's setup page.
//
//   GET /api/tag-link
//     Authorization: Bearer <supabase access token>
//     -> 200 {"tapUrl": "...?t=<TAG_TOKEN>&kind=beer", "postUrl": ".../api/tap", "token": "<TAG_TOKEN>"}
//
// TAG_TOKEN never ships in public/ (see api/config.js). This hands it only to
// a caller whose Supabase session checks out, the same proof the sync button
// gives api/sync.js. The token itself can only append a drink, so showing it
// to its signed-in owner costs nothing.

import { callerIsSignedIn } from "./sync.js";

export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  if (req.method !== "GET") return res.status(405).json({ error: "GET only" });

  let signedIn;
  try {
    signedIn = await callerIsSignedIn(req);
  } catch (err) {
    console.error("tag-link: config error:", err.message);
    return res.status(500).json({ error: "server misconfigured" });
  }
  if (!signedIn) return res.status(401).json({ error: "sign in first" });

  const token = process.env.TAG_TOKEN || "";
  if (!token) return res.status(500).json({ error: "TAG_TOKEN not set" });

  const host = req.headers["x-forwarded-host"] || req.headers.host || "";
  const proto = req.headers["x-forwarded-proto"] || (host.startsWith("localhost") ? "http" : "https");
  const origin = `${proto}://${host}`;
  return res.status(200).json({
    tapUrl: `${origin}/api/tap?t=${encodeURIComponent(token)}&kind=beer`,
    postUrl: `${origin}/api/tap`,
    token,
  });
}
