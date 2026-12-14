"use client";
import { ConsoleLogin } from "@/components/console-login";
import { DEVELOPER_HOME } from "../nav";

export default function DeveloperLoginPage() {
  return (
    <ConsoleLogin
      name="developer"
      title="Developer Console"
      deniedMessage="Access denied. This console is for Anril AI developers only."
      destination={() => DEVELOPER_HOME}
    />
  );
}
