"""Unit tests for BackendRAGClient adhering to internal S2S retrieval contract."""
import json
import logging
import pytest
import httpx
from app.rag.base import RetrievalQuery, RetrievalResult, KnowledgeItem
from app.rag.client import BackendRAGClient
from app.core.errors import RAGError
from app.conversation.manager import ConversationManager
from app.session.state import SessionState


TEST_ENDPOINT = "http://127.0.0.1:8001/api/v1/internal/knowledge/retrieve"
TEST_SERVICE_KEY = "test_internal_service_key_xyz_789"
TEST_ORG_ID = "org_apex_univ_001"
TEST_AGENT_ID = "agent_admissions_002"


@pytest.mark.asyncio
async def test_01_successful_response_with_multiple_items():
    """1. Successful response with multiple knowledge items parsed correctly."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_doc_1",
                "organization_id": TEST_ORG_ID,
                "agent_id": TEST_AGENT_ID,
                "title": "BTech Computer Science Fees",
                "content": "Annual tuition is INR 1,50,000 for CSE.",
                "category": "fees",
                "score": 0.92
            },
            {
                "id": "kb_doc_2",
                "organization_id": TEST_ORG_ID,
                "agent_id": TEST_AGENT_ID,
                "title": "Eligibility Requirements",
                "content": "60% aggregate in 12th PCM required.",
                "category": "eligibility",
                "score": 0.85
            }
        ],
        "total_results": 2
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=mock_payload)

    transport = httpx.MockTransport(handler)
    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        timeout_seconds=0.400,
        transport=transport
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="What are the BTech CSE fees?",
        top_k=3,
        category="fees",
        match_threshold=0.65
    )

    result = await client.retrieve(query)
    assert result.has_verified_info is True
    assert len(result.items) == 2
    assert result.items[0].id == "kb_doc_1"
    assert result.items[0].title == "BTech Computer Science Fees"
    assert result.items[0].content == "Annual tuition is INR 1,50,000 for CSE."
    assert result.items[0].category == "fees"
    assert result.items[0].score == 0.92
    assert result.items[0].organization_id == TEST_ORG_ID
    assert result.items[0].agent_id == TEST_AGENT_ID

    assert result.items[1].id == "kb_doc_2"
    assert result.items[1].score == 0.85


@pytest.mark.asyncio
async def test_02_empty_result_response():
    """2. Empty-result response gracefully handled."""
    mock_payload = {
        "success": True,
        "items": [],
        "total_results": 0
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=mock_payload)

    transport = httpx.MockTransport(handler)
    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=transport
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="Do you offer Aerospace engineering?"
    )

    result = await client.retrieve(query)
    assert result.has_verified_info is False
    assert result.items == []


@pytest.mark.asyncio
async def test_03_invalid_json_response():
    """3. Non-JSON response (e.g. 200 with HTML) handled gracefully."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>502 Bad Gateway</body></html>")

    transport = httpx.MockTransport(handler)
    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=transport
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="Fees inquiry"
    )

    result = await client.retrieve(query)
    assert result.has_verified_info is False
    assert result.items == []


@pytest.mark.asyncio
async def test_04_unexpected_response_schema():
    """4. Unexpected schema (non-dict or missing items) returns safe fallback."""
    # Test 4a: root is an array instead of dict
    def handler_list(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["unexpected", "array"])

    client_a = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler_list)
    )
    res_a = await client_a.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="fees"))
    assert res_a.has_verified_info is False
    assert res_a.items == []

    # Test 4b: items is null or string
    def handler_invalid_items(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "items": None, "total_results": 0})

    client_b = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler_invalid_items)
    )
    res_b = await client_b.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="fees"))
    assert res_b.has_verified_info is False
    assert res_b.items == []


@pytest.mark.asyncio
async def test_05_http_401_or_403_unauthorized():
    """5. HTTP 401 or 403 returned cleanly without exceptions."""
    def handler_401(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "Invalid internal service key"})

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler_401)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="Admission dates"
    )

    result = await client.retrieve(query)
    assert result.has_verified_info is False
    assert result.items == []


@pytest.mark.asyncio
async def test_06_http_5xx_server_error():
    """6. HTTP 500 or 503 returned safely without crashing."""
    def handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "Database connection pool exhausted"})

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler_500)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="Hostel fee"
    )

    result = await client.retrieve(query)
    assert result.has_verified_info is False
    assert result.items == []


@pytest.mark.asyncio
async def test_07_connection_failure():
    """7. Network connection failure handled gracefully."""
    def handler_conn_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Failed to connect to 127.0.0.1:8001")

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler_conn_error)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="BTech courses"
    )

    result = await client.retrieve(query)
    assert result.has_verified_info is False
    assert result.items == []


@pytest.mark.asyncio
async def test_08_retrieval_timeout():
    """8. Timeout handled cleanly within configured seconds."""
    def handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("Read timed out after 400ms")

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        timeout_seconds=0.400,
        transport=httpx.MockTransport(handler_timeout)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="BTech courses"
    )

    result = await client.retrieve(query)
    assert result.has_verified_info is False
    assert result.items == []


@pytest.mark.asyncio
async def test_09_correct_request_fields():
    """9. Correct payload fields sent to the Backend endpoint."""
    captured_body = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = json.loads(request.read())
        return httpx.Response(200, json={"success": True, "items": [], "total_results": 0})

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="What is the CSE curriculum?",
        top_k=5,
        category="academics",
        match_threshold=0.72
    )

    await client.retrieve(query)

    assert captured_body["organization_id"] == TEST_ORG_ID
    assert captured_body["agent_id"] == TEST_AGENT_ID
    assert captured_body["query_text"] == "What is the CSE curriculum?"
    assert captured_body["top_k"] == 5
    assert captured_body["category"] == "academics"
    assert captured_body["match_threshold"] == 0.72


@pytest.mark.asyncio
async def test_10_correct_service_authentication_header():
    """10. Correct X-Internal-Service-Key header sent, never reusing SARVAM_API_KEY."""
    captured_headers = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_headers
        captured_headers = dict(request.headers)
        return httpx.Response(200, json={"success": True, "items": [], "total_results": 0})

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key="secret_s2s_key_4455",
        transport=httpx.MockTransport(handler)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="Fees"
    )

    await client.retrieve(query)

    assert captured_headers.get("x-internal-service-key") == "secret_s2s_key_4455"
    assert "authorization" not in captured_headers
    assert "sarvam" not in str(captured_headers).lower()


@pytest.mark.asyncio
async def test_11_missing_configuration():
    """11. Missing service key returns safe empty result without calling network."""
    network_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal network_called
        network_called = True
        return httpx.Response(200, json={"success": True, "items": []})

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=None,  # Missing configuration
        transport=httpx.MockTransport(handler)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="Fees"
    )

    result = await client.retrieve(query)
    assert network_called is False
    assert result.has_verified_info is False
    assert result.items == []


@pytest.mark.asyncio
async def test_12_no_secrets_in_logs(caplog):
    """12. Secrets never leak into log records during execution or errors."""
    secret_canary = "SUPER_SECRET_CANARY_VALUE_98765"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "Forbidden"})

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=secret_canary,
        transport=httpx.MockTransport(handler)
    )

    query = RetrievalQuery(
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        query_text="Test secrets in logs"
    )

    with caplog.at_level(logging.DEBUG):
        await client.retrieve(query)

    for record in caplog.records:
        assert secret_canary not in record.message
        assert secret_canary not in str(record.__dict__)


@pytest.mark.asyncio
async def test_13_org_and_agent_ids_preserved_from_session():
    """13. Returned items with matching or absent org context preserve session IDs."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_xyz",
                "title": "Scholarship info",
                "content": "Merit scholarships available.",
                "organization_id": "org_strictly_enforced_1",
                "agent_id": "agent_strictly_enforced_2",
                "category": "scholarship",
                "score": 0.88
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    query = RetrievalQuery(
        organization_id="org_strictly_enforced_1",
        agent_id="agent_strictly_enforced_2",
        query_text="Scholarship"
    )

    result = await client.retrieve(query)
    assert len(result.items) == 1
    assert result.items[0].organization_id == "org_strictly_enforced_1"
    assert result.items[0].agent_id == "agent_strictly_enforced_2"


@pytest.mark.asyncio
async def test_13b_cross_tenant_mismatch_rejected():
    """13b. Backend items with mismatched organization_id are strictly rejected to prevent data leak."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_leaked_doc",
                "title": "Confidential internal doc",
                "content": "Other university confidential tuition and discounts.",
                "organization_id": "org_different_university",  # Cross-tenant leak from Backend
                "category": "fees",
                "score": 0.95
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    query = RetrievalQuery(
        organization_id="org_caller_institution",
        agent_id="agent_caller",
        query_text="Tuition discounts"
    )

    result = await client.retrieve(query)
    # The leaked item must NOT be concealed or stamped with org_caller_institution; it must be rejected!
    assert len(result.items) == 0
    assert result.has_verified_info is False


@pytest.mark.asyncio
async def test_14_no_cross_session_context_mixing():
    """14. Independent calls with different org contexts do not bleed state."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read())
        calls.append(body["organization_id"])
        return httpx.Response(200, json={
            "success": True,
            "items": [
                {
                    "id": f"doc_{body['organization_id']}",
                    "title": "Doc",
                    "content": f"Content for {body['organization_id']}",
                    "organization_id": body["organization_id"],
                    "agent_id": body["agent_id"],
                    "score": 0.90
                }
            ]
        })

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler)
    )

    res1 = await client.retrieve(RetrievalQuery(organization_id="org_A", agent_id="agent_1", query_text="Fees"))
    res2 = await client.retrieve(RetrievalQuery(organization_id="org_B", agent_id="agent_2", query_text="Fees"))

    assert res1.items[0].organization_id == "org_A"
    assert "org_A" in res1.items[0].content
    assert res2.items[0].organization_id == "org_B"
    assert "org_B" in res2.items[0].content
    assert calls == ["org_A", "org_B"]


@pytest.mark.asyncio
async def test_15_no_fabricated_factual_answer_when_retrieval_fails():
    """15. ConversationManager preserves safe fallback when RAG fails; does not fabricate."""
    # When RAG fails with 500, conversation manager continues with verified_context=""
    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(500, text="Internal Error"))
    )

    conv_mgr = ConversationManager(rag_provider=client)
    session = SessionState(
        session_id="sess_test_999",
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        conversation_state="SPEAKING"
    )
    session.language_selection_complete = True
    session.preferred_language = "en-IN"

    # Call assemble_llm_messages
    messages = await conv_mgr.assemble_llm_messages(session, "What is the fee for MBA?")
    assert len(messages) >= 1
    system_prompt = messages[0]["content"]

    # System prompt must instruct strict verified knowledge constraints and anti-hallucination guardrail
    assert "CRITICAL FEE SAFETY DIRECTIVE:" in system_prompt
    assert "Verified fee evidence for this query is NOT present in your institutional context" in system_prompt
    assert "You MUST NOT state, calculate, guess, or invent any fee numbers or amounts" in system_prompt


@pytest.mark.asyncio
async def test_16_no_accidental_conversion_of_error_to_grounding():
    """16. Verify that error responses (401, 500, timeout, invalid JSON) never set has_verified_info=True."""
    for error_status in [400, 401, 403, 404, 500, 502, 503]:
        client = BackendRAGClient(
            endpoint_url=TEST_ENDPOINT,
            service_key=TEST_SERVICE_KEY,
            transport=httpx.MockTransport(lambda req, st=error_status: httpx.Response(st, text="error"))
        )
        res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="fees"))
        assert res.has_verified_info is False
        assert len(res.items) == 0


@pytest.mark.asyncio
async def test_17_score_and_title_schema_fallback():
    """17. Client parses document_title and similarity fallbacks gracefully."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_alt_1",
                "organization_id": TEST_ORG_ID,
                "agent_id": TEST_AGENT_ID,
                "document_title": "Apex Prospectus 2026",  # Alternative title key
                "content": "Hostel fee is 80,000 INR.",
                "similarity": 0.89  # Alternative score key
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="hostel"))
    assert res.has_verified_info is True
    assert res.items[0].title == "Apex Prospectus 2026"
    assert res.items[0].score == 0.89
    assert res.items[0].content == "Hostel fee is 80,000 INR."


@pytest.mark.asyncio
async def test_18_missing_organization_id_raises_rag_error():
    """18. Missing or empty organization_id strictly raises RAGError to safeguard tenant isolation."""
    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY
    )

    with pytest.raises(RAGError, match="organization_id is strictly required"):
        await client.retrieve(RetrievalQuery(organization_id="   ", agent_id=TEST_AGENT_ID, query_text="fees"))


@pytest.mark.asyncio
async def test_19_missing_both_score_and_similarity():
    """19. Items missing both score and similarity are rejected; cannot establish grounding."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_no_score",
                "title": "BTech Syllabus",
                "content": "Computer Science core syllabus details.",
                "category": "academics"
                # Missing both "score" and "similarity"
            }
        ],
        "total_results": 1
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="syllabus"))
    assert res.has_verified_info is False
    assert len(res.items) == 0


@pytest.mark.asyncio
async def test_20_nonnumeric_score_rejected():
    """20. Non-numeric score values are rejected; do not silently become 1.0."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_bad_score_1",
                "title": "BTech Fees",
                "content": "Tuition is 1,50,000 INR.",
                "score": "very_high_match"  # Non-numeric string
            },
            {
                "id": "kb_bad_score_2",
                "title": "Hostel Fees",
                "content": "Hostel is 80,000 INR.",
                "similarity": ["invalid", "type"]  # Non-numeric structure
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="fees"))
    assert res.has_verified_info is False
    assert len(res.items) == 0


@pytest.mark.asyncio
async def test_21_nonfinite_score_rejected():
    """21. Non-finite score values (NaN, Inf, -Inf) are rejected."""
    # Testing both JSON string literals and float constants
    for nonfinite_val in ["NaN", "Infinity", "-Infinity", float("nan"), float("inf"), float("-inf")]:
        mock_payload = {
            "success": True,
            "items": [
                {
                    "id": "kb_nonfinite",
                    "title": "BTech Eligibility",
                    "content": "60% in PCM required.",
                    "score": nonfinite_val
                }
            ]
        }

        client = BackendRAGClient(
            endpoint_url=TEST_ENDPOINT,
            service_key=TEST_SERVICE_KEY,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
        )

        res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="eligibility"))
        assert res.has_verified_info is False, f"Failed to reject non-finite score: {nonfinite_val}"
        assert len(res.items) == 0


@pytest.mark.asyncio
async def test_22_out_of_range_score_rejected():
    """22. Out-of-range scores (< 0.0 or > 1.0) are rejected."""
    for bad_score in [-0.01, -1.0, 1.01, 2.0, 99.0]:
        mock_payload = {
            "success": True,
            "items": [
                {
                    "id": "kb_out_of_range",
                    "title": "BTech Dates",
                    "content": "Admissions close July 31.",
                    "score": bad_score
                }
            ]
        }

        client = BackendRAGClient(
            endpoint_url=TEST_ENDPOINT,
            service_key=TEST_SERVICE_KEY,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
        )

        res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="dates"))
        assert res.has_verified_info is False, f"Failed to reject out-of-range score: {bad_score}"
        assert len(res.items) == 0


@pytest.mark.asyncio
async def test_23_malformed_result_with_success_true():
    """23. Malformed results with success=true (e.g. empty content, non-dict elements) fail safely."""
    mock_payload = {
        "success": True,
        "items": [
            "unexpected_string_element",
            None,
            {
                "id": "kb_empty_content",
                "title": "Empty Doc",
                "content": "   ",  # Whitespace-only content cannot ground
                "score": 0.90
            }
        ],
        "total_results": 3
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="admissions"))
    assert res.has_verified_info is False
    assert len(res.items) == 0


@pytest.mark.asyncio
async def test_24_valid_score_and_similarity_preference():
    """24. Valid score [0.0, 1.0] is parsed, preferring 'score' when both score and similarity exist."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_dual_scores",
                "organization_id": TEST_ORG_ID,
                "agent_id": TEST_AGENT_ID,
                "title": "Tuition Breakdown",
                "content": "CSE tuition is 1,50,000 INR per year.",
                "score": 0.94,
                "similarity": 0.81  # 'score' takes precedence
            },
            {
                "id": "kb_sim_only",
                "organization_id": TEST_ORG_ID,
                "agent_id": TEST_AGENT_ID,
                "title": "Hostel Breakdown",
                "content": "Hostel is 80,000 INR per year.",
                "similarity": 0.88  # Valid similarity fallback
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="fees"))
    assert res.has_verified_info is True
    assert len(res.items) == 2
    assert res.items[0].score == 0.94
    assert res.items[1].score == 0.88


@pytest.mark.asyncio
async def test_25_correct_tenant_metadata_accepted():
    """25. Item with matching organization_id and agent_id is accepted."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_correct_tenant",
                "organization_id": TEST_ORG_ID,
                "agent_id": TEST_AGENT_ID,
                "title": "Admissions 2026",
                "content": "Admissions begin in May.",
                "score": 0.91
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="admissions"))
    assert res.has_verified_info is True
    assert len(res.items) == 1
    assert res.items[0].organization_id == TEST_ORG_ID
    assert res.items[0].agent_id == TEST_AGENT_ID


@pytest.mark.asyncio
async def test_26_organization_mismatch_rejected():
    """26. Item with organization_id differing from query is strictly rejected."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_foreign_org",
                "organization_id": "org_different_institution_999",
                "agent_id": TEST_AGENT_ID,
                "title": "Foreign Fee Schedule",
                "content": "Tuition is 5,00,000 INR.",
                "score": 0.95
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="fees"))
    assert res.has_verified_info is False
    assert len(res.items) == 0


@pytest.mark.asyncio
async def test_27_agent_mismatch_rejected():
    """27. Item with agent_id differing from query is strictly rejected."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_foreign_agent",
                "organization_id": TEST_ORG_ID,
                "agent_id": "agent_unrelated_counselor_888",
                "title": "Private Notes",
                "content": "Specific counselor notes.",
                "score": 0.90
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="notes"))
    assert res.has_verified_info is False
    assert len(res.items) == 0


@pytest.mark.asyncio
async def test_28_missing_organization_metadata_rejected():
    """28. Item missing organization_id is rejected; cannot prove tenant provenance."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_no_org",
                "agent_id": TEST_AGENT_ID,
                "title": "Unproven Doc",
                "content": "Unverified institutional facts.",
                "score": 0.90
                # "organization_id" missing
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="facts"))
    assert res.has_verified_info is False
    assert len(res.items) == 0


@pytest.mark.asyncio
async def test_29_missing_agent_metadata_rejected():
    """29. Item missing agent_id is rejected; cannot verify agent authorization."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_no_agent",
                "organization_id": TEST_ORG_ID,
                "title": "Unproven Agent Doc",
                "content": "Unverified agent facts.",
                "score": 0.90
                # "agent_id" missing
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="facts"))
    assert res.has_verified_info is False
    assert len(res.items) == 0


@pytest.mark.asyncio
async def test_30_malformed_tenant_metadata_rejected():
    """30. Items with non-string, integer, list, or empty/whitespace tenant metadata are rejected."""
    malformed_cases = [
        {"organization_id": 12345, "agent_id": TEST_AGENT_ID},
        {"organization_id": ["list", "of", "orgs"], "agent_id": TEST_AGENT_ID},
        {"organization_id": "   ", "agent_id": TEST_AGENT_ID},
        {"organization_id": None, "agent_id": TEST_AGENT_ID},
        {"organization_id": TEST_ORG_ID, "agent_id": 99999},
        {"organization_id": TEST_ORG_ID, "agent_id": ["invalid"]},
        {"organization_id": TEST_ORG_ID, "agent_id": "   "},
        {"organization_id": TEST_ORG_ID, "agent_id": None},
    ]

    for i, meta in enumerate(malformed_cases):
        mock_payload = {
            "success": True,
            "items": [
                {
                    "id": f"kb_malformed_{i}",
                    "title": "Doc",
                    "content": "Content",
                    "score": 0.90,
                    **meta
                }
            ]
        }

        client = BackendRAGClient(
            endpoint_url=TEST_ENDPOINT,
            service_key=TEST_SERVICE_KEY,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
        )

        res = await client.retrieve(RetrievalQuery(organization_id=TEST_ORG_ID, agent_id=TEST_AGENT_ID, query_text="test"))
        assert res.has_verified_info is False, f"Failed to reject malformed case: {meta}"
        assert len(res.items) == 0


@pytest.mark.asyncio
async def test_31_no_accidental_grounding_from_invalid_item():
    """31. Invalid tenant items cannot cause ConversationManager to present unverified facts as verified."""
    mock_payload = {
        "success": True,
        "items": [
            {
                "id": "kb_leaked_fee",
                "organization_id": "org_other_univ",  # Mismatched org
                "agent_id": TEST_AGENT_ID,
                "title": "MBA Fees",
                "content": "MBA tuition is INR 10,00,000 per year.",
                "score": 0.99
            }
        ]
    }

    client = BackendRAGClient(
        endpoint_url=TEST_ENDPOINT,
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=mock_payload))
    )

    conv_mgr = ConversationManager(rag_provider=client)
    session = SessionState(
        session_id="sess_safety_check_001",
        organization_id=TEST_ORG_ID,
        agent_id=TEST_AGENT_ID,
        conversation_state="SPEAKING"
    )
    session.language_selection_complete = True
    session.preferred_language = "en-IN"

    messages = await conv_mgr.assemble_llm_messages(session, "What is the fee for MBA?")
    system_prompt = messages[0]["content"]

    # Must NOT contain the leaked foreign university fee
    assert "10,00,000" not in system_prompt
    assert "MBA tuition is INR 10,00,000" not in system_prompt
    # Must activate critical fee safety directive
    assert "CRITICAL FEE SAFETY DIRECTIVE:" in system_prompt
    assert "Verified fee evidence for this query is NOT present in your institutional context" in system_prompt


@pytest.mark.asyncio
async def test_32_organizations_knowledge_search_contract():
    """32. Client handles POST /api/v1/organizations/{organization_id}/knowledge/search with success/data envelope."""
    captured_url = None
    captured_body = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_url, captured_body
        captured_url = str(request.url)
        captured_body = json.loads(request.read())
        return httpx.Response(200, json={
            "success": True,
            "data": [
                {
                    "id": "chunk_indian_college_1",
                    "title": "Fee Structure 2026",
                    "content": "Indian College BTech tuition is INR 1,25,000 per year.",
                    "similarity": 0.89
                }
            ],
            "total": 1
        })

    client = BackendRAGClient(
        endpoint_url="http://127.0.0.1:8001/api/v1/organizations/{organization_id}/knowledge/search",
        service_key=TEST_SERVICE_KEY,
        transport=httpx.MockTransport(handler)
    )

    query = RetrievalQuery(
        organization_id="org_indian_college_123",
        agent_id="agent_admissions_456",
        query_text="What is the tuition fee?"
    )

    result = await client.retrieve(query)
    assert captured_url == "http://127.0.0.1:8001/api/v1/organizations/org_indian_college_123/knowledge/search"
    assert captured_body["organization_id"] == "org_indian_college_123"
    assert result.has_verified_info is True
    assert len(result.items) == 1
    assert result.items[0].id == "chunk_indian_college_1"
    assert result.items[0].content == "Indian College BTech tuition is INR 1,25,000 per year."
    assert result.items[0].score == 0.89
    assert result.items[0].organization_id == "org_indian_college_123"
    assert result.items[0].agent_id == "agent_admissions_456"


@pytest.mark.asyncio
async def test_33_illustrative_fee_anti_hallucination_directive():
    """33. System prompt instructs agent not to present illustrative/sample fees as confirmed facts."""
    conv_mgr = ConversationManager(rag_provider=None)
    session = SessionState(
        session_id="sess_indian_college_001",
        organization_id="org_indian_college_123",
        agent_id="agent_admissions_456",
        conversation_state="SPEAKING"
    )
    session.language_selection_complete = True
    session.preferred_language = "en-IN"

    messages = await conv_mgr.assemble_llm_messages(session, "What are the fees?")
    system_prompt = messages[0]["content"]

    assert "If retrieved document information indicates that fees or details are illustrative" in system_prompt
    assert "do NOT state them as confirmed facts" in system_prompt
    assert "Explicitly state that fee details are illustrative and offer to connect the caller with an admissions counselor" in system_prompt





