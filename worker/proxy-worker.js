/**
 * Cloudflare Worker Proxy (اختياري للإنتاج الآمن)
 * يخفي مفاتيح Gemini / Groq / OpenRouter بعيداً عن المتصفح تماماً.
 * المتغيرات المطلوبة في Cloudflare Worker Secrets:
 *   GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY, ALLOWED_ORIGIN
 */
export default {
  async fetch(request, env) {
    const origin = request.headers.get("Origin") || "";
    const allowed = env.ALLOWED_ORIGIN || "*";
    const cors = {
      "Access-Control-Allow-Origin": allowed,
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
    };
    if (request.method === "OPTIONS") return new Response(null, { headers: cors });
    if (request.method !== "POST") return new Response("Method Not Allowed", { status: 405, headers: cors });

    try {
      const { provider, prompt } = await request.json();
      if (!prompt || typeof prompt !== "string") {
        return new Response(JSON.stringify({ error: "prompt is required" }), { status: 400, headers: cors });
      }
      if (provider === "gemini" && env.GEMINI_API_KEY) {
        const r = await fetch(
          `https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=${env.GEMINI_API_KEY}`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ contents: [{ parts: [{ text: prompt }] }] }),
          }
        );
        return new Response(await r.text(), { status: r.status, headers: { ...cors, "Content-Type": "application/json" } });
      }
      if (provider === "groq" && env.GROQ_API_KEY) {
        const r = await fetch("https://api.groq.com/openai/v1/chat/completions", {
          method: "POST",
          headers: { Authorization: `Bearer ${env.GROQ_API_KEY}`, "Content-Type": "application/json" },
          body: JSON.stringify({ model: "llama-3.3-70b-versatile", messages: [{ role: "user", content: prompt }] }),
        });
        return new Response(await r.text(), { status: r.status, headers: { ...cors, "Content-Type": "application/json" } });
      }
      if (provider === "openrouter" && env.OPENROUTER_API_KEY) {
        const r = await fetch("https://openrouter.ai/api/v1/chat/completions", {
          method: "POST",
          headers: { Authorization: `Bearer ${env.OPENROUTER_API_KEY}`, "Content-Type": "application/json" },
          body: JSON.stringify({ model: "openai/gpt-4o-mini", messages: [{ role: "user", content: prompt }] }),
        });
        return new Response(await r.text(), { status: r.status, headers: { ...cors, "Content-Type": "application/json" } });
      }
      return new Response(JSON.stringify({ error: "Unsupported or unconfigured provider" }), { status: 400, headers: cors });
    } catch (err) {
      return new Response(JSON.stringify({ error: "Proxy error" }), { status: 500, headers: cors });
    }
  },
};
