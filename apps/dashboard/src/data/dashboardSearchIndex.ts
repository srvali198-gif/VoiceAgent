export type SearchCategory =
  | "Component"
  | "Widget"
  | "Modal"
  | "Section"
  | "Agent"
  | "Tool"
  | "Metric";

export interface SearchItem {
  id: string;
  name: string;
  componentName: string;
  section: string;
  category: SearchCategory;
  description: string;
  keywords: string[];
  href: string;
  iconName: string;
  badge?: string;
  actionHint?: string;
  modalTrigger?: "schedule" | "topup" | "createAgent" | "startCampaign" | "uploadContacts" | "uploadKnowledge" | "exportReport" | "palette" | "testCall";
}

export const DASHBOARD_SEARCH_INDEX: SearchItem[] = [
  {
    "name": "Overview",
    "id": "home",
    "componentName": "Overview",
    "section": "Overview",
    "category": "Section",
    "description": "Open Overview",
    "keywords": [
      ""
    ],
    "href": "/dashboard",
    "iconName": "LayoutGrid"
  },
  {
    "name": "AI Agents",
    "id": "agents",
    "componentName": "AI Agents",
    "section": "AI Agents",
    "category": "Section",
    "description": "Open AI Agents",
    "keywords": [
      "voice language prompt simulate"
    ],
    "href": "/dashboard/agents",
    "iconName": "Bot"
  },
  {
    "name": "Live Calling",
    "id": "calls",
    "componentName": "Live Calling",
    "section": "Live Calling",
    "category": "Section",
    "description": "Open Live Calling",
    "keywords": [
      "calls"
    ],
    "href": "/dashboard/calls",
    "iconName": "Radio"
  },
  {
    "name": "Call History & Transcripts",
    "id": "call-history",
    "componentName": "Call History & Transcripts",
    "section": "Call History & Transcripts",
    "category": "Section",
    "description": "Open Call History & Transcripts",
    "keywords": [
      "audio recordings transcripts"
    ],
    "href": "/dashboard/call-history",
    "iconName": "History"
  },
  {
    "name": "Analytics & Leads",
    "id": "analytics",
    "componentName": "Analytics & Leads",
    "section": "Analytics & Leads",
    "category": "Section",
    "description": "Open Analytics & Leads",
    "keywords": [
      "report export leads"
    ],
    "href": "/dashboard/analytics",
    "iconName": "Gauge"
  },
  {
    "name": "Calling Lists",
    "id": "campaigns",
    "componentName": "Calling Lists",
    "section": "Calling Lists",
    "category": "Section",
    "description": "Open Calling Lists",
    "keywords": [
      "outbound csv bulk"
    ],
    "href": "/dashboard/campaigns",
    "iconName": "PhoneOutgoing"
  },
  {
    "name": "Callbacks",
    "id": "callbacks",
    "componentName": "Callbacks",
    "section": "Callbacks",
    "category": "Section",
    "description": "Open Callbacks",
    "keywords": [
      "callbacks"
    ],
    "href": "/dashboard/callbacks",
    "iconName": "Calendar"
  },
  {
    "name": "Appointments",
    "id": "calendar",
    "componentName": "Appointments",
    "section": "Appointments",
    "category": "Section",
    "description": "Open Appointments",
    "keywords": [
      "google calendar"
    ],
    "href": "/dashboard/calendar",
    "iconName": "Calendar"
  },
  {
    "name": "WhatsApp",
    "id": "whatsapp",
    "componentName": "WhatsApp",
    "section": "WhatsApp",
    "category": "Section",
    "description": "Open WhatsApp",
    "keywords": [
      "whatsapp"
    ],
    "href": "/dashboard/whatsapp",
    "iconName": "MessageSquare"
  },
  {
    "name": "Knowledge Base",
    "id": "knowledge",
    "componentName": "Knowledge Base",
    "section": "Knowledge Base",
    "category": "Section",
    "description": "Open Knowledge Base",
    "keywords": [
      "knowledge"
    ],
    "href": "/dashboard/knowledge",
    "iconName": "BookOpen"
  },
  {
    "name": "Phone Numbers",
    "id": "phone-numbers",
    "componentName": "Phone Numbers",
    "section": "Phone Numbers",
    "category": "Section",
    "description": "Open Phone Numbers",
    "keywords": [
      "phone-numbers"
    ],
    "href": "/dashboard/phone-numbers",
    "iconName": "PhoneCall"
  },
  {
    "name": "Counselor Handoff",
    "id": "settings/human-handoff",
    "componentName": "Counselor Handoff",
    "section": "Counselor Handoff",
    "category": "Section",
    "description": "Open Counselor Handoff",
    "keywords": [
      "settings/human-handoff"
    ],
    "href": "/dashboard/settings/human-handoff",
    "iconName": "Users"
  },
  {
    "name": "Usage & Controls",
    "id": "billing",
    "componentName": "Usage & Controls",
    "section": "Usage & Controls",
    "category": "Section",
    "description": "Open Usage & Controls",
    "keywords": [
      "credits wallet"
    ],
    "href": "/dashboard/billing",
    "iconName": "Gauge"
  },
  {
    "name": "Settings & Keys",
    "id": "settings",
    "componentName": "Settings & Keys",
    "section": "Settings & Keys",
    "category": "Section",
    "description": "Open Settings & Keys",
    "keywords": [
      "settings"
    ],
    "href": "/dashboard/settings",
    "iconName": "Settings"
  },
  {
    "name": "Team",
    "id": "team",
    "componentName": "Team",
    "section": "Team",
    "category": "Section",
    "description": "Open Team",
    "keywords": [
      "team"
    ],
    "href": "/dashboard/team",
    "iconName": "Users"
  }
];
