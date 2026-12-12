"use client";
import { OwnerWhatsappPanel } from "../OwnerWhatsappPanel";

// Settings → Anril in WhatsApp. The backend decides who may see what (owner only, and only a client
// it is switched on for); the panel shows its answer.
export default function OwnerWhatsappSettingsPage() {
  return <OwnerWhatsappPanel />;
}
