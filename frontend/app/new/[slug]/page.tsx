import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { LandingPage } from "@/components/site/LandingPage";
import { ALL_LANDINGS, PRODUCT_PAGES, findLanding } from "@/components/site/landing-content";

// Only the product and alternative slugs exist; anything else is a 404.
export const dynamicParams = false;

export function generateStaticParams() {
  return ALL_LANDINGS.map((p) => ({ slug: p.slug }));
}

export function generateMetadata({ params }: { params: { slug: string } }): Metadata {
  const { slug } = params;
  const page = findLanding(ALL_LANDINGS, slug);
  if (!page) return {};
  return { title: { absolute: page.title }, description: page.description, alternates: { canonical: page.path } };
}

export default function ProductLandingPage({ params }: { params: { slug: string } }) {
  const { slug } = params;
  const page = findLanding(ALL_LANDINGS, slug);
  if (!page) notFound();
  const isProduct = PRODUCT_PAGES.some((p) => p.slug === slug);
  return <LandingPage page={page} parent={isProduct ? ["Products", "/product"] : undefined} />;
}
