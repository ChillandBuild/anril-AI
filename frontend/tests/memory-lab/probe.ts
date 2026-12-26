// Shared by the locked tests (must find nothing) and one offline test (must find data, so the check itself is proven).

/** A phrase from every kind of data the pages hold: demo text, real test text, client names, page furniture. */
export const DATA = /Bangalore|Demo A: Ninai|Round 3|User lives in|Simulated offline|astrotamil|Test run/i;

/** Next's page-data request, which always answers 200. */
export const RSC = { RSC: "1" };

/** The same, claiming the layouts are already on screen, so only the page's own check stands in the way. */
export const pageOnly = (slug: string) => {
  const page = ["__PAGE__", {}, null, "refetch"];
  const lab = ["memory-lab", { children: slug ? [slug, { children: page }] : page }];
  return { RSC: "1", "Next-Router-State-Tree": encodeURIComponent(JSON.stringify(["", { children: ["developer", { children: ["(memory-lab)", { children: lab }] }] }])) };
};
