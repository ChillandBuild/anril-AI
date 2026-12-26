import { test, expect, HOME } from "../guard";

const path = HOME + "/live";
test.beforeEach(async ({context}) => {
  const session = { access_token:"offline-test-token", refresh_token:"offline-refresh",
    expires_at: Math.floor(Date.now()/1000)+3600, token_type:"bearer", user:{id:"dev", email:"dev@example.test"} };
  await context.addCookies([{name:"sb-developer-auth-token", value:"base64-"+Buffer.from(JSON.stringify(session)).toString("base64url"), url:"http://127.0.0.1:3417"}]);
});

for (const width of [1440,390]) {
  test("developer feed at " + width, async ({page}) => {
    await page.setViewportSize({width,height:900});
    await page.goto(path);
    const select = page.getByRole("combobox", {name:"Client"});
    await select.selectOption("a");
    await page.getByText("Read events").click();
    await expect(page.locator("article")).toHaveCount(2);
    await expect(page.getByText("Playground",{exact:true})).toHaveCount(2);
    await page.getByText("Refresh",{exact:true}).click();
    await expect(page.getByText("Refresh",{exact:true})).toBeVisible();
    await expect(page.locator("details")).toHaveCount(2);
    await page.locator("summary").first().click();
    await expect(page.getByText("42",{exact:true}).first()).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if (process.env.MEMORY_LAB_SHOTS) await page.screenshot({path: process.env.MEMORY_LAB_SHOTS + "/mock-live-" + width + ".png", fullPage:true});
    await select.selectOption("b");
    await expect(page.locator("article")).toHaveCount(0);
    await page.getByText("Read events").click();
    await expect(page.getByText("Connected API",{exact:true})).toBeVisible();
    await expect(page.getByText("Latency Not recorded")).toBeVisible();
    await select.selectOption("empty");
    await page.getByText("Read events").click();
    await expect(page.getByText("No events recorded.")).toBeVisible();
  });
}

test("late results cannot follow a client switch", async ({page}) => {
  await page.goto(path);
  const select = page.getByRole("combobox", {name:"Client"});
  let release!: () => void;
  const delayed = new Promise<void>(resolve => {release = resolve;});
  await page.route("**/live/events?tenant_id=a*", async route => {
    const response = await route.fetch();
    await delayed;
    await route.fulfill({response});
  });
  await select.selectOption("a");
  await page.getByText("Read events").click();
  await expect(page.getByText("Loading…",{exact:true})).toBeVisible();
  await select.selectOption("b");
  release();
  await page.getByText("Read events").click();
  await expect(page.getByText("Connected API",{exact:true})).toBeVisible();
  await expect(page.locator("article")).toHaveCount(1);
});

test("unauthorized client and cursor paging", async ({context}) => {
  const get = (id:string, after:string) => context.request.get(path+"/events?tenant_id="+id+"&after="+after+"&limit=1");
  expect((await get("other","0")).status()).toBe(403);
  const first = await get("a","0");
  expect(first.headers()["cache-control"]).toContain("no-store");
  expect(await first.json()).toMatchObject({nextCursor:"1",hasMore:true});
  expect(await (await get("a","1")).json()).toMatchObject({nextCursor:"2",hasMore:false});
  await context.clearCookies();
  expect((await get("a","0")).status()).toBe(401);
});

test("pagination retains repeated stages, then clears evidence on invalid data", async ({page}) => {
  await page.goto(path);
  await page.getByRole("combobox", {name:"Client"}).selectOption("a");
  const cursors:string[] = [];
  await page.route("**/live/events?*", async route => {
    const after = new URL(route.request().url()).searchParams.get("after")!;
    cursors.push(after);
    const header = {tenantId:"a",contractVersion:"memory-lab-1"};
    const eventId = after === "0" ? "1" : "2";
    const event = {...header, eventId, engine:"mem0_oss", stage:"storage", traceId:"a".repeat(32),
      outcome:"passed", chatSource:"playground", at:"2026-12-31T18:30:00Z"};
    await route.fulfill({json:{...header, events:[event,event], nextCursor:eventId, hasMore:after === "0"}});
  });
  await page.getByText("Read events").click();
  await page.getByText("Load more").click();
  await expect(page.locator("article")).toHaveCount(1);
  await expect(page.locator("details")).toHaveCount(2);
  await page.getByText("Refresh",{exact:true}).click();
  await expect(page.getByRole("alert").filter({hasText:"failed validation"})).toBeVisible();
  await expect(page.locator("article")).toHaveCount(0);
  expect(cursors).toEqual(["0","1","2"]);
});

test("shows a turn's answer verdict separately from each operation", async ({page}) => {
  const header = {tenantId:"a", contractVersion:"memory-lab-1"};
  const reply = {...header, engine:"mem0_oss", stage:"final_reply", outcome:"passed",
    chatSource:"playground", at:"2026-12-31T18:30:00Z"};
  const correctedTrace = "a".repeat(32);
  await page.route("**/live/events?*", async route => {
    const firstPage = new URL(route.request().url()).searchParams.get("after") === "0";
    const events = firstPage ? [
      {...reply, eventId:"1", traceId:correctedTrace, verdict:"correct"},
      {...reply, eventId:"2", traceId:"b".repeat(32), verdict:"incorrect"},
      {...reply, eventId:"3", traceId:"c".repeat(32)},
      {...reply, eventId:"4", traceId:"d".repeat(32), verdict:"inconclusive"},
    ] : [
      {...reply, eventId:"5", traceId:correctedTrace, verdict:"incorrect"},
    ];
    await route.fulfill({json:{...header, events, nextCursor:firstPage ? "4" : "5", hasMore:firstPage}});
  });

  await page.goto(path);
  await page.getByRole("combobox", {name:"Client"}).selectOption("a");
  await page.getByRole("button", {name:"Read events"}).click();
  const correctedTurn = page.locator("article").filter({hasText:correctedTrace});
  const incorrectTurn = page.locator("article").filter({hasText:"b".repeat(32)});
  await expect(page.getByText("Answer correctness", {exact:true})).toHaveCount(4);
  await expect(correctedTurn.getByText("Correct", {exact:true})).toBeVisible();
  await expect(incorrectTurn.getByText("Incorrect", {exact:true})).toBeVisible();
  await expect(incorrectTurn.getByText("Operation succeeded", {exact:true})).toBeVisible();
  await expect(page.getByText("Not evaluated", {exact:true})).toHaveCount(1);
  await expect(page.getByText("Inconclusive", {exact:true})).toHaveCount(1);

  await page.getByRole("button", {name:"Load more"}).click();
  await expect(correctedTurn.getByText("Inconclusive", {exact:true})).toBeVisible();
  await expect(correctedTurn.getByText("Operation succeeded", {exact:true})).toHaveCount(2);
});

test("reloads previously read pages to pick up new and revoked reviews", async ({page}) => {
  const header = {tenantId:"a", contractVersion:"memory-lab-1"};
  const reply = {...header, engine:"mem0_oss", stage:"final_reply", outcome:"passed",
    chatSource:"playground", at:"2026-12-31T18:30:00Z"};
  const first = {...reply, eventId:"1", traceId:"a".repeat(32)};
  const second = {...reply, eventId:"2", traceId:"b".repeat(32)};
  const third = {...reply, eventId:"3", traceId:"c".repeat(32)};
  const cursors: string[] = [];
  let reviewsUpdated = false;
  await page.route("**/live/events?*", async route => {
    const after = new URL(route.request().url()).searchParams.get("after")!;
    cursors.push(after);
    const events = after === "0" ? [reviewsUpdated ? {...first, verdict:"correct"} : first]
      : after === "1" ? [reviewsUpdated ? second : {...second, verdict:"incorrect"}]
      : after === "2" && reviewsUpdated ? [third] : [];
    await route.fulfill({json:{...header, events, nextCursor:events[0]?.eventId ?? after,
      hasMore:after === "0" || (after === "1" && reviewsUpdated)}});
  });

  await page.goto(path);
  await page.getByRole("combobox", {name:"Client"}).selectOption("a");
  await page.getByRole("button", {name:"Read events"}).click();
  await page.getByRole("button", {name:"Load more"}).click();
  const firstTurn = page.locator("article").filter({hasText:first.traceId});
  const secondTurn = page.locator("article").filter({hasText:second.traceId});
  await expect(firstTurn.getByText("Not evaluated", {exact:true})).toBeVisible();
  await expect(secondTurn.getByText("Incorrect", {exact:true})).toBeVisible();
  await page.getByRole("button", {name:"Refresh", exact:true}).click();
  await expect(page.getByRole("button", {name:"Refresh", exact:true})).toBeEnabled();
  expect(cursors).toEqual(["0", "1", "2"]);

  reviewsUpdated = true;
  await page.getByRole("button", {name:"Reload reviews"}).click();
  await expect(firstTurn.getByText("Correct", {exact:true})).toBeVisible();
  await expect(secondTurn.getByText("Not evaluated", {exact:true})).toBeVisible();
  await expect(page.locator("article")).toHaveCount(2);
  expect(cursors).toEqual(["0", "1", "2", "0", "1"]);

  await page.getByRole("button", {name:"Load more"}).click();
  await expect(page.locator("article")).toHaveCount(3);
  expect(cursors).toEqual(["0", "1", "2", "0", "1", "2"]);
});
