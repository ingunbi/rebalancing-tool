// Fixed upstream only. Brokerage credentials stay on the Mac.
const PUBLIC = 'https://balance.example.com';
const UPSTREAM = 'https://balance-upstream.example.com';

export default {
  async fetch(request) {
    const url = new URL(request.url);
    if (url.hostname !== new URL(PUBLIC).hostname) {
      return new Response('Not found', {status: 404});
    }
    if (url.protocol !== 'https:') {
      url.protocol = 'https:';
      return Response.redirect(url.toString(), 308);
    }
    const headers = new Headers(request.headers);
    const origin = headers.get('Origin');
    // Never turn an untrusted Origin into a trusted one.
    if (!['GET', 'HEAD'].includes(request.method) && origin !== PUBLIC) {
      return new Response('같은 사이트에서 다시 시도해 주세요.', {
        status: 403, headers: {'Cache-Control': 'no-store', 'Content-Type': 'text/plain; charset=utf-8'}
      });
    }
    if (origin === PUBLIC) headers.set('Origin', UPSTREAM);
    const referer = headers.get('Referer');
    if (referer) {
      try {
        const ref = new URL(referer);
        if (ref.origin === PUBLIC) headers.set('Referer', UPSTREAM + ref.pathname + ref.search);
        else headers.delete('Referer');
      } catch { headers.delete('Referer'); }
    }
    headers.delete('Host');
    headers.delete('Forwarded');
    headers.delete('X-Forwarded-Host');
    headers.delete('X-Forwarded-Proto');
    headers.delete('X-Forwarded-For');
    // Do not retry state-changing requests: a timeout may follow an accepted order.
    try {
      const upstream = await fetch(new Request(UPSTREAM + url.pathname + url.search, {
        method: request.method, headers,
        body: ['GET', 'HEAD'].includes(request.method) ? undefined : request.body,
        redirect: 'manual'
      }), {cf: {cacheTtl: 0, cacheEverything: false}});
      const response = new Response(upstream.body, upstream);
      response.headers.set('Cache-Control', 'no-store');
      response.headers.set('Strict-Transport-Security', 'max-age=31536000');
      const location = response.headers.get('Location');
      if (location) {
        const destination = new URL(location, UPSTREAM);
        if (destination.origin === UPSTREAM) {
          response.headers.set('Location', PUBLIC + destination.pathname + destination.search + destination.hash);
        }
      }
      return response;
    } catch {
      return new Response('서버에 연결할 수 없습니다. Mac의 실행 상태를 확인해 주세요.', {
        status: 502,
        headers: {'Cache-Control':'no-store','Content-Type':'text/plain; charset=utf-8'}
      });
    }
  }
};
