"""
Crypto Social Alert Bot v4
===========================
Monitor trending crypto from social media + breaking news.
Features: Virality Score 1-10, Indonesian translation, multi-source.

Data Sources (all FREE):
  1. RSS Feeds (NO key) — CoinDesk, CoinTelegraph, Decrypt
  2. CryptoPanic (free key) — trending from Twitter, Reddit
  3. CoinGecko (free key) — trending coins
  4. X/Twitter (OPTIONAL, paid) — viral tweets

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
NEWS_MAX_AGE_HOURS = 24

RSS_FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "CoinTelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
}

WIB = timezone(timedelta(hours=7))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("crypto-alert")


# ---------------------------------------------------------------------------
# VIRALITY SCORING — keyword impact tiers
# ---------------------------------------------------------------------------

# Kata-kata yang menunjukkan berita HIGH IMPACT (score +4)
HIGH_IMPACT = [
    "hack", "hacked", "exploit", "stolen", "drain", "breach", "attack",
    "crash", "plunge", "collapse", "ban", "arrest", "fraud", "scam",
    "billion", "SEC sues", "indictment", "shutdown", "bankrupt",
    "record high", "all-time high", "ATH", "surge",
]

# Kata-kata MEDIUM IMPACT (score +2)
MED_IMPACT = [
    "ETF", "regulation", "approve", "reject", "launch", "partnership",
    "million", "whale", "dump", "pump", "lawsuit", "investigation",
    "upgrade", "fork", "halving", "airdrop", "listing",
    "stablecoin", "CBDC", "crackdown",
]

# Kata-kata LOW IMPACT (score +1)
LOW_IMPACT = [
    "bitcoin", "ethereum", "solana", "cardano", "ripple", "XRP",
    "altcoin", "memecoin", "defi", "nft", "token", "blockchain",
    "exchange", "wallet", "mining", "staking",
]


def score_bar(score: int) -> str:
    """Convert score 1-10 to visual bar emoji."""
    if score >= 9:
        return "🔴🔴🔴"  # EXTREME
    elif score >= 7:
        return "🟠🟠"     # HIGH
    elif score >= 5:
        return "🟡"        # MEDIUM
    else:
        return "🟢"        # LOW


def calc_virality_score_rss(article: dict, all_articles: list) -> int:
    """
    Calculate virality score 1-10 for RSS news article.
    Since RSS doesn't have view counts, we use:
    - Keyword impact analysis (what's in the title)
    - Multi-source coverage (same story in multiple outlets)
    - Source authority weight
    """
    title = article.get("title", "").lower()
    desc = article.get("description", "").lower()
    full = f"{title} {desc}"
    score = 2  # Base score

    # 1. Keyword impact
    for kw in HIGH_IMPACT:
        if kw.lower() in full:
            score += 4
            break  # Only count highest tier once

    for kw in MED_IMPACT:
        if kw.lower() in full:
            score += 2
            break

    # 2. Multi-source coverage (same topic in multiple feeds)
    title_words = set(title.split()[:6])  # First 6 words
    coverage_count = 0
    for other in all_articles:
        if other is article:
            continue
        other_words = set(other.get("title", "").lower().split()[:6])
        overlap = len(title_words & other_words)
        if overlap >= 3:  # 3+ shared words = same topic
            coverage_count += 1

    if coverage_count >= 2:
        score += 3  # Covered by 3+ sources = very viral
    elif coverage_count == 1:
        score += 1  # Covered by 2 sources

    # 3. Numbers in title suggest data/facts = more impactful
    if any(c.isdigit() for c in title):
        score += 1

    return min(max(score, 1), 10)  # Clamp 1-10


def calc_virality_score_cp(post: dict) -> int:
    """Calculate virality score for CryptoPanic post based on votes."""
    votes = post.get("votes", 0)
    title = post.get("title", "").lower()

    # Map votes to base score
    if votes >= 50:
        score = 9
    elif votes >= 30:
        score = 7
    elif votes >= 15:
        score = 6
    elif votes >= 8:
        score = 5
    elif votes >= 5:
        score = 4
    else:
        score = 3

    # Boost for high-impact keywords
    for kw in HIGH_IMPACT:
        if kw.lower() in title:
            score += 1
            break

    return min(max(score, 1), 10)


def calc_virality_score_tweet(tweet: dict) -> int:
    """Calculate virality score for tweet based on engagement."""
    rt = tweet.get("retweets", 0)
    likes = tweet.get("likes", 0)
    impr = tweet.get("impressions", 0)

    # Primary: retweets (strongest signal of virality)
    if rt >= 10000:
        score = 10
    elif rt >= 5000:
        score = 9
    elif rt >= 2000:
        score = 8
    elif rt >= 1000:
        score = 7
    elif rt >= 500:
        score = 6
    else:
        score = 5

    # Bonus: high like-to-RT ratio means resonance
    if rt > 0 and likes / rt > 5:
        score += 1

    return min(max(score, 1), 10)


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def http_get_raw(url: str, headers: dict | None = None, timeout: int = 30) -> bytes | None:
    req = Request(url)
    req.add_header("User-Agent", "CryptoAlertBot/4.0")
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
    raw = http_get_raw(url, headers, timeout)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        log.error(f"JSON parse failed: {e}")
        return None


def http_post(url: str, payload: dict, headers: dict | None = None, timeout: int = 30) -> dict | None:
    data = json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "CryptoAlertBot/4.0")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        log.error(f"HTTP {e.code}: {body[:300]}")
        return None
    except Exception as e:
        log.error(f"POST failed: {e}")
        return None


def is_recent(date_str: str, max_hours: int = 24) -> bool:
    try:
        dt = parsedate_to_datetime(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() < (max_hours * 3600)
    except Exception:
        return True


def translate_to_id(text: str) -> str:
    """Translate EN→ID via MyMemory API (free, no key)."""
    if not text or len(text.strip()) < 3:
        return text
    try:
        encoded = quote(text[:500])
        url = f"https://api.mymemory.translated.net/get?q={encoded}&langpair=en|id"
        data = http_get(url, timeout=10)
        if data and "responseData" in data:
            translated = data["responseData"].get("translatedText", "")
            if translated and "MYMEMORY WARNING" not in translated:
                return translated
    except Exception as e:
        log.warning(f"Translation failed: {e}")
    return text


def translate_batch(items: list[dict]) -> list[dict]:
    """Translate title field for a list of items."""
    for item in items:
        original = item.get("title", "")
        if original:
            item["title_id"] = translate_to_id(original)
            item["title_en"] = original
    return items


# ---------------------------------------------------------------------------
# SOURCE 1: RSS FEEDS
# ---------------------------------------------------------------------------

def fetch_rss_news() -> list[dict]:
    """Fetch latest crypto news from CoinDesk, CoinTelegraph, Decrypt."""
    results = []
    for source_name, feed_url in RSS_FEEDS.items():
        log.info(f"  📰 {source_name}...")
        raw = http_get_raw(feed_url)
        if raw is None:
            log.warning(f"  ⚠️  {source_name}: no response")
            continue
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as e:
            log.warning(f"  ⚠️  {source_name} parse error: {e}")
            continue

        items = root.findall(".//item")
        count = 0
        for item in items:
            title = item.findtext("title", "").strip()
            link = item.findtext("link", "").strip()
            pub_date = item.findtext("pubDate", "").strip()
            desc = item.findtext("description", "").strip()
            if not title:
                continue
            if pub_date and not is_recent(pub_date, NEWS_MAX_AGE_HOURS):
                continue
            results.append({
                "title": title, "url": link, "source": source_name,
                "published": pub_date, "description": desc[:200] if desc else "",
            })
            count += 1
        log.info(f"  ✅ {source_name}: {count} articles")

    # Deduplicate
    seen = set()
    unique = []
    for r in results:
        key = r["title"][:50].lower()
        if key not in seen:
            seen.add(key)
            unique.append(r)

    # Score virality AFTER collecting all (so cross-source detection works)
    for article in unique:
        article["score"] = calc_virality_score_rss(article, unique)

    unique.sort(key=lambda x: x["score"], reverse=True)
    log.info(f"✅ RSS Total: {len(unique)} articles")
    return unique[:15]


# ---------------------------------------------------------------------------
# SOURCE 2: CryptoPanic
# ---------------------------------------------------------------------------

def fetch_cryptopanic_trending() -> list[dict]:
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
            total = sum([
                votes.get("positive", 0), votes.get("negative", 0),
                votes.get("important", 0), votes.get("liked", 0),
                votes.get("lol", 0), votes.get("toxic", 0),
                votes.get("saved", 0),
            ])
            pos = votes.get("positive", 0)
            neg = votes.get("negative", 0)
            sentiment = "🟢" if pos > neg else ("🔴" if neg > pos else "⚪")
            source_info = post.get("source", {})
            src = source_info.get("title", "?") if isinstance(source_info, dict) else str(source_info)
            currencies = post.get("currencies", [])
            coins = ", ".join([c.get("code", "?") for c in currencies]) if currencies else ""

            entry = {
                "title": post.get("title", ""), "url": post.get("url", ""),
                "source": src, "votes": total, "sentiment": sentiment, "coins": coins,
            }
            entry["score"] = calc_virality_score_cp(entry)
            results.append(entry)

    filtered = [r for r in results if r["votes"] >= MIN_VOTES_CRYPTOPANIC]
    filtered.sort(key=lambda x: x["score"], reverse=True)
    log.info(f"✅ CryptoPanic: {len(filtered)} trending")
    return filtered[:10]


# ---------------------------------------------------------------------------
# SOURCE 3: CoinGecko Trending
# ---------------------------------------------------------------------------

def fetch_trending_coins() -> tuple[list, list]:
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
        c = item.get("item", {})
        coins.append({
            "name": c.get("name", "?"), "symbol": c.get("symbol", "?"),
            "rank": c.get("market_cap_rank", "?"), "score": c.get("score", 0),
        })
    categories = []
    for cat in data.get("categories", []):
        ch = cat.get("data", {}).get("market_cap_change_percentage_24h", {}).get("usd", 0)
        categories.append({"name": cat.get("name", "?"), "change": ch})

    log.info(f"✅ CoinGecko: {len(coins)} coins, {len(categories)} categories")
    return coins, categories


# ---------------------------------------------------------------------------
# SOURCE 4: X/Twitter (OPTIONAL)
# ---------------------------------------------------------------------------

def fetch_x_viral_crypto() -> list[dict]:
    if not X_BEARER_TOKEN:
        log.info("ℹ️  X_BEARER_TOKEN not set — skipping")
        return []

    query = "(crypto OR bitcoin OR ethereum OR BTC OR ETH) -is:retweet lang:en"
    params = urlencode({
        "query": query, "max_results": 50, "sort_order": "relevancy",
        "tweet.fields": "public_metrics,created_at,author_id",
        "expansions": "author_id", "user.fields": "username",
    })
    data = http_get(
        f"https://api.x.com/2/tweets/search/recent?{params}",
        headers={"Authorization": f"Bearer {X_BEARER_TOKEN}"},
    )
    if not data or "data" not in data:
        log.warning("X/Twitter: no data")
        return []

    authors = {u["id"]: u.get("username", "?") for u in data.get("includes", {}).get("users", [])}
    results = []
    for tw in data["data"]:
        m = tw.get("public_metrics", {})
        rt = m.get("retweet_count", 0)
        if rt < MIN_RETWEETS_X:
            continue
        uname = authors.get(tw.get("author_id", ""), "?")
        entry = {
            "title": tw.get("text", "")[:200], "source": f"@{uname}",
            "url": f"https://x.com/{uname}/status/{tw.get('id','')}",
            "retweets": rt, "likes": m.get("like_count", 0),
            "impressions": m.get("impression_count", 0),
        }
        entry["score"] = calc_virality_score_tweet(entry)
        results.append(entry)

    results.sort(key=lambda x: x["score"], reverse=True)
    log.info(f"✅ X/Twitter: {len(results)} viral tweets")
    return results[:10]


# ---------------------------------------------------------------------------
# TELEGRAM
# ---------------------------------------------------------------------------

def send_telegram(text: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.error("❌ Telegram credentials missing!")
        return False
    result = http_post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        {"chat_id": TELEGRAM_CHAT_ID, "text": text,
         "parse_mode": "HTML", "disable_web_page_preview": True},
    )
    return bool(result and result.get("ok"))


# ---------------------------------------------------------------------------
# FORMATTER
# ---------------------------------------------------------------------------

def format_messages(rss_news, cp_posts, coins, categories, x_posts) -> list[str]:
    now = datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB")
    messages = []

    # ── MSG 1: News + Coins ──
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
            sc = a.get("score", 0)
            bar = score_bar(sc)
            title_id = a.get("title_id", a["title"])[:120]
            title_en = a.get("title_en", a["title"])[:120]
            m1.append(f"{i}. {bar} [{sc}/10] <b>{title_id}</b>")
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

    # ── MSG 2: Social + Twitter ──
    m2 = []

    if cp_posts:
        m2.append("━━━ <b>🔥 VIRAL SOCIAL MEDIA</b> ━━━")
        m2.append("<i>Trending di Twitter, Reddit via CryptoPanic</i>")
        m2.append("")
        for i, p in enumerate(cp_posts[:8], 1):
            sc = p.get("score", 0)
            bar = score_bar(sc)
            coins_str = f" | 🪙 {p['coins']}" if p.get("coins") else ""
            title_id = p.get("title_id", p["title"])[:120]
            title_en = p.get("title_en", p["title"])[:120]
            m2.append(f"{i}. {bar} [{sc}/10] {p['sentiment']} <b>{title_id}</b>")
            m2.append(f"   🇬🇧 <i>{title_en}</i>")
            m2.append(f"   🗳 {p['votes']} votes{coins_str}")
            if p.get("url"):
                m2.append(f"   🔗 {p['url']}")
            m2.append("")

    if x_posts:
        m2.append("━━━ <b>🐦 VIRAL TWEETS</b> ━━━")
        m2.append("")
        for i, t in enumerate(x_posts[:5], 1):
            sc = t.get("score", 0)
            bar = score_bar(sc)
            m2.append(f"{i}. {bar} [{sc}/10] <b>{t['source']}</b>")
            m2.append(f"   {t['title'][:150]}")
            m2.append(f"   🔄 {t['retweets']:,} RTs | ❤️ {t['likes']:,}")
            if t.get("url"):
                m2.append(f"   🔗 {t['url']}")
            m2.append("")

    if not cp_posts and not x_posts:
        m2.append("😴 Tidak ada konten viral di social media hari ini.")
        m2.append("")

    # Score Legend
    m2.append("━━━ <b>📊 SCORE GUIDE</b> ━━━")
    m2.append("🔴🔴🔴 9-10 = EXTREME — harus baca!")
    m2.append("🟠🟠 7-8 = HIGH — berita penting")
    m2.append("🟡 5-6 = MEDIUM — worth knowing")
    m2.append("🟢 1-4 = LOW — info biasa")
    m2.append("")
    m2.append("🤖 <i>Crypto Alert Bot v4</i>")
    m2.append("⚙️ <i>Otomatis setiap 08:00 WIB</i>")

    msg2 = "\n".join(m2)
    if len(msg2) > 4000:
        msg2 = msg2[:3950] + "\n\n<i>... (truncated)</i>"
    if len(msg2.strip()) > 50:
        messages.append(msg2)

    if not messages:
        messages.append(
            f"🚨 <b>CRYPTO DAILY BRIEFING</b>\n📅 {now}\n\n"
            f"😴 Tidak ada data hari ini.\n\n🤖 <i>Bot v4</i>"
        )
    return messages


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    log.info("=" * 50)
    log.info("🚀 Crypto Alert Bot v4 — Starting")
    log.info("=" * 50)

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.error("❌ TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID required!")
        sys.exit(1)

    log.info("📡 [1/4] RSS Feeds...")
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

    log.info("🌐 Translating to Bahasa Indonesia...")
    rss_news = translate_batch(rss_news[:10])
    cp_posts = translate_batch(cp_posts[:8])
    log.info("✅ Translation done")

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
