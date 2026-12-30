"""ConversationManager coordinating prompt assembly, tool execution, language selection, and message history."""
import asyncio
import re
from typing import List, Dict, Any, Optional, Tuple
from app.session.state import SessionState
from app.rag.base import RAGProvider, RetrievalQuery
from app.tools.base import ToolRegistry, ToolExecutionResult
from app.conversation.prompts import build_admission_system_prompt
from app.conversation.language import (
    LanguageDetector,
    LanguagePreferenceParser,
    LANGUAGE_SELECTION_ACKNOWLEDGMENT,
    INITIAL_ACKNOWLEDGMENT,
    SWITCH_ACKNOWLEDGMENT,
    LANGUAGE_CLARIFICATION_PROMPT,
    GREETING_RESPONSES
)
from app.rag.normalizer import SemanticQueryNormalizer, SemanticIntent
from app.whatsapp.models import WhatsAppTopic, ConsentState, WhatsAppIntentType, TopicInterest, WhatsAppIntentResult
from app.whatsapp.detector import WhatsAppTopicDetector, WhatsAppConsentDetector
from app.whatsapp.state_machine import WhatsAppConsentTracker
from app.whatsapp.client import BackendWhatsAppClient
from app.core.config import CALLWISE_DOMAIN, get_settings
from app.compliance import hooks
from app.core.logging import get_logger

logger = get_logger("conversation.manager")


CONVERSATION_STYLE_DIRECTIVE = (
    "\n\nCONVERSATION STYLE (highest priority, overrides any earlier length or format instruction):\n"
    "Talk like a friendly human admissions counselor on a phone call, not like a brochure. "
    "Reply in ONE or TWO short sentences (about 20 words in total). "
    "Answer only what the caller just asked. Ask at most ONE question per reply, and only when needed. "
    "Never list many options or ask for several details at once; let the caller lead. "
    "If the caller only greets you (hello, hi, namaskaram, హలో), greet back in a few words and ask how you can help. "
    "Do not repeat what you already said earlier in the call. "
    "Examples: Caller: 'Hello sir' -> 'Hello sir, cheppandi, how can I help?' | "
    "Caller: 'What courses do you have?' -> 'We have JEE and NEET coaching, including repeater batches. Which exam are you preparing for?'"
)


CALLER_ID_DIRECTIVE = (
    "\n\nCALLER ID DIRECTIVE (highest priority, overrides any earlier instruction):\n"
    "The caller's phone number is already known from caller ID and saved with this call. "
    "NEVER ask the caller for their phone, mobile or contact number. "
    "When a counselor callback or follow-up is needed, say the counselor will call back on this same number, "
    "e.g. English: 'Our counselor will call you back on this same number.' "
    "Telugu: 'మా కౌన్సిలర్ ఇదే నంబర్‌కి మీకు కాల్ చేస్తారు.' "
    "ANOTHER PERSON OR NUMBER: when the caller asks you to call someone else (father, mother, husband, wife, friend) or a different number, "
    "or says they will give a number, do NOT say 'this same number'. Ask for it at once: 'Please tell me your father's ten-digit number.' "
    "Telugu: 'సరే అండి, మీ నాన్నగారి నంబర్ చెప్పండి.' Hindi: 'जी, अपने पिताजी का नंबर बताइए।' "
    "When they say it, read back all ten digits and ask if it is correct, for example 'I noted 9XXXXXXXXX, is that correct?' "
    "If it does not have ten digits, ask them to say it again. After they confirm, ask what time to call if no time was given. "
    "Then say the counselor will call that person on that number, e.g. 'Our counselor will call your father on his number tomorrow at 6.' "
    "Telugu: 'మా కౌన్సిలర్ రేపు 6 గంటలకి మీ నాన్నగారికి కాల్ చేస్తారు.' Do not say 'call you' or 'same number' for another person. "
    "Never say a call is arranged to another number before you have that number. "
    "Ask for the caller's name at most once per call."
)


# Added once the caller has said another number on this call.
OTHER_NUMBER_NOTE = (
    "\n\nTHE CALLER HAS GIVEN ANOTHER PERSON'S NUMBER ON THIS CALL. From now on the agreed call goes to that person on that number, not to the "
    "caller. Never say 'will call you' or 'this same number' / 'ఇదే నంబర్‌కి మీకు' / 'इसी नंबर पर आपको'. Name the person instead: "
    "'మీ నాన్నగారికి కాల్ చేస్తారు', 'will call your father', 'आपके पिताजी को call करेंगे'. Ask the time if it is not agreed yet."
)


class ConversationManager:
    """Coordinates turn conversation context, tenant knowledge retrieval, tool execution, and WhatsApp automation."""

    def __init__(
        self,
        rag_provider: Optional[RAGProvider] = None,
        tool_registry: Optional[ToolRegistry] = None,
        max_history_turns: int = 10,
        whatsapp_client: Optional[BackendWhatsAppClient] = None
    ):
        self.rag_provider = rag_provider
        self.tool_registry = tool_registry
        self.max_history_turns = max_history_turns
        self.whatsapp_client = whatsapp_client

    def handle_language_selection_or_switch(
        self,
        session: SessionState,
        user_text: str,
        detected_language: Optional[str] = None
    ) -> Optional[str]:
        """
        Evaluates user text for initial language selection, two-minute consent response, or explicit language switching.
        Returns:
            Optional direct acknowledgment response text if language was set/switched/clarified.
        """
        if not user_text or not user_text.strip():
            return None

        # 1. Check for explicit mid-call language switch first
        policy = getattr(session, "response_language_policy", "locked_with_explicit_switch")
        allowed_switches = getattr(session, "allowed_switch_languages", ["en-IN", "hi-IN", "te-IN"]) or ["en-IN", "hi-IN", "te-IN"]
        permitted_switches = set(allowed_switches) | {getattr(session, "primary_language", "en-IN")}

        if session.language_selection_complete or policy in ("locked_with_explicit_switch", "strict_locked"):
            switch_lang = LanguagePreferenceParser.detect_language_switch(user_text)
            if switch_lang:
                if switch_lang in permitted_switches:
                    old_lang = session.current_response_language or session.preferred_language
                    session.current_response_language = switch_lang
                    session.preferred_language = switch_lang
                    session.language = switch_lang
                    session.explicit_language_switch_detected = True
                    # An explicit switch is the caller's language choice. Without this, the next turn re-ran
                    # initial selection and an English-worded question flipped the voice back to en-IN.
                    session.language_selection_complete = True
                    session.waiting_for_consent = False
                    session.consent_granted = True
                    session.conversation_state = "LISTENING"
                    logger.info(f"Language switched to: {switch_lang} (was {old_lang})", extra={"session_id": session.session_id})

                    # Check if user asked a substantive domain question along with the switch (e.g. 'Switch to English, what is the CSE fee?')
                    remaining_q = LanguagePreferenceParser.strip_language_switch_phrases(user_text)
                    is_specific_inquiry = False
                    if remaining_q and remaining_q.strip() != user_text.strip():
                        cleaned_sub = re.sub(r'^[,\.\s\?!]+|[,\.\s\?!]+$', '', remaining_q).strip()
                        if len(cleaned_sub.split()) >= 2 and self._check_is_domain_inquiry(session, cleaned_sub):
                            is_specific_inquiry = True

                    if is_specific_inquiry:
                        # User asked a domain question along with language switch -> route directly to FastQueryRouter/LLM in new language!
                        return None

                    return SWITCH_ACKNOWLEDGMENT.get(switch_lang, SWITCH_ACKNOWLEDGMENT["en-IN"])
                else:
                    logger.warning(
                        f"Unsupported language switch requested: {switch_lang} (allowed: {allowed_switches})",
                        extra={"session_id": session.session_id}
                    )
                    from app.conversation.language import get_unsupported_language_switch_response
                    curr = session.current_response_language or session.preferred_language or session.primary_language or "en-IN"
                    return get_unsupported_language_switch_response(curr, allowed_switches)

        # 2. Initial language selection (transitions directly to LISTENING with zero two-minute consent)
        if not session.language_selection_complete:
            selected_lang = LanguagePreferenceParser.parse_language_preference(user_text)
            _policy = getattr(session, "response_language_policy", None)
            _primary = getattr(session, "primary_language", None)
            if (_policy in ("locked_with_explicit_switch", "strict_locked") and _primary in ("en-IN", "hi-IN", "te-IN")
                    and selected_lang == "en-IN" and _primary != "en-IN"
                    and LanguagePreferenceParser.detect_language_switch(user_text) is None
                    and not LanguagePreferenceParser.names_language(user_text)):
                # Locked Telugu/Hindi call: English-looking text (often an English translation of Telugu speech
                # from speech-to-text) is not a request to change language. Native-script speech is still respected. Stay in the call's language; an explicit request still switches.
                selected_lang = _primary
                detected_language = _primary
            
            # If no explicit language keyword was mentioned:
            if selected_lang is None:
                primary = getattr(session, "primary_language", None)
                if primary in ("te-IN", "hi-IN", "en-IN") and LanguagePreferenceParser.is_short_latin_reply(user_text):
                    # Short English-looking reply: stay in the language the call started in.
                    selected_lang = primary
                elif detected_language in ("te-IN", "hi-IN", "en-IN"):
                    selected_lang = detected_language
                else:
                    selected_lang = LanguageDetector.detect_language(user_text) or "en-IN"

                clean_text = user_text.strip().lower()
                is_greeting = clean_text in (
                    "hello", "hi", "hey", "namaste", "namaskaram", "namaskaram andi",
                    "హలో", "హలో అండి", "నమస్కారం", "నమస్కారం అండి", "నమస్తే"
                )

                session.preferred_language = selected_lang
                session.language = selected_lang
                session.language_selection_complete = True
                session.waiting_for_consent = False
                session.consent_granted = True
                session.conversation_state = "LISTENING"
                logger.info(
                    f"Language preference selected: {selected_lang}, proceeding to normal conversation",
                    extra={"session_id": session.session_id}
                )

                if is_greeting:
                    logger.info(
                        f"[LANG_SELECT_ACK] First-turn greeting '{user_text}' detected; acknowledging in {selected_lang}.",
                        extra={"session_id": session.session_id}
                    )
                    return GREETING_RESPONSES.get(selected_lang, GREETING_RESPONSES["en-IN"])

                # No explicit language keyword and not a simple greeting -> set language silently, route directly to LLM/FastQueryRouter
                logger.info(
                    f"[LANG_SELECT_SILENT] No explicit language keyword in first turn ('{user_text}'); "
                    f"setting language={selected_lang} silently (no acknowledgment).",
                    extra={"session_id": session.session_id}
                )
                return None

            session.preferred_language = selected_lang
            session.language = selected_lang
            session.language_selection_complete = True
            session.waiting_for_consent = False
            session.consent_granted = True
            session.conversation_state = "LISTENING"
            logger.info(f"Language preference selected: {selected_lang}, proceeding to normal conversation", extra={"session_id": session.session_id})

            # Gate 1: Check if user directly asked an inquiry or domain question along with language selection
            is_specific_inquiry = self._check_is_domain_inquiry(session, user_text)
            if is_specific_inquiry:
                # User asked a direct domain question right away -> Let FastQueryRouter / LLM answer immediately!
                logger.info(
                    f"[LANG_SELECT_SILENT] First-turn domain inquiry detected; "
                    f"setting language={selected_lang} silently, routing to LLM without acknowledgment.",
                    extra={"session_id": session.session_id}
                )
                return None

            # Gate 2: word-count guard.
            # Only return an acknowledgment for SHORT utterances (<=3 words) that are genuine
            # language-selection-only responses (e.g. "English", "Telugu please", "Hindi mein").
            # A 4+ word first-turn utterance is almost certainly a domain query -- do NOT speak over it.
            word_count = len(user_text.strip().split())
            if word_count > 3:
                logger.info(
                    f"[LANG_SELECT_SILENT] First-turn utterance is {word_count} words; "
                    f"setting language={selected_lang} silently (no acknowledgment).",
                    extra={"session_id": session.session_id}
                )
                return None

            # Short response with no language named ("నమః ఏ", "hello sir") is a greeting, not a language choice:
            # stay silent here and let the normal reply answer it.
            if not LanguagePreferenceParser.names_language(user_text):
                logger.info(
                    f"[LANG_SELECT_SILENT] Short first reply '{user_text}' names no language; no acknowledgment.",
                    extra={"session_id": session.session_id}
                )
                return None

            # Short response (<=3 words) naming a language: genuine language-selection utterance.
            # Acknowledge in the chosen language and invite the caller's question.
            logger.info(
                f"[LANG_SELECT_ACK] Short language-selection utterance ({word_count} words); "
                f"acknowledging in {selected_lang}.",
                extra={"session_id": session.session_id}
            )
            return LANGUAGE_SELECTION_ACKNOWLEDGMENT.get(selected_lang, LANGUAGE_SELECTION_ACKNOWLEDGMENT["en-IN"])

        return None

    def detect_and_record_topics(
        self,
        session: SessionState,
        user_text: str,
        detected_language: Optional[str] = None
    ) -> List[TopicInterest]:
        """Detect and record information topics from caller speech into session WhatsApp tracker."""
        if not user_text or not user_text.strip():
            return []
        active_lang = detected_language or session.preferred_language or session.language or "en-IN"
        turn_id = getattr(session.current_turn, "turn_id", None) if hasattr(session, "current_turn") else None
        interests = WhatsAppTopicDetector.detect_topics(user_text, detected_language=active_lang, turn_id=turn_id)
        for item in interests:
            session.whatsapp_tracker.record_interest(
                topic=item.topic,
                evidence=item.evidence,
                detected_language=active_lang,
                turn_id=turn_id,
                confidence=item.confidence,
                is_direct_request=item.is_direct_request
            )
        return interests

    async def handle_whatsapp_turn(
        self,
        session: SessionState,
        user_text: str,
        detected_language: Optional[str] = None
    ) -> Tuple[Optional[str], Optional[WhatsAppTopic], Optional[ConsentState]]:
        """
        Evaluates caller response against pending WhatsApp consent or direct WhatsApp requests.
        Returns:
            (acknowledgment_text, topic, consent_decision)
        """
        if (not user_text or not user_text.strip()) and not session.whatsapp_tracker.active_awaiting_topic:
            return None, None, None

        active_lang = detected_language or session.preferred_language or session.language or "en-IN"
        from app.whatsapp.availability import ready_topics
        ready = ready_topics(session)
        if not ready or not self.whatsapp_client:
            # Nothing can be sent on this call: the normal reply answers honestly (see whatsapp_directive).
            return None, None, None
        tracker = session.whatsapp_tracker
        if tracker.active_awaiting_topic is None:
            last = session.last_response_text or ""
            if "?" in last and re.search(r"whats\s?app|వాట్సాప్|व्हाट्सएप|व्हाट्सऐप", last, re.IGNORECASE):
                # The agent offered it in its own words: a "yes" now must really send.
                offered = WhatsAppTopicDetector.detect_primary_topic(last, detected_language=active_lang)
                if offered:
                    offered_topic = offered.topic if offered.topic.value in ready else None
                else:  # "the details" without a topic: clear only when one topic can be sent
                    offered_topic = WhatsAppTopic(next(iter(ready))) if len(ready) == 1 else None
                if offered_topic and tracker.can_offer_whatsapp(offered_topic):
                    tracker.mark_awaiting_consent(offered_topic)
        if tracker.active_awaiting_topic is None:
            asked = WhatsAppTopicDetector.detect_topics(user_text, detected_language=active_lang)
            if asked and asked[0].topic.value not in ready:
                return None, None, None
        decision, topic = tracker.handle_caller_response(user_text, detected_language=active_lang)

        if decision == ConsentState.EXPLICITLY_ACCEPTED and topic:
            # Say it was sent only when WhatsApp accepted it.
            outcome = "sent"
            if not tracker.is_already_submitted(topic, WhatsAppIntentType.EXPLICIT_REQUEST):
                task = asyncio.ensure_future(self._dispatch_intent_safe(
                    session=session,
                    topic=topic,
                    intent_type=WhatsAppIntentType.EXPLICIT_REQUEST,
                    language=active_lang
                ))
                try:
                    res = await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
                    outcome = "sent" if res.sent else "requested" if res.success else "failed"
                except asyncio.TimeoutError:
                    outcome = "requested"
            ack_text = WhatsAppConsentTracker.get_consent_acknowledgment_text(topic, active_lang, outcome)
            return ack_text, topic, decision

        elif decision == ConsentState.EXPLICITLY_DECLINED:
            ack_text = WhatsAppConsentTracker.get_decline_acknowledgment_text(active_lang)
            return ack_text, topic, decision

        elif decision == ConsentState.AMBIGUOUS and topic:
            return None, topic, decision

        return None, None, None

    async def _dispatch_intent_safe(
        self,
        session: SessionState,
        topic: WhatsAppTopic,
        intent_type: WhatsAppIntentType,
        language: Optional[str] = None,
        knowledge_item_id: Optional[str] = None
    ) -> WhatsAppIntentResult:
        """Asynchronously dispatches WhatsApp intent to Backend without crashing or blocking."""
        from app.whatsapp.availability import ready_topics
        if topic.value not in ready_topics(session):
            return WhatsAppIntentResult(
                success=False,
                status="not_available",
                topic=topic.value,
                intent_type=intent_type.value,
                message="WhatsApp cannot send this topic for this organization"
            )
        if not self.whatsapp_client:
            return WhatsAppIntentResult(
                success=False,
                status="no_client",
                topic=topic.value,
                intent_type=intent_type.value,
                message="WhatsApp client unconfigured"
            )

        try:
            res = await self.whatsapp_client.submit_intent(
                organization_id=session.organization_id,
                call_id=session.call_id or "",
                topic=topic,
                intent_type=intent_type,
                language=language or session.language,
                knowledge_item_id=knowledge_item_id,
                agent_id=session.agent_id,
                session_id=session.session_id
            )
            if res.success:
                session.whatsapp_tracker.mark_submitted(topic, intent_type)
            else:
                session.whatsapp_tracker.mark_failed(topic, intent_type)
            return res
        except Exception as e:
            logger.warning(f"[WHATSAPP_DISPATCH] Error during background dispatch: {e}")
            session.whatsapp_tracker.mark_failed(topic, intent_type)
            return WhatsAppIntentResult(
                success=False,
                status="exception",
                topic=topic.value,
                intent_type=intent_type.value,
                message=str(e)
            )

    def should_offer_whatsapp_for_topic(self, session: SessionState, topic: WhatsAppTopic) -> bool:
        """Check whether we should naturally append a WhatsApp offer to an answer for this topic."""
        from app.whatsapp.availability import ready_topics
        return topic.value in ready_topics(session) and session.whatsapp_tracker.can_offer_whatsapp(topic)

    def format_whatsapp_offer(self, session: SessionState, topic: WhatsAppTopic) -> str:
        """Mark topic as awaiting consent and return natural prompt text in caller's language."""
        session.whatsapp_tracker.mark_awaiting_consent(topic)
        active_lang = session.preferred_language or session.language or "en-IN"
        return WhatsAppConsentTracker.get_consent_prompt_text(topic, active_lang)

    def _check_is_domain_inquiry(self, session: SessionState, text: str) -> bool:
        """Check if utterance contains domain-relevant questions based on the active agent template."""
        if not text:
            return False
        clean = text.lower().strip()
        template_type = getattr(session, "template_type", "education")

        # Exclude pure language switches from domain inquiry classification
        if LanguagePreferenceParser.detect_language_switch(text):
            stripped = LanguagePreferenceParser.strip_language_switch_phrases(text)
            if not stripped or stripped.strip() == text.strip() or len(stripped.strip().split()) <= 1:
                return False

        if template_type == "education":
            norm_q = SemanticQueryNormalizer.normalize(text)
            has_domain_intent = norm_q and norm_q.intent != SemanticIntent.GENERAL_INQUIRY
            domain_kw = any(q in clean for q in [
                "fee", "fees", "course", "courses", "cse", "csc", "ece", "hostel", "dates", "eligibility",
                "admission", "admissions", "placement", "placements", "campus", "scholarship", "btech", "mtech",
                "b.tech", "m.tech", "mba", "bba", "apply", "how to apply", "offer", "offering", "programs",
                "timing", "timings", "weekend", "morning", "evening", "batch", "batches", "branch", "branches",
                "location", "address", "where", "online", "offline", "lab", "computer", "transport", "bus",
                "refund", "certificate", "demo", "faculty", "professor", "syllabus", "exam", "rank", "cutoff",
                "seat", "seats", "quota", "management",
                "కాలేజ్", "ఫీజు", "ఎప్పుడు", "ఎంత", "కోర్సులు", "కోర్స్", "కోర్సు", "వివరాలు", "డీటెయిల్స్",
                "ఎలా", "ఉన్నాయి", "ఉంది", "చెప్పండి", "ఫీస్", "టైమింగ్స్", "ల్యాబ్", "బ్రాంచ్", "అడ్రస్",
                "कब", "कितना", "कोर्स", "एडमिशन", "बताइए", "क्या", "समय", "बैच", "शाखा", "पता"
            ])
            return bool(has_domain_intent or domain_kw)
        else:
            from app.templates.registry import AgentTemplateRegistry
            template = AgentTemplateRegistry.get_template(template_type)
            return template.is_domain_query(text)

    async def assemble_llm_messages(
        self,
        session: SessionState,
        latest_user_text: str
    ) -> List[Dict[str, Any]]:
        """Construct full prompt messages list including system prompt, verified RAG context, and history."""
        # 1. Manage language selection & state
        policy = getattr(session, "response_language_policy", "locked_with_explicit_switch")
        allowed_switches = getattr(session, "allowed_switch_languages", ["en-IN", "hi-IN", "te-IN"]) or ["en-IN", "hi-IN", "te-IN"]
        permitted_switches = set(allowed_switches) | {getattr(session, "primary_language", "en-IN")}

        if not session.language_selection_complete and policy not in ("locked_with_explicit_switch", "strict_locked"):
            selected = LanguagePreferenceParser.parse_language_preference(latest_user_text)
            if selected:
                session.preferred_language = selected
                session.language = selected
                session.current_response_language = selected
                session.language_selection_complete = True
                session.conversation_state = "LISTENING"
        else:
            # Check for explicit language switch
            switched = LanguagePreferenceParser.detect_language_switch(latest_user_text)
            if switched and switched in permitted_switches:
                session.current_response_language = switched
                session.preferred_language = switched
                session.language = switched
                session.explicit_language_switch_detected = True

        active_lang = session.current_response_language or session.preferred_language or session.primary_language or session.language or "en-IN"
        session.preferred_language = active_lang
        session.language = active_lang

        # 2. Retrieve verified tenant knowledge with a short timeout so RAG cannot block LLM TTFT.
        # Reuse per-session RAG cache when FastQueryRouter already retrieved this query on the same turn.
        verified_context = ""
        if self.rag_provider:
            rag_cache = getattr(session, "_rag_cache", None)
            if rag_cache is None:
                rag_cache = {}
                try:
                    setattr(session, "_rag_cache", rag_cache)
                except Exception:
                    pass
            rag_cache_key = (
                getattr(session, "organization_id", None),
                getattr(session, "agent_id", None),
                id(self.rag_provider),
                (latest_user_text or "").strip().lower(),
            )
            rag_timeout = getattr(self.rag_provider, "timeout_seconds", 0.400)
            try:
                if rag_cache_key in rag_cache:
                    retrieval_res = rag_cache[rag_cache_key]
                else:
                    query = RetrievalQuery(
                        organization_id=session.organization_id,
                        agent_id=session.agent_id,
                        query_text=latest_user_text,
                        top_k=2
                    )
                    retrieval_res = await asyncio.wait_for(self.rag_provider.retrieve(query), timeout=rag_timeout)
                    rag_cache[rag_cache_key] = retrieval_res
                if retrieval_res.has_verified_info:
                    verified_context = "\n".join(f"- [{item.title}]: {item.content}" for item in retrieval_res.items[:2])
            except asyncio.TimeoutError:
                logger.info(
                    f"[RAG] Retrieve timed out after {rag_timeout:.3f}s; continuing LLM without verified context",
                    extra={"session_id": session.session_id}
                )
            except Exception as e:
                logger.debug(f"[RAG] Retrieve notice: {e}")

        # 3. Build system message using the active agent template
        from app.templates.registry import AgentTemplateRegistry
        template = AgentTemplateRegistry.get_template(getattr(session, "template_type", "education"))
        system_content = template.get_system_prompt(
            session=session,
            verified_context=verified_context,
            lang=active_lang
        )
        from app.conversation.prompts import PLATFORM_VOICE_RULES
        system_content += PLATFORM_VOICE_RULES
        # Response brain: 3 speaking skills (only when switched on; never twice)
        from app.brain.skills import add_skills
        system_content = add_skills(system_content, (getattr(session, "speech_config", None) or {}).get("custom_settings"))
        system_content += now_in_india_line()
        from app.conversation.router import greeting_heard
        if not greeting_heard(session):
            try:
                _g = (session.get_greeting_text(getattr(session, "language", None)) or "").strip()
            except Exception:  # noqa: BLE001
                _g = ""
            if _g:
                system_content += ("\n\nThe caller spoke before hearing your greeting. In this reply, first introduce yourself "
                                   f"briefly the way the greeting does (\"{_g}\"), then respond to what they said.")

        if (
            str(getattr(session, "call_direction", "inbound")).lower() in (
                "outbound",
                "outbound-api",
                "outbound-dial",
                "callback",
            )
            or bool(getattr(session, "is_demo_call", False))
        ):
            cb_reason = getattr(session, "callback_reason", None) or "customer_requested"
            cb_topic = getattr(session, "callback_topic", None) or "admissions and course details"
            cb_summary = getattr(session, "callback_context_summary", None) or ""
            is_demo = bool(getattr(session, "is_demo_call", False) or cb_reason == "investor_demo")
            visitor_name = getattr(session, "visitor_name", None) or ""

            if is_demo:
                system_content += (
                    "\n\nLIVE OUTBOUND INVESTOR DEMO DIRECTIVE:\n"
                    f"This is a live Callwise AI outbound demonstration call{' with ' + visitor_name if visitor_name else ''}. "
                    "You have ALREADY greeted them and said this is the demo they asked for: do not introduce yourself again. "
                    "Stay in your normal role, with only the facts in your instructions above; the visitor may test you like a real caller. "
                    f"If asked for the Callwise website, give {CALLWISE_DOMAIN}, pronounced Callwise dot in. "
                    "If they ask what Callwise is: it is the platform that runs AI voice agents like you for businesses and institutes, "
                    "answering and making calls in English, Telugu and Hindi. If they want Callwise for their business, say the Callwise team will contact them. "
                    "Speak warmly, naturally, and concisely (1-2 short sentences)."
                )
            else:
                ctx_line = f" Previous context: {cb_summary}." if cb_summary else ""
                system_content += (
                    "\n\nCONTEXTUAL SCHEDULED CALLBACK DIRECTIVE:\n"
                    f"You are calling the person back ({cb_reason}) regarding: {cb_topic}.{ctx_line} "
                    "You have ALREADY greeted them naturally at the start of the call—do NOT repeat 'This is Maya calling back from...' or restart your introduction. "
                    "If they confirm now is a good time (e.g., 'Yes', 'Go ahead', 'చెప్పండి'), immediately share the key details about their inquiry topic in 1-2 natural sentences. "
                    "If they ask a direct question right away, answer that question directly without repeating your intro."
                )

        # Explicit language lock directive preventing language bleed from previous turns
        if active_lang == "en-IN":
            system_content += (
                "\n\nCRITICAL LANGUAGE ENFORCEMENT DIRECTIVE:\n"
                "The caller is communicating in English. You MUST respond EXCLUSIVELY in clear, natural Indian English. "
                "Do NOT use any Telugu words, Telugu script, or Tenglish, even if previous turns in the conversation history were in Telugu."
            )
        elif active_lang == "te-IN":
            system_content += (
                "\n\nCRITICAL LANGUAGE ENFORCEMENT DIRECTIVE:\n"
                "The caller is communicating in Telugu. You MUST respond in friendly, modern spoken Telugish (Telugu script combined with common English terms). "
                "Do NOT respond in English."
            )
        elif active_lang == "hi-IN":
            system_content += (
                "\n\nCRITICAL LANGUAGE ENFORCEMENT DIRECTIVE:\n"
                "The caller is communicating in Hindi. You MUST respond in friendly, modern spoken Hinglish (Devanagari script combined with common English terms). "
                "Do NOT respond in pure English."
            )

        # Defense-in-depth: If the query asks for fee data but verified context has no fee information,
        # explicitly direct LLM not to guess or invent numbers.
        clean_user_q = latest_user_text.lower()
        words_q = set(re.findall(r'[\w\u0900-\u097F\u0C00-\u0C7F]+', clean_user_q))
        is_fee_query = (
            bool(words_q & SemanticQueryNormalizer.FEE_MARKERS)
            or any(p in clean_user_q for p in SemanticQueryNormalizer.FEE_PHRASES)
        )
        has_prior_fee_in_history = any(
            m.get("role") == "assistant" and any(k in m.get("content", "").lower() for k in ["fee", "fees", "tuition", "cost", "inr", "rupees", "₹", "లక్ష", "వేల", "रुपये"])
            for m in session.messages[-4:]
        )
        repeat_markers = ["repeat", "say that again", "again", "what did you say", "pardon", "sorry", "మళ్ళీ", "మరోసారి", "దోబారా", "फिर से", "क्या कहा"]
        is_repeat_query = any(rm in clean_user_q for rm in repeat_markers)

        if is_fee_query and not any(k in verified_context.lower() for k in ["fee", "fees", "tuition", "cost", "inr", "rupees", "₹", "ఫీజు", "शुल्क", "फीस"]):
            from app.conversation.turn_coaching import profile
            if profile(session):
                system_content += (
                    "\nOnly state prices explicitly verified in this agent's business instructions. "
                    "If the exact amount is missing, say so kindly. Never repeat an unsupported figure "
                    "from an earlier turn. Stay in your business role."
                )
            elif has_prior_fee_in_history and is_repeat_query:
                system_content += (
                    "\n\nCONVERSATIONAL REPEAT DIRECTIVE:\n"
                    "The caller is asking you to repeat or clarify details you already stated earlier in the conversation. "
                    "You may faithfully repeat the exact details, program information, and figures you already provided in your previous response without changing them."
                )
            else:
                system_content += (
                    "\n\nCRITICAL FEE SAFETY DIRECTIVE:\n"
                    "Verified fee evidence for this query is NOT present in your institutional context. "
                    "You MUST NOT state, calculate, guess, or invent any fee numbers or amounts. "
                    "State in ONE sentence that verified fee details are not currently available for that program "
                    "and offer to connect the caller with an admissions counselor to confirm."
                )

        # Conversational style: short, one thing at a time, like a human counselor on the phone.
        system_content += CONVERSATION_STYLE_DIRECTIVE

        from app.whatsapp.availability import whatsapp_directive
        system_content += whatsapp_directive(session)
        from app.conversation.calendar_booking import calendar_directive
        system_content += calendar_directive(session, latest_user_text)

        if getattr(session, "call_id", None):
            # Phone call: the caller's number is already on the call record (caller ID). Appended last so it
            # overrides older rules and custom Agent Builder prompts that ask callers for their number.
            system_content += CALLER_ID_DIRECTIVE
            if any(m.get("role") == "user" and re.fullmatch(r"\D*[6-9]\d{9}\D*", re.sub(r"(?<=\d)[\s-]+(?=\d)", "", str(m.get("content") or "")))
                   for m in session.messages):
                system_content += OTHER_NUMBER_NOTE

        if get_settings().is_production:
            system_content += "\n\n" + hooks.system_rules(session)
        if getattr(session, "call_id", None):
            from app.conversation.caller_cues import coaching
            system_content += coaching(latest_user_text)
        from app.conversation.turn_coaching import guidance
        system_content += guidance(session, latest_user_text)
        from app.conversation.turn_coaching import hospital_demo
        if hospital_demo(session):
            # Do not append shopping, sales, callback or calendar instructions to a simulation.
            system_content = session.system_prompt + "\nReply as the AI demo receptionist in " + active_lang + "."
            if get_settings().is_production:
                system_content += "\n" + hooks.system_rules(session)
            system_content += "\nThis is a fictional demo. No real patient data, appointments, referrals or contact requests."
        messages = [{"role": "system", "content": system_content}]

        # 4. Append recent message history
        history = session.messages[-self.max_history_turns * 2:]
        for m in history:
            messages.append({"role": m["role"], "content": m["content"]})

        # 5. Append current user query if not already the trailing message in history
        if not (history and history[-1].get("role") == "user" and history[-1].get("content") == latest_user_text):
            messages.append({"role": "user", "content": latest_user_text})

        # A short language note just before the caller's latest words: the AI otherwise copies the
        # language of the greeting in the history and answers an English caller in Telugu.
        _lang_note = {
            "en-IN": "Reply to the next caller message in English only. Do not use any Telugu or Hindi words or script, even if example lines in your instructions are in Telugu.",
            "te-IN": "Reply to the next caller message in Telugu (Telugu script, common English words are fine).",
            "hi-IN": "Reply to the next caller message in Hindi (Devanagari script, common English words are fine). Use \"जी\" for respect; never use the Telugu word \"అండి\" or \"अंडी\".",
        }.get(active_lang)
        if _lang_note and len(messages) >= 2 and messages[-1].get("role") == "user":
            messages.insert(len(messages) - 1, {"role": "system", "content": _lang_note})
        return messages

    async def execute_tool_if_matched(
        self,
        session: SessionState,
        tool_name: str,
        arguments: Dict[str, Any]
    ) -> Optional[ToolExecutionResult]:
        """Execute tool if registered."""
        if not self.tool_registry:
            return None

        tool = self.tool_registry.get_tool(tool_name)
        if not tool:
            logger.warning(f"Requested tool {tool_name} not found in registry")
            return None

        logger.info("Executing tool %s", tool_name, extra={"session_id": session.session_id})
        call_kwargs = dict(arguments)
        if get_settings().is_production:
            state = session.compliance
            if state and state.data_collection_blocked and tool_name in {"create_lead", "schedule_callback"}:
                return ToolExecutionResult(tool_name=tool_name, success=False, error="Caller declined follow-up")
            call_kwargs, refusal = hooks.guard_tool_call(session, tool_name, call_kwargs)
            if refusal:
                return ToolExecutionResult(tool_name=tool_name, success=False, error=refusal)
        if getattr(session, "call_id", None) and "call_id" not in call_kwargs:
            call_kwargs["call_id"] = session.call_id
        result = await tool.execute(
            organization_id=session.organization_id,
            agent_id=session.agent_id,
            **call_kwargs
        )
        if get_settings().is_production:
            hooks.on_tool_result(session, tool_name, result.success, call_kwargs)
        return result


def now_in_india_line(now=None) -> str:
    """'Now in India: Tuesday, 15 December 2026, 6:56 PM.' Last line of the instructions (keeps the rest cached)."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    t = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Kolkata"))
    return f"\n\nNow in India: {t.strftime('%A')}, {t.day} {t.strftime('%B %Y')}, {t.strftime('%I:%M %p').lstrip('0')}."
