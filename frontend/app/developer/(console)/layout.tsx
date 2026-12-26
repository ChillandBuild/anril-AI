import { redirect } from "next/navigation";
import { BackendUnreachable } from "@/components/backend-unreachable";
import { checkConsoleAccess } from "@/lib/console-access";
import { createDeveloperClient } from "@/lib/supabase/server";
import { DeveloperSidebar } from "./sidebar";

export default async function DeveloperLayout({ children }: { children: React.ReactNode }) {
  const supabase = await createDeveloperClient();
  const { data: { user } } = await supabase.auth.getUser();
  if (!user) redirect("/developer/login");

  const { data: { session } } = await supabase.auth.getSession();
  const access = await checkConsoleAccess("developer", session?.access_token, 8000);
  if (access === "denied") redirect("/developer/login");
  if (access === "unreachable") return <BackendUnreachable />;

  return (
    <div className="min-h-screen bg-background lg:flex">
      <DeveloperSidebar userEmail={user.email || ""} memoryLab={process.env.MEMORY_LAB === "developer"} />
      <main className="min-w-0 flex-1">{children}</main>
    </div>
  );
}
