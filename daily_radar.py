import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
import feedparser
import requests

STORE_CATEGORIES = [
    "قرطاسية وأدوات مدرسية",
    "الألوان وأدوات الرسم",
    "الأكواب والديكورات",
    "الكتب والروايات",
    "إكسسوارات المناسبات والهدايا والتوزيعات",
    "ألعاب الأطفال",
    "رمضان",
    "الطابعات والإلكترونيات",
]

RIYADH_TZ = timezone(timedelta(hours=3))


def fetch_google_trends_sa(limit: int = 12) -> list[dict]:
    url = "https://trends.google.com/trending/rss?geo=SA"
    feed = feedparser.parse(url)
    items = []
    for entry in feed.entries[:limit]:
        items.append({
            "keyword": entry.get("title", "").strip(),
            "growth": entry.get("ht_approx_traffic", "صاعد"),
            "region": "السعودية",
        })
    return items


def fetch_saudi_news(limit: int = 12) -> list[dict]:
    query = "السعودية OR رمضان OR التأسيس OR مدارس OR قرطاسية OR هدايا"
    url = f"https://news.google.com/rss/search?q={requests.utils.quote(query)}&hl=ar&gl=SA&ceid=SA:ar"
    feed = feedparser.parse(url)
    items = []
    for entry in feed.entries[:limit]:
        items.append({
            "title": entry.get("title", "").strip(),
            "source": (entry.get("source") or {}).get("title", "Google News"),
            "date": entry.get("published", "")[:16],
        })
    return items


def build_prompt(trends: list[dict], news: list[dict]) -> str:
    return f"""
أنت مستشار مشتريات وتجارة إلكترونية خبير لمتجر "مكتبة التوفير" في السعودية (https://eltawfer.com/).
أقسام المتجر هي فقط: {", ".join(STORE_CATEGORIES)}.

بناءً على ترندات Google السعودية التالية:
{json.dumps(trends, ensure_ascii=False)}

وعناوين الأخبار السعودية اليوم:
{json.dumps(news, ensure_ascii=False)}

اقترح 8 منتجات رائجة ومناسبة فعلاً لبيعها في مكتبة التوفير في السعودية.
أعد النتيجة بصيغة JSON فقط بدون أي نص خارج JSON، بالشكل التالي:
{{
  "summary": "ملخص تنفيذي قصير باللغة العربية",
  "items": [
    {{
      "name": "اسم المنتج المقترح",
      "category": "قسم واحد حرفياً من أقسام المتجر أعلاه",
      "score": 85,
      "vote": "order",
      "priceRange": "30 - 65 ر.س",
      "estMargin": 42,
      "trialQty": "25 قطعة",
      "trendGrowth": 120,
      "reason": "سبب مختصر وعملي باللغة العربية",
      "risks": "أهم تنبيه أو مخاطرة"
    }}
  ]
}}
قيمة vote يجب أن تكون واحدة من: "order" (اطلب كمية تجريبية)، "study" (ادرسه أولاً)، "wait" (انتظر).
""".strip()


def extract_json(text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    return json.loads(match.group(0) if match else cleaned)


def call_gemini(prompt: str) -> dict | None:
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        return None
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    resp = requests.post(url, json={
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
    }, timeout=45)
    resp.raise_for_status()
    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    return extract_json(text)


def call_openai_compat(base_url: str, key: str, model: str, prompt: str) -> dict | None:
    if not key:
        return None
    resp = requests.post(base_url, headers={
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }, json={
        "model": model,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": "أعد JSON صالح فقط باللغة العربية."},
            {"role": "user", "content": prompt},
        ],
    }, timeout=45)
    resp.raise_for_status()
    text = resp.json()["choices"][0]["message"]["content"]
    return extract_json(text)


def merge_consensus(results: dict[str, dict | None]) -> tuple[list[dict], str]:
    buckets: dict[str, dict] = {}
    summary = "تم تحديث تقرير رادار التوفير الصباحي عبر النماذج المتاحة."

    for provider, payload in results.items():
        if not payload:
            continue
        if payload.get("summary"):
            summary = payload["summary"]
        for item in payload.get("items", []):
            name = item.get("name", "").strip()
            if not name:
                continue
            key = re.sub(r"\s+", " ", name.lower())
            if key not in buckets:
                buckets[key] = {
                    "id": f"ai-{abs(hash(key)) % 100000}",
                    "name": name,
                    "category": item.get("category") if item.get("category") in STORE_CATEGORIES else STORE_CATEGORIES[0],
                    "sourceType": "ترندات Google + أخبار السعودية",
                    "trendGrowth": int(item.get("trendGrowth", 60) or 60),
                    "priceRange": item.get("priceRange", "30 – 75 ر.س"),
                    "estMargin": int(item.get("estMargin", 38) or 38),
                    "trialQty": item.get("trialQty", "20 قطعة"),
                    "scores": {"gemini": 0, "groq": 0, "openrouter": 0},
                    "votes": {"gemini": "study", "groq": "study", "openrouter": "study"},
                    "reasons": {"gemini": "", "groq": "", "openrouter": ""},
                    "risks": item.get("risks", "تحقق من سعر الجملة وتوفر المورد قبل الشراء."),
                }
            score = max(0, min(100, int(item.get("score", 60) or 60)))
            vote = item.get("vote", "study")
            if vote not in ("order", "study", "wait"):
                vote = "order" if score >= 80 else ("study" if score >= 62 else "wait")
            buckets[key]["scores"][provider] = score
            buckets[key]["votes"][provider] = vote
            buckets[key]["reasons"][provider] = item.get("reason", "")

    products = list(buckets.values())
    for p in products:
        nonzero = [v for v in p["scores"].values() if v > 0]
        avg = round(sum(nonzero) / len(nonzero)) if nonzero else 60
        for prov in ("gemini", "groq", "openrouter"):
            if p["scores"][prov] == 0:
                p["scores"][prov] = avg
                p["reasons"][prov] = "لم يتوفر رد مباشر من هذا النموذج في هذه الدورة؛ استُخدم متوسط النماذج الأخرى."
    products.sort(key=lambda x: sum(x["scores"].values()) / 3, reverse=True)
    return products[:15], summary


def main():
    trends = fetch_google_trends_sa()
    news = fetch_saudi_news()
    prompt = build_prompt(trends, news)

    results = {}
    for name, fn in [
        ("gemini", lambda: call_gemini(prompt)),
        ("groq", lambda: call_openai_compat(
            "https://api.groq.com/openai/v1/chat/completions",
            os.getenv("GROQ_API_KEY", ""),
            os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            prompt,
        )),
        ("openrouter", lambda: call_openai_compat(
            "https://openrouter.ai/api/v1/chat/completions",
            os.getenv("OPENROUTER_API_KEY", ""),
            os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini"),
            prompt,
        )),
    ]:
        try:
            results[name] = fn()
        except Exception as exc:
            print(f"[{name}] failed: {exc}")
            results[name] = None

    products, summary = merge_consensus(results)
    now = datetime.now(RIYADH_TZ)
    report = {
        "id": f"rep-{now.strftime('%Y-%m-%d-%H%M')}",
        "timestamp": now.strftime("%Y-%m-%d • %H:%M بتوقيت الرياض"),
        "type": "آلي (09:00 ص)" if os.getenv("GITHUB_EVENT_NAME") == "schedule" else "تقرير يدوي",
        "mode": "تشغيل حي عبر 3 نماذج AI",
        "summary": summary,
        "trends": trends,
        "news": news,
        "products": products,
    }

    data_dir = Path("data")
    data_dir.mkdir(exist_ok=True)
    (data_dir / "latest_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    history_path = data_dir / "history.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []
    history.insert(0, report)
    history_path.write_text(json.dumps(history[:30], ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved report with {len(products)} products.")


if __name__ == "__main__":
    main()
