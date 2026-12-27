// /phone/<token>.<key>/ : the page a phone opens from the code on an ftask board, to allow alerts without an app (public/phone/page.html).
// The same page for every code: what differs is in the address, which the page's script reads. <token> is where the page leaves the
// phone's address for the board (functions/api/phone/[token].js); <key> is the public half of the board's signing key.
// The address is the only thing that lets a phone connect to that board, so it is never passed on (no-referrer) nor kept by anyone (no-store).
export const ID = /^[A-Za-z0-9_-]{32}\.[A-Za-z0-9_-]{87}$/;
export const HEADERS = {
  "cache-control": "no-store",
  "referrer-policy": "no-referrer",
  "x-content-type-options": "nosniff",
  "x-frame-options": "DENY",
  "x-robots-tag": "noindex",
};
const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const FILE = /^(page|[a-z0-9-]+\.(js|css|png))$/;       // public/phone/: the files themselves

export async function onRequest({ request, env, params, next }) {
  const url = new URL(request.url), id = String(params.id);
  if (FILE.test(id)) return next();
  if (!ID.test(id)) return new Response("This address is not complete. Scan the code on your ftask board again.\n", { status: 404, headers: { ...HEADERS, "content-type": "text/plain; charset=utf-8" } });
  if (request.method !== "GET" && request.method !== "HEAD") return new Response("Method not allowed\n", { status: 405, headers: { ...HEADERS, allow: "GET, HEAD" } });
  if (!url.pathname.endsWith("/")) return new Response(null, { status: 308, headers: { ...HEADERS, location: url.pathname + "/" } });
  const page = await env.ASSETS.fetch(new URL("/phone/page", url));
  if (!page.ok) return new Response("Not found\n", { status: 404, headers: HEADERS });
  return new Response(request.method === "HEAD" ? null : page.body, { status: 200, headers: { ...HEADERS, "content-type": "text/html; charset=utf-8", "content-security-policy": CSP } });
}
