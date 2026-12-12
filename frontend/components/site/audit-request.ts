// The free AI website audit form's logic. It goes to the same place as the demo form (see demo-request.ts);
// `form` tells the team on the lead's note which of the two the visitor filled.
import { INDUSTRY_OPTIONS, companyError, nameError, onlyErrors, phoneError, postSiteForm, type SubmitResult } from "./demo-request";

export const AUDIT_PATH = "/free-ai-website-audit";
export const AUDIT_LABEL = "Get a free AI website audit";

export type AuditFields = { name: string; phone: string; company: string; website: string; businessType: string; city: string };

// "example.com", with or without https:// and a path. 200 is the most the intake keeps of one answer.
const SITE_RE = /^(https?:\/\/)?([a-z0-9-]+\.)+[a-z]{2,}([/?#]\S*)?$/i;
const MAX_WEBSITE = 200;
const MAX_CITY = 60;

/** The website may be left empty: a business with no website yet can ask too. */
function websiteError(raw: string): string {
  const site = raw.trim();
  return !site || (site.length <= MAX_WEBSITE && SITE_RE.test(site)) ? "" : "Enter a website address like example.com, or leave this empty.";
}

function cityError(raw: string): string {
  const city = raw.trim();
  if (!city) return "Enter your city.";
  return city.length > MAX_CITY ? `Keep the city under ${MAX_CITY} characters.` : "";
}

export function validateAudit(f: AuditFields): Partial<Record<keyof AuditFields, string>> {
  return onlyErrors({
    name: nameError(f.name),
    phone: phoneError(f.phone),
    company: companyError(f.company),
    website: websiteError(f.website),
    businessType: INDUSTRY_OPTIONS.includes(f.businessType) ? "" : "Choose your type of business.",
    city: cityError(f.city),
  });
}

export function submitAudit(f: AuditFields, honeypot: string): Promise<SubmitResult> {
  return postSiteForm(
    {
      form: "Free AI website audit",
      name: f.name.trim(),
      phone: f.phone.trim(),
      company: f.company.trim(),
      website: f.website.trim() || "No website yet",
      business_type: f.businessType,
      city: f.city.trim(),
    },
    honeypot,
  );
}
