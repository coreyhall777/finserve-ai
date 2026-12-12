// Same-origin proxy to the FastAPI service on the private Compose network.
// The API port is never published on the host; the browser only talks to Next.js.

const API = process.env.API_INTERNAL_URL ?? "http://api:8000";
const FORWARD_REQUEST_HEADERS = ["cookie", "content-type", "accept"];
const FORWARD_RESPONSE_HEADERS = ["content-type", "set-cookie", "cache-control"];

async function proxy(req: Request, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  const url = new URL(req.url);
  const target = `${API}/api/${path.map(encodeURIComponent).join("/")}${url.search}`;

  const headers = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const value = req.headers.get(name);
    if (value) headers.set(name, value);
  }

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: req.method,
      headers,
      body: req.method === "GET" || req.method === "HEAD" ? undefined : await req.text(),
      cache: "no-store",
      redirect: "manual",
    });
  } catch {
    return Response.json({ detail: "API unavailable" }, { status: 502 });
  }

  const out = new Headers();
  for (const name of FORWARD_RESPONSE_HEADERS) {
    if (name === "set-cookie") {
      for (const cookie of upstream.headers.getSetCookie()) out.append("set-cookie", cookie);
    } else {
      const value = upstream.headers.get(name);
      if (value) out.set(name, value);
    }
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { proxy as GET, proxy as POST, proxy as PUT, proxy as DELETE };
export const dynamic = "force-dynamic";
