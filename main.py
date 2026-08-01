"""
Crypto Social Alert Bot v2
===========================
Monitor trending crypto content from social media AND breaking news.
Send alerts to Telegram when viral posts/news are found.

Data Sources (all FREE):
  1. CryptoPanic API (free, needs key) — trending crypto from Twitter, Reddit, etc.
  2. cryptocurrency.cv (free, NO key) — breaking crypto news from 200+ sources
  3. CoinGecko Demo API (free, needs key) — trending coins being searched
  4. X/Twitter API (OPTIONAL, pay-per-use) — direct viral tweet search

Schedule: Daily at 08:00 WIB via GitHub Actions
"""

import os
import sys
import json
import logging
from datetime import datetime, timezone, timedelta
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import quote, urlencode

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

# Telegram (WAJIB)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# CryptoPanic (free, perlu sign up)
CRYPTOPANIC_API_KEY = os.environ.get("CRYPTOPANIC_API_KEY", "")

# CoinGecko Demo (free, perlu sign up)
COINGECKO_API_KEY = os.environ.get("COINGECKO_API_KEY", "")

# X/Twitter (OPSIONAL — pay-per-use, ~$0.005 per tweet read)
X_BEARER_TOKEN = os.environ.get("X_BEARER_TOKEN", "")

# Thresholds
MIN_VOTES_CRYPTOPANIC = 3   # CryptoPanic "votes" threshold
MIN_RETWEETS_X = 500        # X/Twitter: minimum retweets

# Timezone
WIB = timezone(timedelta(hours=7))

# Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("crypto-alert")


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def http_get(url: str, headers: dict | None = None, timeout: int = 30) -> dict | list | None:
    """Simple HTTP GET that returns parsed JSON, or None on failure."""
    req = Request(url)
    req.add_header("User-Agent", "CryptoAlertBot/2.0")
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data
    except HTTPError as e:
        log.error(f"HTTP {e.code} for {url}: {e.reason}")
        return None
    except URLError as e:
        log.error(f"URL Error for {url}: {e.reason}")
        return None
    except Exception as e:
        log.error(f"Request failed for {url}: {e}")
        return None


def http_post(url: str, payload: dict, headers: dict | None = None, timeout: int = 30) -> dict | None:
    """Simple HTTP POST with JSON body."""
    data = json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "CryptoAlertBot/2.0")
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


# ---------------------------------------------------------------------------
# SOURCE 1: CryptoPanic (FREE — trending social media + news)
# ---------------------------------------------------------------------------

def fetch_cryptopanic_trending() -> list[dict]:
    """
    Fetch trending/hot crypto posts from CryptoPanic.
    Aggregates from 50+ sources including Twitter, Reddit, blogs.
    FREE: needs API key from https://cryptopanic.com/developers/api/
    """
    if not CRYPTOPANIC_API_KEY:
        log.warning("⚠️  CRYPTOPANIC_API_KEY not set — skipping CryptoPanic")
        return []

    results = []
    for kind in ["news", "media"]:
        url = (
            f"https://cryptopanic.com/api/free/v1/posts/"
            f"?auth_token={CRYPTOPANIC_API_KEY}"
            f"&filter=hot"
            f"&kind={kind}"
            f"&public=true"
        )
        data = http_get(url)
        if not data or "results" not in data:
            log.warning(f"CryptoPanic: no data for kind={kind}")
            continue

        for post in data["results"]:
            votes = post.get("votes", {})
            total_votes = sum([
                votes.get("positive", 0),
                votes.get("negative", 0),
                votes.get("important", 0),
                votes.get("liked", 0),
                votes.get("lol", 0),
                votes.get("toxic", 0),
                votes.get("saved", 0),
            ])

            pos = votes.get("positive", 0)
            neg = votes.get("negative", 0)
            sentiment = "🟢 Bullish" if pos > neg else ("🔴 Bearish" if neg > pos else "⚪ Neutral")

            source_info = post.get("source", {})
            source_name = source_info.get("title", "Unknown") if isinstance(source_info, dict) else str(source_info)

            currencies = post.get("currencies", [])
            coin_tags = ", ".join([c.get("code", "?") for c in currencies]) if currencies else "General"

            results.append({
                "title": post.get("title", "No title"),
                "url": post.get("url", ""),
                "source": source_name,
                "votes": total_votes,
                "sentiment": sentiment,
                "published": post.get("published_at", ""),
                "coins": coin_tags,
                "kind": kind,
            })

    filtered = [r for r in results if r["votes"] >= MIN_VOTES_CRYPTOPANIC]
    filtered.sort(key=lambda x: x["votes"], reverse=True)
    log.info(f"✅ CryptoPanic: {len(filtered)} trending posts (≥{MIN_VOTES_CRYPTOPANIC} votes)")
    return filtered[:15]


# ---------------------------------------------------------------------------
# SOURCE 2: cryptocurrency.cv (FREE — NO API KEY NEEDED)
# ---------------------------------------------------------------------------

def fetch_breaking_crypto_news() -> list[dict]:
    """
    Fetch breaking crypto news from cryptocurrency.cv.
    FREE: No API key required. 200+ international sources.
    Endpoints: /api/breaking, /api/news
    """
    results = []

    # Try breaking news first (hottest stories)
    for endpoint in ["/api/breaking", "/api/news?limit=10"]:
        url = f"https://cryptocurrency.cv{endpoint}"
        data = http_get(url)

        if data is None:
            log.warning(f"cryptocurrency.cv {endpoint}: no response")
            continue

        # Response format: {"articles": [...]} or direct list
        articles = []
        if isinstance(data, dict) and "articles" in data:
            articles = data["articles"]
        elif isinstance(data, list):
            articles = data

        for article in articles:
            title = article.get("title", "")
            if not title:
                continue

            results.append({
                "title": title,
                "url": article.get("url", article.get("link", "")),
                "source": article.get("source", article.get("source_name", "Unknown")),
                "published": article.get("published", article.get("pubDate", "")),
                "sentiment": article.get("sentiment", ""),
                "category": article.get("category", article.get("categories", "")),
            })

        if articles:
            log.info(f"✅ cryptocurrency.cv {endpoint}: {len(articles)} articles")
            break  # Got data from one endpoint, no need to try the other
    else:
        log.warning("cryptocurrency.cv: no data from any endpoint")

    # Deduplicate by title
    seen = set()
    unique = []
    for r in results:
        key = r["title"][:60].lower()
        if key not in seen:
            seen.add(key)
            unique.append(r)

    log.info(f"✅ Breaking News: {len(unique)} unique articles")
    return unique[:10]


# ---------------------------------------------------------------------------
# SOURCE 3: CoinGecko Trending (FREE — trending coins)
# ---------------------------------------------------------------------------

def fetch_trending_coins() -> list[dict]:
    """
    Fetch trending coins from CoinGecko.
    Shows top coins being searched by users in last 24h.
    FREE: Demo API key from https://www.coingecko.com/en/api
    Also works without key (keyless public API) with stricter rate limits.
    """
    # Try with Demo API key first, fall back to keyless
    url = "https://api.coingecko.com/api/v3/search/trending"
    headers = {"accept": "application/json"}

    if COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = COINGECKO_API_KEY

    data = http_get(url, headers=headers)

    if not data or "coins" not in data:
        log.warning("CoinGecko: no trending data returned")
        return []

    results = []
    for item in data.get("coins", []):
        coin = item.get("item", {})
        results.append({
            "name": coin.get("name", "Unknown"),
            "symbol": coin.get("symbol", "?"),
            "rank": coin.get("market_cap_rank", "?"),
            "score": coin.get("score", 0),
            "price_btc": coin.get("price_btc", 0),
            "slug": coin.get("slug", ""),
            "thumb": coin.get("thumb", ""),
        })

    # Also get trending categories if available
    categories = []
    for cat in data.get("categories", []):
        categories.append({
            "name": cat.get("name", "Unknown"),
            "coins_count": cat.get("coins_count", 0),
            "market_cap_change_24h": cat.get("data", {}).get("market_cap_change_percentage_24h", {}).get("usd", 0),
        })

    log.info(f"✅ CoinGecko: {len(results)} trending coins, {len(categories)} trending categories")
    return results, categories


# ---------------------------------------------------------------------------
# SOURCE 4: X/Twitter (OPTIONAL — pay-per-use)
# ---------------------------------------------------------------------------

def fetch_x_viral_crypto() -> list[dict]:
    """
    Search X/Twitter for viral crypto tweets (>500 retweets).
    COST: ~$0.005 per tweet read. 50 results ≈ $0.25
    """
    if not X_BEARER_TOKEN:
        log.info("ℹ️  X_BEARER_TOKEN not set — skipping X/Twitter (opsional)")
        return []

    query = "(crypto OR bitcoin OR ethereum OR BTC OR ETH OR altcoin OR memecoin) -is:retweet lang:en"
    params = urlencode({
        "query": query,
        "max_results": 50,
        "sort_order": "relevancy",
        "tweet.fields": "public_metrics,created_at,author_id",
        "expansions": "author_id",
        "user.fields": "username,name",
    })
    url = f"https://api.x.com/2/tweets/search/recent?{params}"

    data = http_get(url, headers={"Authorization": f"Bearer {X_BEARER_TOKEN}"})
    if not data or "data" not in data:
        log.warning("X/Twitter: no data — check Bearer Token and credits")
        if data and "errors" in data:
            for err in data["errors"]:
                log.error(f"  X API error: {err.get('message', err)}")
        return []

    authors = {}
    if "includes" in data and "users" in data["includes"]:
        for user in data["includes"]["users"]:
            authors[user["id"]] = user.get("username", "unknown")

    results = []
    for tweet in data["data"]:
        metrics = tweet.get("public_metrics", {})
        retweets = metrics.get("retweet_count", 0)
        likes = metrics.get("like_count", 0)
        impressions = metrics.get("impression_count", 0)

        if retweets < MIN_RETWEETS_X:
            continue

        author_id = tweet.get("author_id", "")
        username = authors.get(author_id, "unknown")
        text = tweet.get("text", "")
        tweet_id = tweet.get("id", "")

        results.append({
            "title": text[:200] + ("..." if len(text) > 200 else ""),
            "url": f"https://x.com/{username}/status/{tweet_id}",
            "source": f"@{username}",
            "retweets": retweets,
            "likes": likes,
            "impressions": impressions,
            "published": tweet.get("created_at", ""),
        })

    results.sort(key=lambda x: x["retweets"], reverse=True)
    log.info(f"✅ X/Twitter: {len(results)} viral tweets (≥{MIN_RETWEETS_X} RTs)")
    return results[:10]


# ---------------------------------------------------------------------------
# TELEGRAM SENDER
# ---------------------------------------------------------------------------

def send_telegram_message(text: str) -> bool:
    """Send a message via Telegram Bot API."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log.error("❌ TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set!")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    result = http_post(url, payload)
    if result and result.get("ok"):
        return True
    else:
        log.error(f"❌ Telegram send failed: {result}")
        return False


def send_telegram_messages(messages: list[str]) -> bool:
    """Send multiple messages (for when content exceeds 4096 char limit)."""
    all_ok = True
    for i, msg in enumerate(messages):
        log.info(f"📤 Sending message {i+1}/{len(messages)}...")
        if not send_telegram_message(msg):
            all_ok = False
    return all_ok


# ---------------------------------------------------------------------------
# MESSAGE FORMATTER
# ---------------------------------------------------------------------------

def format_alert_messages(
    cryptopanic_posts: list,
    breaking_news: list,
    trending_coins: list,
    trending_categories: list,
    x_posts: list,
) -> list[str]:
    """
    Format all data into Telegram messages.
    Returns a LIST of messages (split if content > 4000 chars).
    """
    now = datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB")

    # ── MESSAGE 1: Header + Trending Coins + Breaking News ──
    msg1_lines = [
        f"🚨 <b>CRYPTO DAILY BRIEFING</b>",
        f"📅 {now}",
        "",
    ]

    # Trending Coins
    if trending_coins:
        msg1_lines.append("━━━ <b>📈 TRENDING COINS (24h)</b> ━━━")
        msg1_lines.append("<i>Koin paling banyak dicari di CoinGecko</i>")
        msg1_lines.append("")
        for i, coin in enumerate(trending_coins[:7], 1):
            rank_str = f"#{coin['rank']}" if coin['rank'] != '?' else ""
            msg1_lines.append(
                f"  {i}. <b>{coin['name']}</b> ({coin['symbol']}) {rank_str}"
            )
        msg1_lines.append("")

    # Trending Categories
    if trending_categories:
        msg1_lines.append("📂 <b>Trending Categories:</b>")
        for cat in trending_categories[:5]:
            change = cat.get("market_cap_change_24h", 0)
            arrow = "🟢" if change > 0 else "🔴" if change < 0 else "⚪"
            msg1_lines.append(
                f"  {arrow} {cat['name']} ({change:+.1f}%)"
            )
        msg1_lines.append("")

    # Breaking News
    if breaking_news:
        msg1_lines.append("━━━ <b>📰 BREAKING CRYPTO NEWS</b> ━━━")
        msg1_lines.append("<i>From 200+ sources via cryptocurrency.cv</i>")
        msg1_lines.append("")
        for i, article in enumerate(breaking_news[:8], 1):
            source = article.get("source", "")
            source_str = f" — {source}" if source else ""
            msg1_lines.append(
                f"{i}. <b>{article['title'][:120]}</b>{source_str}"
            )
            if article.get("url"):
                msg1_lines.append(f"   🔗 {article['url']}")
            msg1_lines.append("")

    msg1 = "\n".join(msg1_lines)

    # ── MESSAGE 2: Social Media Trending + Twitter ──
    msg2_lines = []

    # CryptoPanic (social media trending)
    if cryptopanic_posts:
        msg2_lines.append("━━━ <b>🔥 VIRAL SOCIAL MEDIA</b> ━━━")
        msg2_lines.append("<i>Trending di Twitter, Reddit, etc. via CryptoPanic</i>")
        msg2_lines.append("")
        for i, post in enumerate(cryptopanic_posts[:8], 1):
            msg2_lines.append(
                f"{i}. {post['sentiment']} <b>{post['title'][:120]}</b>"
            )
            msg2_lines.append(
                f"   📰 {post['source']} | 🗳 {post['votes']} votes | 🪙 {post['coins']}"
            )
            if post.get("url"):
                msg2_lines.append(f"   🔗 {post['url']}")
            msg2_lines.append("")

    # X/Twitter viral
    if x_posts:
        msg2_lines.append("━━━ <b>🐦 VIRAL TWEETS</b> ━━━")
        msg2_lines.append("")
        for i, post in enumerate(x_posts[:5], 1):
            msg2_lines.append(f"{i}. <b>{post['source']}</b>")
            msg2_lines.append(f"   {post['title'][:150]}")
            msg2_lines.append(
                f"   🔄 {post['retweets']:,} RTs | ❤️ {post['likes']:,} Likes | 👁 {post['impressions']:,} Views"
            )
            if post.get("url"):
                msg2_lines.append(f"   🔗 {post['url']}")
            msg2_lines.append("")

    # If no social data at all
    if not cryptopanic_posts and not x_posts:
        msg2_lines.append("😴 Tidak ada konten crypto viral hari ini di social media.")
        msg2_lines.append("")

    # Footer
    msg2_lines.append("━━━━━━━━━━━━━━━━━━━━━")
    msg2_lines.append("🤖 <i>Crypto Social Alert Bot v2</i>")
    msg2_lines.append("⚙️ <i>Jalan otomatis setiap 08:00 WIB</i>")

    msg2 = "\n".join(msg2_lines)

    # Build final message list — only include non-empty messages
    messages = []
    if len(msg1.strip()) > 50:
        # Truncate if too long
        if len(msg1) > 4000:
            msg1 = msg1[:3950] + "\n\n<i>... (truncated)</i>"
        messages.append(msg1)

    if len(msg2.strip()) > 50:
        if len(msg2) > 4000:
            msg2 = msg2[:3950] + "\n\n<i>... (truncated)</i>"
        messages.append(msg2)

    # Fallback: if everything is empty, send a minimal report
    if not messages:
        messages.append(
            f"🚨 <b>CRYPTO DAILY BRIEFING</b>\n"
            f"📅 {now}\n\n"
            f"😴 Tidak ada berita atau konten crypto viral hari ini.\n\n"
            f"🤖 <i>Crypto Social Alert Bot v2</i>"
        )

    return messages


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    log.info("=" * 50)
    log.info("🚀 Crypto Social Alert Bot v2 — Starting")
    log.info("=" * 50)

    # Validate required config
    if not TELEGRAM_BOT_TOKEN:
        log.error("❌ TELEGRAM_BOT_TOKEN is required!")
        sys.exit(1)
    if not TELEGRAM_CHAT_ID:
        log.error("❌ TELEGRAM_CHAT_ID is required!")
        sys.exit(1)

    active_sources = []

    # ── Fetch from all sources ──

    # Source 1: CryptoPanic
    log.info("📡 [1/4] CryptoPanic...")
    cryptopanic_posts = fetch_cryptopanic_trending()
    if cryptopanic_posts:
        active_sources.append("CryptoPanic")

    # Source 2: Breaking News (cryptocurrency.cv)
    log.info("📡 [2/4] Breaking crypto news...")
    breaking_news = fetch_breaking_crypto_news()
    if breaking_news:
        active_sources.append("cryptocurrency.cv")

    # Source 3: CoinGecko Trending
    log.info("📡 [3/4] CoinGecko trending...")
    trending_result = fetch_trending_coins()
    # Handle both tuple return and failure
    if isinstance(trending_result, tuple):
        trending_coins, trending_categories = trending_result
    else:
        trending_coins, trending_categories = [], []
    if trending_coins:
        active_sources.append("CoinGecko")

    # Source 4: X/Twitter (optional)
    log.info("📡 [4/4] X/Twitter...")
    x_posts = fetch_x_viral_crypto()
    if x_posts:
        active_sources.append("X/Twitter")

    # Summary
    log.info(f"📊 Active sources: {', '.join(active_sources) if active_sources else 'none'}")
    total = len(cryptopanic_posts) + len(breaking_news) + len(trending_coins) + len(x_posts)
    log.info(f"📊 Total items: {total}")

    # ── Format and send ──
    messages = format_alert_messages(
        cryptopanic_posts, breaking_news,
        trending_coins, trending_categories,
        x_posts,
    )

    log.info(f"📤 Sending {len(messages)} message(s) to Telegram...")
    success = send_telegram_messages(messages)

    if success:
        log.info("✅ All messages sent!")
    else:
        log.error("❌ Some messages failed to send")
        sys.exit(1)

    log.info("🏁 Done!")


if __name__ == "__main__":
    main()
