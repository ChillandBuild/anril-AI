"use client";

import Script from "next/script";
import { useEffect } from "react";
import { ADS_ID, rememberGclid, sessionStore, trackLead, withGoogleText } from "./google-ads";

const GTAG_INIT = `window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}gtag('js',new Date());gtag('config','${ADS_ID}');`;

/** The Google Ads tag for the public site only (mounted in SiteChrome, never on app pages). Counts each
 *  wa.me tap as a lead, and gives visitors from a Google ad the "(G)" WhatsApp text. */
export function GoogleAdsTag() {
  useEffect(() => {
    // Save the gclid on landing, so it still counts after the visitor moves to another page.
    rememberGclid(window.location.search, sessionStore());

    function onClick(e: MouseEvent) {
      const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>('a[href*="wa.me/"]') : null;
      if (!link) return;
      trackLead({ beacon: true });
      if (rememberGclid(window.location.search, sessionStore())) link.href = withGoogleText(link.href);
    }
    // Capture phase: runs before the browser follows the link, so the new href is the one it opens.
    document.addEventListener("click", onClick, true);
    return () => document.removeEventListener("click", onClick, true);
  }, []);

  return (
    <>
      <Script src={`https://www.googletagmanager.com/gtag/js?id=${ADS_ID}`} strategy="afterInteractive" />
      <Script id="google-ads-init" strategy="afterInteractive">
        {GTAG_INIT}
      </Script>
    </>
  );
}
