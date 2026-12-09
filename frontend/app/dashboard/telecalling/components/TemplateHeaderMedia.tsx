import type { SendDetailsTemplate } from "@/lib/api";

/** The picture, video or document a template opens with, shown above its text in a send preview. */
export function TemplateHeaderMedia({ template }: { template: Pick<SendDetailsTemplate, "header_media_type" | "header_media_url"> }) {
  const kind = (template.header_media_type || "").toUpperCase();
  if (!kind || !template.header_media_url) return null;
  if (kind === "IMAGE") {
    return (
      // eslint-disable-next-line @next/next/no-img-element -- a template's own picture on any host; next/image would need every host listed
      <img
        src={template.header_media_url}
        alt="The template's picture"
        className="mb-2 max-h-40 w-full rounded-lg object-cover"
      />
    );
  }
  return (
    <div className="mb-2 flex h-14 items-center justify-center rounded-lg bg-white/70 font-body text-[11px] text-[#64748b]">
      {kind === "VIDEO" ? "The template's video goes with it" : "The template's document goes with it"}
    </div>
  );
}
