"use client";

import { useParams } from "next/navigation";
import { Selfie } from "../../parts";

/** One check-in photo, opened from a link in the Excel file "Every mark". */
export default function SelfiePage() {
  const { id } = useParams<{ id: string }>();
  return <Selfie id={Number(id) || 0} className="mx-auto block min-h-40 w-full max-w-md rounded-card" />;
}
