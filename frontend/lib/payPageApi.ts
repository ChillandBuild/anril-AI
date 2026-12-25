// Anril's own pay page (/pay/[token]): public, the bill token is the key. The backend asks
// Razorpay directly whether a payment went through (backend/app/services/pay_page.py).
const API_URL = process.env.NEXT_PUBLIC_API_URL || "https://aira-ai-5tfr.onrender.com";
const BASE = `${API_URL}/api/v1/public/bills`;

export type PayState = "open" | "paid" | "part_paid" | "expired" | "closed";

export type PayPage = {
  business: string;
  number: string;
  items: { name: string; qty: number; line_total_paise: number }[];
  total_paise: number;
  paid_paise: number;
  balance_paise: number;
  is_booking: boolean;
  whatsapp: string | null;
  prefill: { contact?: string; name?: string };
  state: PayState;
  amount_paise: number;
};

export type PayStart = {
  order_id: string;
  amount_paise: number;
  key: string;
  business: string;
  description: string;
  prefill: { contact?: string; name?: string };
};

export class PayApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}/${path}`, init);
  } catch {
    throw new PayApiError("No internet connection. Check it and try again.", 0);
  }
  if (!res.ok) {
    let detail = "Something went wrong. Try again in a minute.";
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      /* keep the plain message */
    }
    throw new PayApiError(detail, res.status);
  }
  return res.json() as Promise<T>;
}

const enc = encodeURIComponent;

export const getPayPage = (token: string) => call<PayPage>(`${enc(token)}/pay`);

export const startPay = (token: string) => call<PayStart>(`${enc(token)}/pay/start`, { method: "POST" });

export const confirmPay = (token: string, orderId: string, paymentId: string) =>
  call<PayPage>(`${enc(token)}/pay/confirm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ order_id: orderId, payment_id: paymentId }),
  });

export function rupees(paise: number): string {
  const r = paise / 100;
  return "₹" + r.toLocaleString("en-IN", { minimumFractionDigits: r % 1 ? 2 : 0, maximumFractionDigits: 2 });
}

/** Razorpay's Checkout script, loaded once when the customer taps Pay. */
export function loadCheckout(): Promise<void> {
  const w = window as unknown as { Razorpay?: unknown };
  if (w.Razorpay) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = "https://checkout.razorpay.com/v1/checkout.js";
    s.async = true;
    s.onload = () => resolve();
    s.onerror = () => reject(new PayApiError("Couldn't open the payment window. Check your internet and try again.", 0));
    document.body.appendChild(s);
  });
}
