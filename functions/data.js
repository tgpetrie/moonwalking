// The dashboard polls /data, which lives outside /api on the backend. Without
// this, Pages answers it with index.html and the dashboard stays empty.
export async function onRequestGet({ request, env }) {
  if (!env.BACKEND_ORIGIN) {
    return Response.json({ error: 'Backend not configured' }, { status: 502 });
  }
  const { search } = new URL(request.url);
  const target = `${env.BACKEND_ORIGIN.replace(/\/$/, '')}/data${search}`;
  return fetch(target, { headers: request.headers });
}
