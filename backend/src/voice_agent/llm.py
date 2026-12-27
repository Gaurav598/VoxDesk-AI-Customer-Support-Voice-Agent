import json
import os
import re
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from voice_agent.domain import ActionType, AgentDecision, CallSession, KnowledgeHit


class LLMClient(Protocol):
    def decide(self, session: CallSession, user_text: str, knowledge: list[KnowledgeHit]) -> AgentDecision:
        ...


@dataclass(frozen=True)
class OllamaConfig:
    base_url: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    model: str = os.getenv("OLLAMA_MODEL", "llama3.2:3b")


class OllamaLLMClient:
    def __init__(self, config: OllamaConfig | None = None) -> None:
        self.config = config or OllamaConfig()

    def build_payload(self, session: CallSession, user_text: str, knowledge: list[KnowledgeHit]) -> dict:
        knowledge_text = "\n\n".join(
            f"[{hit.document_id}] {hit.title + ': ' if hit.title else ''}{hit.text}"
            for hit in knowledge
        ) or "No matching company knowledge found."
        prompt = (
            "You are an AI phone support agent for an Indian organization.\n"
            "Sound like a calm human support agent, not a menu or form.\n"
            "Keep replies short enough for a live phone call: one or two sentences.\n"
            "You MUST reply in the Required reply language. "
            "If Required reply language is hi-IN, reply in Hindi/Hinglish. "
            "If Required reply language is te-IN, reply in Telugu or Telugu-English. "
            "If Required reply language is en-IN, reply in Indian English.\n"
            "Return only valid JSON with keys: reply, language, intent, status, actions, "
            "ticket_title, ticket_description, whatsapp_summary.\n"
            "Allowed actions: reply, create_ticket, send_whatsapp, schedule_callback, human_handoff.\n"
            "If the issue cannot be solved confidently, create a ticket and send WhatsApp.\n\n"
            f"Call mode: {session.mode.value}\n"
            f"Caller phone: {session.caller_phone}\n"
            f"Required reply language: {session.language}\n"
            f"Known transcript: {' | '.join(session.transcript)}\n"
            f"Company knowledge:\n{knowledge_text}\n\n"
            f"Customer said: {user_text}\n"
        )
        return {
            "model": self.config.model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
        }

    def decide(self, session: CallSession, user_text: str, knowledge: list[KnowledgeHit]) -> AgentDecision:
        payload = self.build_payload(session, user_text, knowledge)
        request = urllib.request.Request(
            f"{self.config.base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=45) as response:
            body = json.loads(response.read().decode("utf-8"))
        raw_decision = json.loads(body["response"])
        decision = decision_from_json(raw_decision)
        return sanitize_decision(
            user_text,
            decision,
            language_hint=session.language,
            citations=[hit.document_id for hit in knowledge],
        )


def decision_from_json(raw: dict) -> AgentDecision:
    allowed = {a.value for a in ActionType}
    actions = [ActionType(action) for action in raw.get("actions", ["reply"]) if action in allowed]
    if not actions:
        actions = [ActionType.REPLY]
    return AgentDecision(
        reply=str(raw["reply"]),
        language=str(raw.get("language", "unknown")),
        intent=str(raw.get("intent", "support_issue")),
        status=str(raw.get("status", "clarifying")),
        actions=actions,
        ticket_title=raw.get("ticket_title"),
        ticket_description=raw.get("ticket_description"),
        whatsapp_summary=raw.get("whatsapp_summary"),
        confidence=float(raw.get("confidence", 0.85)),
        sentiment=str(raw.get("sentiment", "neutral")),
        priority=str(raw.get("priority", "medium")),
        topic=str(raw.get("topic", "general")),
    )


def extract_entities(text: str) -> dict[str, Any]:
    entities: dict[str, Any] = {}
    order_match = re.search(
        r"\b(?:ORD[-_]?\d{3,}|order\s*(?:id|no|number|#)\s*[:#-]?\s*[A-Z0-9-]*\d[A-Z0-9-]*)\b",
        text,
        re.IGNORECASE,
    )
    if order_match:
        entities["order_id"] = order_match.group(0).strip()

    upi_match = re.search(
        r"\b(?:UTR|TXN|REF|PAY)[-_]?(?=[A-Z0-9]*\d)[A-Z0-9]{4,}\b",
        text,
        re.IGNORECASE,
    )
    if upi_match:
        entities["payment_ref"] = upi_match.group(0).strip()

    amount_match = re.search(r"(?:₹|rs\.?|inr)\s*(\d+(?:[.,]\d{1,2})?)|(\d+(?:[.,]\d{1,2})?)\s*(?:rupees|rs\.?|inr)", text, re.IGNORECASE)
    if amount_match:
        raw_amount = amount_match.group(1) or amount_match.group(2)
        entities["amount_inr"] = raw_amount

    email_match = re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", text)
    if email_match:
        entities["email"] = email_match.group(0)

    phone_match = re.search(r"(?:\+91[- ]?)?[6-9]\d{9}\b", text)
    if phone_match:
        entities["phone"] = phone_match.group(0)

    return entities


def detect_sentiment(text: str) -> str:
    lowered = text.lower()
    urgent_terms = ("urgent", "immediately", "asap", "fraud", "scam", "stolen", "police", "legal", "consumer court", "turant", "abhi")
    frustrated_terms = ("worst", "angry", "frustrated", "ridiculous", "unacceptable", "bakwas", "pareshan", "still not", "again failed", "terrible", "pathetic", "horrible", "bad service")
    positive_terms = ("thank", "thanks", "great", "awesome", "helpful", "solved", "resolved", "shukriya", "dhanyawad", "dhanyavaad")
    if any(term in lowered for term in urgent_terms):
        return "urgent"
    if any(term in lowered for term in frustrated_terms):
        return "frustrated"
    if any(term in lowered for term in positive_terms):
        return "positive"
    return "neutral"


def _infer_priority(sentiment: str, topic: str) -> str:
    if sentiment == "urgent" or topic == "escalation_request":
        return "urgent"
    if sentiment == "frustrated" or topic in ("payment_issue", "account_login"):
        return "high"
    if topic in ("refund_request", "order_delivery", "cancellation", "technical_bug"):
        return "medium"
    return "low"


def _classify_topic(cleaned: str) -> str:
    if _mentions_escalation(cleaned):
        return "escalation_request"
    if _mentions_payment(cleaned):
        return "payment_issue"
    if _mentions_refund(cleaned):
        return "refund_request"
    if _mentions_cancellation(cleaned):
        return "cancellation"
    if _mentions_login(cleaned):
        return "account_login"
    if _mentions_order_delivery(cleaned):
        return "order_delivery"
    if _mentions_technical_bug(cleaned):
        return "technical_bug"
    return "general"


def sanitize_decision(
    user_text: str,
    decision: AgentDecision,
    language_hint: str = "unknown",
    citations: list[str] | None = None,
) -> AgentDecision:
    cleaned = _clean(user_text)
    language = _preferred_language(language_hint, user_text)
    intent = decision.intent
    status = decision.status
    actions = list(decision.actions)
    ticket_title = decision.ticket_title
    ticket_description = decision.ticket_description
    whatsapp_summary = decision.whatsapp_summary
    entities = decision.entities or extract_entities(user_text)
    sentiment = decision.sentiment if decision.sentiment != "neutral" else detect_sentiment(user_text)
    topic = decision.topic if decision.topic != "general" else _classify_topic(cleaned)
    priority = decision.priority if decision.priority != "medium" else _infer_priority(sentiment, topic)

    if _is_identity_question(cleaned):
        intent = "identity_question"
        status = "explaining_agent"
        actions = [ActionType.REPLY]
        ticket_title = None
        ticket_description = None
        whatsapp_summary = None
        topic = "identity"
    elif _is_greeting(cleaned):
        intent = "greeting"
        status = "discovering_issue"
        actions = [ActionType.REPLY]
        ticket_title = None
        ticket_description = None
        whatsapp_summary = None
        topic = "greeting"
    elif _is_closing_thanks(cleaned):
        intent = "closing"
        status = "resolved"
        actions = [ActionType.REPLY]
        ticket_title = None
        ticket_description = None
        whatsapp_summary = None
        topic = "closing"
    elif not _is_actionable_issue(cleaned) and ActionType.CREATE_TICKET in actions:
        actions = [action for action in actions if action != ActionType.CREATE_TICKET]
        ticket_title = None
        ticket_description = None

    if ActionType.REPLY not in actions:
        actions.insert(0, ActionType.REPLY)

    return AgentDecision(
        reply=decision.reply,
        language=language if language != "en" or decision.language in {"unknown", "en"} else decision.language,
        intent=intent,
        status=status,
        actions=actions,
        ticket_title=ticket_title,
        ticket_description=ticket_description,
        whatsapp_summary=whatsapp_summary,
        confidence=decision.confidence,
        sentiment=sentiment,
        priority=priority,
        topic=topic,
        entities=entities,
        citations=citations if citations is not None else list(decision.citations),
    )


def _clean(text: str) -> str:
    return " ".join(text.lower().strip().split())


def _detect_language(text: str) -> str:
    if any("\u0c00" <= char <= "\u0c7f" for char in text):
        return "te"
    if any("\u0900" <= char <= "\u097f" for char in text):
        return "hi"
    lowered = text.lower()
    hindi_words = ("namaste", "mera", "meri", "mujhe", "paise", "bhai", "nahi", "wapas", "karna", "aa raha", "kahan")
    telugu_words = ("namaskaram", "naaku", "naku", "naa", "ledu", "order kanipinchadam", "dabbulu")
    if any(word in lowered for word in telugu_words):
        return "te"
    if any(word in lowered for word in hindi_words):
        return "hi"
    return "en"


def _preferred_language(language_hint: str, text: str) -> str:
    if language_hint and language_hint != "unknown":
        return language_hint
    return _detect_language(text)


def _is_greeting(cleaned: str) -> bool:
    greetings = {
        "hi", "hello", "hey", "hello there", "hi there",
        "good morning", "good afternoon", "good evening",
        "namaste", "namaskaram",
    }
    return cleaned in greetings


def _is_closing_thanks(cleaned: str) -> bool:
    closings = {
        "thanks", "thank you", "thank you so much", "ok thanks", "okay thanks",
        "bye", "goodbye", "shukriya", "dhanyawad", "dhanyavaad", "done", "that helps",
    }
    return cleaned in closings


def _is_identity_question(cleaned: str) -> bool:
    return bool(
        re.search(
            r"\b(?:who are you|what are you|are you a bot|are you ai|is this ai|who is speaking|tum kaun ho|aap kaun ho)\b",
            cleaned,
        )
    )


def _mentions_payment(cleaned: str) -> bool:
    terms = ("payment", "deduct", "charged", "debited", "upi", "paid", "paise", "paisa", "transaction", "money", "भुगतान", "पैसे", "पेमेंट", "చెల్లింపు", "డబ్బు")
    return any(term in cleaned for term in terms)


def _mentions_refund(cleaned: str) -> bool:
    terms = ("refund", "reimburse", "money back", "wapas", "return", "रिफंड", "वापस", "రీఫండ్")
    return any(term in cleaned for term in terms)


def _mentions_cancellation(cleaned: str) -> bool:
    terms = ("cancel", "cancellation", "रद्द", "క్యాన్సల్")
    return any(term in cleaned for term in terms)


def _mentions_login(cleaned: str) -> bool:
    terms = ("login", "sign in", "otp", "password", "account locked", "cannot access", "blocked", "लॉगिन", "पासवर्ड", "लागिन", "లాగిన్")
    return any(term in cleaned for term in terms)


def _mentions_order_delivery(cleaned: str) -> bool:
    terms = ("order", "delivery", "shipping", "dispatch", "missing", "not showing", "not visible", "delayed", "late", "damaged", "wrong item", "parcel", "ऑर्डर", "डिलीवरी", "ఆర్డర్", "డెలివరీ")
    return any(term in cleaned for term in terms)


def _mentions_technical_bug(cleaned: str) -> bool:
    terms = ("crash", "bug", "error", "app not working", "website down", "freeze", "broken", "glitch")
    return any(term in cleaned for term in terms)


def _mentions_escalation(cleaned: str) -> bool:
    terms = ("human", "real agent", "supervisor", "manager", "callback", "call me back", "talk to someone", "escalate", "customer care executive")
    return any(term in cleaned for term in terms)


def _is_actionable_issue(cleaned: str) -> bool:
    return (
        _mentions_payment(cleaned)
        or _mentions_refund(cleaned)
        or _mentions_cancellation(cleaned)
        or _mentions_login(cleaned)
        or _mentions_order_delivery(cleaned)
        or _mentions_technical_bug(cleaned)
        or _mentions_escalation(cleaned)
    )


def _short_policy_snippet(knowledge: list[KnowledgeHit]) -> str | None:
    if not knowledge:
        return None
    top = knowledge[0]
    if top.score < 0.25:
        return None
    text = " ".join(top.text.strip().split())
    if len(text) > 190:
        text = text[:187].rstrip() + "..."
    return text


def _reply_lang_bucket(language: str) -> str:
    lowered = language.lower()
    if lowered.startswith("hi"):
        return "hi"
    if lowered.startswith("te"):
        return "te"
    return "en"


class RuleBasedFallbackLLM:
    def decide(self, session: CallSession, user_text: str, knowledge: list[KnowledgeHit]) -> AgentDecision:
        cleaned = _clean(user_text)
        language = _preferred_language(session.language, user_text)
        bucket = _reply_lang_bucket(language)
        entities = extract_entities(user_text)
        sentiment = detect_sentiment(user_text)
        policy = _short_policy_snippet(knowledge)
        citations = [hit.document_id for hit in knowledge if hit.score >= 0.25]
        already_has_ticket = bool(session.metadata.get("ticket_id"))

        if _is_greeting(cleaned):
            replies = {
                "hi": "Namaste! Main aapka AI support assistant hoon. Batayein kya issue aa raha hai — main help karunga ya ticket bana dunga.",
                "te": "Namaskaram! Nenu mee AI support assistant. Mee samasya enti ani cheppandi, nenu help chestanu leda ticket create chestanu.",
                "en": "Hi, I am your AI support assistant. Tell me what happened, and I will help resolve it or create a ticket for you.",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="greeting",
                status="discovering_issue",
                actions=[ActionType.REPLY],
                confidence=0.96,
                sentiment=sentiment,
                priority="low",
                topic="greeting",
                entities=entities,
            )

        if _is_identity_question(cleaned):
            replies = {
                "hi": "Main is organization ka AI support agent hoon. Main aapka issue samajhkar policy ke hisaab se help karta hoon aur zaroorat padne par support ticket bana deta hoon.",
                "te": "Nenu ee organization AI support agent ni. Mee problem ardham chesukoni policy prakaram help chestanu, avasaramite ticket create chestanu.",
                "en": "I am the AI support agent for this demo organization. I can understand your issue, ask the right follow-up questions, and create a support ticket when needed.",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="identity_question",
                status="explaining_agent",
                actions=[ActionType.REPLY],
                confidence=0.95,
                sentiment=sentiment,
                priority="low",
                topic="identity",
                entities=entities,
            )

        if _is_closing_thanks(cleaned):
            replies = {
                "hi": "Aapka swagat hai! Agar koi aur help chahiye ho to batayein. Aapka din shubh ho.",
                "te": "Meeku dhanyavadalu! Inkoka sahayam kavali ante cheppandi.",
                "en": "You are welcome! Let me know anytime if you need more help. Have a great day.",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="closing",
                status="resolved",
                actions=[ActionType.REPLY],
                confidence=0.95,
                sentiment="positive",
                priority="low",
                topic="closing",
                entities=entities,
            )

        # Multi-turn follow-up: caller provided order/ref/email after a ticket already exists on this call.
        if already_has_ticket and entities and not _is_actionable_issue(cleaned):
            details = ", ".join(f"{k}: {v}" for k, v in entities.items())
            replies = {
                "hi": f"Shukriya! Maine ye details ({details}) aapke ticket {session.metadata['ticket_id']} mein add kar di hain. Team jald update degi.",
                "te": f"Dhanyavadalu! Nenu ee vivaralu ({details}) mee ticket {session.metadata['ticket_id']} lo add chesanu. Team tvaralo update istundi.",
                "en": f"Thanks! I have added those details ({details}) to your ticket {session.metadata['ticket_id']}. Our support team will follow up shortly.",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="follow_up_detail",
                status="ticket_updated",
                actions=[ActionType.REPLY, ActionType.CREATE_TICKET],
                ticket_title="Caller provided follow-up details",
                ticket_description=f"Follow-up details: {details} | Message: {user_text}",
                confidence=0.92,
                sentiment=sentiment,
                priority="medium",
                topic="follow_up",
                entities=entities,
                citations=citations,
            )

        topic = _classify_topic(cleaned)
        priority = _infer_priority(sentiment, topic)

        if topic == "escalation_request":
            replies = {
                "hi": "Bilkul, main aapka call human specialist ke liye escalate kar raha hoon aur callback schedule kar diya hai. Aapko WhatsApp par confirmation milega.",
                "te": "Tappakunda, nenu mee call ni human specialist ki escalate chestunnanu. Callback mariyu WhatsApp update vastundi.",
                "en": "Certainly. I am escalating your request to a human support specialist and scheduling a callback. You will receive a WhatsApp confirmation.",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="escalation",
                status="escalating",
                actions=[ActionType.REPLY, ActionType.CREATE_TICKET, ActionType.HUMAN_HANDOFF, ActionType.SCHEDULE_CALLBACK, ActionType.SEND_WHATSAPP],
                ticket_title="Human handoff requested",
                ticket_description=user_text,
                whatsapp_summary="Your request has been escalated to a human specialist. We will call you back shortly.",
                confidence=0.93,
                sentiment=sentiment,
                priority="urgent",
                topic=topic,
                entities=entities,
                citations=citations,
            )

        if topic in ("payment_issue", "order_delivery"):
            policy_suffix = f" Policy note: {policy}" if policy else ""
            ask_ref = "" if ("order_id" in entities or "payment_ref" in entities) else (
                " Please share your order ID or payment reference." if bucket == "en"
                else " Kripya apna order ID ya payment reference share karein." if bucket == "hi"
                else " Dayachesi mee order ID leda payment reference share cheyandi."
            )
            replies = {
                "hi": f"Samajh gaya. Ye payment ya order issue lag raha hai — main support ticket bana raha hoon.{policy_suffix}{ask_ref}",
                "te": f"Ardham ayindi. Idi payment leda order issue la undi — nenu support ticket create chestunnanu.{policy_suffix}{ask_ref}",
                "en": f"Got it. It sounds like a payment or order issue. I am creating a support ticket now.{policy_suffix}{ask_ref}",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="support_issue",
                status="create_ticket",
                actions=[ActionType.REPLY, ActionType.CREATE_TICKET, ActionType.SEND_WHATSAPP],
                ticket_title="Payment deducted but order not visible" if topic == "payment_issue" else "Order / delivery support issue",
                ticket_description=user_text,
                whatsapp_summary="We created a ticket for your payment/order visibility issue.",
                confidence=0.9 if policy else 0.84,
                sentiment=sentiment,
                priority=priority,
                topic=topic,
                entities=entities,
                citations=citations,
            )

        if topic in ("refund_request", "cancellation", "account_login", "technical_bug"):
            title_map = {
                "refund_request": "Refund request from AI call",
                "cancellation": "Order cancellation request",
                "account_login": "Account / login / OTP access issue",
                "technical_bug": "Technical issue reported on call",
            }
            policy_part = f" {policy}" if policy else ""
            replies = {
                "hi": f"Maine aapka {topic.replace('_', ' ')} note kar liya hai aur support ticket create kar raha hoon.{policy_part} Koi order ID ya registered number ho to batayein.",
                "te": f"Mee {topic.replace('_', ' ')} samasya ni note chesi support ticket create chestunnanu.{policy_part}",
                "en": f"I have logged your {topic.replace('_', ' ')} and am creating a support ticket for you.{policy_part} Please share any order ID or registered email to speed this up.",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="support_issue",
                status="create_ticket",
                actions=[ActionType.REPLY, ActionType.CREATE_TICKET, ActionType.SEND_WHATSAPP],
                ticket_title=title_map[topic],
                ticket_description=user_text,
                whatsapp_summary=f"We created a support ticket for your {topic.replace('_', ' ')}.",
                confidence=0.88 if policy else 0.8,
                sentiment=sentiment,
                priority=priority,
                topic=topic,
                entities=entities,
                citations=citations,
            )

        # Knowledge-grounded general answer when KB matches strongly!
        if policy:
            replies = {
                "hi": f"Hamari policy ke mutabik: {policy} Kya isse aapka issue solve hua ya main ticket bana doon?",
                "te": f"Maa policy prakaram: {policy} Idi mee samasyanu parishkarinchinda?",
                "en": f"According to our policy: {policy} Does that help, or should I open a support ticket for you?",
            }
            return AgentDecision(
                reply=replies[bucket],
                language=language,
                intent="knowledge_answer",
                status="answered_from_kb",
                actions=[ActionType.REPLY],
                confidence=round(min(0.95, 0.55 + knowledge[0].score * 0.4), 2),
                sentiment=sentiment,
                priority="low",
                topic="faq",
                entities=entities,
                citations=citations,
            )

        replies = {
            "hi": "Main sun raha hoon. Apni problem ek sentence mein batayein — jaise payment failed, order missing, refund, cancellation, ya login issue.",
            "te": "Nenu vintunnanu. Mee samasyanu oka vakhyam lo cheppandi — payment failed, order missing, refund, leda login problem.",
            "en": "I am listening. Tell me the issue in one sentence, like payment failed, order missing, delivery delayed, login problem, or refund needed.",
        }
        return AgentDecision(
            reply=replies[bucket],
            language=language,
            intent="support_issue",
            status="clarifying",
            actions=[ActionType.REPLY],
            confidence=0.52,
            sentiment=sentiment,
            priority="low",
            topic="general",
            entities=entities,
        )


def create_llm_client(runtime: str | None = None) -> LLMClient:
    selected_runtime = (runtime or os.getenv("VOICE_AGENT_LLM", "fallback")).lower()
    if selected_runtime == "ollama":
        return OllamaLLMClient()
    if selected_runtime == "fallback":
        return RuleBasedFallbackLLM()
    raise ValueError(f"Unsupported LLM runtime: {selected_runtime}")


def active_llm_runtime_name(client: LLMClient) -> str:
    if isinstance(client, OllamaLLMClient):
        return f"ollama ({client.config.model})"
    if isinstance(client, RuleBasedFallbackLLM):
        return "fallback"
    return type(client).__name__
