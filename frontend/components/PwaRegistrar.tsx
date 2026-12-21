"use client";

import { useEffect } from "react";
import { syncPushSubscription } from "@/lib/push";

const SERVICE_WORKER_PATH = "/sw.js";

export function PwaRegistrar() {
  useEffect(() => {
    if (process.env.NODE_ENV !== "production") {
      return;
    }

    if (!("serviceWorker" in navigator)) {
      return;
    }

    // A customer's WhatsApp shop page (/shop/...) and the staff attendance pages (/attendance/...) are not the Anril app:
    // no service worker or push there.
    if (/^\/(shop|attendance)\//.test(window.location.pathname)) {
      return;
    }

    const registerServiceWorker = async () => {
      try {
        await navigator.serviceWorker.register(SERVICE_WORKER_PATH, {
          scope: "/",
        });
        void syncPushSubscription().catch(() => {});
      } catch (error) {
        console.warn("Anril PWA service worker registration failed.", error);
      }
    };

    if (document.readyState === "complete") {
      void registerServiceWorker();
      return;
    }

    window.addEventListener("load", registerServiceWorker);

    return () => {
      window.removeEventListener("load", registerServiceWorker);
    };
  }, []);

  return null;
}
