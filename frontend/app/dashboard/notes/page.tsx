import { redirect } from "next/navigation";

// Call reviews moved to /dashboard/call-reviews; old links and bookmarks keep working, query string included.
export default function NotesRedirect({
  searchParams,
}: {
  searchParams: Record<string, string | string[] | undefined>;
}) {
  const params = searchParams;
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (Array.isArray(value)) value.forEach((v) => qs.append(key, v));
    else if (value !== undefined) qs.set(key, value);
  }
  const suffix = qs.toString();
  redirect(suffix ? `/dashboard/call-reviews?${suffix}` : "/dashboard/call-reviews");
}
