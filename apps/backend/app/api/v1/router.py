"""
Edu-Voice-Ai - API v1 Master Router
Aggregates all /api/v1 domain sub-routers under a unified namespace.
"""

from fastapi import APIRouter
from app.api.v1.health import router as health_router
from app.api.v1.auth import router as auth_router
from app.api.v1.organizations import router as organizations_router
from app.api.v1.agents import router as agents_router
from app.api.v1.did_directory import router as did_directory_router
from app.api.v1.telephony import router as telephony_router, org_phone_router, get_telephony_outbound_status
from app.api.v1.calls import router as calls_router
from app.api.v1.leads import router as leads_router
from app.api.v1.followups import router as followups_router
from app.api.v1.knowledge import router as knowledge_router
from app.api.v1.usage import router as usage_router
from app.api.v1.campaigns import router as campaigns_router
from app.api.v1.privacy import router as privacy_router
from app.api.v1.handoff import router as handoff_router
from app.api.v1.callbacks import router as callbacks_router
from app.api.v1.public_demo import router as public_demo_router
from app.api.v1.internal.telephony import router as internal_telephony_router
from app.api.v1.internal.telephony_outbound import router as internal_telephony_outbound_router
from app.api.v1.whatsapp import router as whatsapp_router, webhook_router as whatsapp_webhook_router
from app.api.v1.whatsapp_coexistence import router as whatsapp_coexistence_router
from app.api.v1.credits import router as credits_router, webhook_router as razorpay_webhook_router
from app.api.v1.outbound import router as outbound_router
from app.api.v1.assist import router as assist_router
from app.api.v1.internal.knowledge_retrieve import router as internal_knowledge_router

api_v1_router = APIRouter()

# Outbound status alias router for /api/v1/phone-numbers/outbound-status
phone_numbers_router = APIRouter(prefix="/phone-numbers", tags=["Telephony"])
phone_numbers_router.add_api_route("/outbound-status", get_telephony_outbound_status, methods=["GET"])

api_v1_router.include_router(health_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(organizations_router)
api_v1_router.include_router(agents_router)
api_v1_router.include_router(telephony_router)
api_v1_router.include_router(org_phone_router)
api_v1_router.include_router(phone_numbers_router)
api_v1_router.include_router(did_directory_router)
api_v1_router.include_router(calls_router)
api_v1_router.include_router(leads_router)
api_v1_router.include_router(followups_router)
api_v1_router.include_router(knowledge_router)
api_v1_router.include_router(usage_router)
api_v1_router.include_router(campaigns_router)
api_v1_router.include_router(privacy_router)
api_v1_router.include_router(handoff_router)
api_v1_router.include_router(callbacks_router)
api_v1_router.include_router(public_demo_router)
api_v1_router.include_router(whatsapp_router)
api_v1_router.include_router(whatsapp_webhook_router)
api_v1_router.include_router(whatsapp_coexistence_router)
api_v1_router.include_router(credits_router)
api_v1_router.include_router(razorpay_webhook_router)
api_v1_router.include_router(outbound_router)
api_v1_router.include_router(assist_router)
api_v1_router.include_router(internal_knowledge_router)
api_v1_router.include_router(internal_telephony_router)
api_v1_router.include_router(internal_telephony_outbound_router)


from app.api.v1.calendar_google import router as calendar_google_router
api_v1_router.include_router(calendar_google_router)
