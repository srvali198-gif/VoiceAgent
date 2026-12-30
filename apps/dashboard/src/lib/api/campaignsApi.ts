import { CampaignData } from "@/types/dashboard";

export interface CreateCampaignRequest {
  title: string;
  assignedAgentId: string;
  targetAudience: string;
  contacts: Array<{
    name: string;
    phone: string;
    email?: string;
    customFields?: Record<string, string>;
  }>;
  scheduledTime?: string;
  concurrencyLimit?: number;
}

/**
 * Campaigns API - V2 Scope (Outbound Calling & Bulk Dialing)
 * Note: V1 is strictly Inbound AI Receptionist. Outbound campaigns are deferred to V2.
 */
export const campaignsApi = {
  getCampaigns: async (): Promise<CampaignData[]> => {
    // V1 strictly inbound: return empty list
    return [];
  },

  createCampaign: async (_data: CreateCampaignRequest): Promise<CampaignData> => {
    throw new Error(
      "Outbound campaigns and automated dialing are disabled in V1 (Inbound Scope Only). This feature is scheduled for V2 release."
    );
  },

  updateCampaignStatus: async (
    _campaignId: string,
    _status: CampaignData["status"]
  ): Promise<CampaignData> => {
    throw new Error("Outbound campaigns are disabled in V1.");
  },
};
