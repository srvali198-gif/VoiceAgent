-- Rollback for 00014_whatsapp_coexistence_chatbot.sql
-- WARNING: drops chat history, campaigns and opt-outs created by the WhatsApp coexistence integration.
-- Existing tables from 00009 (integrations, intents, messages, events) are not touched.
BEGIN;
DROP TABLE IF EXISTS public.whatsapp_campaign_recipients;
DROP TABLE IF EXISTS public.whatsapp_campaigns;
DROP TABLE IF EXISTS public.whatsapp_chat_messages;
DROP TABLE IF EXISTS public.whatsapp_opt_outs;
DROP TABLE IF EXISTS public.whatsapp_conversations;
DROP TABLE IF EXISTS public.whatsapp_templates;
COMMIT;
