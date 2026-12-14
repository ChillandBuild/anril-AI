"use client";
import Link from "next/link";
import { ConsoleLogin } from "@/components/console-login";
import { safeOperatorNext } from "@/lib/claude-access";

export default function OperatorLoginPage() {
  return (
    <ConsoleLogin
      name="operator"
      title="Admin Console"
      deniedMessage="Access denied. This console is for Anril AI admins only."
      // Coming from the Claude consent screen? Go back there. Anything else is ignored.
      destination={() => safeOperatorNext(new URLSearchParams(window.location.search).get("next")) ?? "/operator/attention"}
      footer={
        <>
          Client dashboard?{" "}
          <Link href="/login" className="text-primary hover:underline">Login here</Link>
        </>
      }
    />
  );
}
