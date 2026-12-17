"use client";
import { OwnerWhatsappPanel } from "../OwnerWhatsappPanel";

// Settings → Anril in WhatsApp. The backend decides who may see what (the owner or a role with "Use Anril in
// WhatsApp", only for a client it is switched on for, with a primary number); the panel shows its answer.
export default function OwnerWhatsappSettingsPage() {
  return <OwnerWhatsappPanel />;
}
