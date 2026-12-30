"""Backend RAG HTTP Client and Mock Multi-Tenant RAG Provider."""
from typing import List, Dict, Optional
import math
import httpx
from app.rag.base import RAGProvider, KnowledgeItem, RetrievalQuery, RetrievalResult
from app.core.errors import RAGError
from app.core.logging import get_logger

logger = get_logger("rag.client")


class BackendRAGClient(RAGProvider):
    """Client for querying the FastAPI backend internal RAG service with tenant verification."""

    def __init__(
        self,
        endpoint_url: str = "http://127.0.0.1:8001/api/v1/internal/knowledge/retrieve",
        service_key: Optional[str] = None,
        timeout_seconds: float = 0.400,
        api_key: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.endpoint_url = endpoint_url
        self.service_key = service_key or api_key
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    async def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        if not query.organization_id or not query.organization_id.strip():
            raise RAGError("organization_id is strictly required for knowledge retrieval")

        if not self.service_key or not self.service_key.strip():
            logger.warning("[RAG] INTERNAL_SERVICE_KEY is missing or unconfigured; cannot authenticate with Backend RAG")
            return RetrievalResult(items=[], has_verified_info=False)

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Internal-Service-Key": self.service_key.strip(),
        }

        payload = {
            "query": query.query_text,
            "query_text": query.query_text,
            "organization_id": query.organization_id,
            "agent_id": query.agent_id,
            "top_k": query.top_k,
            "category": query.category,
            "match_threshold": query.match_threshold,
        }

        url = self.endpoint_url
        if "{organization_id}" in url or "{agent_id}" in url:
            url = url.format(organization_id=query.organization_id, agent_id=query.agent_id or "")
        elif "/knowledge/search" in url and f"/organizations/{query.organization_id}" not in url:
            if "/api/v1/knowledge/search" in url:
                url = url.replace("/api/v1/knowledge/search", f"/api/v1/organizations/{query.organization_id}/knowledge/search")
            else:
                url = url.replace("/knowledge/search", f"/organizations/{query.organization_id}/knowledge/search")

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, transport=self.transport) as client:
                resp = await client.post(
                    url,
                    headers=headers,
                    json=payload
                )
                if resp.status_code != 200:
                    if resp.status_code in (401, 403):
                        logger.error(
                            f"[RAG] Backend RAG authentication failed with HTTP {resp.status_code} at {url} - verify INTERNAL_SERVICE_KEY",
                            extra={"status_code": resp.status_code, "organization_id": query.organization_id, "url": url}
                        )
                    elif resp.status_code == 404:
                        logger.error(
                            f"[RAG] Backend RAG endpoint not found (HTTP 404) at {url} - check RAG_ENDPOINT template",
                            extra={"status_code": resp.status_code, "organization_id": query.organization_id, "url": url}
                        )
                    else:
                        logger.warning(
                            f"[RAG] Backend RAG returned HTTP status {resp.status_code} at {url}: {resp.text[:200]}",
                            extra={"status_code": resp.status_code, "organization_id": query.organization_id, "url": url}
                        )
                    return RetrievalResult(items=[], has_verified_info=False)

                try:
                    data = resp.json()
                except Exception as json_err:
                    logger.warning(f"[RAG] Backend RAG response was not valid JSON: {json_err}")
                    return RetrievalResult(items=[], has_verified_info=False)

                if not isinstance(data, dict):
                    logger.warning(f"[RAG] Backend RAG returned non-dictionary response envelope: {type(data)}")
                    return RetrievalResult(items=[], has_verified_info=False)

                if not data.get("success", True):
                    logger.warning("[RAG] Backend RAG returned failure response envelope")
                    return RetrievalResult(items=[], has_verified_info=False)

                raw_items = data.get("items")
                if raw_items is None:
                    raw_items = data.get("data")

                if not isinstance(raw_items, list):
                    logger.warning(f"[RAG] Backend RAG returned invalid items/data type: {type(raw_items)}")
                    return RetrievalResult(items=[], has_verified_info=False)

                items: List[KnowledgeItem] = []
                for d in raw_items:
                    if not isinstance(d, dict):
                        logger.warning("[RAG] Skipping non-dictionary knowledge item from Backend response")
                        continue

                    # 1. Score Validation: require numeric, finite, in range [0.0, 1.0]
                    raw_score = d.get("score")
                    if raw_score is None:
                        raw_score = d.get("similarity")

                    if raw_score is None:
                        logger.warning(
                            f"[RAG] Item {d.get('id', 'unknown')} missing both 'score' and 'similarity'; "
                            "rejecting item from verified grounding"
                        )
                        continue

                    try:
                        score = float(raw_score)
                    except (ValueError, TypeError):
                        logger.warning(
                            f"[RAG] Item {d.get('id', 'unknown')} has non-numeric score ({raw_score!r}); "
                            "rejecting item from verified grounding"
                        )
                        continue

                    if not math.isfinite(score):
                        logger.warning(
                            f"[RAG] Item {d.get('id', 'unknown')} has non-finite score ({raw_score!r}); "
                            "rejecting item from verified grounding"
                        )
                        continue

                    if not (0.0 <= score <= 1.0):
                        logger.warning(
                            f"[RAG] Item {d.get('id', 'unknown')} has out-of-range score ({score}); "
                            "rejecting item from verified grounding"
                        )
                        continue

                    # 2. Content Validation: empty content cannot establish verified grounding
                    content = str(d.get("content") or "").strip()
                    if not content:
                        logger.warning(
                            f"[RAG] Item {d.get('id', 'unknown')} has empty content; "
                            "rejecting item from verified grounding"
                        )
                        continue

                    # 3. Tenant Provenance Validation: require explicit organization_id and agent_id matching query
                    # Client-side metadata assignment must NEVER conceal Backend-side isolation failures.
                    returned_org = d.get("organization_id")
                    if not returned_org and ("/organizations/" in url or "{organization_id}" in self.endpoint_url):
                        returned_org = query.organization_id

                    if not returned_org or not isinstance(returned_org, str) or not returned_org.strip():
                        logger.warning(
                            f"[RAG_SECURITY] Item {d.get('id', 'unknown')} missing or malformed 'organization_id'; "
                            "rejecting item from verified grounding"
                        )
                        continue

                    returned_org_str = returned_org.strip()
                    if returned_org_str != query.organization_id:
                        logger.error(
                            f"[RAG_SECURITY] Organization mismatch detected! Item {d.get('id')} has organization_id='{returned_org_str}' "
                            f"which does not match query.organization_id='{query.organization_id}'. Rejecting item to prevent data leak."
                        )
                        continue

                    returned_agent = d.get("agent_id")
                    if not returned_agent and ("/organizations/" in url or "{organization_id}" in self.endpoint_url):
                        returned_agent = query.agent_id

                    if not returned_agent or not isinstance(returned_agent, str) or not returned_agent.strip():
                        logger.warning(
                            f"[RAG_SECURITY] Item {d.get('id', 'unknown')} missing or malformed 'agent_id'; "
                            "rejecting item from verified grounding"
                        )
                        continue

                    returned_agent_str = returned_agent.strip()
                    if query.agent_id and returned_agent_str != query.agent_id:
                        logger.warning(
                            f"[RAG_SECURITY] Agent mismatch detected! Item {d.get('id')} has agent_id='{returned_agent_str}' "
                            f"which does not match query.agent_id='{query.agent_id}'. Rejecting item."
                        )
                        continue

                    item_id = str(d.get("id") or "")
                    title = str(d.get("title") or d.get("document_title") or "Knowledge Document")
                    category = str(d.get("category") or "general")

                    items.append(
                        KnowledgeItem(
                            id=item_id,
                            organization_id=returned_org_str,
                            agent_id=returned_agent_str,
                            title=title,
                            content=content,
                            category=category,
                            score=score
                        )
                    )

                return RetrievalResult(items=items, has_verified_info=len(items) > 0)

        except (httpx.TimeoutException, TimeoutError) as e:
            logger.warning(f"[RAG] Backend RAG request timed out after {self.timeout_seconds:.3f}s: {type(e).__name__}")
            return RetrievalResult(items=[], has_verified_info=False)
        except (httpx.ConnectError, httpx.NetworkError) as e:
            logger.warning(f"[RAG] Connection failure reaching Backend RAG at {self.endpoint_url}: {type(e).__name__}")
            return RetrievalResult(items=[], has_verified_info=False)
        except Exception as e:
            logger.warning(f"[RAG] Unexpected failure during Backend RAG retrieval: {type(e).__name__} - {e}")
            return RetrievalResult(items=[], has_verified_info=False)


class MockRAGProvider(RAGProvider):
    """Multi-tenant Mock RAG providing deterministic factual data for testing."""

    def __init__(self, timeout_seconds: float = 0.400):
        self.timeout_seconds = timeout_seconds
        # Tenant-isolated mock knowledge base
        self._store: Dict[str, List[KnowledgeItem]] = {
            "org_apex_univ": [
                KnowledgeItem(
                    id="kb_1",
                    organization_id="org_apex_univ",
                    agent_id="agent_admission",
                    title="BTech Courses & Fees",
                    content="Apex University offers BTech Computer Science and Engineering (CSE) with an annual tuition fee of INR 1,50,000 (total 4-year tuition is INR 6,00,000). BTech Electronics and Communication (ECE) annual tuition fee is INR 1,20,000 (total 4-year tuition is INR 4,80,000). The one-time admission fee is INR 25,000. Annual hostel fee is INR 80,000 including food. We only offer B.Tech in CSE and ECE. Other programs like MBA, MBBS, BBA, Law are not offered.",
                    category="fees"
                ),
                KnowledgeItem(
                    id="kb_unoffered",
                    organization_id="org_apex_univ",
                    agent_id="agent_admission",
                    title="Unoffered Programs Policy",
                    content="Apex University only offers B.Tech in CSE and ECE. Courses like MBA, MBBS, BBA, B.Com, Pharmacy, Law, Mechanical, Civil, Arts are not offered. When asked, state clearly we do not offer that course right now, currently only offer B.Tech in CSE and ECE, and offer to connect with a human counselor.",
                    category="courses"
                ),
                KnowledgeItem(
                    id="kb_2",
                    organization_id="org_apex_univ",
                    agent_id="agent_admission",
                    title="Eligibility Criteria",
                    content="Eligibility for BTech CSE: 60% aggregate in 12th Standard PCM and valid state/JEE entrance rank.",
                    category="eligibility"
                ),
                KnowledgeItem(
                    id="kb_3",
                    organization_id="org_apex_univ",
                    agent_id="agent_admission",
                    title="Admission Dates 2026",
                    content="BTech admissions for the 2026-27 academic session open on May 15, 2026 and close on July 31, 2026.",
                    category="dates"
                ),
                KnowledgeItem(
                    id="kb_4",
                    organization_id="org_apex_univ",
                    agent_id="agent_admission",
                    title="Hostel Facilities",
                    content="Separate AC and Non-AC hostels are available for boys and girls. Annual hostel fee is INR 80,000 including food.",
                    category="hostel"
                ),
            ],
            "org_zenith_college": [
                KnowledgeItem(
                    id="kb_5",
                    organization_id="org_zenith_college",
                    agent_id="agent_admission",
                    title="BBA Program Fees",
                    content="Zenith College offers BBA at INR 95,000 per year.",
                    category="fees"
                )
            ]
        }

    async def retrieve(self, query: RetrievalQuery) -> RetrievalResult:
        if not query.organization_id:
            raise RAGError("organization_id is strictly required for retrieval")

        tenant_items = self._store.get(query.organization_id, [])
        from app.rag.normalizer import SemanticQueryNormalizer, SemanticIntent
        normalized = SemanticQueryNormalizer.normalize(query.query_text)
        
        matched: List[KnowledgeItem] = []
        
        # 1. Intent-targeted authoritative retrieval
        category_intent_map = {
            SemanticIntent.LIST_AVAILABLE_COURSES: ["fees", "courses", "general"],
            SemanticIntent.FEES_INQUIRY: ["fees"],
            SemanticIntent.ELIGIBILITY_INQUIRY: ["eligibility"],
            SemanticIntent.ADMISSION_DATES_INQUIRY: ["dates"],
            SemanticIntent.HOSTEL_INQUIRY: ["hostel"],
            SemanticIntent.CAMPUS_INQUIRY: ["general", "campus"]
        }
        
        target_categories = category_intent_map.get(normalized.intent, ["fees", "courses", "general", "eligibility"])
        for item in tenant_items:
            if item.category in target_categories:
                matched.append(item)
                
        # 2. Canonical search term matching if specific category matching produced nothing
        if not matched:
            search_terms = set(normalized.canonical_keywords) | set(query.query_text.lower().split())
            for item in tenant_items:
                if item in matched:
                    continue
                content_lower = item.content.lower() + " " + item.title.lower()
                if any(term.lower() in content_lower for term in search_terms if len(term) > 2):
                    matched.append(item)

        # Fallback to tenant items if no specific match so LLM always has institution grounding
        if not matched and tenant_items:
            matched = list(tenant_items)

        selected_items = matched[:query.top_k]
        
        logger.info(
            f"[GROUNDING]\n"
            f"intent={normalized.intent.value}\n"
            f"organization_id={query.organization_id}\n"
            f"agent_id={query.agent_id or 'default'}\n"
            f"sources={len(selected_items)}",
            extra={"organization_id": query.organization_id}
        )

        return RetrievalResult(
            items=selected_items,
            has_verified_info=len(selected_items) > 0
        )
