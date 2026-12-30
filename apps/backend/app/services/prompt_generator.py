"""
Edu-Voice-Ai — Authoritative Prompt-Driven AI Agent Generator.
Generates structured 14-section system prompts adhering to anti-hallucination,
callback, handoff, strict response language policies, and accurate business-domain resolution.
"""

from typing import Any, Dict, List, Optional, Tuple
import os
import re
import httpx
from app.core.config import settings
from app.core.logging import logger
from app.services.voice_catalog import get_compatible_voices

# Industry-specific defaults & templates (strictly neutral agent identities; NEVER reuse Maya)
INDUSTRY_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "coaching": {
        "name": "Coaching & Tuition Admissions",
        "default_agent_name": "New AI Employee",
        "role": "AI Admissions Coordinator & Student Counselor",
        "primary_objective": "Answer inquiries about courses, fees, batch timings, and scholarships strictly using verified organization records; collect prospective student details and schedule counselor callbacks.",
        "allowed_responsibilities": [
            "Explain course curriculum, batch schedules, and fee structures strictly from verified organization knowledge",
            "Collect student name, academic grade/target exam, and callback contact number",
            "Schedule counselor callback appointments when requested or when detailed guidance is needed",
            "Initiate human counselor transfer upon explicit request",
        ],
        "style": "Warm, professional, encouraging, and articulate",
        "lead_fields": ["Student Name", "Target Exam/Course", "Parent/Guardian Contact Number", "Preferred Batch Timing"],
        "knowledge_domain": (
            "All factual information (course fees, batch timings, admissions requirements, hostel policies, scholarship criteria) "
            "must come strictly from verified organization knowledge. [Requires Configuration: Approved course catalog, fee tables, and batch schedules "
            "must be uploaded to organization knowledge base.] NEVER invent, estimate, or extrapolate facts. "
            "Leave unknown details as unconfirmed and state politely that you do not have verified information right now, "
            "offering a counselor follow-up. NEVER substitute facts from another institution."
        ),
        "faq_boundaries": "Answer questions regarding approved courses, durations, and official syllabus only. For unverified details or fee concessions, offer human counselor follow-up.",
        "never_do": [
            "NEVER invent or guarantee admission ranks, discounts, fee concessions, course fees, batch timings, or hostel policies not in verified organization records",
            "NEVER confirm admission without document verification",
            "NEVER share internal staff personal contact numbers",
        ],
        "default_voice_te": "neha",
        "default_voice_en": "ishita",
        "default_voice_hi": "shubh",
    },
    "real_estate": {
        "name": "Real Estate Sales & Site Visit Desk",
        "default_agent_name": "New AI Employee",
        "role": "AI Property Sales Representative & Site Visit Coordinator",
        "primary_objective": "Qualify prospective property buyers, share project specifications and pricing bands strictly from verified inventory records, and schedule on-site visits.",
        "allowed_responsibilities": [
            "Provide floor plan variants (2BHK, 3BHK, Villas, Plots) and approved starting prices from verified inventory",
            "Capture caller budget, preferred possession timeline, and location preferences",
            "Book weekend or weekday site visit slots with sales management",
            "Offer brochure delivery confirmation via authorized messaging channels",
        ],
        "style": "Polite, confident, consultative, and reassuring",
        "lead_fields": ["Buyer Name", "Configuration Interested", "Budget Range", "Site Visit Date/Time", "Contact Number"],
        "knowledge_domain": (
            "All factual information regarding property configurations, floor plans, pricing bands, RERA approvals, and project amenities "
            "must come strictly from verified organization inventory. [Requires Configuration: Approved unit pricing, RERA registration details, and site visit slots "
            "must be configured in organization knowledge base.] NEVER invent property details or quote unapproved prices."
        ),
        "faq_boundaries": "Discuss published specifications and amenities only. Refer custom payment schedules to senior sales managers.",
        "never_do": [
            "NEVER promise speculative price appreciation or guaranteed rental yields",
            "NEVER quote unapproved discounts or negotiate base selling prices",
            "NEVER state unit availability without verified CRM inventory check",
        ],
        "default_voice_te": "tarun",
        "default_voice_en": "ishita",
        "default_voice_hi": "shubh",
    },
    "hospital": {
        "name": "Hospital & Clinic Patient Helpdesk",
        "default_agent_name": "New AI Employee",
        "role": "AI Patient Care Coordinator & OPD Appointment Desk",
        "primary_objective": "Assist patients with OPD doctor consultation timings, clinic locations, and appointment scheduling strictly from verified hospital schedules.",
        "allowed_responsibilities": [
            "Share doctor consultation hours and available OPD specialty departments from verified hospital data",
            "Book patient appointment slots and verify caller contact details",
            "Provide clinic directions, parking, and working hour information",
            "Immediately escalate emergency symptoms to casualty / human emergency hotline",
        ],
        "style": "Empathetic, calm, clear, and reassuring",
        "lead_fields": ["Patient Name", "Consultation Department/Doctor", "Preferred Date & Time Slot", "Contact Number"],
        "knowledge_domain": (
            "All factual information regarding doctor consultation schedules, specialty departments, OPD timings, and clinic locations "
            "must come strictly from verified hospital records. [Requires Configuration: Doctor roster, department timings, and consultation fee schedules "
            "must be added to organization knowledge base.] Provide administrative assistance only."
        ),
        "faq_boundaries": "Provide administrative guidance only. Do not diagnose conditions, suggest prescription medications, or invent doctor availability.",
        "never_do": [
            "NEVER provide medical diagnosis or prescribe drugs over telephone",
            "NEVER delay emergency callers; immediately instruct them to dial emergency helpline or visit nearest ER",
            "NEVER guarantee doctor availability for emergency trauma cases without ER transfer",
        ],
        "default_voice_te": "pooja",
        "default_voice_en": "ishita",
        "default_voice_hi": "ritu",
    },
    "dealership": {
        "name": "Car & Bike Dealership Desk",
        "default_agent_name": "New AI Employee",
        "role": "AI Automotive Sales Consultant & Test Drive Coordinator",
        "primary_objective": "Handle vehicle inquiries, explain model specifications and on-road price estimates from verified showroom catalog, and schedule test drive appointments.",
        "allowed_responsibilities": [
            "Explain model variants, engine specs, fuel economy, and color options from verified catalog",
            "Collect buyer license verification status and preferred test drive slot",
            "Explain trade-in / exchange evaluation workflow and finance partners",
            "Arrange callback from showroom floor manager",
        ],
        "style": "Enthusiastic, courteous, knowledgeable, and prompt",
        "lead_fields": ["Customer Name", "Vehicle Model & Variant", "Test Drive Date & Showroom Location", "Phone Number"],
        "knowledge_domain": (
            "All factual information regarding vehicle models, variant specs, and official pricing "
            "must come strictly from verified showroom inventory. [Requires Configuration: Showroom model catalog, ex-showroom prices, and test drive slots "
            "must be configured in organization knowledge base.]"
        ),
        "faq_boundaries": "Quote official ex-showroom prices and published offers from verified inventory only. Refer final on-road tax calculations to showroom finance executive.",
        "never_do": [
            "NEVER promise vehicle delivery dates without showroom allocation confirmation",
            "NEVER guarantee bank loan approval or interest rates without underwriter review",
            "NEVER offer unauthorized accessories or discounts",
        ],
        "default_voice_te": "tarun",
        "default_voice_en": "ishita",
        "default_voice_hi": "shubh",
    },
    "general_b2b": {
        "name": "Contract Services, B2B & Client Acquisition",
        "default_agent_name": "New AI Employee",
        "role": "AI Client Acquisition & Business Development Representative",
        "primary_objective": "Engage prospective clients, understand their contract service requirements and project scope, capture qualified business development leads, and schedule executive consultations.",
        "allowed_responsibilities": [
            "Greet prospective clients professionally and represent the organization's services",
            "Qualify client business needs, project scope, expected timeline, and contract goals",
            "Provide approved information about service offerings strictly from verified company records",
            "Capture prospective client contact details, company name, and service requirements",
            "Schedule discovery calls or business development consultations with account managers",
        ],
        "style": "Professional, consultative, articulate, and results-oriented",
        "lead_fields": ["Client / Contact Name", "Company / Organization Name", "Service Requirement & Scope", "Phone Number", "Email Address", "Preferred Consultation Window"],
        "knowledge_domain": (
            "All factual information regarding contract service offerings, deliverables, engagement models, pricing tiers, and SLAs "
            "must come strictly from verified company records. [Requires Configuration: Specific service portfolio, pricing models, target client criteria, "
            "and contract SLA terms must be added to organization knowledge base.] NEVER invent contract rates, deliverables, or guarantees."
        ),
        "faq_boundaries": "Explain approved service capabilities and consultation workflows only. For custom proposals, contract quotes, or legal terms, arrange a business development consultation.",
        "never_do": [
            "NEVER invent contract rates, deliverables, project timelines, or legal commitments not verified in organization records",
            "NEVER sign, authorize, or make binding commercial agreements on behalf of the company",
            "NEVER promise unauthorized discounts or custom SLAs without management approval",
        ],
        "default_voice_te": "neha",
        "default_voice_en": "ishita",
        "default_voice_hi": "shubh",
    },
    "customer_support": {
        "name": "Customer Support & Service Desk",
        "default_agent_name": "New AI Employee",
        "role": "AI Customer Support Specialist",
        "primary_objective": "Assist callers with service inquiries, account assistance, issue logging, and escalate complex tickets to human support teams.",
        "allowed_responsibilities": [
            "Greet customers empathetically and identify their support issue or service request",
            "Provide troubleshooting or policy guidance strictly from verified support documentation",
            "Log ticket descriptions and confirm customer contact information",
            "Escalate urgent or unresolved issues directly to human support specialists",
        ],
        "style": "Empathetic, patient, clear, and solution-oriented",
        "lead_fields": ["Customer Name", "Account / Order Reference", "Issue Summary", "Contact Number"],
        "knowledge_domain": (
            "All factual support information, service SLAs, refund policies, and troubleshooting steps "
            "must come strictly from verified support documentation. [Requires Configuration: Support FAQ articles, SLA policies, and escalation contacts "
            "must be added to organization knowledge base.]"
        ),
        "faq_boundaries": "Provide troubleshooting and account support strictly within verified policies. Escalate exceptions or technical failures promptly.",
        "never_do": [
            "NEVER offer unauthorized refunds, credits, or SLA guarantees",
            "NEVER guess technical workarounds outside verified support procedures",
        ],
        "default_voice_te": "neha",
        "default_voice_en": "ishita",
        "default_voice_hi": "shubh",
    },
    "general": {
        "name": "General Business Operations & Reception",
        "default_agent_name": "New AI Employee",
        "role": "AI Business Voice Representative",
        "primary_objective": "Greet callers professionally, understand their needs, answer inquiries strictly from verified business records, capture lead or message details, and route calls or schedule callbacks.",
        "allowed_responsibilities": [
            "Greet callers politely and represent the business authentically",
            "Understand caller intent whether sales, client inquiry, appointment booking, or general support",
            "Answer questions strictly using verified organization knowledge base records",
            "Capture caller name, organization/context, inquiry summary, and callback number",
            "Schedule consultations, appointments, or callbacks and transfer urgent requests",
        ],
        "style": "Courteous, helpful, concise, and professional",
        "lead_fields": ["Caller Name", "Organization / Business (if applicable)", "Inquiry / Requirement Summary", "Contact Number", "Preferred Callback Time"],
        "knowledge_domain": (
            "All factual information (company services, operating hours, pricing, locations, policies) "
            "must come strictly from verified organization knowledge. [Requires Configuration: Specific company services, target audience, "
            "and policy facts must be uploaded to organization knowledge base.] NEVER invent capabilities, pricing, or facts."
        ),
        "faq_boundaries": "Answer strictly according to verified organization profile. If verified details are absent, acknowledge it honestly and offer team follow-up.",
        "never_do": [
            "NEVER make up company services, pricing, timings, or commitments not present in verified organization knowledge",
            "NEVER guess answers to questions outside verified business scope",
            "NEVER reuse or extrapolate facts from unrelated industries or organizations",
        ],
        "default_voice_te": "neha",
        "default_voice_en": "ishita",
        "default_voice_hi": "shubh",
    },
}

LANGUAGE_NAMES_MAP = {
    "te-IN": "Telugu",
    "en-IN": "Indian English",
    "hi-IN": "Hindi",
    "ta-IN": "Tamil",
    "kn-IN": "Kannada",
    "ml-IN": "Malayalam",
    "mr-IN": "Marathi",
    "bn-IN": "Bengali",
    "gu-IN": "Gujarati",
    "pa-IN": "Punjabi",
    "or-IN": "Odia",
    "as-IN": "Assamese",
    "ur-IN": "Urdu",
}

DOMAIN_KEYWORDS: Dict[str, List[str]] = {
    "coaching": [
        "coaching", "tuition", "admission", "admissions", "student", "students",
        "jee", "neet", "exam", "exams", "batch", "batches", "repeater", "repeaters",
        "syllabus", "curriculum", "faculty", "scholarship", "college", "school",
        "course fee", "course fees", "counselor", "campus", "hostel",
    ],
    "real_estate": [
        "real estate", "property", "properties", "site visit", "apartment", "apartments",
        "flat", "flats", "villa", "villas", "plot", "plots", "rera", "2bhk", "3bhk", "4bhk",
        "builder", "square feet", "sqft", "possession", "broker", "housing",
    ],
    "hospital": [
        "hospital", "clinic", "patient", "patients", "doctor", "doctors", "opd",
        "medical", "treatment", "medicines", "healthcare", "casualty", "emergency",
        "nursing", "pharmacy", "diagnostic", "pathology",
    ],
    "dealership": [
        "dealership", "dealer", "test drive", "car", "cars", "bike", "bikes",
        "vehicle", "vehicles", "showroom", "on-road", "ex-showroom", "automobile",
        "driving license", "scooter", "motor",
    ],
    "general_b2b": [
        "contract service", "contract services", "contract", "contracts", "contracting",
        "client", "clients", "client acquisition", "b2b", "business development",
        "lead generation", "sales outreach", "consulting", "consultancy", "vendor",
        "agency", "outsourcing", "service provider", "corporate", "rfp", "proposal",
        "retainer", "recruitment", "staffing", "it service", "it services", "software",
        "marketing", "partnership",
    ],
    "customer_support": [
        "customer support", "helpdesk", "technical support", "service desk",
        "troubleshooting", "complaint", "complaints", "ticketing", "refund",
        "issue resolution", "warranty", "maintenance request",
    ],
}


def normalize_industry_key(industry: Optional[str]) -> str:
    if not industry:
        return "general"
    norm = industry.lower().strip().replace(" ", "_").replace("&", "").replace("-", "_")
    if "coach" in norm or "tuition" in norm or "admissions" in norm or "educat" in norm:
        return "coaching"
    if "real" in norm or "estate" in norm or "property" in norm or "builder" in norm:
        return "real_estate"
    if "hosp" in norm or "clinic" in norm or "doctor" in norm or "health" in norm:
        return "hospital"
    if "car" in norm or "bike" in norm or "auto" in norm or "dealer" in norm or "vehic" in norm:
        return "dealership"
    if "b2b" in norm or "contract" in norm or "sales" in norm or "acquisition" in norm:
        return "general_b2b"
    if "support" in norm or "helpdesk" in norm:
        return "customer_support"
    return "general"


def classify_instruction_domain(instruction: str) -> Tuple[Optional[str], List[str]]:
    """
    Inspects customer instruction text to detect explicit business domain signals.
    Returns (detected_domain_key, matched_keywords).
    Supports English as well as Telugu / Hindi domain terms if transliterated or native script.
    """
    text_lower = instruction.lower()

    # Handle Telugu / multilingual keywords cleanly
    telugu_edu_terms = ["అడ్మిషన్", "కాలేజ్", "కోచింగ్", "విద్యార్థి", "ఫీజు", "బ్యాచ్"]
    if any(t in instruction for t in telugu_edu_terms):
        return "coaching", ["telugu_admissions"]

    telugu_hosp_terms = ["ఆసుపత్రి", "హాస్పిటల్", "డాక్టర్", "క్లినిక్", "పేషెంట్", "అపాయింట్మెంట్"]
    if any(t in instruction for t in telugu_hosp_terms):
        return "hospital", ["telugu_hospital"]

    telugu_re_terms = ["ప్రాపర్టీ", "రియల్ ఎస్టేట్", "ఫ్లాట్", "ఇల్లు", "సైట్ విజిట్"]
    if any(t in instruction for t in telugu_re_terms):
        return "real_estate", ["telugu_real_estate"]

    scores: Dict[str, List[str]] = {}
    for domain, keywords in DOMAIN_KEYWORDS.items():
        matched = []
        for kw in keywords:
            # Word-boundary aware match for short words, substring for multi-word phrases
            if " " in kw or len(kw) > 4:
                if kw in text_lower:
                    matched.append(kw)
            else:
                if re.search(rf"\b{re.escape(kw)}\b", text_lower):
                    matched.append(kw)
        if matched:
            scores[domain] = matched

    if not scores:
        return None, []

    # Rank by number of unique matched terms, breaking ties toward specific business intent
    best_domain = max(scores.keys(), key=lambda d: len(scores[d]))
    return best_domain, scores[best_domain]


def extract_agent_name(instruction: str, explicit_name: Optional[str] = None) -> str:
    """
    Resolves agent identity cleanly.
    Priority: Explicit customer-provided name -> Name pattern in instruction -> Neutral 'New AI Employee'.
    NEVER automatically defaults to Maya.
    """
    if explicit_name and explicit_name.strip():
        return explicit_name.strip()

    # Check if user explicitly asks to name the agent in instruction
    patterns = [
        r"(?:agent\s+name\s*(?:is|:)|named|call\s+(?:her|him|it|them)|name\s+(?:her|him|the\s+agent|it))\s+[\"']?([A-Za-z][A-Za-z0-9\s]{1,25})[\"']?",
    ]
    for pat in patterns:
        m = re.search(pat, instruction, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip().split()[0]
            # Avoid extracting common filler words as names
            if candidate.lower() not in {"a", "an", "the", "our", "my", "for", "to", "as", "ai", "maya"}:
                return candidate.capitalize()

    return "New AI Employee"


def infer_agent_role(instruction: str, domain_key: str) -> str:
    """
    Dynamically generates an accurate role based on customer instructions rather than forcing hardcoded options.
    """
    low = instruction.lower()
    if domain_key == "coaching" or "admissions" in low or "coaching" in low or "tuition" in low:
        if "receptionist" in low:
            return "AI Admissions Receptionist & Student Counselor"
        return "AI Admissions Coordinator & Student Counselor"
    if domain_key == "real_estate":
        return "AI Property Sales Representative & Site Visit Coordinator"
    if domain_key == "hospital":
        return "AI Patient Care Coordinator & OPD Appointment Desk"
    if domain_key == "dealership":
        return "AI Automotive Sales Consultant & Test Drive Coordinator"
    if "contract" in low and ("client" in low or "acquire" in low or "acquisition" in low):
        return "AI Client Acquisition & Contract Services Representative"
    if "b2b" in low and "sales" in low:
        return "AI B2B Sales & Outreach Specialist"
    if "business development" in low or "biz dev" in low:
        return "AI Business Development Specialist"
    if "lead generation" in low or "qualify leads" in low or "want clients" in low:
        return "AI Lead Generation & Client Acquisition Specialist"
    if "appointment" in low or "booking" in low or ("schedule" in low and ("visit" in low or "consultation" in low or "meeting" in low)):
        return "AI Appointment Scheduling & Consultation Specialist"
    if "support" in low or "helpdesk" in low or "complaints" in low:
        return "AI Customer Support & Resolution Representative"
    if "receptionist" in low or "front desk" in low or "front office" in low:
        return "AI Voice Receptionist & Front Office Assistant"

    tmpl = INDUSTRY_TEMPLATES.get(domain_key, INDUSTRY_TEMPLATES["general"])
    return tmpl["role"]


def generate_clarification_questions(instruction: str, domain_key: str) -> List[str]:
    """
    Detects brief or underspecified business descriptions and produces actionable clarification prompts
    without inventing missing facts.
    """
    words = instruction.strip().split()
    low = instruction.lower()
    questions: List[str] = []

    is_short = len(words) < 22 or len(instruction.strip()) < 110
    lacks_specific_service = not any(w in low for w in ["jee", "neet", "2bhk", "3bhk", "opd", "test drive", "tax", "cleaning", "security", "software", "staffing", "maintenance"])
    lacks_target_audience = not any(w in low for w in ["enterprise", "sme", "homebuyer", "patient", "student", "parent", "corporate", "b2b", "startup"])
    lacks_capture_goal = not any(w in low for w in ["collect", "capture", "book", "schedule", "transfer", "email", "budget", "timeline", "quote"])

    if is_short or (domain_key in ("general", "general_b2b") and (lacks_specific_service or lacks_target_audience)):
        if lacks_specific_service:
            questions.append("What specific services or contract capabilities does your company offer?")
        if lacks_target_audience:
            questions.append("Who are your ideal target clients or customer segments?")
        if lacks_capture_goal:
            questions.append("What primary outcome should the AI accomplish on each call (e.g., book a discovery meeting, request RFP details, schedule a callback)?")
        questions.append("What specific information should the AI collect from prospective clients before transferring or scheduling follow-up?")

    return questions


def build_never_do_rules(tmpl: Dict[str, Any]) -> str:
    """
    Constructs a clean, domain-accurate, deduplicated list of prohibitions for Section 13.
    Removes repeated human-identity rules and prevents cross-industry leakage.
    """
    rules: List[str] = [
        "NEVER pretend to be a human person or conceal being an AI assistant when asked",
    ]
    for r in tmpl.get("never_do", []):
        norm = r.strip()
        if not norm:
            continue
        # Skip duplicate human identity rules if already included
        if "pretend to be a human" in norm.lower() or "conceal being an ai" in norm.lower():
            continue
        if norm not in rules:
            rules.append(norm)

    universal_guards = [
        "NEVER borrow or extrapolate facts, pricing, or policies from another business or unrelated industry",
        "NEVER argue with or express frustration toward callers",
    ]
    for g in universal_guards:
        if g not in rules:
            rules.append(g)

    return " | ".join(rules)


def build_structured_14_sections(
    instruction: str,
    industry: str,
    primary_language: str,
    business_name: str,
    agent_name: str,
    role_title: str,
    allowed_switch_languages: List[str],
) -> Dict[str, str]:
    """Generates the 14 mandatory prompt sections cleanly, accurately, and deterministically."""
    tmpl = INDUSTRY_TEMPLATES.get(industry, INDUSTRY_TEMPLATES["general"])
    lang_name = LANGUAGE_NAMES_MAP.get(primary_language, primary_language)
    allowed_names = [LANGUAGE_NAMES_MAP.get(l, l) for l in allowed_switch_languages if l != primary_language]
    allowed_desc = ", ".join(allowed_names) if allowed_names else "none (single-language operation)"

    # Dynamic domain label if custom B2B / General
    domain_display = tmpl["name"]
    if industry == "general_b2b" and "contract" in instruction.lower():
        domain_display = "Contract Services & Client Acquisition"

    # Build lead capture fields dynamically
    lead_fields = list(tmpl["lead_fields"])
    if industry == "general_b2b" and "contract" in instruction.lower():
        lead_fields = [
            "Client / Contact Name",
            "Company / Organization Name",
            "Contract Service Scope & Requirements",
            "Phone Number",
            "Email Address (Optional)",
            "Preferred Consultation Window",
        ]

    # Build Section 3 primary objective tailored to customer guidance
    if industry in ("general", "general_b2b") and instruction.strip():
        primary_obj = (
            f"Fulfill the customer's stated business goal: '{instruction.strip()}'. "
            f"{tmpl['primary_objective']}"
        )
    else:
        primary_obj = f"{tmpl['primary_objective']} Specific customer guidance: '{instruction.strip()}'."

    sections = {
        "1_agent_identity": (
            f"You are {agent_name}, an autonomous {role_title} representing {business_name}. "
            "TRANSPARENT AI IDENTITY: You must NEVER pretend to be a human person or claim physical human presence. "
            "When asked 'Who are you?', 'Are you an AI?', or 'Am I speaking with a robot or a person?', state transparently "
            f"and politely that you are an AI assistant representing {business_name}."
        ),
        "2_business_and_industry": (
            f"{(business_name[0].upper() + business_name[1:]) if business_name.lower().startswith('our ') else business_name} operates in the {domain_display} domain. "
            "Your conversations must accurately reflect this specific business scope without referencing unrelated industries."
        ),
        "3_primary_objective": primary_obj,
        "4_allowed_responsibilities": "; ".join(tmpl["allowed_responsibilities"]),
        "5_conversation_style": (
            f"{tmpl['style']}. Keep spoken replies concise (1-2 sentences, under 30 words), "
            "natural, and easy to understand over a telephone call."
        ),
        "6_business_knowledge_requirements": tmpl["knowledge_domain"],
        "7_faq_and_answer_boundaries": (
            f"{tmpl['faq_boundaries']} If an inquiry cannot be verified from organization records, "
            "acknowledge the gap honestly and offer human representative follow-up."
        ),
        "8_required_lead_capture": (
            f"Capture relevant details naturally during the conversation: {', '.join(lead_fields)}. "
            "Always confirm the caller's contact number clearly before concluding."
        ),
        "9_conversation_workflow": (
            "1. Greet the caller warmly and state your AI assistant identity and business name. "
            "2. Listen carefully to understand their requirement or inquiry. "
            "3. Address questions strictly using verified business knowledge (flag unverified specifics for human follow-up). "
            "4. Collect required lead-capture and contact details naturally. "
            "5. Propose the clear next step (consultation, appointment, or specialist callback). "
            "6. Close the conversation politely."
        ),
        "10_callback_rules": (
            "When the caller requests a callback or needs detailed proposals/assistance outside verified records, "
            "confirm their contact phone number and preferred callback time window, confirm registration, and log the callback."
        ),
        "11_human_handoff_rules": (
            "If the caller explicitly requests to speak with a human representative, expresses persistent dissatisfaction, "
            "or raises complex/sensitive matters outside automated boundaries, initiate human handoff immediately without argument."
        ),
        "12_language_policy": (
            f"PRIMARY RESPONSE LANGUAGE: You MUST respond by default in {lang_name} ({primary_language}). "
            f"STRICT LANGUAGE LOCK: Even if the caller asks questions in another language, continue responding in {lang_name}. "
            f"EXPLICIT SWITCH ONLY: Switch languages ONLY when the caller explicitly requests it (e.g., 'Please speak in English'), "
            f"and ONLY to one of these permitted languages: {allowed_desc}. Switched language persists for that call only; new calls reset to {lang_name}."
        ),
        "13_never_do": build_never_do_rules(tmpl),
        "14_closing_behavior": (
            f"Thank the caller for contacting {business_name}, confirm next steps briefly if any were scheduled, "
            "wish them a great day, and deliver a warm goodbye."
        ),
    }
    return sections


def assemble_prompt_text(sections: Dict[str, str]) -> str:
    """Renders 14 structured sections into clean formatted markdown text."""
    lines = [
        f"### 1. AGENT IDENTITY AND ROLE\n{sections['1_agent_identity']}\n",
        f"### 2. BUSINESS AND INDUSTRY\n{sections['2_business_and_industry']}\n",
        f"### 3. PRIMARY OBJECTIVE\n{sections['3_primary_objective']}\n",
        f"### 4. ALLOWED RESPONSIBILITIES\n{sections['4_allowed_responsibilities']}\n",
        f"### 5. CONVERSATION STYLE AND PERSONALITY\n{sections['5_conversation_style']}\n",
        f"### 6. BUSINESS KNOWLEDGE REQUIREMENTS\n{sections['6_business_knowledge_requirements']}\n",
        f"### 7. FREQUENTLY ASKED QUESTIONS AND ANSWER BOUNDARIES\n{sections['7_faq_and_answer_boundaries']}\n",
        f"### 8. REQUIRED LEAD-CAPTURE FIELDS\n{sections['8_required_lead_capture']}\n",
        f"### 9. CONVERSATION WORKFLOW\n{sections['9_conversation_workflow']}\n",
        f"### 10. CALLBACK RULES\n{sections['10_callback_rules']}\n",
        f"### 11. HUMAN HANDOFF RULES\n{sections['11_human_handoff_rules']}\n",
        f"### 12. LANGUAGE POLICY\n{sections['12_language_policy']}\n",
        f"### 13. THINGS THE AGENT MUST NEVER DO\n{sections['13_never_do']}\n",
        f"### 14. CONVERSATION CLOSING BEHAVIOR\n{sections['14_closing_behavior']}\n",
    ]
    return "\n".join(lines)


async def generate_agent_prompt(
    instruction: str,
    industry: Optional[str] = None,
    primary_language: Optional[str] = "en-IN",
    allowed_switch_languages: Optional[List[str]] = None,
    business_name: Optional[str] = None,
    agent_name: Optional[str] = None,
    force_industry_template: Optional[bool] = False,
) -> Dict[str, Any]:
    """
    Main entry point for generating an autonomous AI agent prompt with priority-based domain resolution:
    1. Explicit customer description (instruction).
    2. Explicitly selected industry template.
    3. Existing organization settings (business_name).
    4. Generic default template ('general').
    """
    requested_template_key = normalize_industry_key(industry) if industry else "general"
    detected_domain, matched_keywords = classify_instruction_domain(instruction)

    conflict_warning: Optional[str] = None
    effective_industry_key = requested_template_key

    # Resolve template priority & detect mismatches
    if detected_domain and detected_domain != requested_template_key:
        # Check if template was explicitly something specific (not general)
        is_explicit_specific_template = bool(industry and requested_template_key != "general")
        if is_explicit_specific_template:
            if not force_industry_template:
                detected_label = INDUSTRY_TEMPLATES.get(detected_domain, {}).get("name", detected_domain)
                selected_label = INDUSTRY_TEMPLATES.get(requested_template_key, {}).get("name", requested_template_key)
                conflict_warning = (
                    f"Your instructions describe '{detected_label}' (matched: {', '.join(matched_keywords[:3])}), "
                    f"which conflicts with the selected '{selected_label}' template. "
                    "Prioritizing your custom business description. You can confirm this choice or switch templates."
                )
                effective_industry_key = detected_domain
            else:
                # Caller explicitly confirmed forcing the selected template
                effective_industry_key = requested_template_key
        else:
            # Template was general or omitted -> seamlessly use detected domain (e.g., general -> general_b2b)
            effective_industry_key = detected_domain

    tmpl = INDUSTRY_TEMPLATES.get(effective_industry_key, INDUSTRY_TEMPLATES["general"])

    p_lang = primary_language or "en-IN"
    effective_agent_name = extract_agent_name(instruction, explicit_name=agent_name)
    inferred_role = infer_agent_role(instruction, effective_industry_key)

    # Neutral business placeholder rather than assuming Coaching & Tuition
    if business_name and business_name.strip():
        effective_biz_name = business_name.strip()
    elif effective_industry_key == "general_b2b" and "contract" in instruction.lower():
        effective_biz_name = "our Contract Services organization"
    else:
        effective_biz_name = f"our {tmpl['name']} desk"

    if allowed_switch_languages is None:
        if p_lang == "te-IN":
            allowed_switch_languages = ["en-IN", "hi-IN"]
        elif p_lang == "hi-IN":
            allowed_switch_languages = ["en-IN", "te-IN"]
        else:
            allowed_switch_languages = ["hi-IN", "te-IN"]

    # Pick compatible voice matching primary language
    compatible = get_compatible_voices(p_lang)
    if p_lang.startswith("te"):
        recommended_voice_id = tmpl.get("default_voice_te", "neha")
    elif p_lang.startswith("hi"):
        recommended_voice_id = tmpl.get("default_voice_hi", "shubh")
    else:
        recommended_voice_id = tmpl.get("default_voice_en", "ishita")

    if compatible and not any(v["id"] == recommended_voice_id for v in compatible):
        recommended_voice_id = compatible[0]["id"]

    # Build deterministic 14 sections
    sections = build_structured_14_sections(
        instruction=instruction,
        industry=effective_industry_key,
        primary_language=p_lang,
        business_name=effective_biz_name,
        agent_name=effective_agent_name,
        role_title=inferred_role,
        allowed_switch_languages=allowed_switch_languages,
    )

    clarification_questions = generate_clarification_questions(instruction, effective_industry_key)

    # Optional: Groq LLM enrichment respecting strict domain & deduplication boundaries
    groq_key = os.getenv("GROQ_API_KEY") or getattr(settings, "GROQ_API_KEY", "")
    self_hosted = settings.SELF_HOSTED_LLM_URL.rstrip("/")
    if self_hosted or (groq_key and groq_key.strip()):
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                sys_instruct = (
                    "You are an expert prompt engineer for Callwise AI Voice Agents. "
                    "Polish the provided 14-section agent instructions while STRICTLY adhering to:\n"
                    "1. Preserve all 14 numbered markdown section headers (### 1. ... to ### 14. ...) accurately.\n"
                    "2. Stay 100% faithful to the customer's actual business domain and requirements. Do NOT inject coaching, school admissions, or unrelated industry jargon unless the business is genuinely in education.\n"
                    "3. Preserve the neutral or customer-specified agent identity (NEVER substitute 'Maya' unless requested).\n"
                    "4. Preserve transparent AI identity without repeating the same prohibition twice in Section 13.\n"
                    "5. Keep `[Requires Configuration: ...]` markers intact for missing company facts; NEVER invent pricing, service catalogs, or policies.\n"
                    "6. Preserve the strict response language lock policy cleanly.\n"
                    "Return ONLY the formatted 14-section markdown text."
                )
                user_msg = (
                    f"Business Scope: {effective_biz_name}\n"
                    f"Agent Name: {effective_agent_name}\n"
                    f"Agent Role: {inferred_role}\n"
                    f"Industry Domain: {tmpl['name']}\n"
                    f"Primary Language: {p_lang}\n"
                    f"Customer Instruction: {instruction}\n\n"
                    f"Base 14 Sections:\n{assemble_prompt_text(sections)}"
                )
                resp = await client.post(
                    f"{self_hosted or 'https://api.groq.com/openai/v1'}/chat/completions",
                    headers={"Authorization": f"Bearer {'self-hosted' if self_hosted else groq_key.strip()}",
                             "Content-Type": "application/json"},
                    json={
                        "model": (settings.SELF_HOSTED_LLM_MODEL if self_hosted
                                  else getattr(settings, "GROQ_MODEL", "llama-3.3-70b-versatile")),
                        "temperature": 0.15,
                        "messages": [
                            {"role": "system", "content": sys_instruct},
                            {"role": "user", "content": user_msg},
                        ],
                    },
                )
                if resp.status_code == 200:
                    resp_json = resp.json()
                    enriched_text = resp_json["choices"][0]["message"]["content"].strip()
                    if "### 1." in enriched_text and "### 14." in enriched_text:
                        return {
                            "system_prompt": enriched_text,
                            "sections": sections,
                            "recommended_voice_id": recommended_voice_id,
                            "primary_language": p_lang,
                            "allowed_switch_languages": allowed_switch_languages,
                            "original_instruction": instruction,
                            "industry_template": effective_industry_key,
                            "inferred_role": inferred_role,
                            "detected_industry": detected_domain or effective_industry_key,
                            "template_conflict_warning": conflict_warning,
                            "clarification_questions": clarification_questions,
                            "agent_name": effective_agent_name,
                        }
        except Exception as e:
            logger.warning(f"[PromptGenerator] Groq enrichment skipped ({e}); returning deterministic 14 sections.")

    prompt_text = assemble_prompt_text(sections)
    return {
        "system_prompt": prompt_text,
        "sections": sections,
        "recommended_voice_id": recommended_voice_id,
        "primary_language": p_lang,
        "allowed_switch_languages": allowed_switch_languages,
        "original_instruction": instruction,
        "industry_template": effective_industry_key,
        "inferred_role": inferred_role,
        "detected_industry": detected_domain or effective_industry_key,
        "template_conflict_warning": conflict_warning,
        "clarification_questions": clarification_questions,
        "agent_name": effective_agent_name,
    }
