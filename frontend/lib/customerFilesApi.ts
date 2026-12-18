import { API_URL, apiFetch, getAuthHeaders } from "@/lib/api";

// Each customer's own file (an invoice, a ticket) that a template with "Each customer's own file" carries.
// Backend: app/routes/record_files.py, app/services/record_files.py.

export interface CustomerFile {
  id: string;
  lead_id: string;
  deal_id: string | null;
  booking_id: string | null;
  kind: "document" | "image" | "video";
  mime_type: string;
  size_bytes: number;
  filename: string;
  template_name: string | null;
  source: "upload" | "api";
  created_at: string;
  delete_after: string | null;
}

export interface FileTarget {
  id: string;
  label: string;
}

const BASE = "/api/v1/customer-files";

export function listFiles(leadId: string): Promise<{ files: CustomerFile[] }> {
  return apiFetch(`${BASE}?lead_id=${encodeURIComponent(leadId)}`);
}

export function fileTargets(leadId: string): Promise<{ deals: FileTarget[]; bookings: FileTarget[] }> {
  return apiFetch(`${BASE}/targets?lead_id=${encodeURIComponent(leadId)}`);
}

export async function attachFile(file: File, leadId: string, target: { dealId?: string; bookingId?: string }): Promise<CustomerFile> {
  const fd = new FormData();
  fd.append("file", file);
  fd.append("lead_id", leadId);
  if (target.dealId) fd.append("deal_id", target.dealId);
  if (target.bookingId) fd.append("booking_id", target.bookingId);
  const res = await fetch(`${API_URL}${BASE}`, { method: "POST", body: fd, headers: await getAuthHeaders() });
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(typeof err?.detail === "string" ? err.detail : "Couldn't add that file. Try again.");
  }
  return res.json();
}

export function fileLink(id: string): Promise<{ url: string }> {
  return apiFetch(`${BASE}/${id}/link`);
}

export function deleteFile(id: string): Promise<{ ok: boolean }> {
  return apiFetch(`${BASE}/${id}`, { method: "DELETE" });
}
