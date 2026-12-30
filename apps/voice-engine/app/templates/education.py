"""Education Agent Template preserving existing admission baseline behavior."""
from typing import Dict, Any, List, Optional
from app.templates.base import BaseAgentTemplate
from app.conversation.prompts import build_admission_system_prompt
from app.tools.base import ToolRegistry
from app.tools.admission import (
    GetCoursesTool,
    GetFeeTool,
    GetEligibilityTool,
    GetAdmissionDatesTool,
    GetDocumentsRequiredTool,
    GetHostelInformationTool,
    GetCampusInformationTool,
    CreateLeadTool,
)
from app.tools.handoff import RequestHumanHandoffTool
from app.tools.callback import ScheduleCallbackTool
from app.intelligence.lead_extraction import LeadExtractor
from app.intelligence.summary import CallSummarizer


class EducationTemplate(BaseAgentTemplate):
    """Education & University Admissions Agent Template (Apex University / Priya)."""

    ADMISSION_KEYWORDS = {
        "fee", "fees", "course", "courses", "cse", "csc", "ece", "cec", "mec", "mpc", "bipc", "hostel", "dates", "eligibility",
        "admission", "admissions", "placement", "placements", "campus", "scholarship", "btech", "mtech",
        "b.tech", "m.tech", "mba", "bba", "apply", "how to apply", "offer", "offering", "programs",
        "కాలేజ్", "ఫీజు", "ఎప్పుడు", "ఎంత", "కోర్సులు", "కోర్స్", "కోర్సు", "వివరాలు", "డీటెయిల్స్",
        "సిఈసి", "సీఈసీ", "పీఎస్సీ", "ఎలా", "ఉన్నాయి", "ఉంది", "చెప్పండి", "ఫీస్", "कब", "कितना", "कोर्स", "एडमिशन", "बताइए", "क्या", "पीएससी", "सीईसी"
    }

    @property
    def template_type(self) -> str:
        return "education"

    @property
    def default_agent_name(self) -> str:
        return "Priya"

    @property
    def default_business_name(self) -> str:
        return "Apex University"

    @property
    def default_persona_title(self) -> str:
        return "Admission Counselor"

    def _resolve_institution_identity(self, session: Any) -> Optional[str]:
        """Authoritatively resolve institutional identity without unsafe Apex defaults for other tenants."""
        raw_biz = getattr(session, "business_name", None) or getattr(session, "institution_name", None)
        org_id = getattr(session, "organization_id", None)
        if raw_biz and raw_biz not in ("Apex University", "your institution", "our institution"):
            return raw_biz
        if org_id == "org_apex_univ":
            return raw_biz or "Apex University"
        if org_id == "org_test" and raw_biz == "Apex University":
            return "Apex University"
        return None

    def get_system_prompt(
        self,
        session: Any,
        verified_context: str = "",
        lang: str = "en-IN"
    ) -> str:
        # Respect explicit system prompt configured on session (e.g. from Agent Builder or API)
        override = getattr(session, "system_prompt", None)
        if override:
            context_section = f"\nVERIFIED BUSINESS KNOWLEDGE:\n{verified_context}\n" if verified_context else ""
            return f"{override}\n{context_section}".strip()

        agent_name = getattr(session, "agent_name", None) or self.default_agent_name
        biz_name = self._resolve_institution_identity(session) or "your institution"
        active_lang = lang or getattr(session, "preferred_language", None) or getattr(session, "language", "en-IN")
        
        return build_admission_system_prompt(
            institution_name=biz_name,
            agent_name=agent_name,
            language_hint=active_lang,
            preferred_language=active_lang,
            verified_context=verified_context
        )

    def get_greeting(self, session: Any, lang: str = "en-IN") -> str:
        biz_name = self._resolve_institution_identity(session)
        active_lang = lang or getattr(session, "preferred_language", None) or getattr(session, "language", "en-IN")
        norm_lang = str(active_lang).lower()
        is_callback = (
            str(getattr(session, "call_direction", "inbound")).lower() in (
                "outbound",
                "outbound-api",
                "outbound-dial",
                "callback",
            )
            or bool(getattr(session, "is_demo_call", False))
        )
        if is_callback:
            is_demo = bool(
                getattr(session, "is_demo_call", False)
                or str(getattr(session, "callback_reason", "") or "").lower() == "investor_demo"
            )
            if is_demo:
                visitor = (getattr(session, "visitor_name", None) or "").strip()
                if "te" in norm_lang:
                    if visitor:
                        return f"హలో {visitor} గారు! నేను మాయ, మీ Callwise AI డెమో కాల్ చేస్తున్నాను. అడ్మిషన్స్ లేదా ఫీజుల గురించి ఏదైనా అడగండి!"
                    return "హలో అండి! నేను మాయ, మీ Callwise AI డెమో కాల్ చేస్తున్నాను. అడ్మిషన్స్ లేదా ఫీజుల గురించి ఏదైనా అడగండి!"
                if visitor:
                    return f"Hi {visitor}! This is Maya from Callwise's live AI demo. Ask me anything about courses, fees, or admissions!"
                return "Hi! This is Maya from Callwise's live AI demo. Ask me anything about courses, fees, or admissions!"

            topic = str(getattr(session, "callback_topic", None) or "").strip().lower()
            if "fee" in topic or "ఫీజు" in topic or "tuition" in topic:
                if "te" in norm_lang:
                    return "మీరు కోర్సు ఫీజుల గురించి అడిగారు కదా. ఆ వివరాలు చెప్పుకుందామా?"
                if "hi" in norm_lang:
                    return "आपने कोर्स फीस के बारे में पूछा था। क्या हम अभी विवरण देखें?"
                return "You wanted to know about the course fees. Shall we go through the details?"

            if topic and topic not in ("admissions", "admission", "admission details", "general", "inquiry"):
                if "te" in norm_lang:
                    return f"హలో అండి! {topic} గురించి తిరిగి కాల్ చేయమన్నారు కదా. ఇప్పుడు మాట్లాడొచ్చా?"
                return f"Hi! You had asked us to call you back about {topic}. Is now a good time?"

            direction = str(getattr(session, "call_direction", "inbound")).lower()
            if direction == "callback":
                if "te" in norm_lang:
                    return "హలో అండి! నేను మాయ, అడ్మిషన్ వివరాల గురించి తిరిగి కాల్ చేస్తున్నాను. ఇప్పుడు మాట్లాడొచ్చా?"
                if "hi" in norm_lang:
                    return "नमस्ते! मैं माया, एडमिशन विवरण के बारे में वापस कॉल कर रही हूँ। क्या अभी बात करने का सही समय है?"
                return f"Hi! This is Maya calling back from {biz_name or 'the admissions office'} about the admission details. Is now a good time to talk?"

            if "te" in norm_lang:
                return "హలో అండి! అడ్మిషన్ వివరాల గురించి తిరిగి కాల్ చేయమన్నారు కదా. ఇప్పుడు మాట్లాడొచ్చా?"
            if "hi" in norm_lang:
                return "नमस्ते! मैं माया, एडमिशन विवरण के बारे में वापस कॉल कर रही हूँ। क्या अभी बात करने का सही समय है?"
            return "Hi! You had asked us to call you back about the admission details. Is now a good time?"

        if getattr(session, "concise_greeting", False) or biz_name == "Indian College":
            if "te" in norm_lang:
                return "హలో అండి! చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"
            elif "hi" in norm_lang:
                return "नमस्ते! बताइए, मैं आपकी क्या सहायता कर सकता हूँ?"
            return "Hi! How can I help you today?"

        if "te" in norm_lang:
            if biz_name:
                return f"హలో అండి! మీరు {biz_name} admissions కి కాల్ చేశారు. చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"
            return "హలో అండి! చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"
        elif "hi" in norm_lang:
            if biz_name:
                return f"नमस्ते! आपने {biz_name} के एडमिशन ऑफिस में कॉल किया है। बताइए, मैं आपकी क्या सहायता कर सकता हूँ?"
            return "नमस्ते! बताइए, मैं आपकी क्या सहायता कर सकता हूँ?"
        else:
            if biz_name:
                return f"Hello! You've reached {biz_name} admissions. How can I help you today?"
            return "Hello! How can I help you today?"

    def get_goodbye(self, session: Any, lang: str = "en-IN") -> str:
        biz_name = self._resolve_institution_identity(session)
        if lang == "te-IN":
            return "మాట్లాడినందుకు ధన్యవాదాలు అండి, ఏమైనా సందేహం ఉంటే మళ్ళీ కాల్ చేయండి."
        elif lang == "hi-IN":
            return "बात करने के लिए धन्यवाद जी, कोई सवाल हो तो फिर से कॉल कीजिए."
        if biz_name:
            return f"Thank you for calling {biz_name}. For any doubts, please call us again."
        return "Thank you for calling. For any doubts, please call us again."

    def get_tool_registry(self) -> ToolRegistry:
        registry = ToolRegistry()
        registry.register(GetCoursesTool())
        registry.register(GetFeeTool())
        registry.register(GetEligibilityTool())
        registry.register(GetAdmissionDatesTool())
        registry.register(GetDocumentsRequiredTool())
        registry.register(GetHostelInformationTool())
        registry.register(GetCampusInformationTool())
        registry.register(CreateLeadTool())
        registry.register(RequestHumanHandoffTool())
        registry.register(ScheduleCallbackTool())
        return registry

    def is_domain_query(self, user_text: str) -> bool:
        clean = user_text.lower().strip()
        return any(q in clean for q in self.ADMISSION_KEYWORDS)

    def extract_lead(self, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        lead = LeadExtractor.extract_from_messages(messages)
        return lead.model_dump()

    def generate_summary(
        self,
        session_id: str,
        messages: List[Dict[str, Any]],
        duration_sec: float = 0.0,
        handoff: bool = False
    ) -> Dict[str, Any]:
        summary = CallSummarizer.generate_summary(
            session_id=session_id,
            messages=messages,
            duration_sec=duration_sec,
            handoff_requested=handoff
        )
        return summary.model_dump()
