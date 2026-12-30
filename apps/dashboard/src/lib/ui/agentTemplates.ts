/**
 * Starter templates for the Create AI Voice Agent wizard.
 * Picking one pre-fills the Knowledge step (what the agent does on calls + fact ideas)
 * and suggests a voice. Everything stays editable. Copy only: no backend change.
 */
export type TemplateIcon =
  | "college"
  | "hospital"
  | "coaching"
  | "realestate"
  | "dealership"
  | "restaurant"
  | "support"
  | "bfsi"
  | "interiors"
  | "scratch";

export interface AgentTemplate {
  id: string;
  icon: TemplateIcon;
  title: string;
  description: string;
  namePlaceholder: string;
  instructions: string;
  factIdeas: string[];
  voiceId: string; // Sarvam bulbul:v3 speaker from data/mock/voiceLibrary.ts
  /** Optional card photo under /public/templates (freely licensed; source listed in public/templates/CREDITS.md). */
  image?: string;
}

export const AGENT_TEMPLATES: AgentTemplate[] = [
  {
    id: "college",
    icon: "college",
    image: "/templates/college.jpg",
    title: "College / Admissions",
    description: "Answers questions on courses, fees, eligibility and admissions, and takes the caller's details.",
    namePlaceholder: "e.g. Ria - TechPark",
    instructions:
      "Help students and parents with admissions. Tell them about courses, fees, duration, eligibility and timings. Ask for the caller's name, course of interest and city, and offer a call back from the admissions team.",
    factIdeas: ["Courses offered and their duration", "Fee for each course", "Eligibility for each course", "Admission dates and timings"],
    voiceId: "ritu",
  },
  {
    id: "hospital",
    icon: "hospital",
    image: "/templates/hospital.jpg",
    title: "Hospital / Clinic",
    description: "Shares doctor timings, departments and visiting hours, and helps callers book an appointment.",
    namePlaceholder: "e.g. Sana - Sunrise Hospital",
    instructions:
      "Help patients with general information: departments, doctors and their timings, visiting hours and how to book an appointment. Never give medical advice. For an emergency, ask the caller to come to the emergency ward or call the ambulance number right away.",
    factIdeas: ["Departments and doctors with their OPD timings", "Consultation fees", "Emergency and ambulance number", "Insurance and cashless partners"],
    voiceId: "neha",
  },
  {
    id: "coaching",
    icon: "coaching",
    image: "/templates/coaching.jpg",
    title: "Coaching Institute",
    description: "Explains batches, timings and fees, and books a free demo class.",
    namePlaceholder: "e.g. Arjun - Bright Coaching",
    instructions:
      "Help students and parents choose a batch. Explain subjects, batch timings, fees and results. Offer a free demo class and take the caller's name, class and preferred time.",
    factIdeas: ["Batches and their timings", "Fee for each batch", "Demo class availability", "Branch address"],
    voiceId: "priya",
  },
  {
    id: "realestate",
    icon: "realestate",
    image: "/templates/realestate.jpg",
    title: "Real Estate",
    description: "Shares project details, prices and location, and books site visits.",
    namePlaceholder: "e.g. Kiran - Green Homes",
    instructions:
      "Help buyers learn about our projects: location, flat sizes, price range, amenities and possession date. Take the caller's name, budget and preferred project, and offer to book a site visit.",
    factIdeas: ["Projects and their locations", "Flat sizes and price ranges", "Possession dates", "Site visit timings"],
    voiceId: "shubh",
  },
  {
    id: "dealership",
    icon: "dealership",
    image: "/templates/dealership.jpg",
    title: "Car / Bike Dealership",
    description: "Answers model, price and offer questions, and books test drives and service.",
    namePlaceholder: "e.g. Ravi - City Motors",
    instructions:
      "Help customers with models, on-road prices, current offers and service bookings. Take the caller's name, model of interest and preferred date, and offer to book a test drive or a service slot.",
    factIdeas: ["Models and on-road prices", "Current offers", "Showroom and service timings", "Showroom address"],
    voiceId: "kabir",
  },
  {
    id: "restaurant",
    icon: "restaurant",
    image: "/templates/restaurant.jpg",
    title: "Restaurant / Hotel",
    description: "Shares timings, menu highlights and location, and takes table or room bookings.",
    namePlaceholder: "e.g. Meera - Spice Garden",
    instructions:
      "Help guests with opening hours, menu highlights, prices, location and parking. Take table or room bookings with the guest's name, date, time and number of people.",
    factIdeas: ["Opening hours", "Menu highlights and prices", "Address and parking", "Booking rules"],
    voiceId: "simran",
  },
  {
    id: "support",
    icon: "support",
    image: "/templates/support.jpg",
    title: "Customer Support",
    description: "Answers common questions about your business and takes messages for your team.",
    namePlaceholder: "e.g. Asha - Support",
    instructions:
      "Answer common questions about our business politely and briefly. If you don't know the answer, say the team will confirm, and take the caller's name and number.",
    factIdeas: ["Working hours", "Products or services you offer", "Prices", "How to reach a person"],
    voiceId: "ishita",
  },
  {
    id: "bfsi",
    icon: "bfsi",
    image: "/templates/bfsi.jpg",
    title: "Banking & Insurance",
    description: "Answers loan and policy questions, shares EMI and renewal details, and takes the caller's details.",
    namePlaceholder: "e.g. Kiran - Sunrise Finance",
    instructions:
      "Help callers with loan and insurance questions: products, eligibility, documents needed, EMI and renewal dates. Never ask for card numbers, OTPs, PINs or Aadhaar. Take the caller's name and what they need, and offer a call back from an advisor.",
    factIdeas: ["Loan and policy products", "Eligibility and documents", "Interest rates and charges", "Branch timings"],
    voiceId: "ishita",
  },
  {
    id: "interiors",
    icon: "interiors",
    image: "/templates/interiors.jpg",
    title: "Interiors & Construction",
    description: "Explains packages and timelines, and books a site visit or measurement.",
    namePlaceholder: "e.g. Meera - Nest Interiors",
    instructions:
      "Help callers plan interiors or construction work. Explain our packages, materials, price ranges and timelines. Offer a free site visit or measurement and take the caller's name, area and preferred time.",
    factIdeas: ["Packages and what they include", "Price ranges", "Typical timelines", "Areas you serve"],
    voiceId: "ritu",
  },
];

export const SCRATCH_TEMPLATE: AgentTemplate = {
  id: "scratch",
  icon: "scratch",
  title: "Start from scratch",
  description: "A blank agent. You write what it should do and what it knows.",
  namePlaceholder: "e.g. Ria - TechPark",
  instructions: "",
  factIdeas: [],
  voiceId: "ishita",
};
