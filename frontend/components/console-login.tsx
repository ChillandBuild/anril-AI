"use client";
import { useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { createClient } from "@/lib/supabase/client";
import { checkConsoleAccess, type ConsoleName } from "@/lib/console-access";
import { AnrilLogo } from "@/components/logo";

/** The sign-in page of the Admin and Developer consoles. Which login cookie it writes follows the address
 *  (lib/supabase/client.ts). */
export function ConsoleLogin({ name, title, deniedMessage, destination, footer }: {
  name: ConsoleName;
  title: string;
  deniedMessage: string;
  /** Where to go after signing in; read at that moment, so it may look at the address. */
  destination: () => string;
  footer?: ReactNode;
}) {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function handleLogin(e: React.FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError(null);

    const supabase = createClient();

    try {
      const { data, error: signInError } = await supabase.auth.signInWithPassword({
        email: email.trim(),
        password,
      });

      if (signInError) throw new Error("Invalid email or password");

      const access = await checkConsoleAccess(name, data.session?.access_token);
      if (access !== "ok") {
        await supabase.auth.signOut({ scope: "local" });
        setError(access === "denied" ? deniedMessage : "Can't reach the server. Try again in a minute.");
        return;
      }

      router.push(destination());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Login failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen bg-background flex items-center justify-center px-4">
      <div className="w-full max-w-sm">
        <div className="text-center mb-8">
          <div className="flex justify-center mb-2">
            <AnrilLogo className="h-7 w-auto text-ink" />
          </div>
          <p className="text-xs text-ink-muted mt-1.5 uppercase tracking-widest font-semibold font-label">
            {title}
          </p>
        </div>

        <div className="bg-white rounded-card shadow-card border border-border p-8">
          <form onSubmit={handleLogin} className="space-y-4">
            {error && (
              <div className="p-3 bg-red-50 border border-red-200 rounded-lg text-sm text-red-700 font-body">
                {error}
              </div>
            )}
            <div>
              <label className="text-sm font-medium text-ink block mb-1.5 font-label">Email</label>
              <input
                type="email"
                value={email}
                onChange={e => setEmail(e.target.value)}
                required
                autoFocus
                className="w-full px-3 py-2 border border-border rounded-xl text-ink placeholder-ink-muted focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary font-body"
                placeholder="you@example.com"
              />
            </div>
            <div>
              <label className="text-sm font-medium text-ink block mb-1.5 font-label">Password</label>
              <input
                type="password"
                value={password}
                onChange={e => setPassword(e.target.value)}
                required
                className="w-full px-3 py-2 border border-border rounded-xl text-ink placeholder-ink-muted focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary font-body"
                placeholder="••••••••"
              />
            </div>
            <button
              type="submit"
              disabled={loading}
              className="w-full bg-primary hover:bg-primary-dark text-white font-medium py-2 rounded-xl transition-colors disabled:opacity-50 font-display"
            >
              {loading ? "Verifying..." : "Sign in"}
            </button>
          </form>
        </div>

        {footer && <p className="text-center text-xs text-ink-muted mt-6 font-body">{footer}</p>}
      </div>
    </div>
  );
}
