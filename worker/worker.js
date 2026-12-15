// Cloudflare Worker: بروكسي صغير بين الصفحة وPriceLens.
// المفتاح بيتخزن كـSecret في الـWorker (PRICELENS_KEY) ومش بيوصل للمتصفح خالص.
// Deploy: Workers & Pages -> Create -> Worker -> paste -> Settings -> Variables -> PRICELENS_KEY.

const ALLOWED = /^\/(search|deals|stores|whoami|products\/[^/]+\/market)$/;

export default {
  async fetch(request, env) {
    const origin = env.ALLOWED_ORIGIN || "*";
    const cors = {
      "Access-Control-Allow-Origin": origin,
      "Access-Control-Allow-Methods": "GET, OPTIONS",
      "Access-Control-Allow-Headers": "Accept, Content-Type",
      "Vary": "Origin"
    };

    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    if (request.method !== "GET") return json({ error: { message: "GET only" } }, 405, cors);
    if (!env.PRICELENS_KEY) return json({ error: { message: "PRICELENS_KEY is not set" } }, 500, cors);

    const url = new URL(request.url);
    if (!ALLOWED.test(url.pathname)) return json({ error: { message: "path not allowed" } }, 404, cors);

    const target = "https://pricelens.store/api/v1/partner" + url.pathname + url.search;
    const upstream = await fetch(target, {
      headers: { "Authorization": "Bearer " + env.PRICELENS_KEY, "Accept": "application/json" }
    });

    const body = await upstream.text();
    return new Response(body, {
      status: upstream.status,
      headers: {
        ...cors,
        "Content-Type": upstream.headers.get("Content-Type") || "application/json; charset=utf-8",
        "Cache-Control": "no-store"
      }
    });
  }
};

function json(obj, status, cors) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { ...cors, "Content-Type": "application/json; charset=utf-8" }
  });
}
