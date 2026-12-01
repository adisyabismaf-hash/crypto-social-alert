"""
Crypto Social Alert Bot v4 (bot Telegram "Andre")
=================================================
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
import re
import sys
import html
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


_STOP = set("the a an of to in for on and with is are as at by from its it this that be will new after "
             "over into says say how why what more than about now just has have can could would not but".split())


def _has_kw(text: str, kw: str) -> bool:
    """Keyword cocok sebagai kata utuh ("ath" nggak lagi cocok ke "death", "ban" nggak cocok ke "bank")."""
    return re.search(r"(?<![a-z0-9])" + re.escape(kw.lower()) + r"(?![a-z0-9])", text) is not None


def _topic_words(title: str) -> set:
    return {w for w in re.findall(r"[a-z0-9$]+", title.lower()) if len(w) > 2 and w not in _STOP}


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
        if _has_kw(full, kw):
            score += 4
            break  # Only count highest tier once

    for kw in MED_IMPACT:
        if _has_kw(full, kw):
            score += 2
            break

    # 2. Multi-source coverage (same topic in multiple feeds)
    title_words = _topic_words(title)
    coverage_count = 0
    for other in all_articles:
        if other is article or other.get("source") == article.get("source"):
            continue
        overlap = len(title_words & _topic_words(other.get("title", "")))
        if overlap >= 3:  # 3+ kata penting sama, dari media lain = topik sama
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
        if _has_kw(title, kw):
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

def esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def split_message(lines: list, limit: int = 4000) -> list:
    """Pecah jadi beberapa pesan per blok (dipisah baris kosong), supaya tag HTML nggak kepotong."""
    blocks, cur = [], []
    for ln in lines:
        if ln == "":
            if cur:
                blocks.append("\n".join(cur))
                cur = []
        else:
            cur.append(ln)
    if cur:
        blocks.append("\n".join(cur))
    msgs, m = [], ""
    for b in blocks:
        add = b if not m else m + "\n\n" + b
        if len(add) > limit and m:
            msgs.append(m)
            m = b
        else:
            m = add
    if m.strip():
        msgs.append(m)
    return msgs


def format_messages(rss_news, cp_posts, coins, categories, x_posts) -> list[str]:
    """Nomor berita global pakai huruf C (C1, C2, ...) supaya beda dari nomor Tony (AI).
    Nomor ini dipakai bot komando Caesar: "ambil C3"."""
    now = datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB")
    n = 0
    all_items = list(rss_news[:10]) + list(cp_posts[:8]) + list(x_posts[:5])
    red = sum(1 for x in all_items if x.get("score", 0) >= 9)

    # ── MSG 1: News + Coins ──
    m1 = ["🚨 <b>CRYPTO DAILY BRIEFING</b>", f"📅 {now}", f"🔴 Harus baca hari ini: <b>{red}</b>", ""]

    if coins:
        m1.append("━━━ <b>📈 TRENDING COINS</b> ━━━")
        for i, c in enumerate(coins[:7], 1):
            rank = f" #{c['rank']}" if c['rank'] not in ('?', None) else ""
            m1.append(f"  {i}. <b>{esc(c['name'])}</b> ({esc(c['symbol'])}){rank}")
        m1.append("")

    if categories:
        m1.append("📂 <b>Trending Categories:</b>")
        for cat in categories[:5]:
            ch = cat.get("change") or 0
            arrow = "🟢" if ch > 0 else ("🔴" if ch < 0 else "⚪")
            m1.append(f"  {arrow} {esc(cat['name'])} ({ch:+.1f}%)")
        m1.append("")

    if rss_news:
        m1.append("━━━ <b>📰 BREAKING NEWS (24h)</b> ━━━")
        m1.append("<i>CoinDesk • CoinTelegraph • Decrypt</i>")
        m1.append("")
        for a in rss_news[:10]:
            n += 1
            a["no"] = f"C{n}"
            sc = a.get("score", 0)
            m1.append(f"C{n}. {score_bar(sc)} [{sc}/10] <b>{esc(a.get('title_id', a['title'])[:120])}</b>")
            m1.append(f"   🇬🇧 <i>{esc(a.get('title_en', a['title'])[:120])}</i>")
            m1.append(f"   📰 {esc(a['source'])}")
            if a.get("url"):
                m1.append(f"   🔗 {esc(a['url'])}")
            m1.append("")

    # ── MSG 2: Social + Twitter ──
    m2 = []
    if cp_posts:
        m2.append("━━━ <b>🔥 VIRAL SOCIAL MEDIA</b> ━━━")
        m2.append("<i>Trending di Twitter, Reddit via CryptoPanic</i>")
        m2.append("")
        for p in cp_posts[:8]:
            n += 1
            p["no"] = f"C{n}"
            sc = p.get("score", 0)
            coins_str = f" | 🪙 {esc(p['coins'])}" if p.get("coins") else ""
            m2.append(f"C{n}. {score_bar(sc)} [{sc}/10] {p['sentiment']} <b>{esc(p.get('title_id', p['title'])[:120])}</b>")
            m2.append(f"   🇬🇧 <i>{esc(p.get('title_en', p['title'])[:120])}</i>")
            m2.append(f"   🗳 {p['votes']} votes{coins_str}")
            if p.get("url"):
                m2.append(f"   🔗 {esc(p['url'])}")
            m2.append("")

    if x_posts:
        m2.append("━━━ <b>🐦 VIRAL TWEETS</b> ━━━")
        m2.append("")
        for t in x_posts[:5]:
            n += 1
            t["no"] = f"C{n}"
            sc = t.get("score", 0)
            m2.append(f"C{n}. {score_bar(sc)} [{sc}/10] <b>{esc(t['source'])}</b>")
            m2.append(f"   {esc(t['title'][:150])}")
            m2.append(f"   🔄 {t['retweets']:,} RTs | ❤️ {t['likes']:,}")
            if t.get("url"):
                m2.append(f"   🔗 {esc(t['url'])}")
            m2.append("")

    if not cp_posts and not x_posts:
        m2.append("😴 Tidak ada konten viral di social media hari ini.")
        m2.append("")

    m2.append("━━━ <b>📊 SCORE GUIDE</b> ━━━\n"
              "🔴🔴🔴 9-10 = EXTREME — harus baca!\n"
              "🟠🟠 7-8 = HIGH — berita penting\n"
              "🟡 5-6 = MEDIUM — worth knowing\n"
              "🟢 1-4 = LOW — info biasa")
    m2.append("")
    m2.append("🤖 <i>Crypto Alert Bot v4</i> · ⚙️ <i>Otomatis setiap 08:00 WIB</i>\n"
              "💬 <i>Ambil berita: ketik ambil C3 di grup (Caesar)</i>")

    messages = split_message(m1) + split_message(m2)
    if not messages:
        messages.append(f"🚨 <b>CRYPTO DAILY BRIEFING</b>\n📅 {now}\n\n😴 Tidak ada data hari ini.")
    return messages


def write_latest(rss_news, cp_posts, x_posts, coins, path="latest.json"):
    """Simpan daftar berita bernomor (C1, C2, ...) buat bot komando Caesar."""
    items = []
    for it in list(rss_news) + list(cp_posts) + list(x_posts):
        if not it.get("no"):
            continue
        title_en = it.get("title_en") or it.get("title")
        d = {"no": it["no"], "score": it.get("score"), "title": title_en,
             "title_id": it.get("title_id") if it.get("title_id") != title_en else None,
             "url": it.get("url"), "source": it.get("source"),
             "votes": it.get("votes"), "coins": it.get("coins"), "retweets": it.get("retweets")}
        items.append({k: v for k, v in d.items() if v not in (None, "")})
    data = {"bot": "Andre", "track": "crypto", "sent": datetime.now(WIB).strftime("%Y-%m-%d %H:%M WIB"),
            "trending_coins": [f"{c['name']} ({c['symbol']})" for c in coins[:7]], "items": items}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main(dry_run: bool = False):
    log.info("=" * 50)
    log.info("🚀 Crypto Alert Bot v4 — Starting")
    log.info("=" * 50)

    if not dry_run and (not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID):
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
    write_latest(rss_news, cp_posts, x_posts, coins)

    if dry_run:
        sys.stdout.reconfigure(encoding="utf-8")
        for i, m in enumerate(messages, 1):
            print(f"\n===== PESAN {i}/{len(messages)} ({len(m)} karakter) =====\n{m}")
        return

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
    # python main.py --dry-run  -> ambil berita, tampilkan di layar, tidak kirim ke Telegram
    main(dry_run="--dry-run" in sys.argv or os.environ.get("DRY_RUN") == "1")
