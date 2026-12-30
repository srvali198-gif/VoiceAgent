"""Session-level WhatsApp consent state machine and candidate preservation."""
from typing import Dict, List, Optional, Tuple, Set
from app.whatsapp.models import WhatsAppTopic, ConsentState, WhatsAppIntentType, TopicInterest
from app.whatsapp.detector import WhatsAppTopicDetector, WhatsAppConsentDetector
from app.core.logging import get_logger

logger = get_logger("whatsapp.state_machine")

TOPIC_DISPLAY_NAMES = {
    WhatsAppTopic.FEES: {"en": "fee", "te": "ఫీజు", "hi": "फीस"},
    WhatsAppTopic.COURSES: {"en": "course", "te": "కోర్సుల", "hi": "कोर्स"},
    WhatsAppTopic.ELIGIBILITY: {"en": "eligibility", "te": "అర్హత", "hi": "योग्यता"},
    WhatsAppTopic.ADMISSION_DATES: {"en": "admission dates", "te": "అడ్మిషన్ తేదీల", "hi": "दाखिला तारीख"},
    WhatsAppTopic.APPLICATION_PROCESS: {"en": "application process", "te": "దరఖాస్తు విధానం", "hi": "आवेदन प्रक्रिया"},
    WhatsAppTopic.HOSTEL: {"en": "hostel", "te": "హాస్టల్", "hi": "हॉस्टल"},
    WhatsAppTopic.SCHOLARSHIP: {"en": "scholarship", "te": "స్కాలర్‌షిప్", "hi": "छात्रवृत्ति"},
    WhatsAppTopic.PLACEMENT: {"en": "placement", "te": "ప్లేస్‌మెంట్", "hi": "प्लेसमेंट"},
    WhatsAppTopic.DOCUMENTS_REQUIRED: {"en": "documents required", "te": "కావాల్సిన సర్టిఫికెట్ల", "hi": "दस्तावेज़"},
    WhatsAppTopic.CONTACT_COUNSELLOR: {"en": "counsellor contact", "te": "కౌన్సిలర్ వివరాల", "hi": "काउंसलर संपर्क"},
}


class WhatsAppConsentTracker:
    """Tracks per-session WhatsApp topics, consent lifecycle, and post-call candidates."""

    def __init__(self):
        # Per-topic state tracking
        self.topic_states: Dict[WhatsAppTopic, ConsentState] = {}
        # Detected interests in order of appearance
        self.interests: Dict[WhatsAppTopic, TopicInterest] = {}
        # Active topic awaiting consent from the caller
        self.active_awaiting_topic: Optional[WhatsAppTopic] = None
        # Track if caller ever explicitly declined WhatsApp in this session
        self.has_caller_declined: bool = False
        # Deduplication of submitted intents: set of (topic_value, intent_type_value)
        self.submitted_intents: Set[Tuple[str, str]] = set()
        # Track turns where consent was offered
        self.offers_made_count: int = 0
        # Post-call candidates already finalized
        self._post_call_finalized: bool = False

    def get_topic_state(self, topic: WhatsAppTopic) -> ConsentState:
        """Return the current consent state for a given topic."""
        return self.topic_states.get(topic, ConsentState.NOT_OFFERED)

    def record_interest(
        self,
        topic: WhatsAppTopic,
        evidence: str,
        detected_language: str = "en-IN",
        turn_id: Optional[str] = None,
        confidence: float = 0.85,
        is_direct_request: bool = False,
        knowledge_item_id: Optional[str] = None
    ) -> TopicInterest:
        """
        Records or updates caller interest in a topic with deduplication.
        Preserves highest confidence and earliest timestamp.
        """
        if topic in self.interests:
            existing = self.interests[topic]
            # Deduplicate: update evidence or direct request if new info is stronger
            if is_direct_request and not existing.is_direct_request:
                existing.is_direct_request = True
                existing.confidence = max(existing.confidence, 0.95)
            if knowledge_item_id and not existing.knowledge_item_id:
                existing.knowledge_item_id = knowledge_item_id
            return existing

        interest = TopicInterest(
            topic=topic,
            confidence=confidence,
            evidence=evidence,
            detected_language=detected_language,
            turn_id=turn_id,
            is_direct_request=is_direct_request,
            knowledge_item_id=knowledge_item_id
        )
        self.interests[topic] = interest
        if topic not in self.topic_states:
            self.topic_states[topic] = ConsentState.NOT_OFFERED
        return interest

    def can_offer_whatsapp(self, topic: WhatsAppTopic) -> bool:
        """
        Determines if the Voice Engine should offer WhatsApp delivery for this topic.
        Guards against:
        - Re-offering an explicitly declined topic.
        - Re-offering an already accepted or submitted topic.
        - Offering while already awaiting consent for another topic.
        - Aggressively asking if the caller already explicitly declined WhatsApp in this call.
        - Exceeding reasonable offer limits (max 2 offers per call).
        """
        if self.active_awaiting_topic is not None:
            return False

        if self.has_caller_declined:
            return False

        if self.offers_made_count >= 2:
            return False

        state = self.get_topic_state(topic)
        # Only offer if never offered before
        return state == ConsentState.NOT_OFFERED

    def mark_awaiting_consent(self, topic: WhatsAppTopic):
        """Transition topic state to AWAITING_CONSENT."""
        self.topic_states[topic] = ConsentState.AWAITING_CONSENT
        self.active_awaiting_topic = topic
        self.offers_made_count += 1
        logger.info(f"[WHATSAPP_STATE] Topic {topic.value} transitioned to AWAITING_CONSENT")

    def handle_caller_response(
        self,
        user_text: str,
        detected_language: str = "en-IN"
    ) -> Tuple[ConsentState, Optional[WhatsAppTopic]]:
        """
        Interprets caller response against active awaiting consent or direct request.
        Returns:
            (resulting_consent_state, affected_topic)
        """
        if not user_text or not user_text.strip():
            # Silence or empty transcript while awaiting consent
            if self.active_awaiting_topic:
                topic = self.active_awaiting_topic
                self.topic_states[topic] = ConsentState.AMBIGUOUS
                self.active_awaiting_topic = None
                return ConsentState.AMBIGUOUS, topic
            return ConsentState.NOT_OFFERED, None

        # 1. If currently awaiting consent for a specific topic
        if self.active_awaiting_topic:
            topic = self.active_awaiting_topic
            decision = WhatsAppConsentDetector.evaluate_consent(user_text)

            if decision == ConsentState.EXPLICITLY_ACCEPTED:
                self.topic_states[topic] = ConsentState.EXPLICITLY_ACCEPTED
                self.active_awaiting_topic = None
                logger.info(f"[WHATSAPP_STATE] Topic {topic.value} EXPLICITLY_ACCEPTED by caller")
                return ConsentState.EXPLICITLY_ACCEPTED, topic

            elif decision == ConsentState.EXPLICITLY_DECLINED:
                self.topic_states[topic] = ConsentState.EXPLICITLY_DECLINED
                self.has_caller_declined = True
                self.active_awaiting_topic = None
                logger.info(f"[WHATSAPP_STATE] Topic {topic.value} EXPLICITLY_DECLINED by caller")
                return ConsentState.EXPLICITLY_DECLINED, topic

            else:
                # AMBIGUOUS: Never treat as consent!
                self.topic_states[topic] = ConsentState.AMBIGUOUS
                self.active_awaiting_topic = None
                logger.info(f"[WHATSAPP_STATE] Caller response for {topic.value} was AMBIGUOUS; no consent granted")
                return ConsentState.AMBIGUOUS, topic

        # 2. Check for direct unambiguous request in caller utterance (without prior offer)
        if WhatsAppTopicDetector.is_direct_whatsapp_request(user_text):
            detected_topics = WhatsAppTopicDetector.detect_topics(user_text, detected_language=detected_language)
            if detected_topics:
                primary = detected_topics[0]
                topic = primary.topic
                # Only accept if not previously declined
                if self.get_topic_state(topic) != ConsentState.EXPLICITLY_DECLINED:
                    self.record_interest(
                        topic=topic,
                        evidence=primary.evidence,
                        detected_language=detected_language,
                        confidence=0.95,
                        is_direct_request=True
                    )
                    self.topic_states[topic] = ConsentState.EXPLICITLY_ACCEPTED
                    logger.info(f"[WHATSAPP_STATE] Direct unambiguous request for {topic.value} -> EXPLICITLY_ACCEPTED")
                    return ConsentState.EXPLICITLY_ACCEPTED, topic

        return ConsentState.NOT_OFFERED, None

    def is_already_submitted(self, topic: WhatsAppTopic, intent_type: WhatsAppIntentType) -> bool:
        """Check if this topic and intent type have already been submitted in this session."""
        return (topic.value, intent_type.value) in self.submitted_intents

    def mark_submitted(self, topic: WhatsAppTopic, intent_type: WhatsAppIntentType):
        """Mark intent as successfully submitted."""
        self.submitted_intents.add((topic.value, intent_type.value))
        if intent_type == WhatsAppIntentType.EXPLICIT_REQUEST:
            self.topic_states[topic] = ConsentState.REQUEST_SUBMITTED

    def mark_failed(self, topic: WhatsAppTopic, intent_type: WhatsAppIntentType):
        """Mark intent submission as failed."""
        if intent_type == WhatsAppIntentType.EXPLICIT_REQUEST:
            self.topic_states[topic] = ConsentState.REQUEST_FAILED

    def get_post_call_candidates(self) -> List[TopicInterest]:
        """
        Gathers distinct, high-confidence topics gathered during the call for post-call policy evaluation.
        Rules:
        - Excludes topics where caller EXPLICITLY_ACCEPTED (already submitted as explicit intent).
        - Excludes topics where caller EXPLICITLY_DECLINED.
        - Excludes topics already submitted.
        - Requires high confidence (>= 0.70).
        - Safe against duplicate finalization.
        """
        if self._post_call_finalized:
            return []

        candidates: List[TopicInterest] = []
        for topic, interest in self.interests.items():
            state = self.get_topic_state(topic)
            if state in (ConsentState.EXPLICITLY_ACCEPTED, ConsentState.EXPLICITLY_DECLINED, ConsentState.REQUEST_SUBMITTED):
                continue
            if self.is_already_submitted(topic, WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE):
                continue
            if interest.confidence >= 0.70:
                candidates.append(interest)

        self._post_call_finalized = True
        return candidates

    @classmethod
    def get_consent_prompt_text(cls, topic: WhatsAppTopic, lang: str = "en-IN") -> str:
        """Generates natural consent question in caller's language."""
        names = TOPIC_DISPLAY_NAMES.get(topic, {"en": topic.value, "te": topic.value, "hi": topic.value})
        if lang.startswith("te") or lang in ("te-IN", "telugu"):
            t_name = names.get("te", topic.value)
            return f"ఈ {t_name} వివరాలు మీ WhatsApp కి పంపించమంటారా?"
        elif lang.startswith("hi") or lang in ("hi-IN", "hindi"):
            t_name = names.get("hi", topic.value)
            return f"क्या मैं यह {t_name} विवरण आपके व्हाट्सएप पर भेज दूं?"
        else:
            t_name = names.get("en", topic.value)
            return f"Would you like me to send these {t_name} details to your WhatsApp?"

    @classmethod
    def get_consent_acknowledgment_text(cls, topic: WhatsAppTopic, lang: str = "en-IN", outcome: str = "requested") -> str:
        """Acknowledgement when caller grants consent. outcome: "sent", "failed", or "requested" (no answer yet)."""
        names = TOPIC_DISPLAY_NAMES.get(topic, {"en": topic.value, "te": topic.value, "hi": topic.value})
        key = "te" if lang.startswith("te") else "hi" if lang.startswith("hi") else "en"
        if outcome in ("sent", "failed"):
            return {
                ("sent", "en"): "Done, I've sent the {t} details to your WhatsApp.",
                ("sent", "te"): "సరేనండి, {t} వివరాలు మీ వాట్సాప్‌కి పంపించాను.",
                ("sent", "hi"): "जी, मैंने {t} की जानकारी आपके व्हाट्सएप पर भेज दी है।",
                ("failed", "en"): "Sorry, I couldn't send it on WhatsApp right now. Shall I explain the {t} details here on the call?",
                ("failed", "te"): "క్షమించండి, ఇప్పుడు వాట్సాప్‌లో పంపలేకపోయాను. {t} వివరాలు ఇక్కడే చెప్పమంటారా?",
                ("failed", "hi"): "माफ़ कीजिए, अभी व्हाट्सएप पर नहीं भेज पाई। क्या मैं {t} की जानकारी यहीं बता दूं?",
            }[(outcome, key)].format(t=names.get(key, topic.value))
        if lang.startswith("te") or lang in ("te-IN", "telugu"):
            t_name = names.get("te", topic.value)
            return f"సరేనండి, {t_name} వివరాలు మీ వాట్సాప్‌కి పంపమని రిక్వెస్ట్ చేశాను."
        elif lang.startswith("hi") or lang in ("hi-IN", "hindi"):
            t_name = names.get("hi", topic.value)
            return f"ज़रूर, मैंने {t_name} का विवरण आपके व्हाट्सएप पर भेजने का अनुरोध कर दिया है।"
        else:
            t_name = names.get("en", topic.value)
            return f"Sure, I've requested the {t_name} details to be sent to your WhatsApp."

    @classmethod
    def get_decline_acknowledgment_text(cls, lang: str = "en-IN") -> str:
        """Generates natural polite acknowledgement when caller declines."""
        if lang.startswith("te") or lang in ("te-IN", "telugu"):
            return "సరేనండి, పర్లేదు. మీకు ఇంకేమైనా వివరాలు కావాలా?"
        elif lang.startswith("hi") or lang in ("hi-IN", "hindi"):
            return "कोई बात नहीं। यदि आपको कोई अन्य जानकारी चाहिए तो बताइए।"
        else:
            return "No problem at all. Let me know if you need any other information."
