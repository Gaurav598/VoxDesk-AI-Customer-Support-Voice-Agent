import re
from dataclasses import dataclass

from voice_agent.domain import KnowledgeHit


# Unicode-aware tokenizer covering Latin, digits, Devanagari (Hindi), and Telugu scripts.
TOKEN_RE = re.compile(r"[a-zA-Z0-9\u0900-\u097F\u0C00-\u0C7F]+")

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "am", "to", "of",
    "in", "on", "at", "for", "and", "or", "but", "if", "it", "my", "me", "i", "we",
    "you", "your", "our", "this", "that", "with", "not", "no", "from", "have", "has",
    "had", "do", "did", "can", "will", "should", "would", "could", "please", "tell",
    "hai", "ho", "tha", "thi", "ka", "ki", "ke", "ko", "se", "aur", "par", "nahi",
    "gaya", "gayi", "mera", "meri", "mere", "mujhe", "hum", "aap", "kya",
    "naa", "naku", "naaku", "ledu", "unna", "undi",
}

SYNONYM_GROUPS = {
    "payment": ("payment", "paid", "pay", "paise", "paisa", "money", "charge", "charged", "deduct", "deducted", "upi", "transaction", "debited", "भुगतान", "पैसे", "पेमेंट", "చెల్లింపు", "డబ్బు"),
    "order": ("order", "orders", "purchase", "item", "package", "parcel", "ऑर्डर", "ఆర్డర్"),
    "delivery": ("delivery", "deliver", "delivered", "shipping", "shipment", "dispatch", "delay", "delayed", "late", "tracking", "डिलीवरी", "డెలివరీ"),
    "refund": ("refund", "return", "wapas", "reimbursement", "cashback", "रिफंड", "वापस", "రీఫండ్"),
    "cancel": ("cancel", "cancelled", "cancellation", "रद्द", "క్యాన్సల్"),
    "login": ("login", "signin", "otp", "password", "account", "locked", "access", "blocked", "लॉगिन", "पासवर्ड", "लागिन", "లాగిన్"),
    "ticket": ("ticket", "complaint", "issue", "problem", "escalate", "support", "agent", "human", "शिकायत", "ఫిర్యాదు"),
    "missing": ("missing", "invisible", "notvisible", "failed", "stuck", "broken", "error", "damaged", "wrong", "कटा", "नहीं", "లేదు"),
}

CANONICAL_MAP: dict[str, str] = {}
for canonical, variants in SYNONYM_GROUPS.items():
    for variant in variants:
        CANONICAL_MAP[variant] = canonical


def normalize_token(token: str) -> str:
    lowered = token.lower()
    if lowered in CANONICAL_MAP:
        return CANONICAL_MAP[lowered]
    if lowered.isascii() and len(lowered) > 3:
        if lowered.endswith("ing") and len(lowered) > 5:
            lowered = lowered[:-3]
        elif lowered.endswith("ed") and len(lowered) > 4:
            lowered = lowered[:-2]
        elif lowered.endswith("s") and not lowered.endswith("ss"):
            lowered = lowered[:-1]
    return CANONICAL_MAP.get(lowered, lowered)


def tokenize(text: str) -> set[str]:
    tokens: set[str] = set()
    for raw in TOKEN_RE.findall(text):
        lowered = raw.lower()
        if lowered in STOPWORDS:
            continue
        norm = normalize_token(lowered)
        if norm and norm not in STOPWORDS:
            tokens.add(norm)
    return tokens


@dataclass(frozen=True)
class KnowledgeDocument:
    id: str
    organization_id: str
    text: str
    title: str | None = None
    category: str = "general"


def rank_document(
    query_tokens: set[str],
    doc_text: str,
    doc_title: str | None = None,
    raw_query_tokens: set[str] | None = None,
) -> tuple[float, float]:
    """Return (display_score_capped_0_1, uncapped_rank_score)."""
    if not query_tokens:
        return 0.0, 0.0
    combined = f"{doc_title or ''} {doc_text}".strip()
    doc_tokens = tokenize(combined)
    if not doc_tokens:
        return 0.0, 0.0
    overlap = query_tokens.intersection(doc_tokens)
    if not overlap:
        return 0.0, 0.0
    coverage = len(overlap) / len(query_tokens)
    title_bonus = 0.0
    if doc_title:
        title_tokens = tokenize(doc_title)
        if query_tokens.intersection(title_tokens):
            title_bonus = 0.15
    exact_bonus = 0.0
    if raw_query_tokens:
        raw_doc = {tok.lower() for tok in TOKEN_RE.findall(combined)}
        exact_overlap = raw_query_tokens.intersection(raw_doc)
        if exact_overlap:
            exact_bonus = 0.1 * (len(exact_overlap) / len(raw_query_tokens))
    raw_rank = round(coverage + title_bonus + exact_bonus, 4)
    return round(min(1.0, raw_rank), 4), raw_rank


def score_document(
    query_tokens: set[str],
    doc_text: str,
    doc_title: str | None = None,
    raw_query_tokens: set[str] | None = None,
) -> float:
    return rank_document(query_tokens, doc_text, doc_title, raw_query_tokens)[0]


class InMemoryKnowledgeBase:
    def __init__(self) -> None:
        self._documents: list[KnowledgeDocument] = []

    def add_document(self, document: KnowledgeDocument) -> None:
        self._documents.append(document)

    def search(self, organization_id: str, query: str, limit: int = 3) -> list[KnowledgeHit]:
        query_tokens = tokenize(query)
        raw_query_tokens = {tok.lower() for tok in TOKEN_RE.findall(query) if tok.lower() not in STOPWORDS}
        ranked: list[tuple[float, KnowledgeHit]] = []

        for document in self._documents:
            if document.organization_id != organization_id:
                continue
            score, raw_rank = rank_document(query_tokens, document.text, document.title, raw_query_tokens)
            if score <= 0:
                continue
            ranked.append(
                (
                    raw_rank,
                    KnowledgeHit(
                        document_id=document.id,
                        text=document.text,
                        score=score,
                        title=document.title,
                        category=document.category,
                    ),
                )
            )

        ranked.sort(key=lambda item: item[0], reverse=True)
        return [hit for _rank, hit in ranked[:limit]]
