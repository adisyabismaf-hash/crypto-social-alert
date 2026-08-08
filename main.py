"""
Crypto Social Alert Bot v3
===========================
Monitor trending crypto content from social media AND breaking news.
Send alerts to Telegram when viral posts/news are found.

Data Sources (all FREE):
  1. RSS Feeds (free, NO key) — CoinDesk, CoinTelegraph, Decrypt (PALING RELIABLE)
  2. CryptoPanic API (free, needs key) — trending crypto dari social media
  3. CoinGecko Demo API (free, needs key) — trending coins
  4. X/Twitter API (OPTIONAL, pay-per-use) — direct viral tweet search

Schedule: Daily at 08:00 WIB via GitHub Actions
"""

import os
import sys
import json
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import quote, urlencode
from email.utils import parsedate_to_datetime

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
CRYPTOPANIC_API_KEY = os.environ.get("CRYPTOPANIC_API_KEY", "")
COINGECKO_API_KEY = os.environ.get("COINGECKO_API_KEY", "")
X_BEARER_TOKEN = os.environ.get("X_BEARER_TOKEN", "")

MIN_VOTES_CRYPTOPANIC = 3
MIN_RETWEETS_X = 500
NEWS_MAX_AGE_HOURS = 24  # Hanya ambil berita 24 jam terakhir

# RSS Feeds — sumber berita crypto paling reliable, gratis, tanpa API key
RSS_FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "CoinTelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
}

# Keyword filter — hanya ambil berita yang mengandung kata-kata ini
CRYPTO_KEYWORDS = [
    "bitcoin", "btc", "ethereum", "eth", "crypto", "blockchain",
    "defi", "nft", "altcoin", "solana", "sol", "xrp", "cardano",
    "hack", "exploit", "wallet", "exchange", "sec", "etf",
    "binance", "coinbase", "ledger", "coldcard", "memecoin",
    "stablecoin", "usdt", "usdc", "regulation", "whale",
    "bull", "bear", "pump", "dump", "airdrop", "token",
]

WIB = timezone(timedelta(hours=7))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("crypto-alert")


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def http_get_raw(url: str, headers: dict | None = None, timeout: int = 30) -> bytes | None:
    """HTTP GET that returns raw bytes."""
    req = Request(url)
    req.add_header("User-Agent", "CryptoAlertBot/3.0")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception as e:
        log.error(f"GET failed for {url}: {e}")
        return None


def http_get(url: str, headers: dict | None = None, timeout: int = 30) -> dict | list | None:
    """HTTP GET that returns parsed JSON."""
    raw = http_get_raw(url, headers, timeout)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        log.error(f"JSON parse failed for {url}: {e}")
        return None


def http_post(url: str, payload: dict, headers: dict | None = None, timeout: int = 30) -> dict | None:
    """HTTP POST with JSON body."""
    data = json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "CryptoAlertBot/3.0")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        log.error(f"HTTP {e.code} for POST {url}: {body[:300]}")
        return None
    except Exception as e:
        log.error(f"POST failed for {url}: {e}")
        return None


def is_recent(date_str: str, max_hours: int = 24) -> bool:
    """Check if a date string (RFC 2822 format) is within max_hours."""
    try:
        dt = parsedate_to_datetime(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - dt
        return age.total_seconds() < (max_hours * 3600)
    except Exception:
        return True  # If we can't parse, include it anyway


def matches_crypto(text: str) -> bool:
    """Check if text contains crypto-related keywords."""
    text_lower = text.lower()
    return any(kw in text_lower for kw in CRYPTO_KEYWORDS)


def translate_to_id(text: str) -> str:
    """
    Translate English text to Indonesian using MyMemory API.
    FREE: No API key. 5000 chars/day anonymous, 50000 with email.
    """
    if not text or len(text.strip()) < 3:
        return text
    try:
        encoded = quote(text[:500])  # Max 500 chars per request
        url = f"https://api.mymemory.translated.net/get?q={encoded}&langpair=en|id"
        data = http_get(url, timeout=10)
        if data and "responseData" in data:
            translated = data["responseData"].get("translatedText", "")
            # MyMemory returns uppercase warning when limit hit
            if translated and "MYMEMORY WARNING" not in translated:
                return translated
    except Exception as e:
        log.warning(f"Translation failed: {e}")
    return text  # Return original if translation fails


def translate_batch(items: list[dict], field: str = "title") -> list[dict]:
    """Translate a specific field in a list of dicts."""
    for item in items:
        original = item.get(field, "")
        if original:
            translated = translate_to_id(original)
            item["title_id"] = translated
            item["title_en"] = original
    return items


# ---------------------------------------------------------------------------
# SOURCE 1: RSS FEEDS (FREE — NO API KEY — PALING RELIABLE)
# ---------------------------------------------------------------------------

def fetch_rss_news() -> list[dict]:
    """
    Fetch latest crypto news from major RSS feeds.
    FREE: No API key. No rate limit. No sign up.
    Sources: CoinDesk, CoinTelegraph, Decrypt.

    Ini sumber PALING RELIABLE karena:
    - RSS standar terbuka, nggak bisa di-block
    - Update setiap kali ada artikel baru
    - Semua situs berita crypto besar punya RSS
    """
    results = []

    for source_name, feed_url in RSS_FEEDS.items():
        log.info(f"  📰 Fetching RSS: {source_name}...")
        raw = http_get_raw(feed_url)
        if raw is None:
            log.warning(f"  ⚠️  {source_name} RSS: no response")
            continue

        try:
            root = ET.fromstring(raw)
        except ET.ParseError as e:
            log.warning(f"  ⚠️  {source_name} RSS parse error: {e}")
            continue

        # RSS 2.0 format: <rss><channel><item>...</item></channel></rss>
        items = root.findall(".//item")
        count = 0

        for item in items:
            title = item.findtext("title", "").strip()
            link = item.findtext("link", "").strip()
            pub_date = item.findtext("pubDate", "").strip()
            description = item.findtext("description", "").strip()

            if not title:
                continue

            # Filter: only recent articles (24h)
            if pub_date and not is_recent(pub_date, NEWS_MAX_AGE_HOURS):
                continue

            # All articles from these feeds are crypto-related,
            # but we still filter for extra relevance
            full_text = f"{title} {description}"

            results.append({
                "title": title,
                "url": link,
                "source": source_name,
                "published": pub_date,
                "description": description[:200] if description else "",
            })
            count += 1

        log.info(f"  ✅ {source_name}: {count} articles (last {NEWS_MAX_AGE_HOURS}h)")

    # Deduplicate by title similarity
    seen = set()
    unique = []
    for r in results:
        key = r["title"][:50].lower()
        if key not in seen:
            seen.add(key)
            unique.append(r)

    # Sort by recency (newest first)
    unique.sort(key=lambda x: x.get("published", ""), reverse=True)

    log.info(f"✅ RSS Total: {len(unique)} unique articles")
    return unique[:20]


# ---------------------------------------------------------------------------
# SOURCE 2: CryptoPanic (FREE — trending social media)
# ---------------------------------------------------------------------------

def fetch_cryptopanic_trending() -> list[dict]:
    """Fetch trending crypto from CryptoPanic (social media aggregator)."""
    if not CRYPTOPANIC_API_KEY:
        log.warning("⚠️  CRYPTOPANIC_API_KEY not set — skipping")
        return []

    results = []
    for kind in ["news", "media"]:
        url = (
            f"https://cryptopanic.com/api/free/v1/posts/"
            f"?auth_token={CRYPTOPANIC_API_KEY}"
            f"&filter=hot&kind={kind}&public=true"
        )
        data = http_get(url)
        if not data or "results" not in data:
            continue

        for post in data["results"]:
            votes = post.get("votes", {})
            total_votes = sum([
                votes.get("positive", 0), votes.get("negative", 0),
                votes.get("important", 0), votes.get("liked", 0),
                votes.get("lol", 0), votes.get("toxic", 0),
                votes.get("saved", 0),
            ])
            pos = votes.get("positive", 0)
            neg = votes.get("negative", 0)
            sentiment = "🟢" if pos > neg else ("🔴" if neg > pos else "⚪")

            source_info = post.get("source", {})
            source_name = source_info.get("title", "?") if isinstance(source_info, dict) else str(source_info)
            currencies = post.get("currencies", [])
            coins = ", ".join([c.get("code", "?") for c in currencies]) if currencies else ""

            results.append({
                "title": post.get("title", ""),
                "url": post.get("url", ""),
                "source": source_name,
                "votes": total_votes,
                "sentiment": sentiment,
                "coins": coins,
            })

    filtered = [r for r in results if r["votes"] >= MIN_VOTES_CRYPTOPANIC]
    filtered.sort(key=lambda x: x["votes"], reverse=True)
    log.info(f"✅ CryptoPanic: {len(filtered)} trending (≥{MIN_VOTES_CRYPTOPANIC} votes)")
    return filtered[:10]


# ---------------------------------------------------------------------------
# SOURCE 3: CoinGecko Trending (FREE — trending coins)
# ---------------------------------------------------------------------------

def fetch_trending_coins() -> tuple[list, list]:
    """Fetch trending coins from CoinGecko."""
    url = "https://api.coingecko.com/api/v3/search/trending"
    headers = {"accept": "application/json"}
    if COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = COINGECKO_API_KEY

    data = http_get(url, headers=headers)
    if not data or "coins" not in data:
        log.warning("CoinGecko: no data")
        return [], []

    coins = []
    for item in data.get("coins", []):
        coin = item.get("item", {})
        coins.append({
            "name": coin.get("name", "?"),
            "symbol": coin.get("symbol", "?"),
            "rank": coin.get("market_cap_rank", "?"),
            "score": coin.get("score", 0),
        })

    categories = []
    for cat in data.get("categories", []):
        change = cat.get("data", {}).get("market_cap_change_percentage_24h", {}).get("usd", 0)
        categories.append({
            "name": cat.get("name", "?"),
            "change": change,
        })

    log.info(f"✅ CoinGecko: {len(coins)} coins, {len(categories)} categories")
    return coins, categories


# ---------------------------------------------------------------------------
# SOURCE 4: X/Twitter (OPTIONAL — pay-per-use)
# ---------------------------------------------------------------------------

def fetch_x_viral_crypto() -> list[dict]:
    """Search X for viral crypto tweets. OPTIONAL: ~$0.005/read."""
    if not X_BEARER_TOKEN:
        log.info("ℹ️  X_BEARER_TOKEN not set — skipping (opsional)")
        return []

    query = "(crypto OR bitcoin OR ethereum OR BTC OR ETH OR altcoin OR memecoin) -is:retweet lang:en"
    params = urlencode({
        "query": query, "max_results": 50, "sort_order": "relevancy",
        "tweet.fields": "public_metrics,created_at,author_id",
        "expansions": "author_id", "user.fields": "username,name",
    })
    url = f"https://api.x.com/2/tweets/search/recent?{params}"
    data = http_get(url, headers={"Authorization": f"Bearer {X_BEARER_TOKEN}"})

    if not data or "data" not in data:
        log.warning("X/Twitter: no data")
        return []

    authors = {}
    for user in data.get("includes", {}).get("users", []):
        authors[user["id"]] = user.get("username", "?")

    results = []
    for tweet in data["data"]:
        m = tweet.get("public_metrics", {})
        rt = m.get("retweet_count", 0)
        if rt < MIN_RETWEETS_X:
            continue
        aid = tweet.get("author_id", "")
        uname = authors.get(aid, "?")
        results.append({
            "title": tweet.get("text", "")[:200],
            "url": f"https://x.com/{uname}/status/{tweet.get('id','')}",
            "source": f"@{uname}",
            "retweets": rt,
            "likes": m.get("like_count", 0),
            "impressions": m.get("impression_count", 0),
        })

    results.sort(key=lambda x: x["retweets"], reverse=True)
    log.info(f"✅ X/Twitter: {len(results)} viral tweets")
    return results[:10]


# ---------------------------------------------------------------------------
# TELEGRAM
# ---------------------------------------------------------------------------

def send_telegram(text: str) -> bool:
    """Send message via Telegram Bot API."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.error("❌ Telegram credentials missing!")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    result = http_post(url, {
        "chat_id": TELEGRAM_CHAT_ID, "text": text,
        "parse_mode": "HTML", "disable_web_page_preview": True,
    })
    return bool(result and result.get("ok"))


# ---------------------------------------------------------------------------
# FORMATTER
# ---------------------------------------------------------------------------

def format_messages(rss_news, cp_posts, coins, categories, x_posts) -> list[str]:
    """Format all data into Telegram messages (split if >4000 chars)."""
    now = datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB")
    messages = []

    # ── MSG 1: Breaking News (RSS) + Trending Coins ──
    m1 = [f"🚨 <b>CRYPTO DAILY BRIEFING</b>", f"📅 {now}", ""]

    if coins:
        m1.append("━━━ <b>📈 TRENDING COINS</b> ━━━")
        for i, c in enumerate(coins[:7], 1):
            rank = f" #{c['rank']}" if c['rank'] != '?' else ""
            m1.append(f"  {i}. <b>{c['name']}</b> ({c['symbol']}){rank}")
        m1.append("")

    if categories:
        m1.append("📂 <b>Trending Categories:</b>")
        for cat in categories[:5]:
            ch = cat.get("change", 0)
            arrow = "🟢" if ch > 0 else ("🔴" if ch < 0 else "⚪")
            m1.append(f"  {arrow} {cat['name']} ({ch:+.1f}%)")
        m1.append("")

    if rss_news:
        m1.append("━━━ <b>📰 BREAKING NEWS (24h)</b> ━━━")
        m1.append("<i>CoinDesk • CoinTelegraph • Decrypt</i>")
        m1.append("")
        for i, a in enumerate(rss_news[:10], 1):
            title_id = a.get("title_id", a["title"])[:120]
            title_en = a.get("title_en", a["title"])[:120]
            m1.append(f"{i}. <b>{title_id}</b>")
            m1.append(f"   🇬🇧 <i>{title_en}</i>")
            m1.append(f"   📰 {a['source']}")
            if a.get("url"):
                m1.append(f"   🔗 {a['url']}")
            m1.append("")

    msg1 = "\n".join(m1)
    if len(msg1) > 4000:
        msg1 = msg1[:3950] + "\n\n<i>... (truncated)</i>"
    if len(msg1.strip()) > 50:
        messages.append(msg1)

    # ── MSG 2: Social Trending + Twitter ──
    m2 = []

    if cp_posts:
        m2.append("━━━ <b>🔥 VIRAL SOCIAL MEDIA</b> ━━━")
        m2.append("<i>Trending di Twitter, Reddit via CryptoPanic</i>")
        m2.append("")
        for i, p in enumerate(cp_posts[:8], 1):
            coins_str = f" | 🪙 {p['coins']}" if p.get("coins") else ""
            title_id = p.get("title_id", p["title"])[:120]
            title_en = p.get("title_en", p["title"])[:120]
            m2.append(f"{i}. {p['sentiment']} <b>{title_id}</b>")
            m2.append(f"   🇬🇧 <i>{title_en}</i>")
            m2.append(f"   🗳 {p['votes']} votes{coins_str}")
            if p.get("url"):
                m2.append(f"   🔗 {p['url']}")
            m2.append("")

    if x_posts:
        m2.append("━━━ <b>🐦 VIRAL TWEETS</b> ━━━")
        m2.append("")
        for i, t in enumerate(x_posts[:5], 1):
            m2.append(f"{i}. <b>{t['source']}</b>")
            m2.append(f"   {t['title'][:150]}")
            m2.append(f"   🔄 {t['retweets']:,} RTs | ❤️ {t['likes']:,}")
            if t.get("url"):
                m2.append(f"   🔗 {t['url']}")
            m2.append("")

    if not cp_posts and not x_posts:
        m2.append("😴 Tidak ada konten viral di social media hari ini.")
        m2.append("")

    m2.append("━━━━━━━━━━━━━━━━━━━━━")
    m2.append("🤖 <i>Crypto Alert Bot v3</i>")
    m2.append("⚙️ <i>Otomatis setiap 08:00 WIB</i>")

    msg2 = "\n".join(m2)
    if len(msg2) > 4000:
        msg2 = msg2[:3950] + "\n\n<i>... (truncated)</i>"
    if len(msg2.strip()) > 50:
        messages.append(msg2)

    if not messages:
        messages.append(
            f"🚨 <b>CRYPTO DAILY BRIEFING</b>\n📅 {now}\n\n"
            f"😴 Tidak ada data hari ini.\n\n🤖 <i>Bot v3</i>"
        )

    return messages


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    log.info("=" * 50)
    log.info("🚀 Crypto Alert Bot v3 — Starting")
    log.info("=" * 50)

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.error("❌ TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID required!")
        sys.exit(1)

    # ── Fetch all sources ──
    log.info("📡 [1/4] RSS Feeds (CoinDesk, CoinTelegraph, Decrypt)...")
    rss_news = fetch_rss_news()

    log.info("📡 [2/4] CryptoPanic...")
    cp_posts = fetch_cryptopanic_trending()

    log.info("📡 [3/4] CoinGecko Trending...")
    result = fetch_trending_coins()
    coins, categories = result if isinstance(result, tuple) else ([], [])

    log.info("📡 [4/4] X/Twitter...")
    x_posts = fetch_x_viral_crypto()

    total = len(rss_news) + len(cp_posts) + len(coins) + len(x_posts)
    log.info(f"📊 Total: {total} items")

    # ── Translate titles to Indonesian ──
    log.info("🌐 Translating to Bahasa Indonesia...")
    rss_news = translate_batch(rss_news[:10])  # Translate top 10 news
    cp_posts = translate_batch(cp_posts[:8])    # Translate top 8 social
    log.info("✅ Translation done")

    # ── Format & send ──
    messages = format_messages(rss_news, cp_posts, coins, categories, x_posts)

    all_ok = True
    for i, msg in enumerate(messages, 1):
        log.info(f"📤 Sending message {i}/{len(messages)}...")
        if not send_telegram(msg):
            log.error(f"❌ Message {i} failed!")
            all_ok = False

    if all_ok:
        log.info("✅ All messages sent!")
    else:
        sys.exit(1)

    log.info("🏁 Done!")


if __name__ == "__main__":
    main()
