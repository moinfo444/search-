import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse
import feedparser
import requests
from bs4 import BeautifulSoup

RIYADH_TZ = timezone(timedelta(hours=3))
MARKET_LABELS = {"SA": "السعودية", "AE": "الإمارات", "KW": "الكويت", "EG": "مصر"}


def normalize_url(raw: str) -> str:
    url = (raw or "").strip()
    if not url:
        raise ValueError("يجب تحديد STORE_URL لتحليل الموقع أولاً.")
    if not re.match(r"^https?://", url, flags=re.IGNORECASE):
        url = "https://" + url
    return url


def analyze_website(url: str, notes: str = "") -> dict:
    """Step 1: Fetch and inspect the target website before requesting product ideas."""
    domain = urlparse(url).netloc.replace("www.", "")
    profile = {
        "url": url,
        "domain": domain,
        "title": domain,
        "description": notes,
        "platform": "غير محددة",
        "categories": [],
        "sample_text": "",
    }
    try:
        resp = requests.get(
            url,
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (compatible; StoreRadarBot/1.0)"},
        )
        resp.raise_for_status()
        html = resp.text
        soup = BeautifulSoup(html, "html.parser")

        if soup.title and soup.title.string:
            profile["title"] = soup.title.string.strip()[:120]

        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc and meta_desc.get("content"):
            profile["description"] = meta_desc["content"].strip()[:400]

        # Detect common e-commerce platforms
        low = html.lower()
        if "zid.sa" in low or "zid-cdn" in low:
            profile["platform"] = "زد (Zid)"
        elif "salla.sa" in low or "salla.network" in low:
            profile["platform"] = "سلة (Salla)"
        elif "cdn.shopify.com" in low:
            profile["platform"] = "Shopify"
        elif "woocommerce" in low:
            profile["platform"] = "WooCommerce"

        # Extract likely category/navigation labels
        seen = set()
        for el in soup.select("nav a, header a, h2, h3"):
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            if 3 <= len(txt) <= 40 and txt not in seen:
                seen.add(txt)
                profile["categories"].append(txt)
            if len(profile["categories"]) >= 12:
                break

        body_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        profile["sample_text"] = body_text[:1500]
    except Exception as exc:
        print(f"[analyze_website] warning: could not fully fetch {url}: {exc}")

    return profile


def fetch_google_trends(market_code: str = "SA", limit: int = 12) -> list[dict]:
    geo = market_code if market_code in ("SA", "AE", "KW", "EG") else "SA"
    feed = feedparser.parse(f"https://trends.google.com/trending/rss?geo={geo}")
    return [
        {
            "keyword": entry.get("title", "").strip(),
            "growth": entry.get("ht_approx_traffic", "صاعد"),
            "region": MARKET_LABELS.get(geo, geo),
        }
        for entry in feed.entries[:limit]
    ]


def fetch_market_news(market_code: str = "SA", keywords: str = "", limit: int = 12) -> list[dict]:
    geo = market_code if market_code in ("SA", "AE", "KW", "EG") else "SA"
    query = keywords.strip() or f"{MARKET_LABELS.get(geo, 'السعودية')} تجارة إلكترونية OR موسم OR تسوق"
    url = f"https://news.google.com/rss/search?q={requests.utils.quote(query)}&hl=ar&gl={geo}&ceid={geo}:ar"
    feed = feedparser.parse(url)
    return [
        {
            "title": entry.get("title", "").strip(),
            "source": (entry.get("source") or {}).get("title", "Google News"),
            "date": entry.get("published", "")[:16],
        }
        for entry in feed.entries[:limit]
    ]


def build_prompt(profile: dict, trends: list[dict], news: list[dict], market_code: str) -> str:
    return f"""
أنت مستشار مشتريات وتجارة إلكترونية خبير.
الخطوة الأولى تمت بالفعل وهي تحليل الموقع التالي:
{json.dumps(profile, ensure_ascii=False)}

السوق المستهدف: {MARKET_LABELS.get(market_code, market_code)} ({market_code})
ترندات Google اليوم:
{json.dumps(trends, ensure_ascii=False)}

عناوين الأخبار اليوم:
{json.dumps(news, ensure_ascii=False)}

المطلوب:
1. حدد بدقة نشاط المتجر وأهم 5-8 أقسام مناسبة له بناءً على بيانات الموقع أعلاه.
2. اقترح 8 منتجات رائجة ومناسبة فعلاً للبيع في هذا المتجر تحديداً (لا تقترح منتجات خارج تخصص الموقع).
أعد النتيجة بصيغة JSON فقط بدون أي نص خارج JSON، بالشكل التالي:
{{
  "nicheLabel": "القطاع أو نشاط المتجر باختصار",
  "storeSummary": "ملخص تحليل الموقع أولاً باللغة العربية",
  "categories": ["قسم 1", "قسم 2"],
  "summary": "ملخص تنفيذي قصير باللغة العربية للتقرير",
  "items": [
    {{
      "name": "اسم المنتج المقترح",
      "category": "قسم من الأقسام أعلاه",
      "score": 85,
      "vote": "order",
      "priceRange": "30 - 65 ر.س",
      "estMargin": 42,
      "trialQty": "25 قطعة",
      "trendGrowth": 120,
      "reason": "سبب مختصر وعملي مرتبط بتخصص الموقع",
      "risks": "أهم تنبيه أو مخاطرة"
    }}
  ]
}}
قيمة vote يجب أن تكون واحدة من: "order" أو "study" أو "wait".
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
    resp = requests.post(
        url,
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
        },
        timeout=45,
    )
    resp.raise_for_status()
    return extract_json(resp.json()["candidates"][0]["content"]["parts"][0]["text"])


def call_openai_compat(base_url: str, key: str, model: str, prompt: str) -> dict | None:
    if not key:
        return None
    resp = requests.post(
        base_url,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "temperature": 0.3,
            "messages": [
                {"role": "system", "content": "أعد JSON صالح فقط باللغة العربية."},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=45,
    )
    resp.raise_for_status()
    return extract_json(resp.json()["choices"][0]["message"]["content"])


def merge_consensus(results: dict[str, dict | None], profile: dict) -> tuple[list[dict], dict]:
    buckets: dict[str, dict] = {}
    meta = {
        "nicheLabel": "متجر إلكتروني",
        "storeSummary": profile.get("description") or f"تم تحليل الموقع {profile['domain']} قبل توليد الاقتراحات.",
        "categories": profile.get("categories")[:8] or ["الأكثر مبيعاً", "عروض وباقات"],
        "summary": f"تقرير رادار المتاجر لموقع {profile['domain']} عبر النماذج المتاحة.",
    }

    for provider, payload in results.items():
        if not payload:
            continue
        for k in ("nicheLabel", "storeSummary", "summary"):
            if payload.get(k):
                meta[k] = payload[k]
        if payload.get("categories"):
            meta["categories"] = payload["categories"][:8]
        for item in payload.get("items", []):
            name = item.get("name", "").strip()
            if not name:
                continue
            key = re.sub(r"\s+", " ", name.lower())
            if key not in buckets:
                buckets[key] = {
                    "id": f"ai-{abs(hash(key)) % 100000}",
                    "name": name,
                    "category": item.get("category") or meta["categories"][0],
                    "sourceType": "تحليل الموقع + ترندات السوق",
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
    return products[:15], meta


def main():
    store_url = normalize_url(os.getenv("STORE_URL", ""))
    market_code = os.getenv("MARKET_CODE", "SA").upper()
    store_notes = os.getenv("STORE_NOTES", "")

    profile = analyze_website(store_url, store_notes)
    trends = fetch_google_trends(market_code)
    news_kw = " ".join(profile["categories"][:3]) if profile["categories"] else ""
    news = fetch_market_news(market_code, news_kw)
    prompt = build_prompt(profile, trends, news, market_code)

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

    products, meta = merge_consensus(results, profile)
    now = datetime.now(RIYADH_TZ)
    report = {
        "id": f"rep-{now.strftime('%Y-%m-%d-%H%M')}",
        "timestamp": now.strftime("%Y-%m-%d • %H:%M بتوقيت الرياض"),
        "type": "آلي (09:00 ص)" if os.getenv("GITHUB_EVENT_NAME") == "schedule" else "تقرير يدوي",
        "mode": "تحليل حي للموقع + 3 نماذج AI",
        "store": {
            "url": profile["url"],
            "domain": profile["domain"],
            "name": profile["title"],
            "platform": profile["platform"],
            "market": market_code,
            "marketLabel": MARKET_LABELS.get(market_code, market_code),
            "nicheLabel": meta["nicheLabel"],
            "categories": meta["categories"],
            "summary": meta["storeSummary"],
        },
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
    print(f"Analyzed {profile['domain']} and saved {len(products)} product suggestions.")


if __name__ == "__main__":
    main()
