import PolicyPage from "@/components/PolicyPage";

export const metadata = {
  title: "Privacy Policy | Callwise AI",
  description: "Callwise AI helps businesses answer calls, follow up with customers and schedule appointments. This policy explains what happens to your information when you use Callwise or speak with a business that uses our agents.",
  alternates: { canonical: "https://callwise.in/privacy" },
};

export default function Page() {
  return (
    <PolicyPage
      title="Privacy Policy"
      intro="Callwise AI helps businesses answer calls, follow up with customers and schedule appointments. This policy explains what happens to your information when you use Callwise or speak with a business that uses our agents."
      sections={[
        ["information", "Information we collect", <><p>We process account details such as names, workspaces, email addresses, phone numbers, billing records and sign-in activity. Businesses provide agent instructions, knowledge documents and contact lists.</p><p>Depending on the features used, we process caller numbers, call times, audio, recordings, transcripts, summaries, follow-up requests and appointment details. We also collect technical information such as IP addresses and error logs to operate and protect the service.</p></>],
        ["use", "How we use information", <><p>We use this information to authenticate users, route calls, generate voice responses, show call history and analytics, schedule appointments, bill for usage and resolve support or security issues. A business using Callwise determines the purpose of its calls and who in its workspace can review them.</p></>],
        ["google", "Google sign-in and Calendar", <><p>If you sign in with Google, we use your Google account identifier, email and available profile details to create or match your account. Calendar access is a separate choice for workspace administrators. Callers do not need to connect a Google account.</p><p>When you connect Calendar, Callwise checks busy intervals on your primary calendar for the requested time. This check does not request event titles, descriptions or guests. When an administrator confirms a booking, we check again and send the appointment title and start and end times to Google to create the event. The permission to manage events on calendars you own is broader than the features we use. Our scheduling integration creates events on the primary calendar and does not edit or delete existing events.</p><p>We use Google data only for sign-in and scheduling. We do not sell Google data or use it for advertising or AI model training. Our use and transfer of Google user data follow the <a href="https://developers.google.com/terms/api-services-user-data-policy">Google API Services User Data Policy</a>, including its Limited Use requirements.</p></>],
        ["sharing", "Who receives information", <><p>Authorized workspace members can access information according to their role. We share data as needed with providers of hosting, authentication, telephony, speech processing, AI responses, payments and connected services to deliver those features. We may also disclose information when required by law. Connecting Calendar does not give callers access to your calendar.</p></>],
        ["security", "Storage and security", <><p>Callwise uses workspace access controls and encrypted connections. We store an encrypted Google Calendar refresh token on our server for each connected workspace so administrators can schedule without signing in each time. The availability check uses busy intervals for the requested slot and does not save a copy of your calendar.</p></>],
        ["retention", "Retention and disconnection", <><p>We retain account and workspace records while needed to provide the service, resolve disputes and meet applicable recordkeeping requirements. Retention for recordings and transcripts depends on the workspace arrangement. Copies in backups may remain until backup rotation.</p><p>To stop scheduling access, open Appointments in the relevant workspace and select Disconnect. This deletes the saved Calendar token for that workspace. You can also revoke access in <a href="https://myaccount.google.com/connections">Google Account connections</a>. Existing appointments remain in Google Calendar until you remove them there.</p></>],
        ["requests", "Access and deletion requests", <><p>Email <a href="mailto:support@callwise.in">support@callwise.in</a> to request access, correction or deletion, including deletion of Google account data held by Callwise. Identify your workspace or the business you called and the approximate call date. Do not send passwords or verification codes. We may verify your identity and coordinate with the business before acting. We will explain any records we must retain.</p></>]
      ]}
    />
  );
}
