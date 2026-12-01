from __future__ import annotations

import json
import random
from pathlib import Path

import requests

USER_AGENT = "PrismWall/1.0 (Windows desktop wallpaper manager)"

QUOTE_PROVIDERS: list[tuple[str, str]] = [
    ("dummyjson", "DummyJSON Quotes (Live)"),
    ("zenquotes", "ZenQuotes (Live)"),
    ("stoic", "Stoic Philosophy (Live)"),
    ("advice", "Advice Slip (Live)"),
    ("builtin", "Curated Classics (Offline)"),
    ("funny", "Funny & Wit (Offline)"),
    ("custom", "My Custom Quotes (File)"),
]

LEGACY_PROVIDER_MAP = {
    "quotable": "dummyjson",
}

BUILTIN_QUOTES = [
    ("The future depends on what you do today.", "Mahatma Gandhi"),
    ("The secret of getting ahead is getting started.", "Mark Twain"),
    ("What we think, we become.", "Buddha"),
    ("Make it work, make it right, make it fast.", "Kent Beck"),
    ("Simplicity is the soul of efficiency.", "Austin Freeman"),
    ("Discipline equals freedom.", "Jocko Willink"),
    ("Action is the foundational key to all success.", "Pablo Picasso"),
    ("Well done is better than well said.", "Benjamin Franklin"),
    ("Focus is a matter of deciding what things you are not going to do.", "John Carmack"),
    ("You do not rise to the level of your goals. You fall to the level of your systems.", "James Clear"),
    ("Small daily improvements over time lead to stunning results.", "Robin Sharma"),
    ("Stay hungry, stay foolish.", "Steve Jobs"),
    ("Perfection is achieved not when there is nothing more to add, but when there is nothing left to take away.", "Antoine de Saint-Exupery"),
    ("The best way to predict the future is to invent it.", "Alan Kay"),
    ("Waste no more time arguing what a good person should be. Be one.", "Marcus Aurelius"),
    ("He who has a why to live can bear almost any how.", "Friedrich Nietzsche"),
    ("First, solve the problem. Then, write the code.", "John Johnson"),
    ("Luck is what happens when preparation meets opportunity.", "Seneca"),
    ("It does not matter how slowly you go as long as you do not stop.", "Confucius"),
    ("Your time is limited, so do not waste it living someone else's life.", "Steve Jobs"),
    ("Create things that make your future self proud.", "Unknown"),
    ("Calm mind, sharp focus, steady craft.", "Unknown"),
    ("Do the hard things first; everything else becomes easy.", "Unknown"),
    ("Consistency beats intensity every single time.", "Unknown"),
]

FUNNY_QUOTES = [
    ("I am not lazy. I am on energy-saving mode.", "Unknown"),
    ("I finally know what I want: a nap.", "Unknown"),
    ("My schedule is already full of plans to do things later.", "Unknown"),
    ("Some people graduate with honors. I graduated with snacks.", "Unknown"),
    ("It works on my machine.", "Every Developer"),
    ("I put the 'pro' in procrastinate.", "Unknown"),
    ("A clear desk is a sign of a wiped hard drive.", "Unknown"),
    ("Coffee: because adulting is hard.", "Unknown"),
    ("First I drink the coffee. Then I do the things.", "Unknown"),
    ("6 hours of debugging can save you 5 minutes of reading the docs.", "Unknown"),
    ("I need six months of vacation, twice a year.", "Unknown"),
    ("Silence is golden. Unless you have kids, then silence is suspicious.", "Unknown"),
    ("My brain has too many tabs open.", "Unknown"),
    ("Always give 100%, unless you are donating blood.", "Unknown"),
]


def _quote(quote: str, author: str, source: str) -> dict[str, str]:
    return {"quote": quote.strip(), "author": author.strip() or "Unknown", "source": source}


def normalize_provider(provider: str) -> str:
    key = provider.lower().strip()
    return LEGACY_PROVIDER_MAP.get(key, key)


def fetch_quote(source: str = "dummyjson", tags: str = "") -> dict[str, str]:
    source = normalize_provider(source)
    if source == "zenquotes":
        response = requests.get("https://zenquotes.io/api/random", timeout=(8, 12), headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict) or not payload[0].get("q"):
            raise ValueError("ZenQuotes returned an invalid response")
        item = payload[0]
        return _quote(item.get("q", ""), item.get("a", ""), "ZenQuotes")
    if source == "stoic":
        response = requests.get("https://stoic.tekloon.net/stoic-quote", timeout=(8, 12), headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        if not isinstance(data, dict) or not data.get("quote"):
            raise ValueError("Stoic Quotes returned an invalid response")
        return _quote(data.get("quote", ""), data.get("author", ""), "Stoic Philosophy")
    if source == "advice":
        response = requests.get("https://api.adviceslip.com/advice", timeout=(8, 12), headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
        payload = response.json()
        slip = payload.get("slip", {}) if isinstance(payload, dict) else {}
        if not isinstance(slip, dict) or not slip.get("advice"):
            raise ValueError("Advice Slip returned an invalid response")
        return _quote(slip.get("advice", ""), "Advice Slip", "Advice Slip")
    # Default live source: DummyJSON Quotes
    response = requests.get("https://dummyjson.com/quotes/random", timeout=(8, 12), headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    item = response.json()
    if not isinstance(item, dict) or not item.get("quote"):
        raise ValueError("DummyJSON returned an invalid response")
    return _quote(item.get("quote", ""), item.get("author", ""), "DummyJSON")


def load_custom_quotes(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else data.get("quotes", [])
        return [_quote(str(item.get("quote", "")), str(item.get("author", "")), "Custom") for item in items if isinstance(item, dict) and item.get("quote")]
    result = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        quote, _, author = line.partition("|")
        result.append(_quote(quote, author, "Custom"))
    return result


def random_custom_quote(path: Path) -> dict[str, str]:
    quotes = load_custom_quotes(path)
    if not quotes:
        raise ValueError(f"No quotes found in {path.name}. Add lines formatted as: Quote | Author")
    return random.choice(quotes)


def fallback_quote() -> dict[str, str]:
    quote, author = random.choice(BUILTIN_QUOTES)
    return _quote(quote, author, "Built-in")


def funny_quote() -> dict[str, str]:
    quote, author = random.choice(FUNNY_QUOTES)
    return _quote(quote, author, "Funny quotes")
