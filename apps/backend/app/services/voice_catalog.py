"""
Edu-Voice-Ai — Authoritative Server Voice Catalog & Preview Synthesis Service.
Supported by Sarvam AI Bulbul:v3 provider (37 verified native personas).
"""

import base64
import hashlib
import io
import re
import os
import wave
from typing import Any, Dict, List, Optional, Tuple
import httpx
import numpy as np

from app.core.config import settings
from app.core.exceptions import AppException, ConfigurationException, NotFoundException
from app.core.logging import logger


# Class-level LRU / memory cache for synthesized voice preview samples:
# Key: SHA-256 of (provider, model, voice_id, language, sample_text, pace, include_ambience)
# Value: (audio_base64: str, duration_seconds: float)
_PREVIEW_CACHE: Dict[str, Tuple[str, float]] = {}

# Authoritative catalog of the 37 native personas supported by Sarvam AI Bulbul:v3
SARVAM_BULBUL_V3_VOICES: List[Dict[str, Any]] = [
    {
        "id": "ishita",
        "name": "Ishita",
        "gender": "Female",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN", "kn-IN"],
        "accent": "Pan-Indian Corporate Neutral",
        "tone": "Warm & Reassuring",
        "sample_text": "Hello! Welcome to our admissions and student support desk. How may I assist you today?",
        "latency_ms": 115,
        "tag": "Primary English",
        "recommended_for": "General Admissions & Campus Helpline",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "neha",
        "name": "Neha",
        "gender": "Female",
        "language": "te-IN",
        "supported_languages": ["te-IN", "en-IN", "hi-IN"],
        "accent": "Coastal Andhra & Telangana",
        "tone": "Conversational Friendly",
        "sample_text": "నమస్కారం! మా అడ్మిషన్ల హెల్ప్‌లైన్‌కు స్వాగతం. మీ ప్రశ్నలకు సమాధానం ఇవ్వడానికి నేను సిద్ధంగా ఉన్నాను.",
        "latency_ms": 118,
        "tag": "Primary Telugu",
        "recommended_for": "South India Regional Desk & Counseling",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "pooja",
        "name": "Pooja",
        "gender": "Female",
        "language": "te-IN",
        "supported_languages": ["te-IN", "hi-IN", "en-IN"],
        "accent": "Expressive Regional Counselor",
        "tone": "Clear & Engaging",
        "sample_text": "నమస్కారం! నేను స్వరం అడ్మిషన్స్ కౌన్సిలర్ పూజను. మీకు ఏ కోర్సు లేదా ఫీజు వివరాలు కావాలి?",
        "latency_ms": 120,
        "tag": "Telugu Counselor",
        "recommended_for": "Academic Advising & Course Inquiries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "ritu",
        "name": "Ritu",
        "gender": "Female",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Neutral North Indian Hindi",
        "tone": "Warm & Professional",
        "sample_text": "नमस्ते! हमारे प्रवेश परामर्श केंद्र में आपका स्वागत है। मैं आपकी क्या सहायता कर सकती हूँ?",
        "latency_ms": 112,
        "tag": "Primary Hindi",
        "recommended_for": "North India Admissions & Parent Enquiries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "priya",
        "name": "Priya",
        "gender": "Female",
        "language": "ta-IN",
        "supported_languages": ["ta-IN", "en-IN"],
        "accent": "Standard Chennai Tamil",
        "tone": "Professional Executive",
        "sample_text": "வணக்கம்! எங்கள் சேர்க்கை உதவி மையத்திற்கு வரவேற்கிறோம். நான் உங்களுக்கு எவ்வாறு உதவ முடியும்?",
        "latency_ms": 125,
        "tag": "Primary Tamil",
        "recommended_for": "Tamil Nadu Campus Advising & Support",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "kavitha",
        "name": "Kavitha",
        "gender": "Female",
        "language": "te-IN",
        "supported_languages": ["te-IN", "en-IN"],
        "accent": "Formal Andhra & Telangana",
        "tone": "Warm & Reassuring",
        "sample_text": "నమస్కారం అండి! మీరు కోర్సు వివరాల గురించి అడిగారు కదా. పూర్తి వివరాలు ఇప్పుడు చెప్పుకుందామా?",
        "latency_ms": 116,
        "tag": "Telugu Executive",
        "recommended_for": "Executive Admissions & VIP Enquiries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "simran",
        "name": "Simran",
        "gender": "Female",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Dynamic Corporate Indian English",
        "tone": "Confident & Friendly",
        "sample_text": "Hi there! I am Simran, your AI admissions advisor. Which degree program are you exploring?",
        "latency_ms": 114,
        "tag": "Corporate English",
        "recommended_for": "Tech Programs & International Desk",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "shubh",
        "name": "Shubh",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Corporate Executive Hindi",
        "tone": "Professional & Direct",
        "sample_text": "नमस्ते! मैं आपका प्रवेश सलाहकार हूँ। आज मैं आपकी क्या सहायता कर सकता हूँ?",
        "latency_ms": 115,
        "tag": "Primary Male Hindi",
        "recommended_for": "Executive Inquiries & Placement Cell",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "aditya",
        "name": "Aditya",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Young Corporate Professional",
        "tone": "Warm & Articulate",
        "sample_text": "Hello! Welcome to our campus admissions office. Feel free to ask about our undergraduate courses.",
        "latency_ms": 119,
        "tag": "Corporate Male",
        "recommended_for": "Engineering & Business Admissions",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "kavya",
        "name": "Kavya",
        "gender": "Female",
        "language": "ml-IN",
        "supported_languages": ["ml-IN", "en-IN", "hi-IN"],
        "accent": "Soft & Articulate Kerala Malayalam",
        "tone": "Patient & Gentle",
        "sample_text": "നമസ്കാരം! ഞങ്ങളുടെ കോളേജ് അഡ്മിഷൻ ഹെൽപ്പ്‌ലൈനിലേക്ക് സ്വാഗതം. ഞാൻ എങ്ങനെ സഹായിക്കണം?",
        "latency_ms": 122,
        "tag": "Primary Malayalam",
        "recommended_for": "Kerala Student Advisory",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "roopa",
        "name": "Roopa",
        "gender": "Female",
        "language": "kn-IN",
        "supported_languages": ["kn-IN", "hi-IN", "en-IN"],
        "accent": "Standard Bengaluru Kannada",
        "tone": "Polite & Conversational",
        "sample_text": "ನಮಸ್ಕಾರ! ನಮ್ಮ ಪ್ರವೇಶ ಕೇಂದ್ರಕ್ಕೆ ಸ್ವಾಗತ. ನಾನು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಬಹುದು?",
        "latency_ms": 120,
        "tag": "Primary Kannada",
        "recommended_for": "Karnataka Admissions & Counseling",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "shreya",
        "name": "Shreya",
        "gender": "Female",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Contemporary Urban Hindi",
        "tone": "Melodious & Welcoming",
        "sample_text": "नमस्ते! कॉलेज और हॉस्टल संबंधी किसी भी सवाल के लिए मैं हमेशा उपलब्ध हूँ।",
        "latency_ms": 116,
        "tag": "Expressive Female",
        "recommended_for": "Student Welfare & Hostel Inquiries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "rahul",
        "name": "Rahul",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Conversational Direct Hindi",
        "tone": "Energetic & Helpful",
        "sample_text": "नमस्ते! कॉलेज में एडमिशन और स्कॉलरशिप की पूरी जानकारी के लिए मुझसे पूछिए।",
        "latency_ms": 114,
        "tag": "Conversational Male",
        "recommended_for": "General Student Enquiries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "rohan",
        "name": "Rohan",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Modern Indian English",
        "tone": "Clear & Tech-Savvy",
        "sample_text": "Hi! Thanks for reaching out. Let's find the best program suited for your career aspirations.",
        "latency_ms": 117,
        "tag": "Tech Campus Advisor",
        "recommended_for": "Technology & Science Programs",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "dev",
        "name": "Dev",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Calm Executive Neutral",
        "tone": "Reassuring & Grounded",
        "sample_text": "Hello! I am Dev from student relations. How may I assist you with your application?",
        "latency_ms": 118,
        "tag": "Calm Executive",
        "recommended_for": "Parent Relations & Administration",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "amit",
        "name": "Amit",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Authoritative Academic Hindi",
        "tone": "Dignified & Knowledgeable",
        "sample_text": "नमस्ते! विश्वविद्यालय प्रवेश परीक्षा और पात्रता की सभी जानकारी यहाँ उपलब्ध है।",
        "latency_ms": 119,
        "tag": "Academic Counselor",
        "recommended_for": "Postgraduate & Research Inquiries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "ashutosh",
        "name": "Ashutosh",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN"],
        "accent": "Traditional Respectful Hindi",
        "tone": "Courteous & Formal",
        "sample_text": "नमस्कार! हमारे संस्थान में आपका हार्दिक स्वागत है। बताएं मैं किस प्रकार सहायक हो सकता हूँ?",
        "latency_ms": 121,
        "tag": "Formal Counselor",
        "recommended_for": "Senior Parent Advisory & Chancellor Desk",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "ratan",
        "name": "Ratan",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Mature Advisory Tone",
        "tone": "Experienced & Patient",
        "sample_text": "नमस्ते! सही करियर और उपयुक्त कोर्स चुनने में मैं आपकी पूरी मदद करूँगा।",
        "latency_ms": 123,
        "tag": "Senior Advisor",
        "recommended_for": "Career Guidance & Counseling",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "varun",
        "name": "Varun",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Youthful Indian English",
        "tone": "Casual & Approachable",
        "sample_text": "Hey! Welcome to Callwise AI campus helpline. Ask me anything about our campus facilities.",
        "latency_ms": 115,
        "tag": "Youthful Advisor",
        "recommended_for": "Student Union & Extracurriculars",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "manan",
        "name": "Manan",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Analytical Corporate",
        "tone": "Structured & Precise",
        "sample_text": "Hello! Let us review the semester schedule, fee breakdown, and scholarship criteria.",
        "latency_ms": 118,
        "tag": "Analytical Advisor",
        "recommended_for": "Finance & Scholarships",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "sumit",
        "name": "Sumit",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN"],
        "accent": "Friendly Everyday Hindi",
        "tone": "Helpful & Practical",
        "sample_text": "नमस्ते! कॉलेज एडमिशन से जुड़ा कोई भी सवाल बेझिझक पूछें।",
        "latency_ms": 113,
        "tag": "Practical Advisor",
        "recommended_for": "General Support & FAQs",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "kabir",
        "name": "Kabir",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Dynamic Executive English",
        "tone": "Engaging & Confident",
        "sample_text": "Hello! Great to connect with you. Let me share all the essential admission details.",
        "latency_ms": 116,
        "tag": "Dynamic Advisor",
        "recommended_for": "Prospective Student Outreach",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "aayan",
        "name": "Aayan",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Modern Fast-Paced Neutral",
        "tone": "Efficient & Crisp",
        "sample_text": "Hi! I am here to assist with application deadlines, eligibility, and document submission.",
        "latency_ms": 114,
        "tag": "Modern Advisor",
        "recommended_for": "Application Status & Verification",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "advait",
        "name": "Advait",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Thoughtful Reassuring Hindi",
        "tone": "Empathetic & Attentive",
        "sample_text": "नमस्ते! आपके उज्ज्वल भविष्य के लिए सबसे उपयुक्त पाठ्यक्रम चुनने में हम सहायता करेंगे।",
        "latency_ms": 117,
        "tag": "Thoughtful Advisor",
        "recommended_for": "Personal Counseling & Admissions",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "anand",
        "name": "Anand",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN", "pa-IN"],
        "accent": "Warm Northern Neutral",
        "tone": "Encouraging & Clear",
        "sample_text": "Hello! Welcome to our educational portal. What degree or diploma interests you today?",
        "latency_ms": 118,
        "tag": "Encouraging Advisor",
        "recommended_for": "Degree & Diploma Inquiries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "tanya",
        "name": "Tanya",
        "gender": "Female",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Bright Welcoming English",
        "tone": "Cheerful & Articulate",
        "sample_text": "Hi! So glad you called. Let us get all your college admission questions answered right away.",
        "latency_ms": 115,
        "tag": "Welcoming Advisor",
        "recommended_for": "Front Desk & Reception",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "tarun",
        "name": "Tarun",
        "gender": "Male",
        "language": "te-IN",
        "supported_languages": ["te-IN", "hi-IN", "en-IN"],
        "accent": "Telugu & South Regional",
        "tone": "Confident & Clear",
        "sample_text": "నమస్కారం! అడ్మిషన్ల వివరాల కోసం నేను మీకు సహాయం చేస్తాను. చెప్పండి.",
        "latency_ms": 117,
        "tag": "Telugu Male",
        "recommended_for": "Telangana & Andhra Regional Support",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "sunny",
        "name": "Sunny",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Upbeat Modern English",
        "tone": "Energetic & Approachable",
        "sample_text": "Hey! Looking to join our institution this season? Feel free to ask about any course.",
        "latency_ms": 114,
        "tag": "Upbeat Advisor",
        "recommended_for": "Open House & Orientation Desk",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "mani",
        "name": "Mani",
        "gender": "Male",
        "language": "ta-IN",
        "supported_languages": ["ta-IN", "te-IN", "hi-IN"],
        "accent": "Clear South Indian Tamil",
        "tone": "Direct & Respectful",
        "sample_text": "வணக்கம்! கல்லூரி சேர்க்கை விவரங்களை அறிய வரவேற்கிறோம். சொல்லுங்கள்.",
        "latency_ms": 119,
        "tag": "Tamil Male",
        "recommended_for": "Tamil Nadu Student Support",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "gokul",
        "name": "Gokul",
        "gender": "Male",
        "language": "ta-IN",
        "supported_languages": ["ta-IN", "ml-IN"],
        "accent": "Southern Regional Tamil",
        "tone": "Warm & Attentive",
        "sample_text": "வணக்கம்! உங்களுக்கு தேவையான அனைத்து கல்லூரி தகவல்களையும் தருகிறேன்.",
        "latency_ms": 121,
        "tag": "Southern Advisor",
        "recommended_for": "Coimbatore & Southern Regional Desk",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "vijay",
        "name": "Vijay",
        "gender": "Male",
        "language": "ta-IN",
        "supported_languages": ["ta-IN", "en-IN"],
        "accent": "Executive Chennai Tamil & English",
        "tone": "Clear & Polished",
        "sample_text": "Hello! I am Vijay from admissions relations. How may I assist you today?",
        "latency_ms": 118,
        "tag": "Executive Advisor",
        "recommended_for": "Executive Programs & Placement",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "shruti",
        "name": "Shruti",
        "gender": "Female",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Polite Articulate Hindi",
        "tone": "Corporate & Courteous",
        "sample_text": "नमस्ते! हमारी संस्था की प्रवेश हेल्पलाइन पर आपका स्वागत है।",
        "latency_ms": 115,
        "tag": "Corporate Polite",
        "recommended_for": "Institutional Reception & Info Desk",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "suhani",
        "name": "Suhani",
        "gender": "Female",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Gentle Neutral English",
        "tone": "Reassuring & Patient",
        "sample_text": "Hello! I am here to guide you through every step of your application process.",
        "latency_ms": 116,
        "tag": "Gentle Advisor",
        "recommended_for": "New Applicants & Guidance",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "mohit",
        "name": "Mohit",
        "gender": "Male",
        "language": "hi-IN",
        "supported_languages": ["hi-IN", "en-IN"],
        "accent": "Approachable Urban Hindi",
        "tone": "Friendly & Solution-Oriented",
        "sample_text": "नमस्ते! कोर्स फीस, सीट उपलब्धता और स्कॉलरशिप के बारे में मुझसे पूछिए।",
        "latency_ms": 114,
        "tag": "Approachable Advisor",
        "recommended_for": "Seat Allocation & Fee Queries",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "rehan",
        "name": "Rehan",
        "gender": "Male",
        "language": "en-IN",
        "supported_languages": ["en-IN", "hi-IN"],
        "accent": "Crisp Modern Indian English",
        "tone": "Efficient & Accurate",
        "sample_text": "Hi! Let us quickly check the eligibility criteria and key dates for your chosen program.",
        "latency_ms": 115,
        "tag": "Efficient Advisor",
        "recommended_for": "Admissions Screening & Eligibility",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "soham",
        "name": "Soham",
        "gender": "Male",
        "language": "mr-IN",
        "supported_languages": ["mr-IN", "hi-IN", "en-IN"],
        "accent": "Warm Maharashtra Marathi",
        "tone": "Dedicated & Polite",
        "sample_text": "नमस्कार! आमच्या महाविद्यालयाच्या प्रवेश प्रक्रियेबद्दल सर्व माहिती मी तुम्हाला देईन.",
        "latency_ms": 120,
        "tag": "Primary Marathi Male",
        "recommended_for": "Maharashtra Regional Admissions",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
    {
        "id": "rupali",
        "name": "Rupali",
        "gender": "Female",
        "language": "mr-IN",
        "supported_languages": ["mr-IN", "hi-IN", "en-IN"],
        "accent": "Polite Pune Marathi",
        "tone": "Professional & Welcoming",
        "sample_text": "नमस्कार! आमच्या शैक्षणिक केंद्रात आपले सहर्ष स्वागत आहे. मी आपल्याला कशी मदत करू शकते?",
        "latency_ms": 118,
        "tag": "Primary Marathi Female",
        "recommended_for": "Pune & Mumbai Academic Support",
        "provider": "sarvam",
        "model": "bulbul:v3",
        "ready_for_telephony": True,
        "supports_ambience": True,
    },
]

# Fast lookup dictionary
SARVAM_VOICES_BY_ID = {v["id"].lower(): v for v in SARVAM_BULBUL_V3_VOICES}


def get_sarvam_api_key() -> str:
    """Retrieves Sarvam API key strictly from environment configuration."""
    key = os.getenv("SARVAM_API_KEY") or getattr(settings, "SARVAM_API_KEY", "")
    return key.strip() if key else ""


def is_valid_voice_id(voice_id: str) -> bool:
    """Verifies whether voice_id belongs to the authoritative Bulbul:v3 catalog."""
    if not voice_id:
        return False
    return voice_id.lower().strip() in SARVAM_VOICES_BY_ID


def get_compatible_voices(language_code: str) -> List[Dict[str, Any]]:
    """Return all Sarvam Bulbul:v3 voices that support the given language."""
    base_lang = (language_code or "en-IN").lower().strip()
    return [
        v for v in SARVAM_BULBUL_V3_VOICES
        if (v.get("language") or "").lower() == base_lang
        or base_lang in [l.lower() for l in v.get("supported_languages", [])]
    ]


def is_voice_compatible_with_language(voice_id: str, language_code: str) -> bool:
    """Check if the given voice supports the requested language."""
    voice = get_voice_by_id(voice_id)
    if not voice:
        return False
    base_lang = (language_code or "en-IN").lower().strip()
    if (voice.get("language") or "").lower() == base_lang:
        return True
    return base_lang in [l.lower() for l in voice.get("supported_languages", [])]


def get_voice_by_id(voice_id: str) -> Optional[Dict[str, Any]]:
    """Returns canonical metadata for a verified voice ID."""
    if not voice_id:
        return None
    return SARVAM_VOICES_BY_ID.get(voice_id.lower().strip())


def get_voice_catalog(current_voice_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Returns the complete server-managed catalog of 37 native Sarvam AI Bulbul:v3 voices.
    Marks is_active=True for the item matching the agent's configured voice_id.
    """
    norm_current = (current_voice_id or "ishita").lower().strip()
    # If the database has an older alias like qwen3, default to ishita
    if norm_current not in SARVAM_VOICES_BY_ID:
        norm_current = "ishita"

    catalog: List[Dict[str, Any]] = []
    for item in SARVAM_BULBUL_V3_VOICES:
        entry = dict(item)
        entry["is_active"] = (entry["id"].lower() == norm_current)
        catalog.append(entry)
    return catalog


def _mix_ambience_into_wav(wav_bytes: bytes, gain_db: float = -36.0) -> bytes:
    """
    Mixes subtle room tone into WAV audio at the specified gain (default -36 dBFS).
    Uses backend assets/ambience/ac.wav (or natural_office.wav) if present.
    """
    try:
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        asset_candidates = [
            os.path.join(base_dir, "assets", "ambience", "natural_office.wav"),
            os.path.join(base_dir, "assets", "ambience", "ac.wav"),
        ]
        asset_path = next((p for p in asset_candidates if os.path.exists(p)), None)
        if not asset_path:
            return wav_bytes

        # Read speech WAV
        buf = io.BytesIO(wav_bytes)
        with wave.open(buf, "rb") as speech_wav:
            sr = speech_wav.getframerate()
            n_frames = speech_wav.getnframes()
            channels = speech_wav.getnchannels()
            sampwidth = speech_wav.getsampwidth()
            speech_raw = speech_wav.readframes(n_frames)

        # Read ambience WAV
        with wave.open(asset_path, "rb") as amb_wav:
            amb_sr = amb_wav.getframerate()
            amb_n = amb_wav.getnframes()
            amb_raw = amb_wav.readframes(amb_n)

        # Convert to int16 numpy arrays
        speech_samples = np.frombuffer(speech_raw, dtype=np.int16).astype(np.float32) / 32768.0
        amb_samples = np.frombuffer(amb_raw, dtype=np.int16).astype(np.float32) / 32768.0

        if len(amb_samples) == 0:
            return wav_bytes

        # Linear gain multiplier for ambience
        lin_gain = 10.0 ** (gain_db / 20.0)

        # Loop ambience to cover speech duration
        repeats = int(np.ceil(len(speech_samples) / len(amb_samples))) + 1
        looped_amb = np.tile(amb_samples, repeats)[: len(speech_samples)]

        # Duck ambience during speech by an additional -9 dB
        duck_gain = lin_gain * 0.35
        mixed = speech_samples + (looped_amb * duck_gain)

        # Prevent digital clipping with soft limiter
        peak = float(np.max(np.abs(mixed)))
        if peak > 0.96:
            threshold = 0.90
            excess = np.maximum(0.0, np.abs(mixed) - threshold)
            compressed = threshold + 0.09 * np.tanh(excess / 0.15)
            mixed = np.sign(mixed) * np.where(np.abs(mixed) > threshold, compressed, np.abs(mixed))

        int16_out = (np.clip(mixed, -1.0, 1.0) * 32767.0).astype(np.int16)

        out_buf = io.BytesIO()
        with wave.open(out_buf, "wb") as out_wav:
            out_wav.setnchannels(channels)
            out_wav.setsampwidth(sampwidth)
            out_wav.setframerate(sr)
            out_wav.writeframes(int16_out.tobytes())
        return out_buf.getvalue()
    except Exception as e:
        logger.warning(f"[VoicePreview] Ambience mixing failed: {e}; returning clean speech audio.")
        return wav_bytes


# bulbul:v3 voice adjustments (docs.sarvam.ai bulbul-v3-best-practices). Same limits as
# jarvis-voice-engine app/tts/agent_voice.py. temperature = "expressiveness".
# temperature ("expressiveness") was dropped 16 Dec: no repeatable audible difference.
VOICE_ADJUST_LIMITS = {"pitch": (-0.5, 0.5), "loudness": (0.3, 2.0)}
VOICE_ADJUST_DEFAULTS = {"pitch": 0.0, "loudness": 1.0, "temperature": 0.6}


def clamp_voice_adjustment(key: str, value: Any) -> Optional[float]:
    """Clamps one adjustment to its bulbul:v3 range; None for missing or junk values."""
    if value is None or key not in VOICE_ADJUST_LIMITS:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:
        return None
    lo, hi = VOICE_ADJUST_LIMITS[key]
    return round(max(lo, min(hi, v)), 2)


def merge_voice_adjustments(previous: Optional[Dict[str, Any]], **incoming: Any) -> Dict[str, float]:
    """Adjustments to store on agent_voice: new values win, missing ones keep the old value."""
    out: Dict[str, float] = {}
    prev = previous if isinstance(previous, dict) else {}
    for key in VOICE_ADJUST_LIMITS:
        val = clamp_voice_adjustment(key, incoming.get(key))
        if val is None:
            val = clamp_voice_adjustment(key, prev.get(key))
        if val is not None:
            out[key] = val
    return out


async def synthesize_preview_audio(
    text: str,
    voice_id: str = "ishita",
    language_code: Optional[str] = None,
    pace: float = 1.0,
    include_ambience: bool = False,
    ambient_profile: str = "natural_office",
    pitch: Optional[float] = None,
    loudness: Optional[float] = None,
    temperature: Optional[float] = None,
) -> Tuple[str, float, bool]:
    """
    Synthesizes genuine TTS audio using Sarvam AI Bulbul:v3 model.
    Caches results by SHA-256 key to eliminate redundant upstream calls.
    Returns (audio_base64: str, duration_seconds: float, is_cached: bool).
    """
    voice_entry = get_voice_by_id(voice_id)
    resolved_voice_id = voice_entry["id"] if voice_entry else "ishita"
    resolved_lang = language_code or (voice_entry["language"] if voice_entry else "en-IN")
    clean_text = text.strip() if text else "Hello! Welcome to our campus admissions office."

    # Cache key computation
    adj = {k: clamp_voice_adjustment(k, v) for k, v in (("pitch", pitch), ("loudness", loudness))}
    adj_pitch = adj["pitch"] if adj["pitch"] is not None else VOICE_ADJUST_DEFAULTS["pitch"]
    adj_loud = adj["loudness"] if adj["loudness"] is not None else VOICE_ADJUST_DEFAULTS["loudness"]
    cache_str = (
        f"sarvam:bulbul:v3:{resolved_voice_id}:{resolved_lang}:{pace:.2f}:{adj_pitch:.2f}:{adj_loud:.2f}:"
        f"{include_ambience}:{ambient_profile}:{clean_text}"
    )
    cache_hash = hashlib.sha256(cache_str.encode("utf-8")).hexdigest()

    if cache_hash in _PREVIEW_CACHE:
        b64_aud, dur = _PREVIEW_CACHE[cache_hash]
        return b64_aud, dur, True

    sarvam_key = get_sarvam_api_key()
    if not sarvam_key:
        raise ConfigurationException(
            message="Sarvam TTS integration is not configured. Missing SARVAM_API_KEY in environment configuration.",
            details={"service": "sarvam_tts"},
        )

    url = "https://api.sarvam.ai/text-to-speech"
    headers = {
        "api-subscription-key": sarvam_key,
        "Content-Type": "application/json",
    }
    payload = {
        "inputs": [clean_text],
        "target_language_code": resolved_lang,
        "speaker": resolved_voice_id,
        # Same values a call uses, so the preview sounds like the call.
        "pitch": adj_pitch,
        "pace": max(0.5, min(2.0, pace)),
        "loudness": adj_loud,
        "speech_sample_rate": 16000,
        "enable_preprocessing": True,
        "model": "bulbul:v3",
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                audios = data.get("audios", [])
                if audios and len(audios[0]) > 0:
                    raw_b64 = audios[0]
                    wav_bytes = base64.b64decode(raw_b64)

                    if include_ambience:
                        wav_bytes = _mix_ambience_into_wav(wav_bytes, gain_db=-36.0)

                    final_b64 = base64.b64encode(wav_bytes).decode("ascii")
                    # Calculate duration from WAV container
                    try:
                        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
                            dur = round(w.getnframes() / float(w.getframerate()), 2)
                    except Exception:
                        raw_len = (len(final_b64) * 3) // 4
                        dur = round(max(0.5, (raw_len - 44) / 32000.0), 2)

                    _PREVIEW_CACHE[cache_hash] = (final_b64, dur)
                    return final_b64, dur, False
            else:
                logger.error(f"[VoicePreview] Sarvam AI HTTP {resp.status_code}: {resp.text}")
                raise AppException(
                    message=f"Sarvam AI TTS rejected preview request (HTTP {resp.status_code}): {resp.text}",
                    status_code=resp.status_code,
                    error_code="UPSTREAM_TTS_ERROR",
                )
    except httpx.RequestError as exc:
        logger.error(f"[VoicePreview] Network error connecting to Sarvam AI: {exc}")
        raise AppException(
            message=f"Failed to communicate with Sarvam AI TTS provider: {exc}",
            status_code=502,
            error_code="TTS_GATEWAY_TIMEOUT",
        )



_PERSONA_NAME_RE = re.compile(r"^[^\W\d_][\w .'-]{0,39}$")


def clean_persona_name(name: Optional[str]) -> Optional[str]:
    """Returns a safe spoken name (letters first, max 40 chars) or None."""
    if not isinstance(name, str):
        return None
    name = " ".join(name.split())
    return name if name and _PERSONA_NAME_RE.match(name) else None


def voice_persona(
    voice_id: str,
    override: Optional[str] = None,
    previous: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    The name (and gender) the agent says on calls for a picked voice.

    Order: an explicit override from the owner, else the name the owner already set
    for this same speaker, else the voice's display name from the catalog.
    """
    voice = get_voice_by_id(voice_id) or {}
    speaker = (voice_id or "").lower().strip()
    gender = (voice.get("gender") or "").lower() or None
    name = clean_persona_name(override)
    if not name and isinstance(previous, dict) and (previous.get("speaker") or "").lower() == speaker:
        name = clean_persona_name(previous.get("persona_name"))
    if not name:
        name = voice.get("name") or speaker.title()
    out: Dict[str, Any] = {"persona_name": name}
    if gender in ("male", "female"):
        out["persona_gender"] = gender
    return out
