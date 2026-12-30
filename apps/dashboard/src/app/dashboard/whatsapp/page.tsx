"use client";

import React from "react";
import { PageHeader } from "@/components/cw/shell/Shell";
import WhatsAppLiveWorkspace from "@/components/dashboard/views/WhatsAppLiveWorkspace";
import MessageWriterCard from "@/components/dashboard/components/MessageWriterCard";

// The inbox, templates and connect flow are the existing, working WhatsApp workspace
// (it already shows a "connect first" state until Meta is linked); only the frame is new.
export default function WhatsAppPage() {
  return (
    <div>
      <PageHeader title="WhatsApp" helper="Connect your WhatsApp Business number, then reply to people and send approved messages." />
      <div className="space-y-5">
        <WhatsAppLiveWorkspace />
        <MessageWriterCard />
      </div>
    </div>
  );
}
