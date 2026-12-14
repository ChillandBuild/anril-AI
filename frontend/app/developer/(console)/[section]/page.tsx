import { notFound } from "next/navigation";
import { Hammer } from "lucide-react";
import { developerPage } from "../../nav";

/** Any console page that is not built yet. */
export default function DeveloperComingSoon({ params }: { params: { section: string } }) {
  const page = developerPage(params.section);
  if (!page?.soon) notFound();
  return (
    <div className="mx-auto max-w-5xl px-5 py-8 lg:px-8">
      <h1 className="text-2xl font-bold text-ink">{page.label}</h1>
      <div className="mt-6 flex flex-col items-center rounded-card border border-border bg-white px-6 py-16 text-center shadow-sm">
        <span className="flex h-12 w-12 items-center justify-center rounded-card bg-primary-light text-primary">
          <Hammer size={22} aria-hidden />
        </span>
        <p className="mt-4 text-sm font-semibold text-ink">Not built yet</p>
        <p className="mt-1 max-w-md text-sm leading-relaxed text-ink-secondary">{page.soon}</p>
      </div>
    </div>
  );
}
