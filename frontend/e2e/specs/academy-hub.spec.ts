/**
 * The academy hub (`/app` on the product host) and the app-only "Switch
 * academy" links.
 *
 * playwright.config.ts makes 127.0.0.1 a product host, so the hub is served
 * there; localhost stays a tenant host. Academy hosts are intercepted, so no
 * request leaves the machine. Synthetic data only.
 */

import { test, expect } from "../fixtures/mock-api";
import type { Page } from "@playwright/test";

const BLNO_LOGIN = "https://blno-academy.courtmastr.com/login?from=hub";
const LAST_KEY = "cm.hub.lastAcademy";

function hubUrl(baseURL: string | undefined, query = ""): string {
  const url = new URL(`/app${query}`, baseURL);
  url.hostname = "127.0.0.1";
  return url.toString();
}

async function stubAcademyHosts(page: Page): Promise<void> {
  await page.route(/^https:\/\/[a-z0-9-]+\.courtmastr\.com\//, (route) =>
    route.fulfill({ status: 200, contentType: "text/html", body: "<h1>Academy sign in</h1>" }),
  );
}

/** An app shell; `hubBuild` adds the user-agent marker of builds that can open the hub. */
async function pretendNativeApp(page: Page, { hubBuild = true } = {}): Promise<void> {
  await page.addInitScript((withMarker) => {
    (window as unknown as { Capacitor: unknown }).Capacitor = {
      isNativePlatform: () => true,
      getPlatform: () => "ios",
    };
    if (withMarker) {
      const ua = `${navigator.userAgent} CourtMastrNativeAuth/1 CourtMastrHub/1`;
      Object.defineProperty(navigator, "userAgent", { get: () => ua });
    }
  }, hubBuild);
}

test.describe("academy hub", () => {
  test.beforeEach(async ({ page }) => {
    const academies = [
      { slug: "blno-academy", name: "BLNO Academy" },
      { slug: "demo-academy", name: "Demo Academy" },
      ...Array.from({ length: 12 }, (_, index) => ({
        slug: `shuttle-${index + 1}`,
        name: `Shuttle Club ${index + 1}`,
      })),
    ];
    await page.route("**/api/v2/public/directory?*", (route) => {
      const { searchParams } = new URL(route.request().url());
      const query = searchParams.get("q")?.toLowerCase() ?? "";
      const limit = Number(searchParams.get("limit"));
      const offset = Number(searchParams.get("cursor") ?? 0);
      const matches = academies.filter(({ name, slug }) =>
        [name.toLowerCase(), slug].some((value) => value.includes(query)),
      );
      return route.fulfill({
        json: {
          items: matches.slice(offset, offset + limit).map((academy) => ({
            ...academy,
            host: `${academy.slug}.courtmastr.com`,
            logo_url: null,
            sport: "Badminton",
            city: null,
          })),
          next_cursor: matches.length > offset + limit ? String(offset + limit) : null,
        },
      });
    });
  });

  test("limits browsing and searches beyond the first page", async ({ page, baseURL }) => {
    await page.goto(hubUrl(baseURL));
    const rows = page.getByTestId(/^hub-academy-/);
    await expect(rows).toHaveCount(10);
    await expect(page.getByRole("button", { name: "Show more" })).toHaveCount(0);
    await page.getByTestId("hub-search").fill("shuttle");
    await page.getByRole("button", { name: "Show more" }).click();
    await expect(page.getByTestId("hub-academy-shuttle-12")).toBeVisible();
    await page.getByTestId("hub-search").fill("Shuttle Club 12");
    await expect(rows).toHaveCount(1);
    await expect(page.getByTestId("hub-academy-shuttle-12")).toBeVisible();
  });

  test("finds the picker from product sign-in and the homepage", async ({ page, baseURL }) => {
    await page.goto(new URL("/login", hubUrl(baseURL)).toString());
    await expect(page).toHaveURL(hubUrl(baseURL));
    await expect(page.getByTestId("hub-search")).toBeVisible();

    await page.goto(new URL("/", hubUrl(baseURL)).toString());
    await page.getByRole("link", { name: "Find your academy" }).click();
    await expect(page).toHaveURL(hubUrl(baseURL, "?switch=1"));
    await expect(page.getByTestId("hub-search")).toBeVisible();
  });

  test("keeps a legacy BLNO sign-in return path on the shared host", async ({ request, baseURL }) => {
    const legacy = new URL("/login?returnTo=%2Fparent%2Fpayments", hubUrl(baseURL));
    const response = await request.get(legacy.toString(), { maxRedirects: 0 });
    expect(response.status()).toBe(200);
    expect(await response.text()).toContain("link-register");
  });
  test("lists academies, searches, and opens the chosen academy's sign-in", async ({
    page,
    baseURL,
  }) => {
    await stubAcademyHosts(page);
    await page.goto(hubUrl(baseURL));

    await expect(page.getByTestId("hub-academy-blno-academy")).toBeVisible();
    await expect(page.getByTestId("hub-academy-demo-academy")).toBeVisible();

    await page.getByTestId("hub-search").fill("zzz-no-such-academy");
    await expect(page.getByTestId("hub-no-results")).toBeVisible();
    await page.getByTestId("hub-search").fill("blno");
    await expect(page.getByTestId("hub-academy-demo-academy")).toHaveCount(0);

    await page.getByTestId("hub-academy-blno-academy").click();
    await page.waitForURL(BLNO_LOGIN);
  });

  test("remembers the choice, auto-opens it, and lets the visitor stay", async ({
    page,
    baseURL,
  }) => {
    // The academy answers 204, so the browser records each navigation but stays
    // on the hub; a fake clock keeps the auto-open pause from racing the clicks.
    await page.route(/^https:\/\/[a-z0-9-]+\.courtmastr\.com\//, (route) =>
      route.fulfill({ status: 204, body: "" }),
    );
    await page.clock.install();
    await page.goto(hubUrl(baseURL));
    const chosen = page.waitForRequest(BLNO_LOGIN);
    await page.getByTestId("hub-academy-blno-academy").click();
    await chosen;
    expect(await page.evaluate((key) => window.localStorage.getItem(key), LAST_KEY)).toContain(
      '"autoOpen":true',
    );

    // Back on the hub, the saved academy opens on its own after a short pause.
    await page.goto(hubUrl(baseURL));
    await expect(page.getByTestId("hub-auto-open")).toContainText("BLNO Academy");
    const autoOpened = page.waitForRequest(BLNO_LOGIN);
    await page.clock.runFor(2000);
    await autoOpened;

    // ...unless the visitor chooses to stay.
    await page.goto(hubUrl(baseURL));
    await expect(page.getByTestId("hub-auto-open")).toContainText("BLNO Academy");
    await page.getByTestId("hub-auto-open-cancel").click();
    await expect(page.getByTestId("hub-last-academy")).toBeVisible();
    await expect(page.getByTestId("hub-auto-open-toggle")).not.toBeChecked();

    await page.goto(hubUrl(baseURL));
    await expect(page.getByTestId("hub-auto-open")).toHaveCount(0);
    await expect(page.getByTestId("hub-last-academy")).toBeVisible();
  });

  test("?switch=1 never auto-opens", async ({ page, baseURL }) => {
    await page.addInitScript(
      ([key]) =>
        window.localStorage.setItem(
          key,
          JSON.stringify({ host: "blno-academy.courtmastr.com", name: "BLNO Academy", autoOpen: true }),
        ),
      [LAST_KEY],
    );
    await page.goto(hubUrl(baseURL, "?switch=1"));
    await expect(page.getByTestId("hub-last-academy")).toBeVisible();
    await expect(page.getByTestId("hub-auto-open")).toHaveCount(0);
  });

  test("reopening the last academy keeps auto-open off", async ({ page, baseURL }) => {
    // 204 keeps the page on the hub, so storage can be read without a cross-origin hop.
    await page.route(/^https:\/\/[a-z0-9-]+\.courtmastr\.com\//, (route) => route.fulfill({ status: 204 }));
    await page.addInitScript(
      ([key]) =>
        window.localStorage.setItem(
          key,
          JSON.stringify({ host: "blno-academy.courtmastr.com", name: "BLNO Academy", autoOpen: false }),
        ),
      [LAST_KEY],
    );
    await page.goto(hubUrl(baseURL));
    const navigation = page.waitForRequest(BLNO_LOGIN);
    await page.getByTestId("hub-last-academy").getByRole("button", { name: "BLNO Academy" }).click();
    await navigation;
    const saved = await page.evaluate((key) => window.localStorage.getItem(key), LAST_KEY);
    expect(JSON.parse(saved ?? "{}")).toMatchObject({ autoOpen: false });
  });

  test("a tampered saved academy is ignored", async ({ page, baseURL }) => {
    await page.addInitScript(
      ([key]) =>
        window.localStorage.setItem(key, JSON.stringify({ host: "evil.example", name: "Evil", autoOpen: true })),
      [LAST_KEY],
    );
    await page.goto(hubUrl(baseURL));
    await expect(page.getByTestId("hub-academy-blno-academy")).toBeVisible();
    await expect(page.getByTestId("hub-auto-open")).toHaveCount(0);
    await expect(page.getByTestId("hub-last-academy")).toHaveCount(0);
  });

  test("an invite link must be a CourtMastr academy link", async ({ page, baseURL }) => {
    await stubAcademyHosts(page);
    await page.goto(hubUrl(baseURL));
    await page.getByTestId("hub-invite-toggle").click();

    for (const hostile of [
      "https://evil.com/.courtmastr.com/invite",
      "https://courtmastr.com.evil.com/invite",
      "javascript:alert(1)",
      "//evil.com/invite",
    ]) {
      await page.getByTestId("hub-invite-input").fill(hostile);
      await page.getByRole("button", { name: "Open invite" }).click();
      await expect(page.getByTestId("hub-invite-error")).toBeVisible();
      expect(new URL(page.url()).hostname).toBe("127.0.0.1");
    }

    const invite = "https://blno-academy.courtmastr.com/auth/invite?token=e2e-token";
    await page.getByTestId("hub-invite-input").fill(invite);
    await page.getByRole("button", { name: "Open invite" }).click();
    await page.waitForURL(invite);
  });

  test("the demo card links to the demo academy", async ({ page, baseURL }) => {
    await page.goto(hubUrl(baseURL));
    await expect(page.getByTestId("hub-demo-link")).toHaveAttribute(
      "href",
      "https://demo-academy.courtmastr.com/login?from=hub",
    );
  });

  test("a tenant host has no hub", async ({ page }) => {
    const response = await page.goto("/app");
    expect(response?.status()).toBe(404);
  });
});

test("a hub forward skips the login form for a signed-in visitor", async ({ page }) => {
  await page.goto("/login?from=hub");
  await expect(page).not.toHaveURL(/\/login/);
});

test.describe("switch academy links", () => {
  test("show on the login page inside the app only", async ({ page }) => {
    await page.goto("/login");
    await expect(page.getByTestId("link-register")).toBeVisible();
    await expect(page.getByTestId("switch-academy-link")).toHaveCount(0);

    await pretendNativeApp(page);
    await page.goto("/login");
    await expect(page.getByTestId("switch-academy-link")).toHaveAttribute(
      "href",
      "https://academy.courtmastr.com/app?switch=1",
    );
  });

  test("stay hidden in an app build without the hub marker", async ({ page }) => {
    await pretendNativeApp(page, { hubBuild: false });
    await page.goto("/login");
    await expect(page.getByTestId("link-register")).toBeVisible();
    await expect(page.getByTestId("switch-academy-link")).toHaveCount(0);
  });

  test("show on the 404 page inside the app", async ({ page }) => {
    await pretendNativeApp(page);
    await page.goto("/no-such-page-e2e");
    await expect(page.getByText("Page not found")).toBeVisible();
    await expect(page.getByTestId("switch-academy-link")).toBeVisible();
  });
});
