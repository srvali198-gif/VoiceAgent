import PolicyPage from "@/components/PolicyPage";

export const metadata = {
  title: "Terms of Service | Callwise AI",
  description: "These terms govern your use of Callwise AI at callwise.in. If you use the service for an organization, you must have permission to act on its behalf.",
  alternates: { canonical: "https://callwise.in/terms" },
};

export default function Page() {
  return (
    <PolicyPage
      title="Terms of Service"
      intro="These terms govern your use of Callwise AI at callwise.in. If you use the service for an organization, you must have permission to act on its behalf."
      sections={[
        ["accounts", "Workspace access", <><p>Provide accurate account information, protect your sign-in credentials and give access only to authorized team members. Contact us promptly if you suspect unauthorized activity.</p></>],
        ["calls", "Calls and consent", <><p>Contact people only when authorized. Provide required notices about AI agents and call recording, obtain any necessary consent, respect opt-outs and follow applicable calling restrictions. Do not use Callwise for impersonation, harassment, fraud, spam or unauthorized collection of personal information.</p></>],
        ["content", "Your content", <><p>Upload only contact lists, recordings, instructions and documents you have the right to use. You retain your rights in that content and authorize us to process it to provide the service. Review your knowledge base and test agent responses before enabling live calls.</p></>],
        ["accuracy", "AI responses and booking", <><p>AI agents may mishear names, dates or requests and can give inaccurate answers. Provide human review for important decisions. Callwise is not an emergency service.</p><p>Connect only calendars you are authorized to manage. Check the selected account, time zone and appointment details before confirming. A free slot is not a reservation. If confirmation is interrupted, check Google Calendar before retrying to avoid duplicate bookings.</p></>],
        ["fees", "Plans and billing", <><p>Charges depend on your selected plan, usage and any separate agreement with Callwise AI. Review the prices and limits shown before purchasing. Contact support with your workspace name and invoice reference for billing questions, cancellations or refund requests.</p></>],
        ["access", "Availability and suspension", <><p>Calls and scheduling depend on network, telephony and third-party services. Interruptions can occur. We may restrict or suspend access to address abuse, unauthorized use or threats to the service. Contact support to request a review or close a workspace.</p></>],
        ["privacy", "Privacy and updates", <><p>Read our <a href="/privacy">Privacy Policy</a> for details on recordings, Google permissions and deletion requests. We publish updated terms here with their effective date.</p></>]
      ]}
    />
  );
}
