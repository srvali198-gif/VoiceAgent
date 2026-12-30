"""Unit tests for Telugu fluency, name continuity, acronyms, and TTS chunking."""
import pytest
from app.tts.text_normalizer import SpeechTextNormalizer


def test_name_and_honorific_normalization():
    """Verify names and honorifics are normalized cleanly without orphan punctuation."""
    raw = "Namaskaram Sandeep Kumar garu , how can I help you?"
    normalized = SpeechTextNormalizer.normalize_for_speech(raw)
    assert "Sandeep Kumar garu," in normalized


def test_telugu_name_and_honorific():
    """Verify Telugu native script names with honorifics."""
    raw = "నమస్కారం సందీప్ కుమార్ గారు , మీకు ఏ సమాచారం కావాలి?"
    normalized = SpeechTextNormalizer.normalize_for_speech(raw)
    assert "సందీప్ కుమార్ గారు," in normalized


def test_acronym_normalization():
    """Verify educational acronyms are normalized for fluid pronunciation."""
    assert SpeechTextNormalizer.normalize_for_speech("B.Tech in C.S.E.") == "BTech in CSE."
    assert SpeechTextNormalizer.normalize_for_speech("M.Tech and Ph.D") == "MTech and PhD"
    assert SpeechTextNormalizer.normalize_for_speech("U.G. and P.G. courses") == "UG and PG courses"


def test_safe_chunk_boundary():
    """Verify boundary checks protect names and prefixes."""
    assert SpeechTextNormalizer.is_safe_chunk_boundary("Mr.") is False
    assert SpeechTextNormalizer.is_safe_chunk_boundary("Dr.") is False
    assert SpeechTextNormalizer.is_safe_chunk_boundary("Sandeep") is False
    assert SpeechTextNormalizer.is_safe_chunk_boundary("Sandeep Kumar.") is True
    assert SpeechTextNormalizer.is_safe_chunk_boundary("మా దగ్గర BTech CSE course ఉంది.") is True


def test_extract_safe_chunk_telugu_sentence_boundary():
    """Verify Telugu sentences are split at sentence boundaries without splitting words."""
    text = "మా దగ్గర UG, PG, ఇంకా diploma courses ఉన్నాయి. మీకు ఏ course గురించి details కావాలి?"
    
    chunk1, rest1 = SpeechTextNormalizer.extract_safe_chunk(text, min_chars=40, max_chars=250, is_eof=False)
    assert chunk1 == "మా దగ్గర యు జి, పి జి, ఇంకా diploma courses ఉన్నాయి."
    assert rest1 == "మీకు ఏ course గురించి details కావాలి?"

    chunk2, rest2 = SpeechTextNormalizer.extract_safe_chunk(rest1, min_chars=40, max_chars=250, is_eof=True)
    assert chunk2 == "మీకు ఏ course గురించి details కావాలి?"
    assert rest2 == ""


def test_extract_safe_chunk_no_mid_word_splitting():
    """Verify stream fed word-by-word or character-by-character never slices words in half."""
    text = "Your counsellor is Sandeep Kumar. The admission process for Computer Science and Engineering is open."
    
    # Simulate gradual streaming
    buf = ""
    chunks = []
    for char in text:
        buf += char
        chunk, buf = SpeechTextNormalizer.extract_safe_chunk(buf, min_chars=30, max_chars=100, is_eof=False)
        if chunk:
            chunks.append(chunk)

    final_chunk, _ = SpeechTextNormalizer.extract_safe_chunk(buf, min_chars=30, max_chars=100, is_eof=True)
    if final_chunk:
        chunks.append(final_chunk)

    full_reconstructed = " ".join(chunks)
    # Check that critical words and names are intact
    assert "Sandeep Kumar." in chunks[0]
    assert "Computer Science and Engineering" in full_reconstructed
    assert not any("admis" in c and "sion" not in c for c in chunks)
    assert not any("Engin" in c and "eering" not in c for c in chunks)


def test_extract_safe_chunk_oversized_fallback():
    """Verify oversized text without period falls back to last whitespace before max_chars."""
    long_sentence = (
        "We offer a four year undergraduate Bachelor of Technology degree in Computer Science and Engineering "
        "with multiple specializations including Artificial Intelligence and Machine Learning as well as Data Science"
    )
    chunk, rest = SpeechTextNormalizer.extract_safe_chunk(long_sentence, min_chars=40, max_chars=120, is_eof=False)
    assert chunk is not None
    # Must end at a complete word, not mid-word
    last_word = chunk.split()[-1]
    assert last_word in ["multiple", "Engineering", "Science", "degree"]
    assert len(chunk) <= 120
    assert not chunk.endswith("multi") and not chunk.endswith("Engin")


def test_telugu_currency_normalization():
    """Verify Telugu and English currency symbols are expanded without double-normalization."""
    # Telugu context expands to రూపాయలు
    te_text = "B.Tech CSE ఫీజు సంవత్సరానికి ₹85,000. హాస్టల్ ఫీజు వేరుగా ఉంటుంది."
    norm_te = SpeechTextNormalizer.normalize_for_speech(te_text)
    assert "85,000 రూపాయలు" in norm_te
    assert "₹" not in norm_te

    # Existing unit is preserved without doubling
    mixed_text = "B.Tech in C.S.E. fee is ₹1,50,000 rupees per year."
    norm_mixed = SpeechTextNormalizer.normalize_for_speech(mixed_text)
    assert "1,50,000 rupees" in norm_mixed
    assert "rupees rupees" not in norm_mixed

    # Slash-dash notation is stripped cleanly in Telugu fee sentences
    slash_text = "నాలుగు సంవత్సరాల మొత్తం ఫీజు ₹6,00,000/- మాత్రమే."
    norm_slash = SpeechTextNormalizer.normalize_for_speech(slash_text)
    assert "6,00,000 రూపాయలు" in norm_slash
    assert "/-" not in norm_slash


def test_telugu_eamcet_and_acronyms():
    """Verify entrance exams and educational acronyms are standardized for natural TTS."""
    raw = "మీ EAMCET ర్యాంక్ చెప్తారా? E.A.M.C.E.T. ర్యాంక్ వివరాలు వివరిస్తాను."
    norm = SpeechTextNormalizer.normalize_for_speech(raw)
    assert "EAMCET" in norm
    assert "E.A.M.C.E.T." not in norm

    ai_raw = "మా కాలేజ్ లో A.I. & M.L. కోర్సులు అందుబాటులో ఉన్నాయి."
    norm_ai = SpeechTextNormalizer.normalize_for_speech(ai_raw)
    assert "ఏ ఐ and ఎం ఎల్" in norm_ai


def test_telugu_connector_boundary_safety():
    """Verify Telugu postpositions and conjunctions prevent premature chunk splitting."""
    assert SpeechTextNormalizer.is_safe_chunk_boundary("ఈ కోర్సు గురించి") is False
    assert SpeechTextNormalizer.is_safe_chunk_boundary("గత సంవత్సరం కంటే") is False
    assert SpeechTextNormalizer.is_safe_chunk_boundary("ఈ నెల 30 వరకు") is False
    assert SpeechTextNormalizer.is_safe_chunk_boundary("మీ EAMCET") is False
    # Sentence ending with terminal punctuation is safe
    assert SpeechTextNormalizer.is_safe_chunk_boundary("ఈ కోర్సు గురించి తెలుసుకోండి.") is True


def test_model_specific_speaker_resolution_v4_vs_v3():
    """Verify SarvamTTSProvider maps to model-appropriate personas for v4-flash and v3."""
    from app.tts.sarvam import SarvamTTSProvider

    # Bulbul v4 Flash: conversational personas
    tts_v4 = SarvamTTSProvider(
        api_key="dummy_valid_key_123456",
        model="bulbul:v4-flash",
        telugu_speaker="neha",  # passed old v3 default, should auto-resolve to v4 persona
        default_speaker="ishita"
    )
    assert tts_v4.resolve_speaker("te-IN") == "kavitha_te_conversation"
    assert tts_v4.resolve_speaker("en-IN") == "simran_en_customer"
    assert tts_v4.resolve_speaker(explicit_speaker="pooja_te_conversation") == "pooja_te_conversation"

    # Bulbul v3: standard v3 speakers
    tts_v3 = SarvamTTSProvider(
        api_key="dummy_valid_key_123456",
        model="bulbul:v3",
        telugu_speaker="neha",
        default_speaker="ishita"
    )
    assert tts_v3.resolve_speaker("te-IN") == "neha"
    assert tts_v3.resolve_speaker("en-IN") == "ishita"
    assert tts_v3.resolve_speaker(explicit_speaker="priya") == "priya"


def test_settings_model_speaker_resolution():
    """Verify Settings resolves model-specific speakers dynamically."""
    from app.core.config import Settings

    cfg_v4 = Settings(_env_file=None, TTS_MODEL="bulbul:v4-flash")
    assert cfg_v4.get_speaker_for_language("te-IN") == "kavitha_te_conversation"
    assert cfg_v4.get_speaker_for_language("en-IN") == "simran_en_customer"

    cfg_v3 = Settings(_env_file=None, TTS_MODEL="bulbul:v3")
    assert cfg_v3.get_speaker_for_language("te-IN") == "neha"
    assert cfg_v3.get_speaker_for_language("en-IN") == "ishita"


def test_telugu_representative_test_corpus():
    """Verify all 6 representative Telugu caller phrases normalize and chunk cleanly."""
    corpus = [
        "నమస్కారం! నేను మీ అడ్మిషన్స్ అసిస్టెంట్ని. మీకు ఏ కోర్సు గురించి వివరాలు కావాలి?",
        "B.Tech CSE ఫీజు సంవత్సరానికి ₹85,000. హాస్టల్ ఫీజు వేరుగా ఉంటుంది.",
        "మీకు ఫీజు వివరాలు WhatsAppలో పంపించనా?",
        "మీ EAMCET ర్యాంక్ చెప్తారా? దాన్ని బట్టి మీకు అందుబాటులో ఉన్న కోర్సుల గురించి వివరిస్తాను.",
        "సరే, మీకు అర్థమయ్యేలా ఒక్కొక్క విషయం చెప్తాను. ముందుగా ఏ కోర్సు గురించి తెలుసుకోవాలి?",
        "మీరు చెప్పింది అర్థమైంది. మీకు తెలుగు లోనే కొనసాగించాలా, లేక English లో మాట్లాడాలా?"
    ]

    for phrase in corpus:
        norm = SpeechTextNormalizer.normalize_for_speech(phrase)
        # Verify Unicode intact
        assert any(0x0C00 <= ord(c) <= 0x0C7F for c in norm)
        # Verify no orphan punctuation
        assert " ," not in norm
        assert " ." not in norm
        assert " ?" not in norm
        # Verify extract safe chunk yields a clean result
        chunk, remaining = SpeechTextNormalizer.extract_safe_chunk(norm, min_chars=20, max_chars=200, is_eof=True)
        assert chunk is not None
        assert remaining == ""


def test_settings_pace_and_gain_resolution():
    """Verify Settings resolves pace and output gain correctly across languages without affecting English."""
    from app.core.config import Settings

    settings = Settings(
        _env_file=None,
        TTS_MODEL="bulbul:v4-flash",
        TTS_TELUGU_PACE=1.10,
        TTS_PACE=1.0,
        TTS_TELUGU_OUTPUT_GAIN=1.30
    )

    # Default settings without explicit overrides
    default_settings = Settings(_env_file=None)
    assert default_settings.get_pace_for_language("te-IN") == 1.10
    assert default_settings.get_output_gain_for_language("te-IN") == 1.10
    assert default_settings.get_pace_for_language("en-IN") == 1.0
    assert default_settings.get_output_gain_for_language("en-IN") == 1.0


def test_five_canonical_receptionist_phrases_integrity():
    """Verify the 5 canonical receptionist phrases normalize, keep acronyms and numbers intact, and chunk cleanly."""
    canonical_phrases = [
        "నమస్కారం అండి! మీకు ఏ కోర్సు గురించి వివరాలు కావాలి?",
        "BTech CSE కోర్సు గురించి తెలుసుకోవాలనుకుంటున్నారా? మీకు వివరంగా చెప్తాను.",
        "ఈ కోర్సు ఫీజు సంవత్సరానికి ఎనభై ఐదు వేల రూపాయలు. హాస్టల్ ఫీజు వేరుగా ఉంటుంది.",
        "మీ EAMCET ర్యాంక్ చెప్తారా? దాన్ని బట్టి మీకు సరిపోయే కోర్సుల గురించి వివరిస్తాను.",
        "సరే అండి, మీకు ఫీజు వివరాలు WhatsAppలో పంపించనా?"
    ]

    for phrase in canonical_phrases:
        norm = SpeechTextNormalizer.normalize_for_speech(phrase)
        # BTech, CSE, EAMCET, WhatsApp preserved
        if "BTech" in phrase:
            assert "BTech" in norm
        if "CSE" in phrase:
            assert "సి ఎస్ ఈ" in norm
        if "EAMCET" in phrase:
            assert "EAMCET" in norm
        if "WhatsApp" in phrase:
            assert "వాట్సాప్" in norm

        # Full phrase extracts as a clean complete sentence
        chunk, remaining = SpeechTextNormalizer.extract_safe_chunk(norm, min_chars=20, max_chars=250, is_eof=True)
        assert chunk == norm
        assert remaining == ""

    # Verify English preserves Latin WhatsApp
    en_norm = SpeechTextNormalizer.normalize_for_speech("Should I send you fee details on WhatsApp?", language_code="en-IN")
    assert "WhatsApp" in en_norm


