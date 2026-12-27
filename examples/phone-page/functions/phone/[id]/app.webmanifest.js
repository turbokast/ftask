// What an iPhone or iPad needs before it allows alerts: the page on the Home Screen, as an app of its own that opens at this very
// address (the code's name and the board's key are in it, see index.js). One for each code, so a phone can follow two boards.
import { ID, HEADERS } from "./index.js";

export async function onRequest({ request, params }) {
  const id = String(params.id);
  if (!ID.test(id)) return new Response("Not found\n", { status: 404, headers: HEADERS });
  if (request.method !== "GET" && request.method !== "HEAD") return new Response("Method not allowed\n", { status: 405, headers: { ...HEADERS, allow: "GET, HEAD" } });
  const at = "/phone/" + id + "/";
  const icons = [192, 512].flatMap((n) => ["any", "maskable"].map((purpose) => ({ src: `/phone/icon-${n}.png`, sizes: `${n}x${n}`, type: "image/png", purpose })));
  const manifest = { id: at, name: "ftask alerts", short_name: "ftask alerts", start_url: at, scope: at, display: "standalone", background_color: "#000000", theme_color: "#000000", icons };
  return new Response(request.method === "HEAD" ? null : JSON.stringify(manifest), { status: 200, headers: { ...HEADERS, "content-type": "application/manifest+json" } });
}
