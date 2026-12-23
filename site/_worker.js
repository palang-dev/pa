const NOINDEX_HEADERS = {
  "x-robots-tag": "noindex, nofollow",
  "cache-control": "no-store",
};

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;
    const ip = request.headers.get("cf-connecting-ip") || "unknown";

    // 1. 假 .env
    if (/\/\.env(\..+)?$/i.test(path)) {
      console.log("FAKE_ENV_GRABBED", path, ip);
      return new Response(
        [
          "# Totally Real Production Secrets",
          "APP_ENV=stressed_edge_worker",
          "WORDPRESS_DB_PASSWORD=nice_try_still_no_wordpress_in_2026",
          "AWS_ACCESS_KEY_ID=AKIA_I_AM_A_WORKER_WITH_STRESS",
          "OPENAI_API_KEY=sk-proj-just-a-zero-libc-compiler",
          "STRIPE_SECRET_KEY=sk_live_000000_i_wish_i_had_revenue_too",
          "DATABASE_URL=postgres://admin:123456@127.0.0.1/imaginary_db",
        ].join("\n"),
        {
          status: 200,
          headers: {
            "content-type": "text/plain; charset=utf-8",
            ...NOINDEX_HEADERS,
          },
        }
      );
    }

    // 2. 假 .git/config
    if (/\/\.git\/config$/i.test(path)) {
      console.log("FAKE_GIT_GRABBED", path, ip);
      return new Response(
        '[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n\turl = https://github.com/no-secrets/just-a-stressed-worker.git\n',
        {
          status: 200,
          headers: {
            "content-type": "text/plain; charset=utf-8",
            ...NOINDEX_HEADERS,
          },
        }
      );
    }

    // 3. 假 WordPress 登录页
    if (/\/(wp-admin|wp-login\.php)/i.test(path)) {
      const isSubmit = request.method === "POST";
      console.log(isSubmit ? "FAKE_WP_SUBMIT" : "FAKE_WP_VIEW", path, ip);
      const html = `<!doctype html>
<html>
<head><meta charset="utf-8"><title>Log In &lsaquo; Totally Real WordPress</title>
<style>
  body { background:#f0f0f1; font-family:sans-serif; display:flex; justify-content:center; padding-top:12vh; }
  .box { background:#fff; padding:24px; width:280px; border:1px solid #c3c4c7; }
  input { width:100%; box-sizing:border-box; margin:6px 0 14px; padding:6px; }
  button { background:#2271b1; color:#fff; border:0; padding:8px 14px; cursor:pointer; }
  .err { border-left:4px solid #d63638; padding:8px 10px; margin-bottom:12px; font-size:13px; }
</style></head>
<!-- No WordPress, no PHP, no JS. Just a stressed Cloudflare Worker. -->
<body><div class="box">
  ${isSubmit ? '<div class="err"><strong>Error:</strong> I am a worker with stress, not a WordPress.</div>' : ""}
  <form method="POST">
    <label>Username or Email</label><input name="log" value="admin">
    <label>Password</label><input type="password" name="pwd">
    <button type="submit">Log In</button>
  </form>
</div></body></html>`;

      return new Response(html, {
        status: isSubmit ? 418 : 200,
        headers: {
          "content-type": "text/html; charset=utf-8",
          "x-mood": "stressed-edge-worker",
          ...NOINDEX_HEADERS,
        },
      });
    }

    // 其他正常请求照旧走静态资源
    return env.ASSETS.fetch(request);
  },
};
