import { apiClient } from "./client";

export interface WrittenMessage {
  call_opening: string;
  call_points: string[];
  whatsapp_message: string;
  written_by: "ai" | "template";
}

export const assistApi = {
  /** Turn an idea or a few keywords into a call opening, call points and a WhatsApp message. */
  writeMessage: async (orgId: string, idea: string, language: string, agentName?: string) =>
    apiClient.post<WrittenMessage>(
      `/organizations/${orgId}/assist/write-message`,
      { idea, language, agent_name: agentName || undefined },
      { organizationId: orgId, timeoutMs: 40000 },
    ),
};
