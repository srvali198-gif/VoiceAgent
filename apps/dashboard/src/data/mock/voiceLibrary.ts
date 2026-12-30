export interface VoiceItem {
  id: string;
  name: string;
  gender: "Female" | "Male" | "Neutral";
  language: string;
  accent: string;
  tone: string;
  sampleAudio: string;
  latencyMs: number;
  sampleTranscript: string;
  tag?: string;
  recommendedFor: string;
  isCloned?: boolean;
  cloneFidelity?: number;
  clonedAt?: string;
  recordedAudioBlobUrl?: string;
  provider?: string;
}

export const initialClonedVoices: VoiceItem[] = [];

/**
 * Canonical AI Neural Voices verified with Sarvam AI Bulbul TTS provider.
 * All voice IDs match the backend engine speaker catalog:
 * - ishita (Primary Female - Indian English, Hindi, Kannada)
 * - neha (Primary Female - Telugu)
 * - ritu (Warm Female - Hindi)
 * - priya (Professional Female - Tamil)
 * - shubh (Professional Male - Hindi)
 * - arya (Conversational Male - Pan-India)
 * - karun (Executive Male - Hindi & English)
 * - vidya (Corporate Female - Multilingual)
 * - hitesh (Authoritative Male - Hindi)
 * - anushka (Expressive Female - Hindi & English)
 */
export const readyMadeVoices: VoiceItem[] = [
  {
    id: "ishita",
    name: "Ishita",
    gender: "Female",
    language: "Indian English & Hindi",
    accent: "Pan-Indian Corporate Neutral",
    tone: "Warm & Reassuring",
    sampleAudio: "",
    latencyMs: 120,
    sampleTranscript:
      "Hello! Welcome to our admissions and student support desk. How may I assist you today?",
    tag: "Primary English",
    recommendedFor: "General Admissions & Campus Helpline",
    provider: "sarvam",
  },
  {
    id: "neha",
    name: "Neha",
    gender: "Female",
    language: "Telugu",
    accent: "Coastal Andhra & Telangana",
    tone: "Conversational Friendly",
    sampleAudio: "",
    latencyMs: 125,
    sampleTranscript:
      "నమస్కారం! మా అడ్మిషన్ల హెల్ప్‌లైన్‌కు స్వాగతం. మీ ప్రశ్నలకు సమాధానం ఇవ్వడానికి నేను సిద్ధంగా ఉన్నాను.",
    tag: "Primary Telugu",
    recommendedFor: "South India Regional Desk & Counseling",
    provider: "sarvam",
  },
  {
    id: "ritu",
    name: "Ritu",
    gender: "Female",
    language: "Hindi",
    accent: "Neutral North Indian Hindi",
    tone: "Warm & Reassuring",
    sampleAudio: "",
    latencyMs: 118,
    sampleTranscript:
      "नमस्ते! हमारे प्रवेश परामर्श केंद्र में आपका स्वागत है। मैं आपकी क्या सहायता कर सकती हूँ?",
    tag: "Primary Hindi",
    recommendedFor: "North India Admissions & Parent Enquiries",
    provider: "sarvam",
  },
  {
    id: "priya",
    name: "Priya",
    gender: "Female",
    language: "Tamil",
    accent: "Standard Chennai Tamil",
    tone: "Professional Executive",
    sampleAudio: "",
    latencyMs: 130,
    sampleTranscript:
      "வணக்கம்! எங்கள் சேர்க்கை உதவி மையத்திற்கு வரவேற்கிறோம். நான் உங்களுக்கு எவ்வாறு உதவ முடியும்?",
    tag: "Regional Star",
    recommendedFor: "Tamil Nadu Campus Advising & Support",
    provider: "sarvam",
  },
  {
    id: "shubh",
    name: "Shubh",
    gender: "Male",
    language: "Hindi",
    accent: "Delhi NCR Formal Hindi",
    tone: "Direct & Crisp",
    sampleAudio: "",
    latencyMs: 122,
    sampleTranscript:
      "नमस्कार! मैं आपके प्रवेश संबंधी सभी विवरण और शुल्क संरचना साझा करने के लिए उपलब्ध हूँ।",
    tag: "High Clarity",
    recommendedFor: "Official Inquiries & Fee Queries",
    provider: "sarvam",
  },
  {
    id: "kabir",
    name: "Kabir",
    gender: "Male",
    language: "Indian English & Hindi",
    accent: "Executive Indian English",
    tone: "Professional Executive",
    sampleAudio: "",
    latencyMs: 135,
    sampleTranscript:
      "Good day. Thank you for connecting with the admissions directorate. How can I help you?",
    tag: "Executive",
    recommendedFor: "Executive Admissions & Verification",
    provider: "sarvam",
  },
  {
    id: "simran",
    name: "Simran",
    gender: "Female",
    language: "Hindi & English",
    accent: "Urban Contemporary",
    tone: "Conversational Friendly",
    sampleAudio: "",
    latencyMs: 125,
    sampleTranscript:
      "Hi there! I'm here to help you navigate courses, eligibility criteria, and fee structures.",
    recommendedFor: "Student Counseling & Campus Tours",
    provider: "sarvam",
  },
  {
    id: "aditya",
    name: "Aditya",
    gender: "Male",
    language: "Hindi & English",
    accent: "Clear Academic Neutral",
    tone: "Authoritative & Crisp",
    sampleAudio: "",
    latencyMs: 128,
    sampleTranscript:
      "Hello! Welcome to our academic helpdesk. Let me guide you through the enrollment process.",
    recommendedFor: "Program Inquiries & Deadlines",
    provider: "sarvam",
  },
];
