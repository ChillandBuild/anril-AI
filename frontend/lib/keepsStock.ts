import { apiFetch } from "@/lib/api";

/**
 * Settings > Business details & bills > "Do you keep stock of goods?" (backend services/keeps_stock.py).
 * Off hides the stock screens and stock wording and turns off the AI's out-of-stock handling.
 */
export function fetchKeepsStock(): Promise<{ keeps_stock: boolean }> {
  return apiFetch<{ keeps_stock: boolean }>("/api/v1/settings/keeps-stock");
}

export function saveKeepsStock(value: boolean): Promise<{ keeps_stock: boolean }> {
  return apiFetch<{ keeps_stock: boolean }>("/api/v1/settings/keeps-stock", {
    method: "PUT",
    body: JSON.stringify({ keeps_stock: value }),
  });
}
